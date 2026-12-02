"""Tell whether a Celery task is still queued, held by a worker, or encoding.

The broker of a running server can change only when its old database holds no task, and deploy/README.md runs this
command to find that out. It reads Redis and the database and writes to neither.
"""

import signal
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from kombu.exceptions import KombuError
from kombu.transport.redis import Channel as RedisChannel
from redis import RedisError

from cms.celery import app, broker_urls
from files.models import Encoding

POLL_INTERVAL_SECONDS = 5
LIST_KEYS_PER_SCAN = 1000


# A BaseException, as KeyboardInterrupt is, so that no handler of Exception in Kombu or redis-py swallows it.
class TimeoutPassed(BaseException):
    """The time that --timeout allows has passed."""


@contextmanager
def ending_after(seconds):
    """Raise TimeoutPassed when the seconds pass, wherever the command is then: connecting, reading, or sleeping."""
    if not seconds:
        yield
        return

    def stop(signal_number, frame):
        raise TimeoutPassed

    previous_handler = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)


def printable(list_name):
    name = list_name.decode("utf-8", "backslashreplace").replace(RedisChannel.sep, " at priority ")
    return "".join(character if character.isprintable() else repr(character)[1:-1] for character in name)


def clock_time(timestamp):
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d %H:%M UTC")


def tasks_in_broker(channel):
    """Describe the tasks that one broker database holds: in a queue, or delivered to a worker and not acknowledged.

    Kombu keeps each queue, and each priority of a queue, in a Redis list, and Redis deletes a list when its last item
    leaves. Every list counts as a queue, because a queue that no setting names keeps its tasks in a list even after a
    cache clear has deleted the bindings that name it. A list of the cache would count too: the cache stores strings.

    A worker keeps a task with a start time unacknowledged until that time, so those tasks count as held.
    """
    with channel.conn_or_acquire() as client:
        # SCAN can return a key more than once.
        list_names = sorted(set(client.scan_iter(count=LIST_KEYS_PER_SCAN, _type="list")))
        with client.pipeline(transaction=True) as reading:
            for list_name in list_names:
                reading.llen(list_name)
            reading.hlen(channel.unacked_key)
            reading.zrange(channel.unacked_index_key, 0, 0, withscores=True)
            *queued, held, longest_held = reading.execute()
    remaining = [
        f"{count} queued in {printable(name)}" for name, count in zip(list_names, queued, strict=True) if count
    ]
    if held:
        description = f"{held} held by workers"
        if longest_held:
            delivered = longest_held[0][1]
            description += (
                f", the longest since {clock_time(delivered)}; a task whose worker was killed returns to its queue "
                f"at {clock_time(delivered + channel.visibility_timeout)}"
            )
        remaining.append(description)
    return remaining


def running_encodes():
    """Describe the encodes that run now. A worker acknowledges an encode when it starts, so the broker no longer
    holds it, and a worker that stops interrupts it and queues it again."""
    last_heartbeat_of_a_live_encode = timezone.now() - timedelta(seconds=settings.RUNNING_STATE_STALE)
    running = Encoding.objects.filter(status="running", update_date__gte=last_heartbeat_of_a_live_encode).count()
    return [f"{running} encode running"] if running else []


class Command(BaseCommand):
    help = "Exit 0 when no Celery task is queued, held by a worker, or encoding; with --timeout, wait for that"

    def add_arguments(self, parser):
        parser.add_argument(
            "--timeout",
            type=int,
            default=0,
            metavar="SECONDS",
            help="read again every few seconds, and fail when this many seconds have passed since the start; "
            "without it, one reading decides",
        )

    def handle(self, *args, timeout, **options):
        self.last_reading = None
        try:
            with ending_after(timeout), ExitStack() as connections:
                channels = [connections.enter_context(app.connection(url)).default_channel for url in broker_urls()]
                if not all(isinstance(channel, RedisChannel) for channel in channels):
                    raise CommandError("this command reads only a Redis broker")
                self.wait_until_drained(channels, timeout)
        except TimeoutPassed:
            if self.last_reading is None:
                raise CommandError(f"no reading of the Celery broker finished within {timeout} seconds") from None
            raise CommandError(
                f"Celery tasks remain after {timeout} seconds:\n" + "\n".join(self.last_reading)
            ) from None
        # Kombu raises ValueError for a database that is not a number.
        except (RedisError, KombuError, OSError, ValueError) as error:
            raise CommandError(f"cannot read the Celery broker: {error}") from error

    def wait_until_drained(self, channels, timeout):
        """Read until nothing remains. Without a timeout one reading decides; with one, ending_after ends the wait."""
        while True:
            remaining = [task for channel in channels for task in tasks_in_broker(channel)] + running_encodes()
            if not remaining:
                self.stdout.write("No Celery task is queued, held by a worker, or encoding.")
                return
            if not timeout:
                raise CommandError("Celery tasks remain:\n" + "\n".join(remaining))
            if remaining != self.last_reading:
                self.stdout.write("Waiting for: " + "; ".join(remaining))
                self.last_reading = remaining
            time.sleep(POLL_INTERVAL_SECONDS)
