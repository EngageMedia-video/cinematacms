# Repository instructions for coding agents

Lints, tests and pre-commit hooks enforce the mechanical rules. This file holds
what they cannot check.

- Read `CONTEXT.md` for canonical domain terminology before introducing or renaming product concepts.
- Uncommitted changes you did not make belong to the contributor. Leave them.
- The work is done when `make agent-check` passes and the checks for each area
  you changed pass. Report a check you could not run as not run.
  - Django: start the test database once with `make test-db-up`, then run
    `make test TEST_ARGS="<test labels>"`. After a model change, also run
    `uv run python manage.py makemigrations --check`.
  - Frontend: `pnpm --dir frontend run lint:modern` and
    `pnpm --dir frontend run test:run`. After a change under
    `frontend/src/static/js/`, also run `pnpm --dir frontend run lint:legacy`.
- New pages and features belong in the modern track,
  `frontend/src/features/<feature-name>/`. Code under `frontend/src/static/js/`
  is legacy and takes fixes only.
- A mockup, prototype, slide or explainer page that shows Cinemata uses the
  design system in `frontend/design-system/README.md`.
- Enforce access on the server. A hidden frontend control is not an access check.
- A new visitor-facing feature records its Umami events in
  `docs/technical/analytics-coverage.json`. A new HTTP route or operation needs
  an entry in `config/observability/coverage.json`. Their contract tests report
  what is missing.
- A test takes its expected values from the requirement or a fixed example, not
  from the code under test, and fails when the behavior is absent.
- A `pull_request_target` workflow runs only base-branch code with the smallest
  permissions. It never checks out or runs the pull request head.
- A commit with AI-written content carries `Assisted-by: <tool> <model>`, never
  `Co-Authored-By` for the tool.
- Commit, push or open a pull request only when asked.
