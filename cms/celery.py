import os

from celery import Celery
from celery.signals import worker_process_init, worker_process_shutdown
from django.conf import settings
from django.core.checks import Error as CheckError
from django.core.checks import Warning as CheckWarning
from django.core.checks import register
from kombu.utils.url import maybe_sanitize_url
from prometheus_client import multiprocess

from cms.broker_database import REDIS_CACHE_BACKENDS, broker_database, cache_databases, server_database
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


@register(BROKER_DATABASE_CHECK_TAG)
def broker_database_is_not_a_cache_database(app_configs, **kwargs):
    """Warn when a cache clear, which flushes the cache's whole Redis database, would delete the queued tasks."""
    if app.conf.task_always_eager:
        return []
    broker_databases = {broker_database(url) for url in broker_urls()}
    return [
        CheckWarning(
            f"The Celery broker and the cache share Redis database {database.number} of {database.server}, "
            "so a cache clear deletes the queued tasks.",
            hint=(
                "Give the broker a Redis database of its own with CELERY_BROKER_URL. On a server that already "
                'queues tasks, follow "Celery broker database" in deploy/README.md, which lets the queued tasks '
                "run before the broker changes."
            ),
            id="cms.W001",
        )
        for database in sorted(broker_databases & cache_databases(settings.CACHES))
    ]


@register(BROKER_DATABASE_CHECK_TAG, deploy=True)
def broker_database_answers_apart_from_the_cache_databases(app_configs, **kwargs):
    """Ask the Redis servers what no URL shows: that the broker database exists, and which names are one server.

    A deploy check runs only for "manage.py check --deploy", so no other command waits for a server.
    """
    if app.conf.task_always_eager:
        return []
    # Only this check needs the cache backends, so a process that starts Celery does not load them with this module.
    from cms.cache_telemetry import cache_backend

    problems = []
    cache_of_each_database = {}
    for alias, cache in settings.CACHES.items():
        backend = REDIS_CACHE_BACKENDS.get(cache.get("BACKEND"))
        if backend is None:
            continue
        try:
            cache_of_each_database[server_database(backend.write_client(cache_backend(alias)))] = alias
        except Exception as error:
            problems.append(redis_server_does_not_answer(f"the cache {alias!r}", error))
    for url in sorted(broker_urls()):
        broker = f"the Celery broker {maybe_sanitize_url(url)}"
        try:
            with app.connection(url) as connection:
                if connection.transport.driver_type != "redis":
                    continue
                # default_channel would try an unreachable server again for several seconds.
                with connection.channel().conn_or_acquire() as client:
                    database = server_database(client)
        except Exception as error:
            problems.append(redis_server_does_not_answer(broker, error))
            continue
        if database in cache_of_each_database:
            problems.append(
                CheckWarning(
                    f"{broker} and the cache {cache_of_each_database[database]!r} use database {database.number} of "
                    "one Redis server, so a cache clear deletes the queued tasks.",
                    hint="Give the broker another Redis database with CELERY_BROKER_URL.",
                    id="cms.W002",
                )
            )
    return problems


def redis_server_does_not_answer(asked_as, error):
    return CheckError(
        f"The Redis server of {asked_as} does not answer: {error}",
        hint=(
            "The check cannot tell whether a cache clear deletes the queued tasks. Correct the URL, or start the "
            "server. A Redis database is a number below the `databases` setting of the server."
        ),
        id="cms.E001",
    )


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
