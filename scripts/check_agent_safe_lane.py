"""Hold an agent-safe pull request to the burn-down lane in docs/technical/agent-safe-lane.md.

Scope mode compares --head-ref with the commit where it branched from --base-ref:

- every changed file is in the lane's scope: a source file that held baseline
  entries at the merge base and holds fewer at the head, outside the denied
  categories,
- no entry of a tracked baseline grows, and for a burn-down the baselines
  hold fewer entries in all,
- no changed file holds a suppression directive that it did not hold at the
  merge base, and no added line carries one.

Error-budget mode reads the merged agent-safe pull requests, as
`gh pr list --json number,mergedAt,labels` prints them, and fails when more
than one of the last ten needed human rework or a revert.

It reads only git objects and its input, never the working tree, so CI can run
the base branch's copy of it against a pull request.

Usage:
    check_agent_safe_lane.py --base-ref origin/main [--head-ref HEAD] [--dependabot-title TITLE]
    check_agent_safe_lane.py --error-budget outcomes.json   (- reads standard input)

Exit status: 0 when the lane holds, 1 when it does not, 2 for a usage error, a
ref that does not resolve or a baseline it cannot read, such as a count that is
not a positive integer.
"""

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

type Entries = Counter[tuple[str, str]]


def counted(path: str, rule: str, count: object) -> int:
    """A negative count would lower the total without a fix, and json reads true as a bool that counts as 1."""
    if type(count) is not int or count < 1:
        raise ValueError(f"{path} {rule} has the count {count!r}; a baseline count is a positive integer")
    return count


def ruff_entries(text: str) -> Entries:
    baseline = json.loads(text)["baseline"]
    return Counter(
        {(path, code): counted(path, code, count) for path, codes in baseline.items() for code, count in codes.items()}
    )


def eslint_entries(text: str) -> Entries:
    suppressions = json.loads(text)
    return Counter(
        {
            (path, rule): counted(path, rule, entry["count"])
            for path, rules in suppressions.items()
            for rule, entry in rules.items()
        }
    )


def basedpyright_entries(text: str) -> Entries:
    """basedpyright lists one object per error, so the count is a list's length and cannot go below zero."""
    files = json.loads(text)["files"]
    if not isinstance(files, dict):
        raise ValueError("files is not an object of paths")
    entries: Entries = Counter()
    for path, errors in files.items():
        if not isinstance(errors, list) or not all(
            isinstance(error, dict) and isinstance(error.get("code"), str) for error in errors
        ):
            raise ValueError(f"{path}: each error must be an object with a code")
        entries.update((path, error["code"]) for error in errors)
    return entries


RUFF_RATCHET = "config/ruff-ratchet.json"
ESLINT_SUPPRESSIONS = "frontend/eslint-suppressions.json"
BASELINES: dict[str, Callable[[str], Entries]] = {
    RUFF_RATCHET: ruff_entries,
    ESLINT_SUPPRESSIONS: eslint_entries,
    ".basedpyright/baseline.json": basedpyright_entries,
}


def repository_path(baseline: str, path: str) -> str:
    """ESLint names files from frontend/, basedpyright from ./, Ruff from the repository root."""
    return f"frontend/{path}" if baseline == ESLINT_SUPPRESSIONS else path.removeprefix("./")


def file_debt(entries: Mapping[str, Entries | None]) -> Counter[str]:
    """How many baseline entries each file holds, across the three baselines."""
    debt: Counter[str] = Counter()
    for baseline, counts in entries.items():
        for (path, _rule), count in (counts or Counter()).items():
            debt[repository_path(baseline, path)] += count
    return debt


SOURCE_SUFFIXES = (".py", ".pyi", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
UI_SUFFIXES = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".css", ".scss", ".html")
DEPENDENCY_FILES = (
    "pyproject.toml",
    "uv.lock",
    "requirements.txt",
    "frontend/package.json",
    "frontend/pnpm-lock.yaml",
    "frontend/packages/*/package.json",
)
# Applied to the files that hold baseline entries, which is the only set the lane can reach (see debt_errors).
SECURITY_WORDS = (
    "auth",
    "permission",
    "security",
    "secure",
    "password",
    "csrf",
    "oauth",
    "saml",
    "crypt",
    "secret",
    "token",
    "adapter",
    "middleware",
    "restricted",
)


def denied_reason(path: str) -> str | None:
    """Return why the lane never accepts a change to path, or None."""
    parts = PurePosixPath(path).parts
    name = parts[-1].lower()
    if parts[0] == ".github":
        return "a workflow or repository automation file"
    if parts[0] == "scripts":
        return "a repository check or script"
    if parts[0] == "deploy" or name.endswith(".sh"):
        return "a deploy script"
    if parts[0] == "cms":
        return "the project package (settings, environment schema, CSP, middleware, permissions)"
    if "migrations" in parts:
        return "a migration"
    if "settings" in name:
        return "a settings file"
    if any(word in part.lower() for part in parts for word in SECURITY_WORDS):
        return "an auth or security file"
    if ".config." in name or name.startswith(("eslint", "vite", "vitest", "tsconfig", "conftest")):
        return "tool configuration"
    return None


def ratchet_rule_errors(base_text: str | None, head_text: str | None) -> list[str]:
    """Dropping a rule from the ratchet would empty its baseline entries without a fix."""
    if base_text is None or head_text is None:
        return []
    dropped = set(json.loads(base_text)["rules"]) - set(json.loads(head_text)["rules"])
    return [
        f"{RUFF_RATCHET}: stops ratcheting {rule}; the lane fixes violations, never drops a rule"
        for rule in sorted(dropped)
    ]


def scope_errors(paths: list[str], dependabot: bool) -> list[str]:
    errors = []
    for path in paths:
        if dependabot:
            if not any(fnmatch.fnmatchcase(path, pattern) for pattern in DEPENDENCY_FILES):
                errors.append(f"{path}: a Dependabot bump in the lane changes only dependency manifests and lockfiles")
            continue
        if path in BASELINES:
            continue
        reason = denied_reason(path)
        if reason:
            errors.append(f"{path}: {reason} is outside the agent-safe lane")
        elif not path.endswith(SOURCE_SUFFIXES):
            errors.append(f"{path}: not a source file or tracked baseline, so outside the agent-safe lane")
    return errors


def debt_errors(paths: list[str], base_debt: Mapping[str, int], head_debt: Mapping[str, int]) -> list[str]:
    """A burn-down changes only files whose own baseline entries shrink.

    Baselines never gain entries, so the files the lane can reach are a closed set that only shrinks: a new or
    unlisted module, a security one included, is outside the lane without anyone naming it. scope_errors reports
    the denied and non-source paths.
    """
    errors = []
    for path in paths:
        if path in BASELINES or denied_reason(path) or not path.endswith(SOURCE_SUFFIXES):
            continue
        if not base_debt.get(path, 0):
            errors.append(f"{path}: holds no baseline entry at the merge base, so outside the lane")
        elif head_debt.get(path, 0) >= base_debt[path]:
            errors.append(f"{path}: its own baseline entries do not shrink, so outside the lane")
    return errors


def baseline_errors(
    base: Mapping[str, Entries | None], head: Mapping[str, Entries | None], dependabot: bool
) -> tuple[list[str], list[str]]:
    """Return (errors, report lines) for the baselines at the merge base and at head."""
    errors, report = [], []
    base_total = head_total = 0
    for name in BASELINES:
        before, after = base[name], head[name]
        if after is None:
            if before is not None:
                errors.append(f"{name}: deleted; the lane only shrinks baselines")
            continue
        before = before if before is not None else Counter()
        for (path, rule), count in sorted(after.items()):
            if count > before[(path, rule)]:
                errors.append(f"{name}: {path} {rule} grows from {before[(path, rule)]} to {count}")
        base_total += before.total()
        head_total += after.total()
        report.append(f"{name}: {before.total()} -> {after.total()} ({after.total() - before.total():+d})")
    report.append(f"all baselines: {base_total} -> {head_total} ({head_total - base_total:+d})")
    if not dependabot and head_total >= base_total:
        errors.append("no baseline shrinks; a burn-down must remove at least one baseline entry")
    return errors, report


# A comment that turns a check off: noqa, a ruff, flake8, isort, pyright, mypy or pylint directive, type: ignore,
# any ESLint comment, a global or exported declaration, or a @ts- directive. Over-matching is cheap, because only
# a directive that the merge base did not hold fails.
PYTHON_COMMENT = re.compile(r"#[^\n]*")
PYTHON_DIRECTIVE = re.compile(
    r"\bnoqa\b|\b(?:ruff|flake8|isort|pyright|basedpyright|mypy|pylint)\s*:|\btype\s*:\s*ignore", re.IGNORECASE
)
SCRIPT_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)|//[^\n]*", re.DOTALL)
SCRIPT_DIRECTIVE = re.compile(r"\beslint\b|@ts-(?:ignore|expect-error|nocheck)|^[/*\s]*(?:globals?|exported)\b", re.I)
PYTHON_SUFFIXES = (".py", ".pyi")


def directives(path: str, text: str | None) -> Counter[str]:
    """The suppression directives of a whole file, each as its comment's text with whitespace collapsed."""
    if text is None:
        return Counter()
    comment, directive = (
        (PYTHON_COMMENT, PYTHON_DIRECTIVE) if path.endswith(PYTHON_SUFFIXES) else (SCRIPT_COMMENT, SCRIPT_DIRECTIVE)
    )
    return Counter(
        " ".join(match.group().split()) for match in comment.finditer(text) if directive.search(match.group())
    )


def directive_errors(path: str, base_text: str | None, head_text: str | None) -> list[str]:
    """A directive the merge base did not hold, such as one widened in place or an ESLint block over lines."""
    added = directives(path, head_text) - directives(path, base_text)
    return [f"{path}: adds the suppression {text}" for text in sorted(added)]


# A line-level check on top of directive_errors, so a directive moved to the line of another violation also fails.
SUPPRESSION = re.compile(
    r"#.*(?:\bnoqa\b|\b(?:ruff|flake8|isort|pyright|basedpyright|mypy|pylint)\s*:|\btype\s*:\s*ignore)"
    r"|\beslint\b|@ts-(?:ignore|expect-error|nocheck)|/\*\s*(?:globals?|exported)\b",
    re.IGNORECASE,
)


def added_lines(diff: str) -> list[str]:
    """Return each line that a `git diff --unified=0` of one file adds."""
    lines, in_hunk = [], False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            lines.append(line[1:])
    return lines


def suppression_errors(path: str, diff: str) -> list[str]:
    return [
        f"{path}: adds an inline suppression: {line.strip()}" for line in added_lines(diff) if SUPPRESSION.search(line)
    ]


DEPENDABOT_TITLE = re.compile(
    r"\bbump (?P<name>\S+) from v?(?P<old>\d+(?:\.\d+)*)\S* to v?(?P<new>\d+(?:\.\d+)*)", re.I
)


def patch_bump_errors(title: str) -> list[str]:
    match = DEPENDABOT_TITLE.search(title)
    if not match:
        return [f"cannot read one dependency bump from the title {title!r}; only single patch bumps are in the lane"]
    old = [int(part) for part in match["old"].split(".")]
    new = [int(part) for part in match["new"].split(".")]
    if len(old) < 3 or len(new) < 3 or old[:2] != new[:2] or new[2] <= old[2]:
        return [f"{match['name']} {match['old']} -> {match['new']} is not a patch-level bump"]
    return []


class GitError(Exception):
    pass


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, errors="replace")
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def resolve(root: Path, ref: str, flag: str) -> str:
    try:
        return git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
    except GitError:
        raise GitError(
            f"{flag} {ref!r} is not a commit in this repository. Fetch it first (in CI, check out with fetch-depth: 0)."
        ) from None


def baselines_at(root: Path, commit: str) -> dict[str, str | None]:
    present = set(git(root, "ls-tree", "-r", "--name-only", commit, "--", *BASELINES).splitlines())
    return {name: git(root, "show", f"{commit}:{name}") if name in present else None for name in BASELINES}


def parsed(texts: Mapping[str, str | None]) -> dict[str, Entries | None]:
    entries: dict[str, Entries | None] = {}
    for name, text in texts.items():
        try:
            entries[name] = None if text is None else BASELINES[name](text)
        except ValueError as error:
            raise ValueError(f"{name}: {error}") from None
    return entries


def blob(root: Path, commit: str, path: str) -> str | None:
    """The file at commit as git stores it, without filters, or None when commit does not hold it."""
    try:
        return git(root, "cat-file", "blob", f"{commit}:{path}")
    except GitError:
        return None


@dataclass
class LaneResult:
    errors: list[str] = field(default_factory=list)
    report: list[str] = field(default_factory=list)


def check_lane(root: Path, base_ref: str, head_ref: str, dependabot_title: str | None = None) -> LaneResult:
    base = resolve(root, base_ref, "--base-ref")
    head = resolve(root, head_ref, "--head-ref")
    try:
        merge_base = git(root, "merge-base", base, head).strip()
    except GitError:
        raise GitError(f"--base-ref {base_ref!r} and --head-ref {head_ref!r} share no history.") from None
    dependabot = dependabot_title is not None
    # -z keeps a path with non-ASCII characters as it is; without it git quotes the path.
    paths = [
        path for path in git(root, "diff", "-z", "--name-only", "--no-renames", merge_base, head).split("\0") if path
    ]
    result = LaneResult(report=[f"{len(paths)} changed files between {merge_base[:12]} and {head[:12]}"])
    if not paths:
        result.errors.append("no changed files")
    result.errors += scope_errors(paths, dependabot)
    base_texts, head_texts = baselines_at(root, merge_base), baselines_at(root, head)
    base_entries, head_entries = parsed(base_texts), parsed(head_texts)
    if not dependabot:
        result.errors += debt_errors(paths, file_debt(base_entries), file_debt(head_entries))
    result.errors += ratchet_rule_errors(base_texts[RUFF_RATCHET], head_texts[RUFF_RATCHET])
    errors, report = baseline_errors(base_entries, head_entries, dependabot)
    result.errors += errors
    result.report += report
    for path in paths:
        if not path.endswith(SOURCE_SUFFIXES):
            continue
        result.errors += directive_errors(path, blob(root, merge_base, path), blob(root, head, path))
        diff = git(
            root, "diff", "--unified=0", "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv",
            merge_base, head, "--", path,
        )  # fmt: skip
        result.errors += suppression_errors(path, diff)
    if dependabot_title is not None:
        result.errors += patch_bump_errors(dependabot_title)
    ui = [path for path in paths if path.startswith(("frontend/src/", "templates/")) and path.endswith(UI_SUFFIXES)]
    if ui:
        result.report.append(
            f"{len(ui)} UI files changed; the pull request must attach a passing scripts/verify_flow.py run"
        )
    return result


REWORK_LABELS = {"agent-safe:rework": "rework", "agent-safe:revert": "revert"}
CHECK_ADDED_LABEL = "agent-safe:check-added"
WINDOW = 10
ALLOWED_FAILURES = 1


def error_budget(pull_requests: list[dict]) -> LaneResult:
    """Judge the last WINDOW merged agent-safe pull requests, as gh pr list prints them."""
    recent = sorted(pull_requests, key=lambda pr: pr["mergedAt"], reverse=True)[:WINDOW]
    failures = []
    for pr in recent:
        labels = {label["name"] for label in pr.get("labels", [])}
        outcomes = [outcome for label, outcome in REWORK_LABELS.items() if label in labels]
        if outcomes and CHECK_ADDED_LABEL not in labels:
            failures.append(f"#{pr['number']} ({', '.join(outcomes)})")
    result = LaneResult(
        report=[f"{len(failures)} of the last {len(recent)} agent-safe pull requests needed rework or a revert"]
    )
    if len(failures) > ALLOWED_FAILURES:
        result.errors.append(
            f"error budget spent by {', '.join(failures)}: pause new agent-safe pull requests until the check "
            f"that missed each one exists, then label it {CHECK_ADDED_LABEL}"
        )
    return result


def main(argv: list[str], root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hold an agent-safe pull request to the burn-down lane.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--base-ref", help="the branch the pull request merges into, such as origin/main")
    mode.add_argument("--error-budget", metavar="FILE", help="gh pr list JSON of merged agent-safe pull requests")
    parser.add_argument("--head-ref", default="HEAD", help="the pull request's head (default HEAD)")
    parser.add_argument("--dependabot-title", help="judge a Dependabot bump with this pull request title")
    args = parser.parse_args(argv)
    root = root or Path.cwd()
    try:
        if args.error_budget:
            path = args.error_budget
            result = error_budget(json.loads(sys.stdin.read() if path == "-" else Path(path).read_text()))
        else:
            result = check_lane(root, args.base_ref, args.head_ref, args.dependabot_title)
    except (GitError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"check_agent_safe_lane: {error}", file=sys.stderr)
        return 2
    for line in result.report:
        print(line)
    for error in result.errors:
        print(f"FAIL {error}")
    print("agent-safe lane: " + ("fail" if result.errors else "pass"))
    return 1 if result.errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
