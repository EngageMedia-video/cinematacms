"""Move the Celery tasks that wait in the cache's Redis database to the broker's database.

Before CELERY_BROKER_URL named a database of its own, the broker was the cache URL. Run this command after that
setting changes and while every process that sends or runs tasks is stopped; deploy/README.md gives the steps.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from kombu.transport.redis import Channel as RedisChannel
from redis import Redis, RedisError

from cms.broker_database import redis_database
from cms.celery import broker_urls
from cms.redis_telemetry import BROKER_SOCKET_TIMEOUT_SECONDS, priority_list_names

# A worker that dies keeps its tasks here, and a worker of the same database reclaims them after the visibility timeout.
HELD_TASK_KEYS = [RedisChannel.unacked_key, RedisChannel.unacked_index_key]


def server_run_id(client):
    return client.info("server")["run_id"]


def printable(keys):
    """Name the keys without the control characters that separate a queue from its priority."""
    return ", ".join(key.replace(RedisChannel.sep, " at priority ") for key in keys)


def connect(url):
    return Redis.from_url(
        url, socket_connect_timeout=BROKER_SOCKET_TIMEOUT_SECONDS, socket_timeout=BROKER_SOCKET_TIMEOUT_SECONDS
    )


class Command(BaseCommand):
    help = "Move the queued Celery tasks from the cache's Redis database to the database of CELERY_BROKER_URL"

    def handle(self, *args, **options):
        cache_database = redis_database(settings.REDIS_LOCATION)
        broker_url_by_database = {redis_database(url): url for url in broker_urls()}
        if None in broker_url_by_database or len(broker_url_by_database) != 1:
            raise CommandError(
                "CELERY_BROKER_URL, CELERY_BROKER_READ_URL and CELERY_BROKER_WRITE_URL must name one Redis database"
            )
        ((broker_database, broker_url),) = broker_url_by_database.items()
        if broker_database == cache_database:
            raise CommandError(
                f"the Celery broker still uses the cache's Redis database, {cache_database.number}; "
                "set CELERY_BROKER_URL, and CELERY_BROKER_READ_URL and CELERY_BROKER_WRITE_URL where they are set, "
                "to another database of the same Redis server"
            )
        try:
            with connect(settings.REDIS_LOCATION) as cache, connect(broker_url) as broker:
                moved = self.move_tasks(cache, broker, broker_database.number)
        except RedisError as error:
            raise CommandError(f"Redis failed, and no task moved: {error}") from error
        if not moved:
            self.stdout.write(f"Redis database {cache_database.number} holds no Celery task.")
            return
        self.stdout.write(
            f"Moved {printable(moved)} from Redis database {cache_database.number} to database {broker_database.number}."
        )

    def move_tasks(self, cache, broker, broker_database_number):
        """Move every key that holds tasks, or none of them, and return the names of the moved keys."""
        if server_run_id(cache) != server_run_id(broker):
            raise CommandError(
                "the Celery broker is on another Redis server than the cache; this command moves tasks only between "
                "databases of one server"
            )
        queue_keys = [key for queue in settings.OBSERVABILITY_CELERY_QUEUES for key in priority_list_names(queue)]
        waiting = [key for key in queue_keys + HELD_TASK_KEYS if cache.exists(key)]
        already_in_broker = [key for key in waiting if broker.exists(key)]
        if already_in_broker:
            raise CommandError(
                f"both Redis databases hold {printable(already_in_broker)}, so the new broker already "
                "received tasks; run the workers until the new broker no longer holds these keys, stop them, and "
                "run this command again"
            )
        with cache.pipeline(transaction=True) as transaction:
            for key in waiting:
                transaction.move(key, broker_database_number)
            results = transaction.execute()
        left_behind = [key for key, was_moved in zip(waiting, results, strict=True) if not was_moved]
        if left_behind:
            raise CommandError(f"Redis did not move {printable(left_behind)}; run the command again")
        return waiting
