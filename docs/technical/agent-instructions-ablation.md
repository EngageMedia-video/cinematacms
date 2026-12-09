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
