# CinemataCMS coding standards

These standards apply to production code, tests, migrations, build
configuration, and user-facing documentation. `CONTRIBUTING.md` defines the
contribution workflow. This file defines the rules for the change itself.

## Keep each change coherent

- Make one coherent change per pull request.
- Keep unrelated formatting, dependency updates, and refactors out of the diff.
- Follow the existing application boundary unless the change explicitly alters
  the architecture.
- Add or update tests when behavior changes.
- Update the source documentation when a command, configuration option, public
  interface, contributor rule, or user workflow changes.

## Follow the Python and Django configuration

`pyproject.toml` and `.pre-commit-config.yaml` define Python formatting, lint,
import ordering and Django upgrade rules. `make agent-check` runs them.
`config/ruff-ratchet.json` lists the stricter rules (naive datetimes, `print`,
log formatting, bare `except`, `raise` without `from` inside `except`, model
conventions) and each file's current violation count per rule. A file may not
gain violations for a rule (the count is compared, so swapping one violation for
another passes). After a fix, run
`uv run python scripts/check_ruff_ratchet.py --prune`.
`scripts/check_media_listing_writes.py` fails when a Media's `state`,
`is_reviewed` or `encoding_status` changes outside `files/media_operations.py`
(see [ADR 0002](docs/adr/0002-media-listing-changes-go-through-domain-operations.md)).

## Protect Django request boundaries

Follow the [Django 6.0 security guidance](https://docs.djangoproject.com/en/6.0/topics/security/).

- Enforce authentication, authorization, and object access on the server. A
  hidden frontend control is not an access check.
- Validate request data with a Django form or a Django REST Framework serializer
  before the data reaches a model, task, or service.
- Keep CSRF protection enabled for browser requests. Add `csrf_exempt` only for
  a documented non-browser integration with its own authentication check.
- Keep Django template autoescaping enabled. Sanitize untrusted HTML before
  using `mark_safe` or the `safe` template filter.
- Use the ORM or parameterized raw SQL. Never interpolate untrusted data into an
  SQL string.
- Pass subprocess arguments as a list. Do not interpolate untrusted data into a
  shell command.
- Validate data before sending it to storage or an external service.
- Keep credentials and private service details in local settings or environment
  variables. Do not add them to source, fixtures, logs, or screenshots.

`files/tests/test_django_practices.py` and `files/tests/test_template_markup.py`
list each `csrf_exempt` view (decorated, or through `method_decorator`) and each
`|safe` value with its reason. A new one fails until it is listed. An f-string or
`+` written directly in a `raw()`, `execute()` or `extra()` call also fails; SQL
built in a variable first is not detected, so review it.

## Preserve Django data integrity

Use the database to enforce an invariant when Django can express the invariant
as a field option, `UniqueConstraint`, or `CheckConstraint`.

- Wrap writes that form one operation in `transaction.atomic()`.
- Catch `DatabaseError` and `IntegrityError` outside the `atomic()` block that
  can fail.
- Keep transactions short. Do not perform slow network or file operations inside
  a transaction.
- Schedule a Celery task, email, cache update, or other post-write side effect
  with `transaction.on_commit()` when it depends on a successful commit.
- Test both the successful commit and the rollback path for a transactional
  operation.

The Django practice test fails on a `.delay()` or `.apply_async()` task, a
module-level `requests`, `httpx`, `urllib` or mail call inside `atomic()`, and
on a database error caught inside the block that raised it. A callback passed
to `on_commit()` is not counted. It does not follow calls through a
`requests.Session` or a helper function.

Read the [Django transaction documentation](https://docs.djangoproject.com/en/6.0/topics/db/transactions/)
before changing a transaction boundary.

## Keep Django queries deliberate

- Treat a `QuerySet` as lazy. Know where iteration, serialization, template
  rendering, `list()`, `len()`, or a boolean check evaluates it.
- Do not issue one related-object query per row. Use `select_related()` for
  single-valued relations and `prefetch_related()` for multi-valued relations
  when the caller uses those relations.
- Fetch only the rows and fields that the operation needs. Do not add `only()` or
  `defer()` without measuring the result.
- Profile a query before and after an optimization. Use `QuerySet.explain()`,
  Django Debug Toolbar, or database query metrics.
- Add `assertNumQueries()` coverage when a query count is part of a regression or
  a performance-sensitive contract.

The [Django database optimization guide](https://docs.djangoproject.com/en/6.0/topics/db/optimization/)
defines the ORM behavior behind these rules.

## Write safe Django migrations

- Do not edit a migration that has run in a shared environment. Add a new
  migration.
- Add a reverse operation when the data transformation has a safe inverse.
- For a large table, assess locks, transaction duration, and deployment order.
  Process data in bounded batches when one transaction would be unsafe.
- When a backfill on a large table, such as `files_media`, precedes or follows
  a schema change, put the backfill in its own migration. Django runs each
  migration in one transaction on PostgreSQL, so a combined migration holds its
  locks for the data writes plus the schema change, and a failed schema step
  rolls back the finished backfill. To add a unique field, follow Django's
  three steps: add the field as nullable, populate it, then make it unique.
- A small, one-shot data change that a schema operation needs, such as copying
  data out of a field before `RemoveField` on a small table, can stay in the
  same migration as that operation.
- When a backfill is too long for one transaction, must resume after an
  interruption, or must run outside a maintenance window, write an idempotent
  management command in `<app>/management/commands/`. Document when to run it
  between the schema migrations. Before the schema change that depends on it,
  add a `RunPython` check that fails with a clear message when rows remain
  unpopulated.
- Test the forward migration. Test the reverse migration when it is supported.

CI fails a pull request that edits, renames or deletes a migration on its base
branch. The Django practice test fails on `RunPython` without `reverse_code`;
pass `migrations.RunPython.noop` when there is nothing to undo.

Use the [Django migration guidance](https://docs.djangoproject.com/en/6.0/howto/writing-migrations/)
for data migrations, non-atomic migrations, and migration ordering.

## Test observable behavior

- Test through the public boundary used by a caller or user.
- Add a regression test that fails before a bug fix and passes after it.
- Prefer the real Django test database and repository components. Mock an
  external service, time, randomness, or another true system boundary.
- Keep a focused test deterministic. Fix or isolate a flaky dependency before
  treating the result as evidence.
- Do not weaken, skip, or delete a valid test to make a change pass.

## Track new visitor features

For every new visitor-facing feature, decide which eligible page visits and
meaningful actions to count before implementation. Add Umami events for those
actions as part of the feature. Send an action event after it succeeds. A
download click records intent because the browser cannot confirm the download.
Do not count menu toggles or raw playback ticks.

Use the APIs and privacy rules in the [analytics integration guide](docs/technical/analytics.md#new-feature-events).
Give each event a fixed name, and add a focused check that the event fires at the
right time without sending personal data or access tokens. New public pages must
opt in after their access check. Denied pages and staff-only screens must not
load the tracker.

Register each feature's events, emitters, trigger, privacy boundary and tests in
`docs/technical/analytics-coverage.json`. Run
`node .github/scripts/analytics-coverage.mjs` and the focused success/failure tests.
The CI contract check rejects missing emitters, missing tests and unregistered
fixed event names. It does not prove that a new handler emits at the right time;
tests must exercise that behavior, including failures and partial bulk success.
In `frontend/src` and the Django apps, ESLint and
`cms/tests/test_telemetry_boundaries.py` also reject an event name that is not a
string literal (or a ternary of literals) or is not registered, and a tracker
call written without `window.CinemataAnalytics?.`. The media player package in
`frontend/packages/` is not linted; review its analytics calls by hand.

In the pull request, list the event names, their triggers, the verification and
the coverage catalogue entry IDs.
If the feature has no eligible visit or meaningful visitor action, state why in
the Analytics section of the pull request. Backend-only and staff-only features
can use that exception.

## Make new behavior observable

Before implementation, map the feature to the existing
[application observability contract](docs/technical/observability-contract.md)
and its machine-readable source of truth,
[`config/observability/coverage.json`](config/observability/coverage.json). If
the contract already covers the feature's operation, outcomes, dependencies,
and operator workflow, use the existing application-owned telemetry.

If the contract does not cover the feature, extend the coverage matrix and its
contract tests first. Register each new HTTP route and supported method in
`cms.http_telemetry.ROUTE_OPERATION_REGISTRY`. Define the bounded labels,
privacy constraints, diagnostic events, implementation point, and operator
query. Then implement the feature through the owned HTTP, database, cache,
Redis, authentication, Celery, scheduled-job, and domain-outcome interfaces.

Never put raw URLs, SQL, parameters, cache keys, credentials, tokens, user or
media identifiers, IP addresses, hostnames, exception messages, or unrestricted
task names in telemetry. Use operational identifiers only where the
observability contract permits `trace_id`, `span_id`, `task_id`, a delivery
UUID, or `recipient_ref`. Do not use these identifiers as metric labels.

Only the modules in `TELEMETRY_OWNERS` in `cms/tests/test_telemetry_boundaries.py`
import OpenTelemetry or `prometheus_client`. Other code records through them.

Run the contract checks with the feature tests:

```bash
uv run python scripts/validate_observability_coverage.py
make test TEST_ARGS="cms.tests.test_observability_coverage"
make agent-check
```

### Tautological tests are harmful

A tautological test derives its expected result with the same rules as the code
under test. The test passes when both copies contain the same mistake, so it
does not provide independent evidence.

- Take expected values from the requirement, a worked example, a fixed fixture,
  or another independent source of truth.
- Do not repeat the implementation algorithm in the assertion.
- Do not assert a constant against itself or verify only that a mock returns its
  configured value.
- Confirm that the test fails when the behavior it specifies is absent or wrong.

## Choose the frontend track by directory

CinemataCMS keeps existing frontend code stable while new features use the
modern frontend. The directory determines which rules apply.

| Rule | Modern frontend | Legacy frontend |
|---|---|---|
| Use for | New features and new pages | Fixes and small changes to existing features |
| Source | `frontend/src/features/<feature-name>/` | `frontend/src/static/js/pages/` and `frontend/src/static/js/components/` |
| Client state | React state or Zustand | Flux stores and `EventEmitter` |
| Server state | TanStack Query | Existing request and store patterns |
| Styling | Tailwind CSS utilities | Existing SCSS |
| React context | `use(SomeContext)` | Existing access patterns, including `_currentValue` |

`frontend/src/static/js/components/-NEW-/` belongs to the legacy track despite
its directory name.

`lint:legacy` also checks the rest of `frontend/src/static/js/`,
`frontend/src/entries/`, and `frontend/packages/`; `lint:static` checks
`static/js/cinemata-analytics.js`. Unused variables and undefined names fail
there. Violations that predate these checks are listed in
`frontend/eslint-suppressions.json`. After you fix a listed one, run
`pnpm --dir frontend run lint:legacy --prune-suppressions`.

Modern code does not import from `frontend/src/static/js/`. When a feature
needs legacy code, move that code into `frontend/src/features/shared/` and
import it from there in both tracks. The imports that predate this rule are
listed in `frontend/eslint-suppressions.json`, so a new one fails
`lint:modern`. After you remove a listed import, run
`pnpm --dir frontend run lint:modern --prune-suppressions` so the list shrinks.

## Write predictable React components

The modern track follows the [Rules of React](https://react.dev/reference/rules).
The React Compiler lints in `eslint-plugin-react-hooks` check purity,
immutability, refs, Effects, and Hook dependencies. `no-restricted-syntax`
checks the mechanical rules from Vercel's React skills; each message names its
rule. Violations that predate these lints are listed in `frontend/eslint-suppressions.json`. A new violation fails
the lint. After you fix a listed one, run
`pnpm --dir frontend run lint:modern --prune-suppressions`.

- Let React call component functions. Render a component with JSX instead of
  calling it as a regular function.
- Use a stable identifier from the data as a list key. Use an array index only
  for a static list that cannot reorder, insert, or delete items.

Keep each piece of client state with its closest owner:

1. Calculate a value during render when props or existing state determine it.
2. Use local component state for information one component owns.
3. Lift state to the closest common owner when a small subtree coordinates it.
4. Use context for data that many descendants need when passing props obscures
   ownership.
5. Use Zustand when components in distant branches must update the same client
   state, or non-React code must read or update that state.

Do not store redundant, duplicated, contradictory, or deeply nested state. Read
[Choosing the State Structure](https://react.dev/learn/choosing-the-state-structure)
when a component needs multiple related state values.

## Use Effects only for external synchronization

- Handle an action caused by a user event in that event's handler.
- Use an Effect to synchronize with a browser API, subscription, timer, or
  another system outside React. Load remote data with TanStack Query.
- Return cleanup for subscriptions, timers, object URLs, and asynchronous work
  that can outlive the Effect.
- If a dependency causes a loop, fix the state ownership or value identity
  instead of omitting the dependency.

Read [You Might Not Need an Effect](https://react.dev/learn/you-might-not-need-an-effect)
before adding an Effect that only updates React state.

## Add a modern frontend page

For a new page:

1. Create `frontend/src/features/<feature-name>/`.
2. Choose the state owner with the React state rules in this document.
3. Use TanStack Query for remote state. Put `QueryClientProvider` at the page or
   feature root, not inside a reusable leaf component.
4. Add `frontend/src/entries/<feature-name>.js` and its `rollupOptions.input`
   key in `frontend/vite.config.js`. A test fails when an entry file has no
   matching input, when an input points at a missing file, or when a name is not
   kebab case.
5. Add the Django template, view, and URL pattern.
6. Use `PageLayout` from `frontend/src/static/js/pages/page.js` when the page
   uses the existing application shell.

Name a Zustand store `useFooStore.js`. Use `snake_case` for Django templates.

Read `docs/technical/FRONTEND_WORKFLOW.md` before choosing an application shell
or changing a frontend entry point.

## Color a modern component with semantic tokens

Modern code names the role, not the color. A semantic token already carries the
light and dark value, so a component that uses one needs no `dark:` variant.

Choose the first layer that covers the case:

1. A modern semantic token utility, such as `bg-bg-page`, `text-text-strong`,
   `border-border`, or `ring-ring-focus`. This is the default.
2. A raw `--cinemata-*` palette utility, such as `bg-cinemata-neutral-200`, when
   the color must stay the same in both themes and no semantic role covers it.
3. A legacy alias, such as `bg-brand-primary` or `text-content-body`, when the
   component must match a legacy SCSS rule.

- `docs/modern-track-color-system.md` lists the few bridges that keep a raw CSS
  variable on purpose. If you add one, extend that list and the bridge block in
  `frontend/eslint.config.mjs`, which skips only the raw-color selectors, in the
  same change.
- Add a semantic token instead of reaching for the same raw palette step a
  second time for the same role.

`frontend/src/static/css/tokens.json` holds the canonical token list. Edit it,
then run `uv run python scripts/generate_color_tokens.py` to regenerate the
token blocks in `frontend/src/static/css/tailwind.css`. Do not edit the
generated region by hand. `scripts/check_color_token_references.py` fails a
color utility or `var(--bg-*)`-style reference whose token no stylesheet
defines, such as a removed or misspelled name. `docs/modern-track-color-system.md` explains the
token format, the palette, the token layers, and the deliberate exceptions. When `DEBUG=True`,
`/modern-demo/` shows the tokens and their theme behavior.

## Keep styling in Tailwind and controls accessible

- Do not add an SCSS file for a modern feature.
- Write complete Tailwind class strings. Do not build class names at runtime.

For a UI change, verify semantic controls, accessible names, keyboard
operation, visible focus, image dimensions, alternative text, and
reduced-motion behavior. Check each affected viewport and theme.

## Keep dependency changes reproducible

- Change a dependency declaration and its lockfile in the same change.
- Use the package manager and version declared by the repository.
- Change `frontend/pnpm-lock.yaml` only with the pnpm version that
  `packageManager` declares in `frontend/package.json`.
- Explain why a new production dependency is necessary.
- Keep dependency-only updates separate from feature work unless the feature
  requires the update.

## Keep comments short

- State only a non-obvious reason, invariant, constraint, or trade-off.
- Delete any claim that a reader can derive from the code.
- Keep the comment next to the code that gives it meaning.
- Update or delete the comment when the underlying behavior changes.
- Delete commented-out code. Git keeps the previous version.

## Write durable documentation

- Document public behavior, setup requirements, and operational constraints.
- Use repository-relative paths and commands that work at the current commit.
- Pin a count or baseline to a commit and include the command that reproduces
  it.

## Verify the applicable standards

Run the commands in `CONTRIBUTING.md` that cover every changed area.
Record passed, failed, blocked, and unrun checks accurately in the pull request.
