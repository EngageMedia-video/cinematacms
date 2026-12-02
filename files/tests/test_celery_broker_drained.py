import os
import signal
import time
from contextlib import contextmanager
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


def key(name):
    """Name a key as Redis returns it, in bytes."""
    return name if isinstance(name, bytes) else name.encode()


class RedisDatabase:
    """The keys of one Redis database, as far as the command may read them."""

    def __init__(self):
        self.lists = {}
        self.strings = {}
        self.hashes = {}
        self.sorted_sets = {}
        self.commands = []

    def list_lengths(self):
        """Return the length of each list. Redis deletes a list when its last item leaves it."""
        return {key(name): len(items) for name, items in self.lists.items() if items}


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
        self.replies.append(self.database.list_lengths().get(key(name), 0))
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
    def __init__(self, database, during_scan=lambda: None):
        self.database = database
        self.during_scan = during_scan

    def ping(self):
        return True

    def scan_iter(self, match=None, count=None, _type=None):
        self.database.commands.append("SCAN")
        self.during_scan()
        every_key = {
            "list": self.database.list_lengths(),
            "string": self.database.strings,
            "hash": self.database.hashes,
            "zset": self.database.sorted_sets,
        }
        for key_type, names in every_key.items():
            if _type in (None, key_type):
                yield from (name for name in map(key, names) if match is None or name == key(match))

    def pipeline(self, transaction=True):
        assert transaction, "one transaction reads the queues and the held tasks together"
        return ReadingPipeline(self.database)


class Clock:
    """A clock that only a sleep or a slow reading moves, with the alarm signal of the process on it.

    A test states when each reading happens, and the alarm interrupts whatever runs when its time comes.
    """

    def __init__(self, during_sleep=lambda: None):
        self.now = 0
        self.slept = []
        self.during_sleep = during_sleep
        self.alarm_at = None
        self.alarm_handler = signal.SIG_DFL

    def set_alarm(self, which, seconds):
        assert which == signal.ITIMER_REAL, which
        self.alarm_at = self.now + seconds if seconds else None

    def handle_signal(self, number, handler):
        assert number == signal.SIGALRM, number
        previous, self.alarm_handler = self.alarm_handler, handler
        return previous

    def advance(self, seconds):
        if self.alarm_at is not None and self.now + seconds >= self.alarm_at:
            self.now, self.alarm_at = self.alarm_at, None
            self.alarm_handler(signal.SIGALRM, None)
        self.now += seconds

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.advance(seconds)
        self.during_sleep()

    @contextmanager
    def installed(self):
        with (
            mock.patch.multiple(celery_broker_drained.signal, setitimer=self.set_alarm, signal=self.handle_signal),
            mock.patch.object(celery_broker_drained.time, "sleep", self.sleep),
        ):
            yield


class CeleryBrokerDrainedTests(TestCase):
    """The command reads the broker through Kombu, with the Redis client replaced by one that only reads."""

    def setUp(self):
        self.databases = {}
        self.during_scan = lambda: None
        self.during_connection = lambda: None

        def reading_client(channel, asynchronous=False):
            self.during_connection()
            connection = channel._connparams()
            database = self.database(connection["host"], connection["port"], connection["db"])
            return ReadingRedis(database, during_scan=lambda: self.during_scan())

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
        # The broker can share its database with the cache, whose entries are strings.
        self.database().strings[":1:views.media.42"] = "cached"
        self.database().hashes["unacked"] = {}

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

    def test_a_task_in_a_queue_that_neither_a_setting_nor_a_binding_names_is_reported(self):
        # A cache clear in a database that the broker shares deletes the bindings of Kombu, and the tasks that a
        # producer sends to the queue after it wait in the list alone.
        for list_name in ("ingest", f"ingest{PRIORITY_SEPARATOR}9"):
            with self.subTest(list_name=list_name):
                self.databases.clear()
                self.database().lists[list_name] = ["task"]

                with self.assertRaises(CommandError) as refused:
                    self.drained()

                self.assertIn(
                    "1 queued in " + list_name.replace(PRIORITY_SEPARATOR, " at priority "), str(refused.exception)
                )

    def test_a_list_that_may_not_hold_tasks_is_reported_by_its_name(self):
        # The command cannot tell which lists hold no task, so each counts and the operator decides.
        for list_name, shown in (
            ("3f1c.reply.celery.pidbox", "1 queued in 3f1c.reply.celery.pidbox"),
            (b"queue\xff\n", r"1 queued in queue\xff\n"),
        ):
            with self.subTest(list_name=list_name):
                self.databases.clear()
                self.database().lists[list_name] = ["item"]

                with self.assertRaises(CommandError) as refused:
                    self.drained()

                self.assertIn(shown, str(refused.exception))
                self.assertTrue(str(refused.exception).replace("\n", " ").isprintable())

    def test_a_queue_that_the_scan_returns_twice_is_reported_once(self):
        # SCAN can return a key more than once while the database grows.
        self.database().lists["long_tasks"] = ["task"]
        scan_once = ReadingRedis.scan_iter

        def scan_twice(client, **options):
            yield from scan_once(client, **options)
            yield from scan_once(client, **options)

        with mock.patch.object(ReadingRedis, "scan_iter", scan_twice), self.assertRaises(CommandError) as refused:
            self.drained()

        self.assertEqual(str(refused.exception).count("queued in long_tasks"), 1)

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
        self.database().strings[":1:views.media.42"] = "cached"
        self.database().hashes["unacked"] = {"tag": "task"}
        self.database().sorted_sets["unacked_index"] = {"tag": 1.0}

        with self.assertRaises(CommandError):
            self.drained()

        self.assertEqual(set(self.database().commands), {"SCAN", "LLEN", "HLEN", "ZRANGE"})

    def test_without_a_timeout_one_reading_decides(self):
        self.database().lists["long_tasks"] = ["task"]
        clock = Clock()

        with clock.installed(), self.assertRaises(CommandError):
            self.drained()

        self.assertEqual(clock.slept, [])

    def test_with_a_timeout_the_command_waits_until_the_last_task_has_run(self):
        self.database().lists["long_tasks"] = ["first", "second"]
        clock = Clock(during_sleep=lambda: self.database().lists["long_tasks"].pop())

        with clock.installed():
            output = self.drained("--timeout", "60")

        self.assertEqual(clock.slept, [5, 5])
        self.assertIn("2 queued in long_tasks", output)
        self.assertIn("1 queued in long_tasks", output)
        self.assertIn("No Celery task", output)

    def test_the_wait_ends_with_a_failure_when_the_timeout_passes(self):
        self.database().lists["long_tasks"] = ["task"]
        clock = Clock()

        with clock.installed(), self.assertRaisesRegex(CommandError, r"after 12 seconds:\n1 queued in long_tasks"):
            self.drained("--timeout", "12")

        # The alarm ends the last sleep at the timeout, and not at the end of a whole interval after it.
        self.assertEqual(clock.now, 12)

    def test_a_broker_that_drains_only_as_the_timeout_passes_fails_the_command(self):
        self.database().lists["long_tasks"] = ["task"]
        clock = Clock(during_sleep=lambda: self.database().lists["long_tasks"].clear())

        with clock.installed(), self.assertRaisesRegex(CommandError, r"after 1 seconds:\n1 queued in long_tasks"):
            self.drained("--timeout", "1")

        self.assertEqual(clock.now, 1)

    def test_a_reading_that_outlasts_the_timeout_ends_at_the_timeout(self):
        self.database().lists["long_tasks"] = ["task"]
        clock = Clock()
        readings = []

        def a_slow_reading():
            readings.append(clock.now)
            clock.advance(4)

        self.during_scan = a_slow_reading

        with clock.installed(), self.assertRaisesRegex(CommandError, r"after 11 seconds:\n1 queued in long_tasks"):
            self.drained("--timeout", "11")

        # The second reading starts at 9 seconds, after a reading of 4 and a sleep of 5, and the timeout ends it.
        self.assertEqual((readings, clock.now), ([0, 9], 11))

    def test_a_first_reading_or_a_connection_that_outlasts_the_timeout_ends_at_the_timeout(self):
        for stage in ("during_connection", "during_scan"):
            with self.subTest(stage):
                clock = Clock()
                setattr(self, stage, lambda clock=clock: clock.advance(3600))

                with clock.installed(), self.assertRaisesRegex(CommandError, "no reading .* within 30 seconds"):
                    self.drained("--timeout", "30")

                self.assertEqual(clock.now, 30)
                setattr(self, stage, lambda: None)

    def test_the_timeout_interrupts_a_reading_that_never_returns(self):
        # The real alarm of the process, and a reading that waits far longer than the timeout.
        self.during_scan = lambda: time.sleep(60)
        started = time.monotonic()

        with self.assertRaisesRegex(CommandError, "within 1 seconds"):
            self.drained("--timeout", "1")

        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))
        self.assertEqual(signal.getsignal(signal.SIGALRM), signal.SIG_DFL)

    def test_a_broker_that_does_not_answer_fails_the_command(self):
        self.reading_client.stop()

        with self.assertRaisesRegex(CommandError, "cannot read the Celery broker"):
            self.drained(CELERY_BROKER_URL="redis://127.0.0.1:1/1")

    def test_a_broker_url_that_kombu_refuses_fails_the_command(self):
        with self.assertRaisesRegex(CommandError, "cannot read the Celery broker.*mistyped"):
            self.drained(CELERY_BROKER_URL="redis://127.0.0.1:6379/mistyped")

    def test_a_broker_that_is_not_redis_fails_the_command(self):
        with self.assertRaisesRegex(CommandError, "Redis"):
            self.drained(CELERY_BROKER_URL="memory://")
