import os
from io import StringIO
from unittest import mock
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings
from kombu import Connection
from redis import Redis

from cms.celery import app

BROKER_ENVIRONMENT = {"CELERY_BROKER_URL", "CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL"}
CACHE_DATABASE = 14
BROKER_DATABASE = 15


def spare_database_url(database):
    return urlunsplit(urlsplit(settings.REDIS_LOCATION)._replace(path=f"/{database}", query=""))


CACHE_URL = spare_database_url(CACHE_DATABASE)
BROKER_URL = spare_database_url(BROKER_DATABASE)


class MoveCeleryQueuesTests(SimpleTestCase):
    """The command runs against two spare databases of the Redis server that the tests use."""

    def setUp(self):
        self.cache = Redis.from_url(CACHE_URL)
        self.broker = Redis.from_url(BROKER_URL)
        for client in (self.cache, self.broker):
            self.assertEqual(client.dbsize(), 0, "databases 14 and 15 of the test Redis must be empty")
            self.addCleanup(client.close)
            self.addCleanup(client.flushdb)

    def move(self, cache_url=CACHE_URL, **broker_environment):
        """Run the command on a server with this cache. Its broker is BROKER_URL unless the variables name another."""
        environment = {name: value for name, value in os.environ.items() if name not in BROKER_ENVIRONMENT}
        environment.update({"CELERY_BROKER_URL": BROKER_URL, **broker_environment})
        output = StringIO()
        with mock.patch.dict(os.environ, environment, clear=True), override_settings(REDIS_LOCATION=cache_url):
            call_command("move_celery_queues", stdout=output)
        return output.getvalue()

    def send(self, url, queue, task, priority=None):
        """Queue a task with the message that the application itself sends."""
        with Connection(url) as connection, override_settings(CELERY_TASK_ALWAYS_EAGER=False):
            app.send_task(task, queue=queue, priority=priority, producer=connection.Producer(), ignore_result=True)

    def hold_like_a_killed_worker(self, url, queue):
        """Receive one task and drop the connection without the acknowledgement or the return of a clean stop."""
        connection = Connection(url)
        self.assertIsNotNone(connection.default_channel.basic_get(queue))
        connection.default_channel.do_restore = False
        connection.release()

    def received(self, url, queue):
        """Return the tasks that a worker of this broker receives, after it reclaims the tasks of dead workers."""
        names = []
        with Connection(url, transport_options={"visibility_timeout": 0}) as connection:
            connection.default_channel.qos.restore_visible()
            tasks = connection.SimpleQueue(queue)
            while True:
                try:
                    message = tasks.get(block=False)
                except tasks.Empty:
                    return names
                names.append(message.headers["task"])
                message.ack()

    def test_queued_prioritized_and_held_tasks_reach_a_worker_of_the_new_broker(self):
        self.send(CACHE_URL, "long_tasks", "held by a killed worker")
        self.hold_like_a_killed_worker(CACHE_URL, "long_tasks")
        self.send(CACHE_URL, "long_tasks", "queued")
        self.send(CACHE_URL, "long_tasks", "queued with a lower priority", priority=6)
        self.send(CACHE_URL, "email_tasks", "queued for another worker")
        self.cache.set(":1:page", "cached")

        output = self.move()

        self.assertCountEqual(
            self.received(BROKER_URL, "long_tasks"),
            ["held by a killed worker", "queued", "queued with a lower priority"],
        )
        self.assertEqual(self.received(BROKER_URL, "email_tasks"), ["queued for another worker"])
        self.assertEqual(self.received(CACHE_URL, "long_tasks"), [])
        self.assertEqual(self.cache.get(":1:page"), b"cached")
        self.assertIsNone(self.broker.get(":1:page"))
        self.assertIn(f"database {CACHE_DATABASE} to database {BROKER_DATABASE}", output)
        self.assertIn("long_tasks at priority 6", output)
        self.assertTrue(output.strip().isprintable(), repr(output))

    def test_a_cache_clear_after_the_move_keeps_the_tasks(self):
        self.send(CACHE_URL, "short_tasks", "queued")
        self.move()

        self.cache.flushdb()

        self.assertEqual(self.received(BROKER_URL, "short_tasks"), ["queued"])

    def test_a_second_run_moves_nothing_and_succeeds(self):
        self.send(CACHE_URL, "short_tasks", "queued")
        self.move()

        output = self.move()

        self.assertIn("no Celery task", output)
        self.assertEqual(self.received(BROKER_URL, "short_tasks"), ["queued"])

    def test_a_broker_that_still_uses_the_cache_database_is_refused(self):
        self.send(CACHE_URL, "short_tasks", "queued")

        for name, environment in (
            ("the broker", {"CELERY_BROKER_URL": CACHE_URL}),
            ("the URL that workers read", {"CELERY_BROKER_READ_URL": CACHE_URL}),
            ("the URL that senders write", {"CELERY_BROKER_WRITE_URL": CACHE_URL}),
        ):
            with self.subTest(name), self.assertRaisesRegex(CommandError, "CELERY_BROKER"):
                self.move(**environment)

        self.assertEqual(self.broker.dbsize(), 0)
        self.assertEqual(self.received(CACHE_URL, "short_tasks"), ["queued"])

    def test_a_broker_that_is_not_one_redis_database_is_refused(self):
        self.send(CACHE_URL, "short_tasks", "queued")

        for broker_url in ("amqp://guest@localhost//", f"{BROKER_URL};{spare_database_url(13)}"):
            with self.subTest(broker_url=broker_url), self.assertRaisesRegex(CommandError, "one Redis database"):
                self.move(CELERY_BROKER_URL=broker_url)

        self.assertEqual(self.received(CACHE_URL, "short_tasks"), ["queued"])

    def test_a_broker_on_another_redis_server_is_refused(self):
        self.send(CACHE_URL, "short_tasks", "queued")

        with (
            mock.patch("files.management.commands.move_celery_queues.server_run_id", side_effect=["cache", "broker"]),
            self.assertRaisesRegex(CommandError, "another Redis server"),
        ):
            self.move()

        self.assertEqual(self.received(CACHE_URL, "short_tasks"), ["queued"])

    def test_tasks_already_queued_in_the_new_broker_are_not_overwritten_and_nothing_moves(self):
        self.send(CACHE_URL, "short_tasks", "queued in the cache database")
        self.send(CACHE_URL, "email_tasks", "queued for another worker")
        self.send(BROKER_URL, "short_tasks", "queued in the new broker")

        with self.assertRaisesRegex(CommandError, "short_tasks"):
            self.move()

        self.assertEqual(self.received(CACHE_URL, "short_tasks"), ["queued in the cache database"])
        self.assertEqual(self.received(CACHE_URL, "email_tasks"), ["queued for another worker"])
        self.assertEqual(self.received(BROKER_URL, "short_tasks"), ["queued in the new broker"])

    def test_a_redis_server_that_does_not_answer_fails_the_command(self):
        with self.assertRaisesRegex(CommandError, "Redis"):
            self.move(cache_url="redis://127.0.0.1:1/1", CELERY_BROKER_URL="redis://127.0.0.1:1/2")
