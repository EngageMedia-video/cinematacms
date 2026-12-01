import os

from celery import Celery
from celery.signals import worker_process_init, worker_process_shutdown
from django.conf import settings
from django.core.checks import Warning as CheckWarning
from django.core.checks import register
from prometheus_client import multiprocess

from cms.broker_database import redis_database
from cms.error_tracking import configure_error_tracking
from cms.observability import configure_celery_worker_process

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "cms.settings")
configure_error_tracking()
app = Celery("cms")

app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

app.conf.broker_transport_options = {"visibility_timeout": 60 * 60 * 24}  # 1 day
# http://docs.celeryproject.org/en/latest/getting-started/brokers/redis.html#redis-caveats


app.conf.worker_prefetch_multiplier = 1

BROKER_DATABASE_CHECK_TAG = "celery_broker"


def broker_urls() -> set[str]:
    """Return every URL that this application reads tasks from or sends them to."""
    urls = set()
    for configured in (app.conf.broker_read_url, app.conf.broker_write_url):
        urls.update(configured.split(";") if isinstance(configured, str) else configured or ())
    return urls


def cache_urls() -> set[str]:
    urls = set()
    for cache in settings.CACHES.values():
        location = cache.get("LOCATION") or ()
        urls.update([location] if isinstance(location, str) else location)
    return urls


@register(BROKER_DATABASE_CHECK_TAG)
def broker_database_is_not_a_cache_database(app_configs, **kwargs):
    """Warn when a cache clear, which flushes the cache's whole Redis database, would delete the queued tasks."""
    if app.conf.task_always_eager:
        return []
    cache_databases = {redis_database(url) for url in cache_urls()} - {None}
    shared = sorted({redis_database(url) for url in broker_urls()} & cache_databases)
    return [
        CheckWarning(
            f"The Celery broker and the cache share Redis database {database.number} of {database.server}, "
            "so a cache clear deletes the queued tasks.",
            hint=(
                "Give the broker a Redis database of its own with CELERY_BROKER_URL. On a server that already "
                'queues tasks, follow "Celery broker database" in deploy/README.md, which moves the queued tasks.'
            ),
            id="cms.W001",
        )
        for database in shared
    ]


@worker_process_init.connect(weak=False, dispatch_uid="cinematacms_otel_worker_process")
def configure_worker_observability(**kwargs):
    configure_celery_worker_process()


@worker_process_shutdown.connect(weak=False, dispatch_uid="cinematacms_metrics_worker_process_exit")
def drop_exited_worker_live_gauges(pid, **kwargs):
    metrics_dir = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if metrics_dir:
        multiprocess.mark_process_dead(pid, metrics_dir)


@app.task(bind=True)
def debug_task(self):
    print(f"Request: {self.request!r}")


@app.task(name="record_beat_freshness", queue="short_tasks")
def record_beat_freshness():
    import time

    from files.metrics import CELERY_BEAT_FRESHNESS_TIMESTAMP

    CELERY_BEAT_FRESHNESS_TIMESTAMP.set(time.time())
    return {"outcome": "succeeded"}
