import os
from datetime import UTC, datetime, timedelta
from io import StringIO
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone
from kombu.transport.redis import Channel as RedisChannel

from files.management.commands import celery_broker_drained
from files.models import EncodeProfile, Encoding
from files.tests.helpers import create_test_media, create_test_user

BROKER_ENVIRONMENT = {"CELERY_BROKER_URL", "CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL"}
BROKER_URL = "redis://127.0.0.1:6379/1"
PRIORITY_SEPARATOR = "\x06\x16"
DAY = 24 * 60 * 60


class RedisDatabase:
    """The keys of one Redis database, as far as the command may read them."""

    def __init__(self):
        self.lists = {}
        self.hashes = {}
        self.sorted_sets = {}
        self.commands = []


class ReadingPipeline:
    """A Redis transaction that accepts read commands only, so a command that writes fails its test."""

    def __init__(self, database):
        self.database = database
        self.replies = []

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        return False

    def llen(self, name):
        self.database.commands.append("LLEN")
        self.replies.append(len(self.database.lists.get(name, [])))
        return self

    def hlen(self, name):
        self.database.commands.append("HLEN")
        self.replies.append(len(self.database.hashes.get(name, {})))
        return self

    def zrange(self, name, start, end, withscores=False):
        self.database.commands.append("ZRANGE")
        members = sorted(self.database.sorted_sets.get(name, {}).items(), key=lambda member: member[1])
        self.replies.append(members[start : end + 1] if withscores else [member for member, _ in members])
        return self

    def execute(self):
        return self.replies


class ReadingRedis:
    def __init__(self, database):
        self.database = database

    def ping(self):
        return True

    def pipeline(self, transaction=True):
        assert transaction, "one transaction reads every key, so no task hides between two reads"
        return ReadingPipeline(self.database)


class CeleryBrokerDrainedTests(TestCase):
    """The command reads the broker through Kombu, with the Redis client replaced by one that only reads."""

    def setUp(self):
        self.databases = {}

        def reading_client(channel, asynchronous=False):
            connection = channel._connparams()
            return ReadingRedis(self.database(connection["host"], connection["port"], connection["db"]))

        self.reading_client = mock.patch.object(RedisChannel, "_create_client", reading_client)
        self.reading_client.start()
        self.addCleanup(self.reading_client.stop)

    def database(self, host="127.0.0.1", port=6379, number=1):
        return self.databases.setdefault((host, port, number), RedisDatabase())

    def drained(self, *arguments, **broker_environment):
        """Run the command on a server whose broker is BROKER_URL unless the variables name another."""
        environment = {name: value for name, value in os.environ.items() if name not in BROKER_ENVIRONMENT}
        environment.update({"CELERY_BROKER_URL": BROKER_URL, **broker_environment})
        output = StringIO()
        with mock.patch.dict(os.environ, environment, clear=True):
            call_command("celery_broker_drained", *arguments, stdout=output)
        return output.getvalue()

    def encode(self, status, last_heartbeat_seconds_ago=0):
        encoding = Encoding.objects.create(
            media=create_test_media(create_test_user()),
            profile=EncodeProfile.objects.create(name="720p", extension="mp4", codec="h264", resolution=720),
            status=status,
        )
        heartbeat = timezone.now() - timedelta(seconds=last_heartbeat_seconds_ago)
        Encoding.objects.filter(pk=encoding.pk).update(update_date=heartbeat)

    def test_a_broker_without_tasks_and_no_running_encode_is_drained(self):
        self.database().lists["a_cache_key_that_is_a_list"] = ["cached"]

        output = self.drained()

        self.assertIn("No Celery task", output)

    def test_a_task_in_any_queue_list_is_reported(self):
        list_names = [
            *settings.OBSERVABILITY_CELERY_QUEUES,
            f"long_tasks{PRIORITY_SEPARATOR}6",
            f"email_tasks{PRIORITY_SEPARATOR}9",
            # Tasks sent before the default queue got its own name wait under Celery's built-in name.
            "celery",
            f"celery{PRIORITY_SEPARATOR}3",
        ]
        for list_name in list_names:
            with self.subTest(list_name=list_name):
                self.databases.clear()
                self.database().lists[list_name] = ["task", "task"]

                with self.assertRaises(CommandError) as refused:
                    self.drained()

                self.assertIn(
                    "2 queued in " + list_name.replace(PRIORITY_SEPARATOR, " at priority "), str(refused.exception)
                )
                self.assertTrue(str(refused.exception).replace("\n", " ").isprintable())

    def test_a_task_that_a_worker_holds_is_reported_with_the_time_it_returns_to_its_queue(self):
        delivered = datetime(2026, 12, 1, 14, 0, tzinfo=UTC).timestamp()
        self.database().hashes["unacked"] = {"first": "task", "second": "task"}
        self.database().sorted_sets["unacked_index"] = {"second": delivered + 60, "first": delivered}

        with self.assertRaises(CommandError) as refused:
            self.drained()

        self.assertIn("2 held by workers", str(refused.exception))
        self.assertIn("since 2026-12-01 14:00 UTC", str(refused.exception))
        # cms/celery.py sets the visibility timeout of the broker to one day.
        self.assertIn("2026-12-02 14:00 UTC", str(refused.exception))

    def test_a_running_encode_is_reported_because_a_stop_interrupts_it(self):
        self.encode("running")

        with self.assertRaisesRegex(CommandError, "1 encode running"):
            self.drained()

    def test_an_encode_of_a_dead_worker_is_not_waited_for(self):
        self.encode("running", last_heartbeat_seconds_ago=settings.RUNNING_STATE_STALE + 60)

        self.assertIn("No Celery task", self.drained())

    def test_an_encode_that_has_ended_is_not_waited_for(self):
        for status in ("success", "fail"):
            self.encode(status)

        self.assertIn("No Celery task", self.drained())

    def test_every_broker_database_that_the_application_reads_or_writes_is_read(self):
        self.database(number=4).lists["short_tasks"] = ["task"]

        for name in ("CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL"):
            with self.subTest(name=name), self.assertRaisesRegex(CommandError, "1 queued in short_tasks"):
                self.drained(**{name: "redis://127.0.0.1:6379/4"})
        with self.subTest("a failover broker"), self.assertRaisesRegex(CommandError, "1 queued in short_tasks"):
            self.drained(CELERY_BROKER_URL=f"{BROKER_URL};redis://127.0.0.1:6379/4")

    def test_the_database_is_the_one_that_kombu_selects_for_the_broker_url(self):
        self.database(host="localhost", number=3).lists["short_tasks"] = ["task"]

        for broker_url in (
            "redis://localhost:6379/+3",
            "redis://localhost:6379//3",
            "redis://localhost/%33?heartbeat=30",
        ):
            with self.subTest(broker_url=broker_url), self.assertRaisesRegex(CommandError, "1 queued in short_tasks"):
                self.drained(CELERY_BROKER_URL=broker_url)

    def test_the_command_sends_only_read_commands(self):
        self.database().lists["long_tasks"] = ["task"]
        self.database().hashes["unacked"] = {"tag": "task"}
        self.database().sorted_sets["unacked_index"] = {"tag": 1.0}

        with self.assertRaises(CommandError):
            self.drained()

        self.assertEqual(set(self.database().commands), {"LLEN", "HLEN", "ZRANGE"})

    def test_without_a_timeout_one_reading_decides(self):
        self.database().lists["long_tasks"] = ["task"]

        with mock.patch.object(celery_broker_drained.time, "sleep") as sleep, self.assertRaises(CommandError):
            self.drained()

        sleep.assert_not_called()

    def test_with_a_timeout_the_command_waits_until_the_last_task_has_run(self):
        self.database().lists["long_tasks"] = ["first", "second"]
        waited = []

        def a_worker_takes_a_task(seconds):
            waited.append(seconds)
            self.database().lists["long_tasks"].pop()

        with mock.patch.object(celery_broker_drained.time, "sleep", a_worker_takes_a_task):
            output = self.drained("--timeout", "60")

        self.assertEqual(len(waited), 2)
        self.assertIn("2 queued in long_tasks", output)
        self.assertIn("1 queued in long_tasks", output)
        self.assertIn("No Celery task", output)

    def test_the_wait_ends_with_a_failure_when_the_timeout_passes(self):
        self.database().lists["long_tasks"] = ["task"]
        clock = iter(range(0, 1000, 20))

        with (
            mock.patch.object(celery_broker_drained.time, "monotonic", lambda: next(clock)),
            mock.patch.object(celery_broker_drained.time, "sleep") as sleep,
            self.assertRaisesRegex(CommandError, r"after 60 seconds:\n1 queued in long_tasks"),
        ):
            self.drained("--timeout", "60")

        self.assertEqual(sleep.call_count, 2)

    def test_a_broker_that_does_not_answer_fails_the_command(self):
        self.reading_client.stop()

        with self.assertRaisesRegex(CommandError, "cannot read the Celery broker"):
            self.drained(CELERY_BROKER_URL="redis://127.0.0.1:1/1")

    def test_a_broker_that_is_not_redis_fails_the_command(self):
        with self.assertRaisesRegex(CommandError, "Redis"):
            self.drained(CELERY_BROKER_URL="memory://")
