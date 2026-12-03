from dataclasses import dataclass

from prometheus_client import Counter, Gauge

from files.metrics import record_domain_outcome


@dataclass(frozen=True)
class ScheduledJob:
    name: str
    cadence_seconds: int
    owner: str
    absence_seconds: int


SCHEDULED_JOBS = {
    job.name: job
    for job in (
        ScheduledJob("record_beat_freshness", 60, "cms", 180),
        ScheduledJob("recover_stale_email_deliveries", 60, "email_delivery", 180),
        ScheduledJob("cleanup_email_delivery_receipts", 86400, "email_delivery", 129600),
        ScheduledJob("recover_domain_events", 60, "events", 180),
        ScheduledJob("cleanup_domain_events", 86400, "events", 129600),
        ScheduledJob("clear_sessions", 604800, "cms", 691200),
        ScheduledJob("update_listings_thumbnails", 1800, "files", 5400),
        ScheduledJob("cleanup_orphaned_uploads", 86400, "uploader", 129600),
        ScheduledJob("cleanup_orphaned_draft_media", 86400, "files", 129600),
        ScheduledJob("purge_playback_summaries", 86400, "files", 129600),
        ScheduledJob("cleanup_media_action_ips", 3600, "actions", 7200),
        ScheduledJob("dispatch_deferred_encodings", 60, "files", 180),
        ScheduledJob("apply_visibility_schedules", 60, "files", 180),
        ScheduledJob("recover_stalled_chunk_groups", 1800, "files", 5400),
        ScheduledJob("check_running_states", 600, "files", 1800),
        # Alerts once the cached list it writes (files.tasks.POPULAR_MEDIA_CACHE_SECONDS) can have expired.
        ScheduledJob("get_list_of_popular_media", 36000, "files", 43200),
    )
}

SCHEDULED_JOB_RUNS_TOTAL = Counter(
    "cinematacms_scheduled_job_runs_total",
    "Scheduled job domain outcomes",
    ["scheduled_job", "outcome", "reason_code"],
)
SCHEDULED_JOB_LAST_STARTED = Gauge(
    "cinematacms_scheduled_job_last_started_timestamp_seconds",
    "Last scheduled job start time",
    ["scheduled_job"],
    multiprocess_mode="mostrecent",
)
SCHEDULED_JOB_LAST_SUCCESS = Gauge(
    "cinematacms_scheduled_job_last_success_timestamp_seconds",
    "Last successful scheduled job completion time",
    ["scheduled_job"],
    multiprocess_mode="mostrecent",
)
SCHEDULED_JOB_ABSENCE_THRESHOLD = Gauge(
    "cinematacms_scheduled_job_absence_threshold_seconds",
    "Age of the last success after which a scheduled job counts as stale",
    ["scheduled_job"],
    multiprocess_mode="mostrecent",
)
SCHEDULED_JOB_ITEMS_TOTAL = Counter(
    "cinematacms_scheduled_job_items_total",
    "Items handled by scheduled jobs",
    ["scheduled_job", "result"],
)


def publish_absence_thresholds() -> None:
    for job in SCHEDULED_JOBS.values():
        SCHEDULED_JOB_ABSENCE_THRESHOLD.labels(scheduled_job=job.name).set(job.absence_seconds)


def record_scheduled_start(job: str, timestamp: float) -> None:
    if job not in SCHEDULED_JOBS:
        return
    SCHEDULED_JOB_LAST_STARTED.labels(scheduled_job=job).set(timestamp)


def record_scheduled_outcome(
    job: str,
    outcome: str,
    reason_code: str = "none",
    *,
    processed: int = 0,
    changed: int = 0,
    failed: int = 0,
    timestamp: float,
) -> None:
    if job not in SCHEDULED_JOBS:
        return
    SCHEDULED_JOB_RUNS_TOTAL.labels(scheduled_job=job, outcome=outcome, reason_code=reason_code).inc()
    record_domain_outcome(f"scheduled.{job}", outcome, reason_code)
    for result, count in (("processed", processed), ("changed", changed), ("failed", failed)):
        if count:
            SCHEDULED_JOB_ITEMS_TOTAL.labels(scheduled_job=job, result=result).inc(count)
    if outcome == "succeeded":
        SCHEDULED_JOB_LAST_SUCCESS.labels(scheduled_job=job).set(timestamp)
