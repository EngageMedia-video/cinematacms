import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import yaml

from scripts.check_agent_safe_lane import (
    BASELINES,
    basedpyright_entries,
    baseline_errors,
    debt_errors,
    directive_errors,
    error_budget,
    eslint_entries,
    file_debt,
    main,
    patch_bump_errors,
    ratchet_rule_errors,
    ruff_entries,
    scope_errors,
    suppression_errors,
)

REPOSITORY = Path(__file__).resolve().parents[1]
WORKFLOW = REPOSITORY / ".github" / "workflows" / "agent-safe-lane.yml"

RUFF = "config/ruff-ratchet.json"
ESLINT = "frontend/eslint-suppressions.json"
PYRIGHT = ".basedpyright/baseline.json"


def ruff_text(baseline, rules=("B904", "S110")):
    return json.dumps({"baseline": baseline, "rules": list(rules)})


def eslint_text(suppressions):
    return json.dumps(
        {path: {rule: {"count": count} for rule, count in rules.items()} for path, rules in suppressions.items()}
    )


def pyright_text(errors):
    error = {"range": {"startColumn": 1, "endColumn": 2, "lineCount": 1}}
    return json.dumps({"files": {path: [{**error, "code": code} for code in codes] for path, codes in errors.items()}})


def entries(**baselines):
    """Every tracked baseline, empty unless given: entries(ruff={...}, eslint={...}, pyright={...})."""
    counts = {RUFF: Counter(), ESLINT: Counter(), PYRIGHT: Counter()}
    for key, name in (("ruff", RUFF), ("eslint", ESLINT), ("pyright", PYRIGHT)):
        counts[name].update(baselines.get(key, {}))
    return counts


def diff_adding(path, *lines, removed=()):
    body = "".join(f"-{line}\n" for line in removed) + "".join(f"+{line}\n" for line in lines)
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n{body}"


def merged(number, day, *labels):
    return {"number": number, "mergedAt": f"2026-12-{day:02d}T00:00:00Z", "labels": [{"name": n} for n in labels]}


class BaselineParsingTests(unittest.TestCase):
    def test_each_baseline_counts_its_entries(self):
        self.assertEqual(ruff_entries(ruff_text({"a.py": {"B904": 2, "S110": 1}})).total(), 3)
        self.assertEqual(eslint_entries(eslint_text({"src/a.js": {"no-unused-vars": 4}})).total(), 4)
        self.assertEqual(
            basedpyright_entries(pyright_text({"./a.py": ["reportCallIssue", "reportCallIssue"]})),
            Counter({("./a.py", "reportCallIssue"): 2}),
        )

    def test_the_three_tracked_baselines(self):
        self.assertEqual(set(BASELINES), {RUFF, ESLINT, PYRIGHT})

    def test_a_count_that_is_not_a_positive_integer_is_rejected(self):
        # A negative count would lower the total without a fix; True counts as 1 in a Counter.
        for count in (-3, 0, True, 1.5, "2", None):
            with self.subTest(count=count):
                with self.assertRaisesRegex(ValueError, "positive integer"):
                    ruff_entries(ruff_text({"a.py": {"B904": count}}))
                with self.assertRaisesRegex(ValueError, "positive integer"):
                    eslint_entries(eslint_text({"src/a.js": {"no-unused-vars": count}}))

    def test_a_malformed_basedpyright_baseline_is_rejected(self):
        # basedpyright counts error objects, so a count cannot go below zero; a malformed shape must not pass.
        for text in (
            json.dumps({"files": []}),
            json.dumps({"files": {"./a.py": {"code": "reportCallIssue"}}}),
            json.dumps({"files": {"./a.py": ["reportCallIssue"]}}),
            json.dumps({"files": {"./a.py": [{"code": 3}]}}),
            json.dumps({"files": {"./a.py": [{}]}}),
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                basedpyright_entries(text)

    def test_debt_is_counted_per_repository_path(self):
        counted = {
            RUFF: ruff_entries(ruff_text({"users/a.py": {"B904": 2}})),
            ESLINT: eslint_entries(eslint_text({"src/a.js": {"no-unused-vars": 3}})),
            PYRIGHT: basedpyright_entries(pyright_text({"./users/a.py": ["reportCallIssue"]})),
        }
        self.assertEqual(file_debt(counted), Counter({"users/a.py": 3, "frontend/src/a.js": 3}))


class ScopeTests(unittest.TestCase):
    def test_accepts_source_files_and_baselines(self):
        paths = ["uploader/views.py", "frontend/src/features/search/Search.jsx", RUFF, ESLINT, PYRIGHT]
        self.assertEqual(scope_errors(paths, dependabot=False), [])

    def test_rejects_each_denied_category(self):
        for path in [
            "files/migrations/0050_add_field.py",
            "deploy/apply-release-config.sh",
            "restart_script.sh",
            ".github/workflows/ci.yml",
            "cms/settings.py",
            "cms/test_settings.py",
            "users/password_validators.py",
            "files/secure_media_views.py",
            "cms/auth_backends.py",
            "scripts/check_agent_safe_lane.py",
            "scripts/check_ruff_ratchet.py",
            "frontend/eslint.config.mjs",
            "frontend/vite.config.js",
        ]:
            with self.subTest(path=path):
                self.assertEqual(len(scope_errors([path], dependabot=False)), 1)

    def test_rejects_files_that_are_not_source(self):
        for path in ["README.md", "templates/root.html", ".pre-commit-config.yaml", "Makefile", "uv.lock"]:
            with self.subTest(path=path):
                self.assertEqual(len(scope_errors([path], dependabot=False)), 1)

    def test_rejects_security_and_settings_modules_whatever_their_name(self):
        for path in [
            "cms/env_schema.py",
            "cms/csp.py",
            "cms/permissions.py",
            "users/middleware.py",
            "users/adapter.py",
            "files/token_utils.py",
            "files/tests/test_restricted_media_views.py",
        ]:
            with self.subTest(path=path):
                self.assertEqual(len(scope_errors([path], dependabot=False)), 1)

    def test_dependabot_bump_changes_only_manifests_and_lockfiles(self):
        allowed = ["uv.lock", "pyproject.toml", "requirements.txt", "frontend/pnpm-lock.yaml"]
        allowed.append("frontend/packages/vjs-plugin/package.json")
        self.assertEqual(scope_errors(allowed, dependabot=True), [])
        self.assertEqual(len(scope_errors(["uploader/views.py", RUFF], dependabot=True)), 2)


class DebtTests(unittest.TestCase):
    def test_a_file_whose_own_entries_shrink_passes(self):
        base = Counter({"uploader/views.py": 2, "frontend/src/a.js": 1})
        head = Counter({"uploader/views.py": 1})
        self.assertEqual(debt_errors(["uploader/views.py", "frontend/src/a.js", RUFF], base, head), [])

    def test_a_file_without_baseline_entries_is_outside_the_lane(self):
        # A new or unlisted module, such as one that signs links, has no tracked debt to burn down.
        for path in ("users/signing.py", "files/new_helper.py", "frontend/src/features/x/New.jsx"):
            with self.subTest(path=path):
                errors = debt_errors([path], Counter({"uploader/views.py": 1}), Counter())
                self.assertEqual(errors, [f"{path}: holds no baseline entry at the merge base, so outside the lane"])

    def test_a_file_whose_entries_do_not_shrink_is_outside_the_lane(self):
        errors = debt_errors(["users/a.py"], Counter({"users/a.py": 2}), Counter({"users/a.py": 2}))
        self.assertEqual(errors, ["users/a.py: its own baseline entries do not shrink, so outside the lane"])


class BaselineTests(unittest.TestCase):
    def test_a_shrinking_baseline_passes(self):
        base = entries(ruff={("uploader/views.py", "B904"): 1, ("users/x.py", "B904"): 4})
        head = entries(ruff={("users/x.py", "B904"): 4})
        errors, report = baseline_errors(base, head, dependabot=False)
        self.assertEqual(errors, [])
        self.assertIn("all baselines: 5 -> 4 (-1)", report)

    def test_rejects_an_increase_in_each_baseline(self):
        for key in ("ruff", "eslint", "pyright"):
            with self.subTest(baseline=key):
                # The total falls from 4 to 2, but one entry grows.
                base = entries(**{key: {("a", "R"): 1, ("b", "R"): 3}})
                head = entries(**{key: {("a", "R"): 2}})
                errors, _ = baseline_errors(base, head, dependabot=False)
                self.assertEqual(
                    errors, [f"{ {'ruff': RUFF, 'eslint': ESLINT, 'pyright': PYRIGHT}[key] }: a R grows from 1 to 2"]
                )

    def test_rejects_a_new_entry_even_when_the_total_falls(self):
        base = entries(eslint={("src/a.js", "no-unused-vars"): 5})
        head = entries(eslint={("src/a.js", "no-unused-vars"): 2, ("src/b.js", "no-unused-vars"): 1})
        errors, _ = baseline_errors(base, head, dependabot=False)
        self.assertEqual(errors, [f"{ESLINT}: src/b.js no-unused-vars grows from 0 to 1"])

    def test_burn_down_must_shrink_the_total(self):
        same = entries(ruff={("a.py", "B904"): 1})
        errors, _ = baseline_errors(same, same, dependabot=False)
        self.assertEqual(len(errors), 1)
        self.assertIn("no baseline shrinks", errors[0])

    def test_dependabot_bump_may_leave_baselines_unchanged(self):
        same = entries(ruff={("a.py", "B904"): 1})
        self.assertEqual(baseline_errors(same, same, dependabot=True)[0], [])

    def test_rejects_a_deleted_baseline(self):
        base = entries(ruff={("a.py", "B904"): 1})
        head = {**entries(), RUFF: None}
        errors, _ = baseline_errors(base, head, dependabot=False)
        self.assertIn(f"{RUFF}: deleted; the lane only shrinks baselines", errors)


class RatchetRuleTests(unittest.TestCase):
    def test_rejects_dropping_a_ratcheted_rule(self):
        errors = ratchet_rule_errors(ruff_text({}, ["B904", "S110"]), ruff_text({}, ["S110"]))
        self.assertEqual(errors, [f"{RUFF}: stops ratcheting B904; the lane fixes violations, never drops a rule"])

    def test_keeping_or_adding_rules_passes(self):
        self.assertEqual(ratchet_rule_errors(ruff_text({}, ["B904"]), ruff_text({}, ["B904", "G004"])), [])


class SuppressionTests(unittest.TestCase):
    def test_rejects_each_added_suppression(self):
        for line in [
            "x = 1  # noqa: E501",
            "x = 1  #noqa",
            "x = f()  # pyright: ignore[reportCallIssue]",
            "x = f()  # basedpyright: ignore",
            "x = f()  # type: ignore",
            "// eslint-disable-next-line no-unused-vars",
            "/* eslint-disable */",
            "// @ts-expect-error",
            "# ruff: noqa: B904",
            "# flake8: noqa",
            "# pyright: basic",
            "# pyright: reportAttributeAccessIssue=false",
            "/* eslint no-unused-vars: off */",
            "# ruff: disable[B904]",
            "# isort: skip",
            "# isort: skip_file",
            "/* global jQuery */",
            "// @ts-nocheck",
        ]:
            with self.subTest(line=line):
                self.assertEqual(len(suppression_errors("a.py", diff_adding("a.py", line))), 1)

    def test_removed_suppressions_and_clean_lines_pass(self):
        diff = diff_adding("a.py", "    raise PermissionDenied() from None", removed=["x = 1  # noqa: B904"])
        self.assertEqual(suppression_errors("a.py", diff), [])

    def test_names_the_file_of_the_added_line(self):
        diff = diff_adding("src/b.js", "// eslint-disable-line")
        self.assertEqual(
            suppression_errors("src/b.js", diff), ["src/b.js: adds an inline suppression: // eslint-disable-line"]
        )


class DirectiveTests(unittest.TestCase):
    """The suppression directives of a whole changed file, compared between the merge base and the head."""

    def test_rejects_each_new_directive(self):
        cases = {
            "a.py": [
                "x = 1  # noqa: B904",
                "# ruff: noqa",
                "# ruff: disable[B904]",
                "# isort: skip_file",
                "import os  # isort: skip",
                "x = f()  # type: ignore[attr-defined]",
                "x = f()  # pyright: ignore",
                "# basedpyright: basic",
                "# flake8: noqa",
            ],
            "a.js": [
                "/* eslint-disable */",
                "f(); // eslint-disable-line no-console",
                "// eslint-disable-next-line no-unused-vars",
                "/*\n  eslint no-console: off\n*/",
                "/* eslint-disable\n   no-console,\n   no-alert */",
                "/* global jQuery */",
                "/*\n globals $ */",
                "/* exported init */",
                "// @ts-ignore",
                "// @ts-expect-error",
                "// @ts-nocheck",
            ],
        }
        for path, texts in cases.items():
            for text in texts:
                with self.subTest(path=path, text=text):
                    self.assertEqual(len(directive_errors(path, "x = 1\n", f"x = 1\n{text}\n")), 1)

    def test_rejects_widening_a_directive_in_place(self):
        self.assertEqual(len(directive_errors("a.py", "f()  # noqa: E501\n", "f()  # noqa\n")), 1)
        base = "/* eslint-disable\n   no-console */\n"
        head = "/* eslint-disable\n   no-console,\n   no-alert */\n"
        self.assertEqual(len(directive_errors("a.js", base, head)), 1)

    def test_rejects_a_directive_in_a_new_file(self):
        self.assertEqual(len(directive_errors("new.py", None, "import os  # noqa: F401\n")), 1)

    def test_kept_moved_and_removed_directives_pass(self):
        base = "a = 1  # noqa: E501\nb = 2\n"
        self.assertEqual(directive_errors("a.py", base, "a = 1  # noqa: E501\nb = 3\n"), [])
        self.assertEqual(directive_errors("a.py", base, "b = 2\n"), [])
        self.assertEqual(directive_errors("a.py", base, None), [])
        self.assertEqual(directive_errors("a.py", "a = 1  # noqa: E501\n", "x = 0\na = 1  # noqa: E501\n"), [])


class WorkflowTests(unittest.TestCase):
    """The workflow judges the pull request with the base branch's code, and never runs the pull request's own."""

    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.safe_load(WORKFLOW.read_text())
        # PyYAML reads the key on: as True.
        cls.trigger = cls.workflow[True]
        cls.steps = cls.workflow["jobs"]["lane"]["steps"]

    def test_runs_the_base_branch_workflow_on_every_change_of_the_pull_request(self):
        self.assertEqual(set(self.trigger), {"pull_request_target"})
        self.assertEqual(
            set(self.trigger["pull_request_target"]["types"]),
            {"opened", "edited", "synchronize", "reopened", "labeled", "unlabeled"},
        )

    def test_holds_a_read_only_token(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read", "pull-requests": "read"})
        self.assertNotIn("permissions", self.workflow["jobs"]["lane"])

    def test_checks_out_only_the_base_commit_without_credentials(self):
        checkouts = [step for step in self.steps if str(step.get("uses", "")).startswith("actions/checkout@")]
        self.assertEqual(len(checkouts), 1)
        self.assertEqual(checkouts[0]["with"]["ref"], "${{ github.event.pull_request.base.sha }}")
        self.assertIs(checkouts[0]["with"]["persist-credentials"], False)

    def test_fetches_the_head_only_as_git_objects(self):
        runs = "\n".join(step.get("run", "") for step in self.steps)
        self.assertIn('git fetch --no-tags --no-recurse-submodules origin "$HEAD_SHA"', runs)
        # A command at the start of a line or after git, a pipe or a separator, so "--state merged" is not one.
        for command in ("checkout", "switch", "worktree", "reset", "merge", "pip", "uv", "pnpm", "npm", "make"):
            self.assertNotRegex(runs, rf"(?m)(^\s*|\bgit\s+|[;&|]\s*){command}\b", command)

    def test_every_value_reaches_the_shell_through_the_environment(self):
        for step in self.steps:
            with self.subTest(step=step.get("name")):
                self.assertNotIn("${{", step.get("run", ""))

    def test_runs_the_checker_of_the_base_checkout(self):
        runs = [step.get("run", "") for step in self.steps]
        self.assertTrue(any("python3 scripts/check_agent_safe_lane.py --error-budget" in run for run in runs))
        self.assertTrue(any('--dependabot-title="$PR_TITLE"' in run for run in runs))


class PatchBumpTests(unittest.TestCase):
    def test_accepts_a_single_patch_bump(self):
        self.assertEqual(patch_bump_errors("Bump django from 5.2.1 to 5.2.2"), [])
        self.assertEqual(patch_bump_errors("chore(deps): bump vite from 7.0.1 to 7.0.3 in /frontend"), [])
        grouped = "build(deps): bump django from 5.2.1 to 5.2.4 in the python-dependencies group across 1 directory"
        self.assertEqual(patch_bump_errors(grouped), [])

    def test_rejects_minor_major_and_grouped_bumps(self):
        for title in [
            "Bump django from 5.2.1 to 5.3.0",
            "Bump celery from 5.4.0 to 6.0.0",
            "build(deps): bump the python-dependencies group across 1 directory with 34 updates",
            "build(deps): bump python-dateutil from 2.9.0.post0 to 4.0.0 in the python-dependencies group",
            "Bump redis from 5.2 to 5.3",
        ]:
            with self.subTest(title=title):
                self.assertEqual(len(patch_bump_errors(title)), 1)


class ErrorBudgetTests(unittest.TestCase):
    def test_one_rework_in_the_window_keeps_the_lane_open(self):
        prs = [merged(n, n) for n in range(1, 10)] + [merged(10, 10, "agent-safe:rework")]
        self.assertEqual(error_budget(prs).errors, [])

    def test_two_failures_in_the_window_pause_the_lane(self):
        prs = [merged(n, n) for n in range(1, 9)]
        prs += [merged(9, 9, "agent-safe:rework"), merged(10, 10, "agent-safe:revert")]
        errors = error_budget(prs).errors
        self.assertEqual(len(errors), 1)
        self.assertIn("#10 (revert), #9 (rework)", errors[0])

    def test_only_the_last_ten_merged_count(self):
        old_failures = [merged(1, 1, "agent-safe:rework"), merged(2, 2, "agent-safe:revert")]
        result = error_budget(old_failures + [merged(n, n) for n in range(3, 13)])
        self.assertEqual(result.errors, [])
        self.assertEqual(result.report, ["0 of the last 10 agent-safe pull requests needed rework or a revert"])

    def test_fewer_than_ten_pull_requests(self):
        self.assertEqual(error_budget([]).errors, [])
        self.assertEqual(
            len(error_budget([merged(1, 1, "agent-safe:rework"), merged(2, 2, "agent-safe:rework")]).errors), 1
        )

    def test_a_failure_stops_counting_once_its_check_exists(self):
        prs = [merged(1, 1, "agent-safe:rework", "agent-safe:check-added"), merged(2, 2, "agent-safe:revert")]
        self.assertEqual(error_budget(prs).errors, [])


class CommandTests(unittest.TestCase):
    def setUp(self):
        # A git hook exports GIT_DIR and GIT_INDEX_FILE, which would point these
        # git commands at the contributor's repository instead of the temporary one.
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        patcher = mock.patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "--quiet", "--initial-branch=main")
        self.commit(
            {
                RUFF: ruff_text({"uploader/views.py": {"B904": 1}, "users/a.py": {"B904": 2}}),
                ESLINT: eslint_text({"src/a.js": {"no-unused-vars": 1}}),
                PYRIGHT: pyright_text({"./users/a.py": ["reportCallIssue"]}),
                "uploader/views.py": "except Media.DoesNotExist:\n    raise PermissionDenied()\n",
            }
        )
        self.git("checkout", "--quiet", "-b", "burn-down")

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def commit(self, files):
        for path, text in files.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text)
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", "change")

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv), root=self.root)
        return code, out.getvalue() + err.getvalue()

    def burn_down(self, source="except Media.DoesNotExist:\n    raise PermissionDenied() from None\n"):
        self.commit({RUFF: ruff_text({"users/a.py": {"B904": 2}}), "uploader/views.py": source})

    def test_a_burn_down_passes(self):
        self.burn_down()
        code, output = self.run_main("--base-ref", "main", "--head-ref", "HEAD")
        self.assertEqual(code, 0, output)
        self.assertIn(f"{RUFF}: 3 -> 2 (-1)", output)
        self.assertIn("agent-safe lane: pass", output)

    def test_a_suppression_instead_of_a_fix_fails(self):
        self.burn_down("except Media.DoesNotExist:\n    raise PermissionDenied()  # noqa: B904\n")
        code, output = self.run_main("--base-ref", "main")
        self.assertEqual(code, 1)
        self.assertIn("uploader/views.py: adds an inline suppression", output)

    def test_an_out_of_scope_file_and_a_growing_baseline_fail(self):
        self.commit(
            {
                ".github/workflows/ci.yml": "on: push\n",
                PYRIGHT: pyright_text({"./users/a.py": ["reportCallIssue", "reportCallIssue"]}),
            }
        )
        code, output = self.run_main("--base-ref", "main")
        self.assertEqual(code, 1)
        self.assertIn(".github/workflows/ci.yml: a workflow or repository automation file", output)
        self.assertIn("./users/a.py reportCallIssue grows from 1 to 2", output)

    def test_dropping_a_rule_to_empty_its_entries_fails(self):
        self.commit({RUFF: ruff_text({}, ["S110"])})
        code, output = self.run_main("--base-ref", "main")
        self.assertEqual(code, 1)
        self.assertIn("stops ratcheting B904", output)

    def test_compares_with_the_merge_base_not_the_moved_base(self):
        self.burn_down()
        self.git("checkout", "--quiet", "main")
        self.commit({ESLINT: eslint_text({})})
        self.git("checkout", "--quiet", "burn-down")
        code, output = self.run_main("--base-ref", "main")
        self.assertEqual(code, 0, output)
        self.assertIn(f"{ESLINT}: 1 -> 1 (+0)", output)

    def test_an_unknown_ref_is_a_usage_error(self):
        code, output = self.run_main("--base-ref", "origin/nowhere")
        self.assertEqual(code, 2)
        self.assertIn("--base-ref 'origin/nowhere' is not a commit in this repository", output)

    def test_a_negative_count_that_lowers_the_total_fails(self):
        self.commit({RUFF: ruff_text({"uploader/views.py": {"B904": 1}, "users/a.py": {"B904": 2, "S110": -5}})})
        code, output = self.run_main("--base-ref", "main")
        self.assertNotEqual(code, 0)
        self.assertIn("users/a.py S110 has the count -5", output)

    def test_a_multi_line_eslint_block_comment_fails(self):
        self.commit(
            {ESLINT: eslint_text({}), "frontend/src/a.js": "/*\n  eslint no-unused-vars: off\n*/\nconst unused = 1;\n"}
        )
        code, output = self.run_main("--base-ref", "main")
        self.assertEqual(code, 1)
        self.assertIn("frontend/src/a.js: adds the suppression /* eslint no-unused-vars: off */", output)

    def test_moving_a_suppression_to_another_line_fails(self):
        self.git("checkout", "--quiet", "main")
        self.commit({"users/a.py": "a = 1  # noqa: S110\nb = 2\n"})
        self.git("checkout", "--quiet", "-B", "burn-down")
        self.commit(
            {
                RUFF: ruff_text({"uploader/views.py": {"B904": 1}, "users/a.py": {"B904": 1}}),
                "users/a.py": "a = 1\nb = 2  # noqa: S110\n",
            }
        )
        code, output = self.run_main("--base-ref", "main")
        self.assertEqual(code, 1)
        self.assertIn("users/a.py: adds an inline suppression: b = 2  # noqa: S110", output)

    def test_a_file_without_baseline_entries_fails_even_beside_a_burn_down(self):
        self.burn_down()
        self.commit({"users/signing.py": "SECRET_LENGTH = 32\n"})
        code, output = self.run_main("--base-ref", "main")
        self.assertEqual(code, 1)
        self.assertIn("users/signing.py: holds no baseline entry at the merge base", output)

    def test_a_burn_down_in_a_file_with_a_non_ascii_name_passes(self):
        self.git("checkout", "--quiet", "main")
        self.commit(
            {
                RUFF: ruff_text(
                    {"uploader/views.py": {"B904": 1}, "users/a.py": {"B904": 2}, "users/café.py": {"B904": 1}}
                ),
                "users/café.py": "except KeyError:\n    raise ValueError()\n",
            }
        )
        self.git("checkout", "--quiet", "-B", "burn-down")
        self.commit(
            {
                RUFF: ruff_text({"uploader/views.py": {"B904": 1}, "users/a.py": {"B904": 2}}),
                "users/café.py": "except KeyError:\n    raise ValueError() from None\n",
            }
        )
        code, output = self.run_main("--base-ref", "main")
        self.assertEqual(code, 0, output)

    def test_reads_the_error_budget_from_a_file(self):
        outcomes = self.root / "outcomes.json"
        outcomes.write_text(json.dumps([merged(1, 1, "agent-safe:rework"), merged(2, 2, "agent-safe:revert")]))
        code, output = self.run_main("--error-budget", str(outcomes))
        self.assertEqual(code, 1)
        self.assertIn("error budget spent by #2 (revert), #1 (rework)", output)


class PilotTests(unittest.TestCase):
    PILOT = "a8ddd903"

    def test_the_pilot_burn_down_still_passes(self):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        present = subprocess.run(
            ["git", "cat-file", "-e", f"{self.PILOT}^{{commit}}"], cwd=REPOSITORY, env=environment, capture_output=True
        )
        if present.returncode != 0:
            self.skipTest(f"the pilot commit {self.PILOT} is not in this clone")
        out = io.StringIO()
        with mock.patch.dict(os.environ, environment, clear=True), contextlib.redirect_stdout(out):
            code = main(["--base-ref", f"{self.PILOT}~1", "--head-ref", self.PILOT], root=REPOSITORY)
        self.assertEqual(code, 0, out.getvalue())


if __name__ == "__main__":
    unittest.main()
