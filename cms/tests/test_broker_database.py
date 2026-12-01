import json
import os
import subprocess
import sys
from unittest import mock

from django.conf import settings
from django.core.checks import run_checks
from django.test import SimpleTestCase, override_settings

from cms.broker_database import redis_database
from cms.celery import BROKER_DATABASE_CHECK_TAG

BROKER_ENVIRONMENT = {"CELERY_BROKER_URL", "CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL"}
REDIS_ENVIRONMENT = BROKER_ENVIRONMENT | {"REDIS_LOCATION", "REDIS_URL"}
CACHE_URL = "redis://127.0.0.1:6379/1"
PRINT_REDIS_URLS = (
    "import json; from cms import settings as loaded; "
    "print(json.dumps({'cache': loaded.REDIS_LOCATION, 'broker': loaded.CELERY_BROKER_URL}))"
)


def broker_database_warnings(broker, cache=CACHE_URL, eager=False, **other_broker_urls):
    """Run the broker database check for a server that queues its tasks with these URLs."""
    environment = {name: value for name, value in os.environ.items() if name not in BROKER_ENVIRONMENT}
    environment["CELERY_BROKER_URL"] = broker
    environment.update(other_broker_urls)
    caches = {"default": {"BACKEND": "django_redis.cache.RedisCache", "LOCATION": cache}}
    with (
        mock.patch.dict(os.environ, environment, clear=True),
        override_settings(CACHES=caches, CELERY_TASK_ALWAYS_EAGER=eager),
    ):
        return run_checks(tags=[BROKER_DATABASE_CHECK_TAG])


class RedisDatabaseTests(SimpleTestCase):
    def test_a_url_names_the_database_that_redis_py_and_kombu_select(self):
        database_by_path = {"/3": 3, "/+3": 3, "/%33": 3, "/03": 3, "//3": 3, "": 0, "/": 0}
        for path, number in database_by_path.items():
            with self.subTest(path=path):
                self.assertEqual(redis_database(f"redis://127.0.0.1:6379{path}").number, number)

    def test_one_server_is_recognized_under_each_of_its_local_names(self):
        local = redis_database("redis://127.0.0.1:6379/1")

        for url in ("redis://localhost:6379/1", "redis://127.0.0.1/1", "redis://[::1]:6379/1", "redis:///1"):
            with self.subTest(url=url):
                self.assertEqual(redis_database(url), local)
        for url in ("redis://127.0.0.1:6380/1", "redis://cache.example:6379/1", "redis://127.0.0.1:6379/2"):
            with self.subTest(url=url):
                self.assertNotEqual(redis_database(url), local)

    def test_a_unix_socket_is_its_own_server(self):
        socket = redis_database("unix:///run/redis/redis.sock?db=1")

        self.assertEqual(socket, redis_database("unix:///run/redis/redis.sock?db=1"))
        self.assertNotEqual(socket, redis_database("unix:///run/redis/redis.sock?db=2"))
        self.assertNotEqual(socket, redis_database("unix:///run/redis/other.sock?db=1"))

    def test_a_url_that_redis_py_does_not_read_names_no_database(self):
        for url in ("amqp://guest@localhost//", "memory://", "sentinel://127.0.0.1:26379/1", "redis://h:1/1?db=x", ""):
            with self.subTest(url=url):
                self.assertIsNone(redis_database(url))


class BrokerDatabaseCheckTests(SimpleTestCase):
    """A cache clear flushes the cache's whole Redis database, so queued tasks that live there are lost."""

    def test_a_broker_in_the_cache_database_is_reported(self):
        (warning,) = broker_database_warnings("redis://:broker-secret@127.0.0.1:6379/1")

        self.assertEqual(warning.id, "cms.W001")
        self.assertIn("database 1 of 127.0.0.1:6379", warning.msg)
        self.assertIn("deploy/README.md", warning.hint)
        self.assertNotIn("broker-secret", warning.msg + warning.hint)

    def test_a_broker_with_a_database_of_its_own_is_not_reported(self):
        for broker in ("redis://127.0.0.1:6379/2", "redis://127.0.0.1:6380/1", "redis://queues.example:6379/1"):
            with self.subTest(broker=broker):
                self.assertEqual(broker_database_warnings(broker), [])

    def test_the_cache_database_is_recognized_however_the_broker_url_spells_it(self):
        for broker in ("redis://127.0.0.1:6379/+1", "redis://127.0.0.1:6379/%31", "redis://localhost/1"):
            with self.subTest(broker=broker):
                self.assertEqual(len(broker_database_warnings(broker)), 1)

    def test_a_separate_read_or_write_url_in_the_cache_database_is_reported(self):
        for name in ("CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL"):
            with self.subTest(name=name):
                warnings = broker_database_warnings("redis://127.0.0.1:6379/2", **{name: CACHE_URL})

                self.assertEqual([warning.id for warning in warnings], ["cms.W001"])

    def test_a_failover_broker_in_the_cache_database_is_reported(self):
        warnings = broker_database_warnings("redis://127.0.0.1:6379/2;redis://127.0.0.1:6379/1")

        self.assertEqual(len(warnings), 1)

    def test_a_broker_that_is_not_redis_is_not_reported(self):
        for broker in ("amqp://guest@localhost//", "memory://", "sentinel://127.0.0.1:26379/1"):
            with self.subTest(broker=broker):
                self.assertEqual(broker_database_warnings(broker), [])

    def test_a_cache_that_is_not_redis_is_not_reported(self):
        self.assertEqual(broker_database_warnings(CACHE_URL, cache="unique-snowflake"), [])

    def test_tasks_that_run_in_the_caller_are_never_queued_so_nothing_is_reported(self):
        self.assertEqual(broker_database_warnings(CACHE_URL, eager=True), [])


def run_as_a_server_with(arguments, **redis_environment) -> subprocess.CompletedProcess:
    """Run Python in a fresh interpreter with the production settings, these Redis settings and no other."""
    environment = {name: value for name, value in os.environ.items() if name not in REDIS_ENVIRONMENT}
    return subprocess.run(
        [sys.executable, *arguments],
        env={
            **environment,
            "DJANGO_SETTINGS_MODULE": "cms.settings",
            "SECRET_KEY": "test",
            # A developer's .env file must not set the broker of this test.
            "PYTHON_DOTENV_DISABLED": "1",
            **redis_environment,
        },
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def redis_urls_of_settings_loaded_with(**redis_environment) -> dict:
    loaded = run_as_a_server_with(["-c", PRINT_REDIS_URLS], **redis_environment)
    return json.loads(loaded.stdout)


class InstallerBrokerCheckTests(SimpleTestCase):
    """install.sh stops a new server when this command fails."""

    INSTALLER_CHECK = ["manage.py", "check", "--tag", BROKER_DATABASE_CHECK_TAG, "--fail-level", "WARNING"]

    def test_the_check_command_fails_for_a_broker_in_the_cache_database(self):
        checked = run_as_a_server_with(
            self.INSTALLER_CHECK, REDIS_LOCATION="redis://127.0.0.1:6379/1", CELERY_BROKER_URL="redis://localhost/+1"
        )

        self.assertNotEqual(checked.returncode, 0)
        self.assertIn("cms.W001", checked.stderr)

    def test_the_check_command_passes_for_a_broker_with_a_database_of_its_own(self):
        checked = run_as_a_server_with(
            self.INSTALLER_CHECK,
            REDIS_LOCATION="redis://127.0.0.1:6379/1",
            CELERY_BROKER_URL="redis://127.0.0.1:6379/2",
        )

        self.assertEqual(checked.returncode, 0, checked.stderr)


class BrokerSettingTests(SimpleTestCase):
    """A release must not move the queues of a running server, so the default broker stays the cache URL."""

    def test_a_server_that_names_no_broker_keeps_its_queues_at_the_cache_url(self):
        for cache_url in ("redis://127.0.0.1:6379/1", "redis://:secret@cache.example:6380/4?timeout=5"):
            with self.subTest(cache_url=cache_url):
                self.assertEqual(
                    redis_urls_of_settings_loaded_with(REDIS_LOCATION=cache_url),
                    {"cache": cache_url, "broker": cache_url},
                )

    def test_a_server_that_names_a_broker_keeps_it(self):
        loaded = redis_urls_of_settings_loaded_with(
            REDIS_LOCATION="redis://127.0.0.1:6379/1", CELERY_BROKER_URL="redis://127.0.0.1:6379/2"
        )

        self.assertEqual(loaded["broker"], "redis://127.0.0.1:6379/2")
