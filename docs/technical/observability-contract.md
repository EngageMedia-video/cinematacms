# Application observability contract

This reference defines the telemetry that CinemataCMS emits. A deployment owns storage, collector endpoints, retention, thresholds, alert routing, and credentials.

## Email delivery

`email_delivery.service.enqueue()` validates an `EmailEnvelope`, creates an `EmailDeliveryReceipt`, and publishes `deliver_email` after the database transaction commits. One task handles one recipient on `email_tasks`.

A receipt stores the delivery UUID, a versioned keyed recipient reference, the email kind, the state, the attempt count, the Celery task ID, a bounded reason code, and timestamps. It does not store an address, a subject, a message body, or an outbox copy.

`smtp_accepted` means that the SMTP server accepted the message. It does not prove inbox delivery. A worker crash can leave acceptance ambiguous. `recover_stale_email_deliveries` changes stale `sending` receipts to `unknown` and does not resend them.

Set `EMAIL_RECIPIENT_HMAC_KEY` to an external secret. Set `EMAIL_RECIPIENT_HMAC_VERSION` when you rotate the key. Keep the previous key outside the application for no longer than the 30-day receipt window. Run a worker that consumes only `email_tasks`. The task has a 30-second SMTP timeout and a 60-second hard limit.

## Domain events

`events.service.emit()` records a `DomainEvent` in the caller's transaction and queues `dispatch_domain_event` after the commit. The dispatcher creates one `EventHandlerRun` per handler and queues `run_domain_event_handler` for each, all on `short_tasks`. The [domain events guide](domain-events.md) describes the delivery, recovery, retention and replay rules.

`cinematacms_domain_event_handler_runs_total` counts each handler attempt that ends, by `outcome` (`succeeded`, `retried`, `failed`) and `reason_code` (`none`, `handler_error`, `handler_missing`, `worker_lost`). `retried` is an attempt that runs again, and `failed` is a run that waits for `replay_domain_event_runs`. `cinematacms_domain_event_dispatch_lag_seconds` observes the time from the event to the first attempt of each handler. The event type and the handler name are not metric labels.

The `events` logger writes `cinematacms.domain_event.emitted`, `cinematacms.domain_event.dispatched` and `cinematacms.domain_event.handler_run`. They carry `domain_event_id` (the event's random UUID), `domain_event_type`, `event_handler`, `attempt`, `outcome` and `reason_code`. `task_id` is the task that wrote the line, and a handler result also carries `handler_task_id`, the task of the attempt it reports: for a `worker_lost` result written by recovery, the two differ. A dispatch or run that could not be queued logs `outcome` `not_queued` with `queue_publish_failed`, and recovery queues it again; a dispatch logs `not_queued` when any of its runs could not be queued. Such a line is written without loading the event, so its `domain_event_type` is empty, and a run's line has no `handler_task_id`; follow it by `domain_event_id`. The logs never carry the payload or the actor; the request's `actor_ref` is the only user reference. The Collector keeps `domain_event_id`, `domain_event_type`, `event_handler`, `attempt` and `handler_task_id`, so email delivery lines now keep their `attempt` too.

`recover_domain_events` and `cleanup_domain_events` are scheduled jobs. A failed handler run raises no alert in this release; watch the "Domain events" row of the overview dashboard.

## Celery and domain outcomes

Celery execution states are `started`, `succeeded`, `failed`, `retried`, and `revoked`. Queue labels are `long_tasks`, `short_tasks`, `whisper_tasks`, and `email_tasks`. A task from any other queue is counted as a contract violation and labelled `default`.

Domain outcomes are `succeeded`, `failed`, `skipped`, `retried`, and `cancelled`. A successful Celery execution does not imply a successful domain operation. Code records domain results with `files.metrics.record_domain_outcome()`.

### FFmpeg, Bento4 and Whisper

The overview row "FFmpeg, Bento4 and Whisper" reads three domain operations: FFmpeg is `encoding`, Bento4 is `hls` (the `mp4hls` command in `create_hls`), and Whisper is `transcription`. Where each is recorded:

- `encoding`: `observe_media_pipeline()` once per `encode_media` run that reaches an outcome. A first failure is retried by Celery without an outcome, so FFmpeg `retried` stays zero and a media shows `failed/encoding_failed` only when the retry also fails.
- `hls`: `create_hls` records every branch it returns from, and records `failed/task_exception` when `mp4hls` raises. `retried/lock_held` is another run already holding the media lock, not a failure.
- `transcription`: the Celery signal handlers. `whisper_transcribe` logs and returns `False` on every failure, which becomes `failed/returned_false`; an exception it raises becomes `failed/task_exception`. A request that already exists also returns `False` and counts as failed.

A worker lost while running `encode_media`, `create_hls`, `whisper_transcribe`, `chunkize_media` or `produce_sprite_from_video` (for example killed by SIGKILL) becomes `failed/worker_lost` of that task's operation, recorded by the Celery failure signal in the worker's main process. The two tasks that record their own outcomes get no second outcome from an exception they raise.

`encode_media` records no outcome when the media, profile or chunk row is gone, when an exception escapes outside the encoding loop, or when the task is revoked. The row's "task errors" tile counts `celery_task_failed_total` from the Celery exporter, so an exception still shows even without an outcome. A revoked encode shows in neither.

The row's runtime tiles read `celery_task_runtime_bucket` from the exporter, which observes only successful runs. The exporter unit sets `--buckets` to the application's task duration buckets plus 14400, so percentiles hold for tasks that run for hours. A range that starts before a deploy of that change mixes the old 10 second buckets with the new ones.

## Traces and logs

The web process configures Django tracing during WSGI startup. A Celery child configures tracing from `worker_process_init`, after the fork. Set `OTEL_SERVICE_ROLE` to `web`, `long-task`, `short-task`, `transcription`, `email`, or `beat`. All roles use the `CinemataCMS` service namespace by default.

Each process that configures tracing sets `cinematacms_tracing_configured` for
its `service_role`. The value is 1 when the tracer provider and the
instrumentation are set up, and 0 when either fails, for example on an
`ImportError` or a credentialed endpoint without HTTPS. The failure stays
non-fatal: the process keeps running without spans. A deployment with tracing
disabled writes no sample, and `beat` never configures tracing. The gauge
exports the lowest value among the live processes of a role, so one process
that failed keeps its role at 0 while healthy siblings report 1.

A process stops counting when its file leaves `PROMETHEUS_MULTIPROC_DIR`. A
Celery child removes its own live gauge files from `worker_process_shutdown`
when it exits, including when its service stops. A gunicorn worker keys its
files by slot, the lowest number that no live worker holds, so the worker that
replaces it overwrites its value. The gunicorn master removes a worker's live
gauge files when it reaps that worker. During a reload the old and new workers
overlap, so the directory holds at most twice the worker count. Some exits leave
a stale 0 behind:

- A Celery child killed before its exit hook runs, for example by `SIGKILL`,
  the out-of-memory killer, or the systemd stop timeout.
- A gunicorn master killed before it reaps its workers, for example by the
  systemd stop timeout, when its role then has tracing disabled or runs fewer
  workers, because nothing writes that slot again.

Delete the stale process's `gauge_livemin_<pid>.db` file, where `<pid>` is the
Celery child's process id or the gunicorn worker slot, or clear the directory
while the application units are stopped.
`CinemataTracingUnconfigured` fires when a role reports 0 for five minutes.
Restart that role's services and read their logs for the configuration error.
A process that keeps running after the Python packages change can import new
modules beside old ones and fail this way.

`OTEL_TRACES_SAMPLER_ARG` sets the ordinary trace ratio. `OTEL_PRIORITY_TRACES_SAMPLER_ARG` sets the ratio for Celery, media, transcription, HLS, and email spans. Parent sampling decisions propagate across queued work.

The deployment mode controls who owns the Collector. `local` installs the
repository's Collector, `managed` sends traces to a Collector managed by the
deployment, and `none` disables application tracing.

JSON logs add `trace_id`, `span_id`, `actor_ref`, `task_id`, `task_name`, and the
normalized queue. For an authenticated request, `actor_ref` is the same
versioned keyed reference used for an email recipient; the current request span
also carries `cinematacms.actor_ref`. This permits restricted incident lookup
without exporting an email address. A deployment may expose the token-protected
`POST /internal/observability/references` endpoint to its restricted monitoring
system. It resolves an actor email or public media token into the versioned,
keyed references used by telemetry without returning the input. Search logs by
`actor_ref` for general user activity or by `recipient_ref` for an email
delivery, then use the matching `trace_id` to follow downstream work. Span
filtering removes attributes whose names identify message bodies, addresses,
authorization data, secrets, passwords, filenames, or URLs. Restricted email
spans may contain only the delivery UUID, the recipient reference, the email
kind, and the attempt number.

Each process anonymises its spans before export, so the guarantee holds in
every deployment mode, including a `managed` Collector. The exporter keeps only
the span attributes in `EXPORTED_SPAN_ATTRIBUTES`, the event attributes in
`EXPORTED_SPAN_EVENT_ATTRIBUTES`, and the resource attributes in
`EXPORTED_RESOURCE_ATTRIBUTES` (`cms/observability.py`). It keeps the status
code and drops the status message, because instrumentations copy the raw
exception text into it. Exception events lose `exception.message` and
`exception.stacktrace` and keep `exception.type`. Links keep
their span context and lose their attributes. Every exported span context drops
its trace state, which callers set through the `tracestate` header. A span that
cannot be anonymised is dropped and counted as a `traces`/`exporter`/`prepare`
telemetry failure. The repository's Collector applies the same allowlist and
clears the status message and trace state again; a test keeps the two
allowlists equal.

The allowlists keep the stable HTTP attribute names `http.request.method` and
`http.response.status_code`. Before it instruments anything, each process adds
`http` to `OTEL_SEMCONV_STABILITY_OPT_IN` unless the variable already names
`http` or `http/dup`, and keeps any other value an operator set there.

The lookup endpoint, `POST /internal/observability/references`, also resolves a
reference found in a trace or log back to its source. Send `{"kind": "actor_ref", "value": "<reference>"}` to get
`{"kind": "actor_ref", "user_ids": [<id>, ...]}`, or `{"kind": "media_ref",
"value": "<reference>"}` to get `{"kind": "media_ref", "media_tokens":
["<token>", ...]}`. A reference ignores case, and neither emails nor media
tokens are unique once case is ignored, so the response lists every match; check
each one before you attribute an incident. The response never contains an email
address. An actor reference made with the
current or the previous `EMAIL_RECIPIENT_HMAC_*` key resolves; a reference with
any other version returns 400 `unknown_reference_version`. A reference that
matches nothing returns 404 `not_found`, and a missing key returns 503
`reference_unavailable`. A keyed reference cannot be reversed, so the endpoint
recomputes it for each account or media instead of storing an index from
reference to person. Each lookup keeps the endpoint's token, source address
check, rate limit, and audit log; the audit log records the kind and outcome,
never the reference or the match.

The Collector reads each rotated application log together with its `.1` copy.
After a Collector outage that spans one rotation, it recovers the unread lines
from the `.1` copy. After an outage that spans two or more rotations, the lines
that moved into `.gz` backups are not backfilled; they stay in those backups for
14 rotations. Ingesting the `.gz` backups was rejected because switching to them
re-ingested every retained backup. Collector 0.159.0 was the version tested.

Rotation renames each application log and creates a new one, owned by `www-data`
with mode `0640`. It then writes a `log_rotated` line to the new log, because the
Collector identifies a file by its first 1000 bytes and Celery lines carry no
timestamp, so a quiet log could otherwise start exactly like its `.1` copy and
never be read. Django and Celery reopen the log by name through
`WatchedFileHandler`. Gunicorn reopens `errorlog.txt` when logrotate sends its
master `SIGUSR1`. A line written before its process reopens the log lands
in the `.1` copy, which the Collector still reads, so a rotation neither drops
nor repeats lines. The `log_rotated` line can land after other lines, so a writer
that emits more than 1000 bytes of the same text as the `.1` copy before that line
arrives still leaves the new log unread. A process started before this change
keeps writing to the renamed file, so restart the application and Celery services
when you install this rotation. The script after each rotation runs as root, so it
writes to the log directory through `runuser -u www-data`: `www-data` owns that
directory and could replace any name in it with a link to a root file.

A 4xx response on the `upload_transfer` route group logs
`cinematacms.http.request.denied` with `route_group`, `operation`, `method`,
`status_code`, a bounded `reason_code`, `trace_id`, and `actor_ref` when the
session is authenticated. `reason_code` is `missing_credentials` or `forbidden`
for 401 and 403, `bad_request` for 400, `conflict` for 409, `gone` for 410,
`payload_too_large` for 413, `locked` for 423, `rate_limited` for 429, and
`other` otherwise. On the tus endpoints 409, 410 and 423 are ordinary answers (a
stale offset after a lost response, an expired upload, a second writer or a
completion in progress), so these three reasons are retries and expiries, not
refusals. The event never carries the
path, query string, address, cookie, or email. nginx answers some upload errors
(408, 413, 499) before Django runs; those appear only in the nginx access log.

### Upload correlation: `upload_ref`

`upload_ref` joins an nginx upload line to the application events of the same
upload, and through them to `actor_ref` and `trace_id`. It is the id the server
gives the upload, a random version-4 UUID. The upload pages send it as the
`X-Upload-Id` header on every request after the creation (offset check and each
`PATCH`), because nginx can log a header, and they send the same id again when
an upload continues after a reload or a new sign-in. The creation request has no
server id yet, so it carries an id the browser creates; a creation that fails is
found by that id only. It carries no personal data and grants no access; it only
attributes log lines. `config/observability/coverage.json` (`log_correlation`)
holds the one definition: header, pattern, maximum length (36), and the events
that carry it. `scripts/validate_observability_coverage.py` checks it, and it is
never a metric label.

- nginx (`deploy/nginx/cinematacms-http.conf`): the `cinematacms` `log_format`
  ends with `uid=$cinematacms_upload_id`. A `map` logs the header only when it
  matches the version-4 UUID pattern (lowercase, 36 characters) and logs `-`
  otherwise. A site must use this format to carry `upload_ref`. The
  `compression` format has no `uid`; its lines still parse but carry no
  `upload_ref`.
- Collector: the regex reads `uid=` into `upload_ref` only when the value is a
  well-formed id that ends the line. `-`, oversize, or any other value leaves
  the attribute unset. The attribute is kept on nginx and application lines.
- Django: `cms.http_telemetry.upload_reference` applies the same pattern to
  `X-Upload-Id` and returns an empty string for anything else. On the
  `upload_transfer` route group, `cinematacms.http.request.denied`, `.failed`,
  and `.slow` carry the `upload_ref` of the header, and `uploader.views` logs
  `cinematacms.upload.started` (upload created) and
  `cinematacms.upload.finished` (media created), both with the server's upload
  id as `upload_ref` and with `actor_ref`. A client can send any well-formed id, so treat `upload_ref` as an
  attribution key and not as proof of ownership.
- CORS: `x-upload-id` is in `CORS_ALLOW_HEADERS`. It matters only when
  `UPLOAD_HOST` is a different origin from the site: without it the browser
  refuses the chunk after the preflight.
- Grafana, Incident Search: resolve the user, copy an `upload_ref` from "Upload
  sessions of the resolved user", paste it into "Upload ref". "One upload" shows
  the application and nginx lines for that id. "nginx upload lines ... of the
  resolved user's uploads" goes straight from the actor to the nginx lines.
  Both panels start from a Django event, so when nginx rejects every chunk before
  Django receives one, neither can link the upload to the user. Ask the user for
  the `X-Upload-Id` value of a failed chunk request from the browser's network
  tools, and paste it into "Upload ref" to find the nginx lines.

The Collector reads every `*access.log` and `*error.log` file in
`/var/log/cinematacms/nginx/`, where the stock site writes `/fu/` chunk requests,
and in `/var/log/nginx/`, which holds the distribution's logs and any vhost an
operator adds. It also reads each log's uncompressed `.1` copy, because nginx
keeps writing to the renamed file until it reopens its logs, and lines written
in that gap would otherwise be lost. A site must use the `cinematacms` `log_format` to carry `upload_ref`
(`compression` also carries `rt=`, `urt=`, and `rl=` but no `uid=`). An nginx access line keeps
only `method`, `status_code`, `bytes_sent`, `request_time`, `upstream_time`,
`request_length`, `upload_ref`, `http.route`, and `route_group` (`nginx_upload` for
`/fu/` and `/upload/`). `http.route` is one of a fixed set of templates, never the
request path: `/api/:resource`, `/media/:resource`, `/static/:resource`,
`/fu/:resource`, `/upload/:resource`, `/metrics`, `/nginx_status`, and `/:other`
for every other path, including the configurable admin URL and scanner probes. The
path, query string, address, referrer, and user agent are dropped. A line the parser
cannot read, such as a request of `"-"` on a 400, keeps its `status_code`, `bytes_sent`,
and timings as fields and exports only `<unparsed-nginx-access>` as its body.
`upstream_time` is `-` when the request never reached Django, as for a 408.
Reading `/var/log/nginx/` needs the `adm` group, which the installer grants to
`otelcol-contrib`. The site log directory is `root:www-data`, `0750`; the
installer adds an ACL entry for the Collector only, so the `acl` package must
be present. The entry is read access (`setfacl -R -m u:otelcol-contrib:rX`) on
the directory and the logs in it, plus a default entry (`setfacl -d`) so logs
created later are readable too.

An nginx error line keeps its message and `server`. Its `client` becomes
`<redacted-ip>` for IPv4 and IPv6. Everything from the first `request`,
`subrequest`, `upstream`, `host`, or `referrer` field to the end of the line
becomes `request: "<redacted-request>"`. nginx writes these fields without
escaping them, so client text can imitate any of them, and no field shape tells
a real one from a fake one.

## Error tracking

CinemataCMS uses the Sentry protocol for exception events. The application
does not select or deploy an event store. A deployment owns the DSN, projects,
retention, storage, backups, alerts, and access controls.

Error tracking is off when `SENTRY_DSN` is empty. `SENTRY_ENVIRONMENT` separates
deployment environments. `SENTRY_SAMPLE_RATE` controls error-event sampling. The
integration does not send logs, traces, profiles, sessions, or default personal
data.

Each web and Celery process names its release after the checkout it started
from, so a deploy or a rollback changes the release when it restarts the
services. The release is `cinematacms@<tag>` when a tag points at `HEAD`
(`git describe --tags --exact-match`), and `cinematacms@<commit>` with the first
12 characters of the commit otherwise. A checkout that holds a release commit
without its tag, such as one deployed with `restart_script.sh --revision`, which
fetches only the commit, reports the commit. Git runs as the user of the
process, so that user must be able to read the checkout. When git fails or
takes longer than five seconds, the process logs a warning from
`cms.error_tracking` and reports `cinematacms@unknown`. The process always gives
the SDK a release, so the SDK never falls back to the `SENTRY_RELEASE`
environment variable or to a git call of its own. `deploy/apply-release-config.sh`
removes `SENTRY_RELEASE` from `/etc/cinematacms/app.env`.

The sanitizer removes request and transaction data, headers, cookies, query
strings, user data, breadcrumbs, performance spans, custom fingerprints, frame
variables, attachments, module inventories, SQL statements, email addresses,
and raw IP addresses. It keeps the exception type, a sanitized exception
message, stack locations, the release, the environment, the service role, and
trace identifiers. Native exception grouping remains enabled.

Django and Celery report exceptions that escape their execution boundaries.
Code that catches an unexpected `Exception` and returns a degraded result must
call `cms.error_tracking.capture_unexpected_exception()`. Expected validation,
permission, retry, media-processing, SMTP, rate-limit, and dependency outcomes
remain in the existing metrics and logs.

The permanent diagnostic endpoint is
`POST /internal/observability/error-probe`. It returns `404` unless
`ERROR_TRACKING_DIAGNOSTICS_ENABLED` is true and `SENTRY_ENVIRONMENT` is
`staging`. Nginx restricts the endpoint to loopback clients. Django also checks
the client address, the method, `ERROR_TRACKING_DIAGNOSTICS_TOKEN`, and a
fail-closed rate limit of at most 50 requests per hour. The endpoint ignores
the request body and raises a fixed exception.

Run `python manage.py verify_error_tracking` on a staging host to check both
the web process and the `long_tasks` Celery queue. The command posts through
the loopback Nginx route and dispatches the existing `sum_two_numbers_two`
diagnostic task. `--repeat` accepts values from 1 through 50. Keep diagnostics
disabled after the check. A deployment should retain error events for 30 days.

## Scheduled jobs

`cms.scheduled_jobs.SCHEDULED_JOBS` defines each job name, cadence, owner, and absence window. Scheduled-job metrics keep last-started and last-success timestamps separate. A skip does not update last success. Every `/metrics` scrape publishes each job's absence window, so a job that fails right after a deploy still has one, and `CinemataScheduledJobStale` compares last-success age with that window.

`cleanup_media_action_ips` uses this contract for hourly 7-day IP retention.
The [operator guide](../security/media-action-ip-privacy.md#retention-and-monitoring)
defines its cleanup checks and absence handling.

## Alert validation

`config/observability/alertability.json` maps each portable condition to its signal, semantic owner, bounded dimensions, data states, recovery condition, and initial guidance. `config/observability/fixtures.json` records healthy, degraded, unknown, and recovered inputs for representative condition families.

The coverage validator also requires every declared metric to appear in a dashboard or alert query, and every declared event to appear by name in a dashboard log query. A signal that has no panel on purpose is listed in `panel_exceptions` in `config/observability/coverage.json` with its reason.

Validate the contract with:

```bash
uv run python scripts/validate_observability_contract.py
uv run python scripts/validate_observability_coverage.py
make test TEST_ARGS="cms.tests.test_alertability_contract cms.tests.test_observability cms.tests.test_scheduled_jobs email_delivery events"
```

Before implementation, map each feature to this contract and
`config/observability/coverage.json`. If the contract does not cover the
feature's operation, outcomes, dependencies, or operator workflow, extend the
coverage matrix and contract tests first. Follow
[Make new behavior observable](../../CODING_STANDARDS.md#make-new-behavior-observable)
for the required inventory, privacy, test, and operator-query fields.
