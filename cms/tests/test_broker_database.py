import json
import os
import subprocess
import sys
from unittest import mock

from django.conf import settings
from django.core.cache import caches as django_caches
from django.core.checks import run_checks
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.test import SimpleTestCase, override_settings
from django_redis.pool import ConnectionFactory
from kombu import Connection
from kombu.transport.redis import Channel as RedisChannel

from cms.broker_database import RedisDatabase, broker_database, cache_database, cache_databases
from cms.celery import BROKER_DATABASE_CHECK_TAG

BROKER_ENVIRONMENT = {"CELERY_BROKER_URL", "CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL"}
REDIS_ENVIRONMENT = BROKER_ENVIRONMENT | {"REDIS_LOCATION", "REDIS_URL"}
CACHE_URL = "redis://127.0.0.1:6379/1"
DJANGO_REDIS = "django_redis.cache.RedisCache"
DJANGO_BUILT_IN_REDIS = "django.core.cache.backends.redis.RedisCache"
PRINT_REDIS_URLS = (
    "import json; from cms import settings as loaded; "
    "print(json.dumps({'cache': loaded.REDIS_LOCATION, 'broker': loaded.CELERY_BROKER_URL}))"
)


def broker_database_warnings(broker, cache=CACHE_URL, eager=False, caches=None, **other_urls):
    """Run the broker database check for a server that queues its tasks with these URLs."""
    environment = {name: value for name, value in os.environ.items() if name not in BROKER_ENVIRONMENT}
    environment["CELERY_BROKER_URL"] = broker
    environment.update(other_urls)
    caches = caches or {"default": {"BACKEND": DJANGO_REDIS, "LOCATION": cache}}
    with (
        mock.patch.dict(os.environ, environment, clear=True),
        override_settings(CACHES=caches, CELERY_TASK_ALWAYS_EAGER=eager),
    ):
        return run_checks(tags=[BROKER_DATABASE_CHECK_TAG])


def database_that_the_cache_connects_to(cache):
    """Build the cache with its own backend, without a Redis server, and return the database of its connection."""
    # django-redis keeps one pool for each URL in the process, whatever the options of the cache that asks.
    with override_settings(CACHES={"default": cache}), mock.patch.dict(ConnectionFactory._pools, clear=True):
        built = django_caches["default"]
        client = built.client if cache["BACKEND"] == DJANGO_REDIS else built._cache
        parameters = client.get_client(write=True).connection_pool.connection_kwargs
    return RedisDatabase(f"{parameters['host']}:{parameters['port']}", parameters.get("db", 0))


def database_that_kombu_connects_to(url):
    """Open a Kombu channel for the URL without a Redis server, and return the database of its connection."""
    with mock.patch.object(RedisChannel, "_create_client"), Connection(url) as connection:
        parameters = connection.default_channel._connparams()
    server = parameters["path"] if "path" in parameters else f"{parameters['host']}:{parameters['port']}"
    return RedisDatabase(server, parameters["db"])


class BrokerDatabaseTests(SimpleTestCase):
    def test_a_broker_url_names_the_database_that_kombu_connects_to(self):
        for url, database in {
            "redis://127.0.0.1:6379/3": RedisDatabase("127.0.0.1:6379", 3),
            "redis://127.0.0.1:6379/+3": RedisDatabase("127.0.0.1:6379", 3),
            "redis://127.0.0.1:6379/%33": RedisDatabase("127.0.0.1:6379", 3),
            "redis://127.0.0.1:6379/03": RedisDatabase("127.0.0.1:6379", 3),
            "redis://127.0.0.1:6379//3": RedisDatabase("127.0.0.1:6379", 3),
            "redis://127.0.0.1:6379": RedisDatabase("127.0.0.1:6379", 0),
            "redis://127.0.0.1:6379/": RedisDatabase("127.0.0.1:6379", 0),
            "redis://127.0.0.1/1": RedisDatabase("127.0.0.1:6379", 1),
            "redis:///1": RedisDatabase("127.0.0.1:6379", 1),
            "redis://:secret@127.0.0.1:6379/1?heartbeat=30": RedisDatabase("127.0.0.1:6379", 1),
            "rediss://:secret@127.0.0.1:6380/2?ssl_cert_reqs=CERT_REQUIRED": RedisDatabase("127.0.0.1:6380", 2),
            "redis+socket:///run/redis/redis.sock": RedisDatabase("/run/redis/redis.sock", 0),
            "redis+socket:///run/redis/redis.sock?virtual_host=1": RedisDatabase("/run/redis/redis.sock", 1),
        }.items():
            with self.subTest(url=url):
                self.assertEqual(broker_database(url), database)
                self.assertEqual(database, database_that_kombu_connects_to(url))

    def test_a_broker_url_that_kombu_does_not_connect_to_redis_with_names_no_database(self):
        for url in (
            "amqp://guest@localhost//",
            "memory://",
            "sentinel://:secret@sentinel-1.example:26379/1",
            # Kombu fails on each of these when the worker starts.
            "redis://127.0.0.1:6379/3/",
            "redis://127.0.0.1:6379/cache",
            "redis://127.0.0.1:6379/1?virtual_host=5",
            "redis://127.0.0.1:port/1",
            "redis://[::1/1",
            "sqs://key:secret@",
            "an-unknown-transport://127.0.0.1/1",
            "",
            None,
        ):
            with self.subTest(url=url):
                self.assertIsNone(broker_database(url))


class CacheDatabaseTests(SimpleTestCase):
    def test_a_cache_url_names_the_database_that_redis_py_connects_to(self):
        for url, database in {
            "redis://127.0.0.1:6379/3": RedisDatabase("127.0.0.1:6379", 3),
            "redis://127.0.0.1:6379/+3": RedisDatabase("127.0.0.1:6379", 3),
            "redis://127.0.0.1:6379/%33": RedisDatabase("127.0.0.1:6379", 3),
            "redis://127.0.0.1:6379": RedisDatabase("127.0.0.1:6379", 0),
            "redis://127.0.0.1/1": RedisDatabase("127.0.0.1:6379", 1),
            "rediss://:secret@127.0.0.1:6380/2?ssl_cert_reqs=required": RedisDatabase("127.0.0.1:6380", 2),
            "unix:///run/redis/redis.sock?db=1": RedisDatabase("/run/redis/redis.sock", 1),
        }.items():
            with self.subTest(url=url):
                self.assertEqual(cache_database(url), database)

    def test_a_cache_location_that_redis_py_does_not_read_names_no_database(self):
        for location in ("unique-snowflake", "127.0.0.1:11211", "redis://127.0.0.1:6379/1?db=x", "", None):
            with self.subTest(location=location):
                self.assertIsNone(cache_database(location))

    def test_a_cache_names_the_database_that_its_backend_connects_to(self):
        no_database_in_the_url = "redis://127.0.0.1:6379"
        for name, cache, database in (
            (
                "Django's options",
                {"BACKEND": DJANGO_BUILT_IN_REDIS, "LOCATION": no_database_in_the_url, "OPTIONS": {"db": 5}},
                5,
            ),
            (
                "Django's options as text",
                {"BACKEND": DJANGO_BUILT_IN_REDIS, "LOCATION": no_database_in_the_url, "OPTIONS": {"db": "5"}},
                5,
            ),
            (
                "Django's options under a URL that names one",
                {"BACKEND": DJANGO_BUILT_IN_REDIS, "LOCATION": CACHE_URL, "OPTIONS": {"db": 5}},
                1,
            ),
            ("Django without options", {"BACKEND": DJANGO_BUILT_IN_REDIS, "LOCATION": no_database_in_the_url}, 0),
            (
                "the pool options of django-redis",
                {
                    "BACKEND": DJANGO_REDIS,
                    "LOCATION": no_database_in_the_url,
                    "OPTIONS": {"CONNECTION_POOL_KWARGS": {"db": 5}},
                },
                5,
            ),
            (
                "the pool options of django-redis under a URL that names one",
                {"BACKEND": DJANGO_REDIS, "LOCATION": CACHE_URL, "OPTIONS": {"CONNECTION_POOL_KWARGS": {"db": 5}}},
                1,
            ),
            # django-redis hands no other option to the connection.
            (
                "another option of django-redis",
                {"BACKEND": DJANGO_REDIS, "LOCATION": no_database_in_the_url, "OPTIONS": {"db": 5}},
                0,
            ),
        ):
            with self.subTest(name):
                self.assertEqual(cache_databases({"default": cache}), {RedisDatabase("127.0.0.1:6379", database)})
                self.assertEqual(
                    int(database_that_the_cache_connects_to(cache).number), database, "the backend connects elsewhere"
                )

    def test_each_backend_splits_a_cache_location_into_servers_by_its_own_rule(self):
        # django-redis splits at "," only, and Django splits at "," and ";".
        location = "redis://127.0.0.1:6379/0?client_name=cache;node&db=2"
        for backend, database in ((DJANGO_REDIS, 2), (DJANGO_BUILT_IN_REDIS, 0)):
            cache = {"BACKEND": backend, "LOCATION": location}
            with self.subTest(backend=backend):
                self.assertEqual(cache_databases({"default": cache}), {RedisDatabase("127.0.0.1:6379", database)})
                self.assertEqual(
                    int(database_that_the_cache_connects_to(cache).number), database, "the backend connects elsewhere"
                )


class OneServerTests(SimpleTestCase):
    def test_one_server_is_recognized_under_each_of_its_local_names(self):
        local = RedisDatabase("127.0.0.1:6379", 1)

        for url in ("redis://localhost:6379/1", "redis://127.0.0.1/1", "redis://[::1]:6379/1", "redis:///1"):
            with self.subTest(url=url):
                self.assertEqual(broker_database(url), local)
                self.assertEqual(cache_database(url), local)
        for url in ("redis://127.0.0.1:6380/1", "redis://cache.example:6379/1", "redis://127.0.0.1:6379/2"):
            with self.subTest(url=url):
                self.assertNotEqual(broker_database(url), local)
                self.assertNotEqual(cache_database(url), local)

    def test_a_unix_socket_is_its_own_server(self):
        socket = cache_database("unix:///run/redis/redis.sock?db=1")

        self.assertEqual(socket, broker_database("redis+socket:///run/redis/redis.sock?virtual_host=1"))
        self.assertNotEqual(socket, cache_database("unix:///run/redis/redis.sock?db=2"))
        self.assertNotEqual(socket, cache_database("unix:///run/redis/other.sock?db=1"))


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
        for broker in (
            "redis://127.0.0.1:6379/+1",
            "redis://127.0.0.1:6379/%31",
            "redis://localhost/1",
            "redis://127.0.0.1:6379/1?heartbeat=30",
        ):
            with self.subTest(broker=broker):
                self.assertEqual(len(broker_database_warnings(broker)), 1)

    def test_a_broker_and_a_cache_on_one_unix_socket_are_reported(self):
        cache = "unix:///run/redis/redis.sock?db=1"

        shared = broker_database_warnings("redis+socket:///run/redis/redis.sock?virtual_host=1", cache=cache)
        apart = broker_database_warnings("redis+socket:///run/redis/redis.sock?virtual_host=2", cache=cache)

        self.assertEqual([warning.id for warning in shared], ["cms.W001"])
        self.assertIn("database 1 of /run/redis/redis.sock", shared[0].msg)
        self.assertEqual(apart, [])

    def test_a_tls_broker_with_certificate_options_is_checked(self):
        cache = "rediss://127.0.0.1:6379/1"

        shared = broker_database_warnings("rediss://127.0.0.1:6379/1?ssl_cert_reqs=CERT_REQUIRED", cache=cache)
        apart = broker_database_warnings("rediss://127.0.0.1:6379/2?ssl_cert_reqs=CERT_REQUIRED", cache=cache)

        self.assertEqual([warning.id for warning in shared], ["cms.W001"])
        self.assertEqual(apart, [])

    def test_a_sentinel_broker_or_cache_is_not_compared_so_it_is_never_reported(self):
        sentinel_cache = {
            "default": {
                "BACKEND": DJANGO_REDIS,
                # django-redis reads the host of this URL as the name of a Sentinel master.
                "LOCATION": "redis://cinemata/1",
                "OPTIONS": {"SENTINELS": [("sentinel-1.example", 26379)]},
            }
        }
        sentinel_broker = "sentinel://sentinel-1.example:26379/1;sentinel://sentinel-2.example:26379/1"

        self.assertEqual(broker_database_warnings(sentinel_broker), [])
        self.assertEqual(broker_database_warnings("redis://cinemata:6379/1", caches=sentinel_cache), [])

    def test_a_separate_read_or_write_url_in_the_cache_database_is_reported(self):
        for name in ("CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL"):
            with self.subTest(name=name):
                warnings = broker_database_warnings("redis://127.0.0.1:6379/2", **{name: CACHE_URL})

                self.assertEqual([warning.id for warning in warnings], ["cms.W001"])

    def test_a_failover_broker_in_the_cache_database_is_reported(self):
        warnings = broker_database_warnings("redis://127.0.0.1:6379/2;redis://127.0.0.1:6379/1")

        self.assertEqual(len(warnings), 1)

    def test_a_broker_that_is_not_redis_is_not_reported(self):
        for broker in ("amqp://guest@localhost//", "memory://"):
            with self.subTest(broker=broker):
                self.assertEqual(broker_database_warnings(broker), [])

    def test_a_broker_url_that_cannot_be_read_is_not_reported_and_does_not_stop_the_command(self):
        for broker in ("redis://127.0.0.1:6379/cache", "redis://127.0.0.1:port/1", "redis://[::1/1", "not a url"):
            with self.subTest(broker=broker):
                self.assertEqual(broker_database_warnings(broker), [])

    def test_every_redis_cache_is_compared(self):
        def caches_with_sessions_in(backend):
            return {
                "default": {"BACKEND": DJANGO_REDIS, "LOCATION": "redis://127.0.0.1:6379/5"},
                "sessions": {"BACKEND": backend, "LOCATION": ["redis://127.0.0.1:6379/6", CACHE_URL]},
            }

        for backend in (DJANGO_REDIS, "django.core.cache.backends.redis.RedisCache"):
            with self.subTest(backend=backend):
                warnings = broker_database_warnings(CACHE_URL, caches=caches_with_sessions_in(backend))

                self.assertEqual(len(warnings), 1)

    def test_every_server_of_a_cache_location_in_one_string_is_compared(self):
        for backend, separator in ((DJANGO_REDIS, ","), (DJANGO_BUILT_IN_REDIS, ","), (DJANGO_BUILT_IN_REDIS, ";")):
            with self.subTest(backend=backend, separator=separator):
                caches = {
                    "default": {"BACKEND": backend, "LOCATION": f"redis://127.0.0.1:6379/6{separator}{CACHE_URL}"}
                }

                self.assertEqual(len(broker_database_warnings(CACHE_URL, caches=caches)), 1)

    def test_a_broker_in_the_database_that_the_query_of_a_django_redis_location_names_is_reported(self):
        # django-redis splits a location at "," only, so it connects to database 2 of this one.
        cache = "redis://127.0.0.1:6379/0?client_name=cache;node&db=2"

        warnings = broker_database_warnings("redis://127.0.0.1:6379/2", cache=cache)

        self.assertEqual([warning.id for warning in warnings], ["cms.W001"])

    def test_a_cache_that_is_not_redis_is_not_reported_whatever_its_location_looks_like(self):
        for backend, location in (
            (DJANGO_REDIS, "unique-snowflake"),
            ("django.core.cache.backends.locmem.LocMemCache", CACHE_URL),
            ("django.core.cache.backends.filebased.FileBasedCache", CACHE_URL),
            ("a.backend.that.is.not.Installed", CACHE_URL),
        ):
            with self.subTest(backend=backend):
                caches = {"default": {"BACKEND": backend, "LOCATION": location}}

                self.assertEqual(broker_database_warnings(CACHE_URL, caches=caches), [])

    def test_tasks_that_run_in_the_caller_are_never_queued_so_nothing_is_reported(self):
        self.assertEqual(broker_database_warnings(CACHE_URL, eager=True), [])

    def test_a_cache_database_that_comes_from_the_options_of_the_cache_is_compared(self):
        for name, backend, options in (
            ("Django", DJANGO_BUILT_IN_REDIS, {"db": 5}),
            ("django-redis", DJANGO_REDIS, {"CONNECTION_POOL_KWARGS": {"db": 5}}),
        ):
            caches = {"default": {"BACKEND": backend, "LOCATION": "redis://127.0.0.1:6379", "OPTIONS": options}}
            with self.subTest(name):
                shared = broker_database_warnings("redis://127.0.0.1:6379/5", caches=caches)
                apart = broker_database_warnings("redis://127.0.0.1:6379/0", caches=caches)

                self.assertEqual([warning.id for warning in shared], ["cms.W001"])
                self.assertEqual(apart, [])


class InstallerBrokerCheckTests(SimpleTestCase):
    """install.sh stops a new server when this command fails."""

    INSTALLER_CHECK = ["check", "--tag", BROKER_DATABASE_CHECK_TAG, "--fail-level", "WARNING"]

    def run_installer_check(self, broker):
        environment = {name: value for name, value in os.environ.items() if name not in BROKER_ENVIRONMENT}
        caches = {"default": {"BACKEND": DJANGO_REDIS, "LOCATION": CACHE_URL}}
        with (
            mock.patch.dict(os.environ, {**environment, "CELERY_BROKER_URL": broker}, clear=True),
            override_settings(CACHES=caches, CELERY_TASK_ALWAYS_EAGER=False),
        ):
            call_command(*self.INSTALLER_CHECK)

    def test_the_check_command_fails_for_a_broker_in_the_cache_database(self):
        with self.assertRaisesRegex(SystemCheckError, "cms.W001"):
            self.run_installer_check("redis://localhost/+1")

    def test_the_check_command_passes_for_a_broker_with_a_database_of_its_own(self):
        self.run_installer_check("redis://127.0.0.1:6379/2")


def redis_urls_of_settings_loaded_with(**redis_environment) -> dict:
    """Load the production settings in a fresh interpreter with these Redis settings and no other."""
    environment = {name: value for name, value in os.environ.items() if name not in REDIS_ENVIRONMENT}
    loaded = subprocess.run(
        [sys.executable, "-c", PRINT_REDIS_URLS],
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
    return json.loads(loaded.stdout)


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
