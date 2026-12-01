"""Tell whether a Celery task is still queued, held by a worker, or encoding.

The broker of a running server can change only when its old database holds no task, and deploy/README.md runs this
command to find that out. It reads Redis and the database and writes to neither.
"""

import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from kombu.exceptions import KombuError
from kombu.transport.redis import Channel as RedisChannel
from redis import RedisError

from cms.celery import app, broker_urls
from cms.redis_telemetry import priority_list_names
from files.models import Encoding

# Tasks sent before CELERY_TASK_DEFAULT_QUEUE named a queue wait under Celery's own default name.
CELERY_BUILT_IN_QUEUE = "celery"
POLL_INTERVAL_SECONDS = 5


def queue_list_names():
    queues = dict.fromkeys([*settings.OBSERVABILITY_CELERY_QUEUES, app.conf.task_default_queue, CELERY_BUILT_IN_QUEUE])
    return [name for queue in queues for name in priority_list_names(queue)]


def printable(list_name):
    return list_name.replace(RedisChannel.sep, " at priority ")


def clock_time(timestamp):
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d %H:%M UTC")


def tasks_in_broker(channel):
    """Describe the tasks that one broker database holds: in a queue, or delivered to a worker and not acknowledged.

    A worker keeps a task with a start time unacknowledged until that time, so those tasks count as held.
    """
    list_names = queue_list_names()
    with channel.conn_or_acquire() as client, client.pipeline(transaction=True) as reading:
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
            help="read again every few seconds for this long before failing; without it, one reading decides",
        )

    def handle(self, *args, timeout, **options):
        try:
            with ExitStack() as connections:
                channels = [connections.enter_context(app.connection(url)).default_channel for url in broker_urls()]
                if not all(isinstance(channel, RedisChannel) for channel in channels):
                    raise CommandError("this command reads only a Redis broker")
                self.wait_until_drained(channels, timeout)
        except (RedisError, KombuError, OSError) as error:
            raise CommandError(f"cannot read the Celery broker: {error}") from error

    def wait_until_drained(self, channels, timeout):
        deadline = time.monotonic() + timeout
        reported = None
        while True:
            remaining = [task for channel in channels for task in tasks_in_broker(channel)] + running_encodes()
            if not remaining:
                self.stdout.write("No Celery task is queued, held by a worker, or encoding.")
                return
            if time.monotonic() >= deadline:
                waited = f" after {timeout} seconds" if timeout else ""
                raise CommandError(f"Celery tasks remain{waited}:\n" + "\n".join(remaining))
            if remaining != reported:
                self.stdout.write("Waiting for: " + "; ".join(remaining))
                reported = remaining
            time.sleep(POLL_INTERVAL_SECONDS)
