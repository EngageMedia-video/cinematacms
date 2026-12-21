# Agent-safe burn-down lane

The agent-safe lane is a pull request label for work that only shrinks tracked
debt. Its scope is narrow enough that a machine can check it, so a reviewer
reads less. A person still approves and merges every pull request in the lane;
nothing merges itself. Issue #1356 set the lane up under epic #1333.

## What the lane accepts

A pull request labelled `agent-safe` does one of these, and nothing else:

- Removes entries from `config/ruff-ratchet.json` by fixing the code. `B904`
  and the rules in #1289 come first.
- Removes entries from `frontend/eslint-suppressions.json` by fixing the code
  (#1288, #1287), including `no-unused-vars` in the modern track.
- Removes errors from `.basedpyright/baseline.json` by fixing the code.
- Bumps one dependency by a patch version, opened by Dependabot.

## What every pull request proves

`scripts/check_agent_safe_lane.py` checks the first three mechanically, and the
`Agent-safe lane` workflow runs it on every pull request with the label.

1. **Scope.** A burn-down changes only source files (`.py`, `.pyi`, `.js`,
   `.jsx`, `.ts`, `.tsx`, `.mjs`, `.cjs`) and the three baselines. It never
   changes migrations, deploy scripts or any `.sh`, `.github/` (workflows and
   this pull request template), `scripts/` (the repository's own checks),
   settings files, tool configuration such as `eslint.config.*` or
   `vite.config.*`, or a file whose path names auth, permissions, security,
   passwords, CSRF, OAuth, SAML, crypto or secrets. Any other file, such as
   Markdown, templates or `pyproject.toml`, is outside the lane. A Dependabot
   bump changes only `pyproject.toml`, `uv.lock`, `requirements.txt`,
   `frontend/package.json`, `frontend/pnpm-lock.yaml` and
   `frontend/packages/*/package.json`.
2. **Baselines.** No entry (a file and rule pair) of any baseline grows or
   appears, so debt cannot move from one file to another. A burn-down also
   lowers the total across the three baselines by at least one entry. A
   Dependabot bump may leave them unchanged. Deleting a baseline fails, and so
   does dropping a rule from the `rules` list of `config/ruff-ratchet.json`,
   which would empty its entries without a fix.
3. **No new suppressions.** No added line carries a `noqa` comment
   (`# noqa`, `# ruff: noqa`, `# flake8: noqa`), a `# pyright:` or
   `# basedpyright:` directive, `# type: ignore`, `eslint-disable`, an
   inline `/* eslint ... */` rule setting, `@ts-ignore`, `@ts-expect-error` or
   `@ts-nocheck`.
4. **Patch level.** For a Dependabot bump the title must name one dependency,
   `bump <name> from X.Y.Z to X.Y.W` with W above Z. `.github/dependabot.yml`
   groups every update, so only a group that holds a single patch update
   qualifies; a group of several updates, or a minor or major bump, is
   outside the lane.
5. **The usual gates.** `make agent-check` and the affected unit suites pass in
   CI, as for any pull request.
6. **UI proof.** When the change touches `frontend/src/` or `templates/`, the
   checker says so, and the pull request attaches a passing
   `scripts/verify_flow.py` run for the affected flow. The workflow cannot run
   a browser, so the reviewer checks this one.

Run the same check locally before you open the pull request:

```sh
uv run python scripts/check_agent_safe_lane.py --base-ref origin/main --head-ref HEAD
```

It compares the head with the commit where it branched from the base, prints
each baseline's count before and after, and exits 0 when the lane holds, 1 when
it does not and 2 when a ref does not resolve. Add
`--dependabot-title "<title>"` to judge a Dependabot bump.

The workflow runs on `pull_request` with a read-only token. `pull-requests:
read` lets it list earlier pull requests for the error budget. It runs the
base branch's copy of the checker, so a pull request cannot loosen the check
that judges it, and the checker reads only git objects.

## Error budget

The lane pauses when it needs people more than it saves them. Over the last 10
merged `agent-safe` pull requests, more than one that needed human rework or a
revert pauses it. Rework means a reviewer had to change the code or ask for a
change that no check caught.

The record lives in labels on the merged pull requests:

- `agent-safe:rework` when a reviewer reworked it.
- `agent-safe:revert` when it was reverted.
- `agent-safe:check-added` once the check that would have caught it is merged.
  The pull request then stops counting against the budget.

The workflow reads these labels with `gh pr list` and fails every new
`agent-safe` pull request while the budget is spent. To resume, add the missing
check (a lint, a test or a rule in this checker) and label the pull request it
would have caught. To read the budget yourself:

```sh
gh pr list --label agent-safe --state merged --limit 50 --json number,mergedAt,labels \
  | uv run python scripts/check_agent_safe_lane.py --error-budget -
```

## After a miss

The pull request template asks three questions on every bug fix and revert:
which check missed it, whether it can become a static rule or test, and if not,
which line of prose it replaces rather than adds to. The answer to the second
is the change that labels a pull request `agent-safe:check-added`.
