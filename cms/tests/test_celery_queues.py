import json
import os
import re
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from cms.celery import app
from cms.redis_broker import broker_url_beside_cache

DEPLOY_DIR = Path(settings.BASE_DIR) / "deploy"
WORKER_QUEUE = re.compile(r'^Environment=CELERY_QUEUE="([^"]+)"', re.MULTILINE)
REDIS_ENVIRONMENT = {"REDIS_LOCATION", "CELERY_BROKER_URL", "REDIS_URL"}
PRINT_REDIS_URLS = (
    "import json; from cms import settings as loaded; "
    "print(json.dumps({'cache': loaded.REDIS_LOCATION, 'broker': loaded.CELERY_BROKER_URL}))"
)


def consumed_queues() -> set[str]:
    queues = set()
    for unit in DEPLOY_DIR.glob("celery_*.service"):
        queues.update(WORKER_QUEUE.findall(unit.read_text()))
    return queues


def redis_urls_of_settings_loaded_with(REDIS_LOCATION, CELERY_BROKER_URL="") -> subprocess.CompletedProcess:
    """Load the settings module in a fresh interpreter with these Redis URLs and no other Redis setting.

    An empty broker URL counts as unset, and stops a local .env file from setting one.
    """
    environment = {name: value for name, value in os.environ.items() if name not in REDIS_ENVIRONMENT}
    return subprocess.run(
        [sys.executable, "-c", PRINT_REDIS_URLS],
        env={
            **environment,
            "SECRET_KEY": "test",
            "REDIS_LOCATION": REDIS_LOCATION,
            "CELERY_BROKER_URL": CELERY_BROKER_URL,
        },
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )


class CeleryQueueContractTests(SimpleTestCase):
    def test_worker_units_consume_the_queues_the_contract_lists(self):
        self.assertEqual(consumed_queues(), set(settings.OBSERVABILITY_CELERY_QUEUES))

    def test_observability_installer_watches_the_queues_the_contract_lists(self):
        installer = (DEPLOY_DIR / "observability/install.sh").read_text()
        watched = re.search(r"^CELERY_CONSUMED_QUEUES=\(([^)]*)\)", installer, re.MULTILINE).group(1).split()
        self.assertEqual(set(watched), set(settings.OBSERVABILITY_CELERY_QUEUES))

    def test_unrouted_tasks_land_in_a_consumed_queue(self):
        self.assertIn(app.conf.task_default_queue, consumed_queues())

    def test_every_task_with_a_declared_queue_has_a_consumer(self):
        app.loader.import_default_modules()
        for name, task in app.tasks.items():
            declared = getattr(task, "queue", None)
            if declared:
                with self.subTest(task=name):
                    self.assertIn(declared, consumed_queues())


class BrokerDatabaseTests(SimpleTestCase):
    """A cache clear flushes the cache's whole Redis database, so the queued tasks live in another one."""

    def test_the_default_broker_is_the_cache_redis_with_another_database(self):
        broker_by_cache = {
            "redis://127.0.0.1:6379/0": "redis://127.0.0.1:6379/1",
            "redis://127.0.0.1:6379/1": "redis://127.0.0.1:6379/2",
            "redis://127.0.0.1:6379/2": "redis://127.0.0.1:6379/3",
            "redis://127.0.0.1:6379/15": "redis://127.0.0.1:6379/0",
            "redis://127.0.0.1:6379": "redis://127.0.0.1:6379/1",
            "redis://127.0.0.1:6379/": "redis://127.0.0.1:6379/1",
            "rediss://:secret@cache.example:6380/3?timeout=5": "rediss://:secret@cache.example:6380/4?timeout=5",
            # redis-py and Kombu decode the path, so they read %31 as database 1.
            "redis://127.0.0.1:6379/%31": "redis://127.0.0.1:6379/2",
            "redis://127.0.0.1:6379/%31%35": "redis://127.0.0.1:6379/0",
        }
        for cache_url, broker_url in broker_by_cache.items():
            with self.subTest(cache_url=cache_url):
                self.assertEqual(broker_url_beside_cache(cache_url), broker_url)

    def test_every_cache_database_redis_serves_by_default_gets_another_one_for_the_broker(self):
        for cache_database in range(16):
            with self.subTest(cache_database=cache_database):
                broker_url = broker_url_beside_cache(f"redis://127.0.0.1:6379/{cache_database}")

                broker_database = int(broker_url.rsplit("/", 1)[1])
                self.assertNotEqual(broker_database, cache_database)
                self.assertIn(broker_database, range(16))

    def test_a_cache_url_whose_database_cannot_be_read_gives_no_default_broker(self):
        for cache_url in (
            "unix:///run/redis/redis.sock?db=1",
            "redis://127.0.0.1:6379/cache",
            "redis://127.0.0.1:6379/1?db=3",
            "redis://127.0.0.1:6379/16",
        ):
            with self.subTest(cache_url=cache_url), self.assertRaisesRegex(ValueError, "CELERY_BROKER_URL"):
                broker_url_beside_cache(cache_url)

    def test_the_settings_give_the_broker_a_database_the_cache_does_not_use(self):
        for cache_database, broker_database in ((0, 1), (1, 2), (2, 3), (15, 0)):
            with self.subTest(cache_database=cache_database):
                cache_url = f"redis://127.0.0.1:6379/{cache_database}"

                loaded = redis_urls_of_settings_loaded_with(REDIS_LOCATION=cache_url)

                self.assertEqual(loaded.returncode, 0, loaded.stderr)
                self.assertEqual(
                    json.loads(loaded.stdout),
                    {"cache": cache_url, "broker": f"redis://127.0.0.1:6379/{broker_database}"},
                )

    def test_an_explicit_broker_url_is_kept(self):
        loaded = redis_urls_of_settings_loaded_with(
            REDIS_LOCATION="unix:///run/redis/redis.sock?db=1", CELERY_BROKER_URL="redis://broker.example:6379/1"
        )

        self.assertEqual(loaded.returncode, 0, loaded.stderr)
        self.assertEqual(json.loads(loaded.stdout)["broker"], "redis://broker.example:6379/1")

    def test_a_cache_url_that_gives_no_default_broker_stops_the_start_and_names_the_setting(self):
        loaded = redis_urls_of_settings_loaded_with(REDIS_LOCATION="unix:///run/redis/redis.sock?db=1")

        self.assertNotEqual(loaded.returncode, 0)
        self.assertIn("CELERY_BROKER_URL", loaded.stderr)
