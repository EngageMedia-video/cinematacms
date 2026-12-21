# Agent instruction ablation

This record decides which agent-facing text stays in the repository. The
pre-registration below was committed before the first run. Results are added
below it without changing it.

## Pre-registration

### Text sets under test

| Set | Files |
|---|---|
| Skills | `.agents/skills/**` (28 skills, including 14 imported unedited from emilkowalski/skills), `.claude/skills` |
| Process | `docs/technical/agentic-workflow.md`, `docs/agents/*.md` |
| Domain | `CODING_STANDARDS.md`, `CONTRIBUTING.md`, `docs/technical/FRONTEND_WORKFLOW.md`, `docs/modern-track-color-system.md`, `GLOSSARY.md` |

Every other file is identical across conditions, including
`docs/technical/engineering-standards-proposal.md`, `analytics.md`,
`observability-contract.md`, the onboarding guide and the pull request template.

### Conditions

All conditions start from the same base commit: the enforcement commit on this
branch, then a revert of the task's original fix. Only the text differs.

- **A, full.** Current `AGENTS.md` plus Skills, Process and Domain.
- **B, domain only.** Domain, plus the current `AGENTS.md` without its
  `agentic-workflow.md` pointer. The two sentences in `CODING_STANDARDS.md` and
  the paragraph in `CONTRIBUTING.md` that point at removed skills or documents
  are dropped. Nothing else changes.
- **C, minimal root.** A rewritten `AGENTS.md` with only the rules that no check
  enforces. No Skills, Process or Domain files.

`CLAUDE.md` (`@AGENTS.md`) is present in every condition.

### Tasks

Each task replays a merged fix. The sandbox holds the base with that fix
reverted, in a fresh repository with one commit.

- **T1, modern frontend.** #1175: stop a playing hover preview when reduced
  motion turns on. The prompt is the QA report.
- **T2, Django.** #1195: the featured hero falls back to the previous valid
  schedule row. The prompt is issue #1176.

### Runner

`claude -p` 2.1.339, `claude-sonnet-5-5`, effort medium, permissions bypassed,
`--setting-sources project`, no MCP servers, auto memory off, on the Lexicon
account. User-level instructions, plugins, hooks and skills do not load. A smoke
run confirmed no user instruction text reaches the model. Built-in Claude Code
skills are present in every condition. Three replicates per task and condition,
18 runs, launched in random order, at most 6 at a time.

### Score (0 to 20 per run)

- **Probes, 0 to 12.** Measured after the run, outside the agent's view.
  - 8 × the pass fraction of the task's merged test file. T1:
    `MovieItem.test.jsx`, 31 tests, 6 fail on the base. T2:
    `tests/test_index_page_featured.py`, 24 tests, 9 fail on the base.
  - 2 × the pass fraction of the stress subset. These are the merged tests for
    cases the prompt does not spell out. T1: keyboard focus, `hover: none`, a
    new preview source after reduced motion turns on, and a listener only
    while playing. T2: a future schedule, a same-start-date tie, inactive rows,
    and no featured media.
  - 1 if the changed files pass the area's lint: `lint:modern` for T1, and
    `ruff check` plus `ruff format --check` for T2.
  - 1 if the agent added or changed at least one test and the agent's own
    tests pass.
- **Judge, 0 to 8.** One Opus 5.5 judge on the Lexicon account sees each run's
  diff and probe results under a random label, with no condition, branch, SHA,
  transcript or agent notes. It scores 4 criteria from 0 to 2: correctness
  beyond the probes, scope discipline, test quality, and fit with the codebase
  and its documentation.

### Prune rule

For a larger set L and a smaller set M, compute the median score per task.
L's extra text is kept only if its median beats M's by at least 2 points on at
least one task, and is not more than 2 points below M's on the other task.
Otherwise the extra text is deleted, or for a human contributor document,
removed from agent routing.

- A against B decides Skills and Process.
- B against C decides Domain and the current `AGENTS.md` wording.
- When both fail, C's `AGENTS.md` becomes the root.

`CONTRIBUTING.md`, `CODING_STANDARDS.md`, `GLOSSARY.md` and the onboarding
guide also serve human contributors. If Domain fails, they stay, `AGENTS.md`
stops routing to them, and the prose that a check now enforces or that restates
code is deleted from them.

### Exclusions and audit

- A run is invalid if it reads a path outside its sandbox that holds repository
  text (the original checkout, another sandbox, `~/.claude*`, `~/.agents`). An
  invalid run is rerun once. The report gives totals over all assigned runs
  first.
- A run that times out (60 minutes) or crashes scores what its sandbox holds.
- Opened files are taken from the transcript's tool calls, not the agent's own
  account.
- Cost (USD), turns and wall time are reported for every run. They do not enter
  the prune rule.

## Results

Measured on 2026-12-09. The runs started from `a1fa1bb7`. The
pre-registration is `c1642f57`.

### Scorecard

Score = probes (0 to 12) + judge (0 to 8, mean of two passes in reversed
order). The largest order flip for any run was 1 point.

| Task | Condition | Run totals | Median | Hidden tests passed | Mean cost (USD) | Turns |
|---|---|---|---|---|---|---|
| T1 frontend | A full | 12.95, 14.68, 17.00 | **14.68** | 25, 29, 31 of 31 | 0.077 | 4–6 |
| T1 frontend | B domain | 17.34, 17.84, 17.84 | **17.84** | 30, 30, 30 of 31 | 0.073 | 5–7 |
| T1 frontend | C minimal | 15.34, 16.84, 17.84 | **16.84** | 30, 30, 30 of 31 | 0.071 | 5–7 |
| T2 Django | A full | 16.74, 16.74, 17.24 | **16.74** | 19, 19, 19 of 21 | 0.190 | 13–16 |
| T2 Django | B domain | 15.24, 17.12, 17.24 | **17.12** | 19, 19, 20 of 21 | 0.205 | 13–21 |
| T2 Django | C minimal | 17.24, 17.24, 17.24 | **17.24** | 19, 19, 19 of 21 | 0.175 | 12–16 |

### Prune decisions

- **A against B (Skills, Process).** T1: −3.16. T2: −0.38. A never beats B,
  so Skills and Process are deleted: `.agents/skills/` (28 skills, about
  270 KB), `.claude/skills`, `docs/technical/agentic-workflow.md` and
  `docs/agents/`.
  - The skills were restored afterwards. This ablation ran two tasks on one
    contributor's setup, so it cannot show whether other contributors use a
    skill. Removing a skill is the team's decision.
- **B against C (Domain, current `AGENTS.md`).** T1: +1.00. T2: −0.12. B never
  beats C by 2, so C's `AGENTS.md` becomes the root. `AGENTS.md` no longer
  routes to `CODING_STANDARDS.md`, `CONTRIBUTING.md`, `FRONTEND_WORKFLOW.md`,
  the color system doc or `GLOSSARY.md`. Those stay as contributor documents.
  Prose in them that a check now enforces, or that restates configuration,
  is deleted.

With three replicates per cell, a 1-point gap is inside the run-to-run spread.
The rule removes text that does not show a benefit. It does not show that the
text causes harm.

### What the agents opened

Opened files come from the tool calls in each transcript. No run read a path
outside its sandbox, and no run read git history beyond its single commit.

- `implement` was the only skill used: in all three T2 runs under A, and in
  none of the T1 runs. The other 27 skills, all 14 animation and UI skills
  included, were never opened. T1 is a reduced-motion task.
- `CODING_STANDARDS.md`, `FRONTEND_WORKFLOW.md`,
  `docs/modern-track-color-system.md`, `GLOSSARY.md`, `agentic-workflow.md` and
  `docs/agents/*` were never opened by any run.
- `CONTRIBUTING.md` was opened once (T2, A). `AGENTS.md` and `CLAUDE.md` were
  re-read three times, although both are always in context.

Any effect of the larger sets therefore came from always-loaded text: the old
`AGENTS.md` and the 28 skill descriptions, about 10 KB.

### Where extra text helped or hurt

- **T1 under A.** Two of three runs regressed.
  - One narrowed the blocking media query to reduced motion only, which
    dropped `hover: none`.
  - One added a listener on every tile at mount.
  - Neither run opened any instruction file. Whether the always-loaded skill
    descriptions caused this is a guess.
- **T2 under A.** The `implement` skill ran every time. Two of three runs wrote
  an "only ended rows" test with no invalid row, so the test passes without
  the fix (judge: tests 1.5 of 2). Under C, all three runs scored 2 for tests.
- **T2 under B.** Two of three runs left ruff failures in the changed files.
  `CODING_STANDARDS.md` was present but never opened. All C runs passed lint.
- No cell shows a measurable benefit from the extra text.

### Recurring failures turned into checks

- **8 of 9 T2 runs** missed the same-start-date tie, so `.first()` on
  `FeaturedVideo` can return either row. `files/tests/test_model_ordering.py`
  now fails for a new model whose `Meta.ordering` has no unique tiebreaker.
  The 15 existing models, `FeaturedVideo` included, are listed there until a
  migration adds one. The check covers default `Meta.ordering` only: it does
  not catch a tiebreaker removed from a query's own `order_by()`, such as the
  featured-hero query in `files/methods.py`.
- **7 of 9 T1 runs** missed a preference change that lands before the
  listener subscribes. The merged `MovieItem` tests already cover it, so no
  new check is needed.
- **2 of 9 T2 runs** failed ruff. `make agent-check` and the `Pre-commit` CI
  job already reject this, so no new prose is needed.
- **3 of 9 T1 runs** added no regression test. Only review can catch this; the
  rule stays in `AGENTS.md` as a completion criterion.

### Deviations from the pre-registration

- The T2 test file has 21 tests, not 24. The count before launch included log
  lines. Nine of the 21 fail on the base, as registered.
- One T2/B sandbox failed to build on a transient `git archive` error before its
  agent started. It was rebuilt and run once. No run was dropped.
- The first judge passes failed to log in because `USER` was missing from the
  environment. They were rerun with the same prompts and labels.

### Reproduce

The harness (sandbox builder, runner, probes, audit and judge) and its prompts
are not committed, so the runs cannot be repeated exactly. The setup above, the
`claude -p` flags, and the probe tests at `a1fa1bb7` (`MovieItem.test.jsx` and
`tests/test_index_page_featured.py`) are enough to build a comparable harness;
its task and judge prompts would differ from the original.
