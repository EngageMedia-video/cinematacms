"""Mark failed the dispatched encodes whose message a broker purge or a Redis failure removed."""

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from kombu.transport.redis import Channel as RedisChannel

from cms import celery_app
from files.models import Encoding

PUBLISHERS_STOPPED_FLAG = "--web-beat-and-workers-stopped"
WORKER_PING_TIMEOUT_SECONDS = 2


class Command(BaseCommand):
    help = (
        "In a maintenance window, once the workers emptied every Celery queue and the web application, Celery "
        "beat and every Celery worker are stopped, list or mark failed the encodes that are pending and "
        "dispatched. With the broker empty, none of them has a message. The command refuses while any queue, at "
        "any priority, or the unacked hash holds a message on the read or the write broker, and when it cannot "
        "check a broker. A failed encode frees its rate-limit slot, so an editor can encode the media again from "
        "its page. The command sends no task and deletes no row or file."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            PUBLISHERS_STOPPED_FLAG,
            action="store_true",
            dest="publishers_stopped",
            help=(
                "Confirm that you stopped the web application, Celery beat and every Celery worker on every "
                "host. Each of them sends encodes. The command pings the workers too, but a busy or unreachable "
                "worker does not answer, and nothing answers for the web application or beat."
            ),
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Mark the lost encodes failed. Without this flag the command is a dry run.",
        )

    def handle(self, *args, **options):
        if not options["publishers_stopped"]:
            raise CommandError(
                "Stop the web application, Celery beat and every Celery worker on every host, then pass "
                f"{PUBLISHERS_STOPPED_FLAG} to confirm it. A process that still sends encodes makes this command "
                "list encodes that are not lost."
            )
        # A worker that is busy or cut off from the broker does not answer, so silence proves nothing
        answering = celery_app.control.ping(timeout=WORKER_PING_TIMEOUT_SECONDS)
        if answering:
            names = sorted(name for reply in answering for name in reply)
            raise CommandError(f"Stop every Celery worker first; these still answer: {', '.join(names)}")

        # Rows are read before the broker: a dispatch marks its row before it publishes, so a message
        # published after the broker check belongs to a row this command already saw.
        lost = list(
            Encoding.objects.filter(status="pending", task_dispatched=True)
            .select_related("media", "profile")
            .order_by("add_date", "id")
        )
        held = _messages_at_the_broker()
        if held:
            counts = ", ".join(f"{key}={count}" for key, count in held.items())
            raise CommandError(
                f"The broker still holds messages ({counts}). Let the workers empty every queue before you stop "
                "them, then run this command again."
            )

        apply = options["apply"]
        failed = []
        changed_since_read = 0
        for encoding in lost:
            if not apply:
                result = "would_fail"
            elif _unchanged_since_read(encoding).update(status="fail", update_date=timezone.now()):
                failed.append(encoding)
                result = "failed"
            else:
                changed_since_read += 1
                result = "changed_since_read"
            self.stdout.write(
                f"encoding={encoding.id} media={encoding.media.friendly_token} profile={encoding.profile.name} "
                f"result={result}"
            )

        affected = failed if apply else lost
        media_by_token = {encoding.media.friendly_token: encoding.media for encoding in affected}
        if apply:
            # A failed encode sets its media's encoding status, as the encode task's failure does
            for media in media_by_token.values():
                media.post_encode_actions()
        self.stdout.write(
            f"lost={len(lost)} failed={len(failed)} changed_since_read={changed_since_read} "
            f"mode={'apply' if apply else 'dry_run'}"
        )
        if not media_by_token:
            return
        self.stdout.write("Encode these media again through the media API, as an editor or manager:")
        for token, media in media_by_token.items():
            profile_ids = sorted({encoding.profile_id for encoding in affected if encoding.media_id == media.id})
            self.stdout.write(
                f"media={token} encoding_profiles={json.dumps(profile_ids)} "
                f"url={settings.SSL_FRONTEND_HOST}{media.get_absolute_url()}"
            )


def _unchanged_since_read(encoding):
    """Select a lost row only while it holds what the command read.

    The UPDATE locks the row and checks these conditions again once it holds the lock, so a row that a
    worker started, or that any process saved, in the meantime is left as it is.
    """
    return Encoding.objects.filter(
        id=encoding.id,
        status="pending",
        task_dispatched=True,
        update_date=encoding.update_date,
    )


def _messages_at_the_broker():
    """Count the messages that every Celery queue and the unacked hash hold on the read and write brokers.

    Each count goes through the channel the Celery app opens, so the key names follow the effective
    transport options: the global key prefix, the priority separator and steps, and the unacked key.
    """
    held = {}
    connections = {"read": celery_app.connection_for_read(), "write": celery_app.connection_for_write()}
    for role, connection in connections.items():
        with connection:
            held.update((f"{role}:{key}", count) for key, count in _messages_on(role, connection).items() if count)
    return held


def _messages_on(role, connection):
    if len(connection.alt) > 1:
        raise CommandError(f"The command cannot check a {role} broker with failover URLs.")
    try:
        channel = connection.channel()
    except (*connection.connection_errors, *connection.channel_errors) as error:
        raise CommandError(f"The command cannot check the {role} broker: {error}") from error
    try:
        if not isinstance(channel, RedisChannel):
            raise CommandError(f"The command cannot check the {role} broker; it reads Redis brokers only.")
        counts = {
            queue: sum(int(channel.client.llen(channel._q_for_pri(queue, step))) for step in channel.priority_steps)
            for queue in settings.OBSERVABILITY_CELERY_QUEUES
        }
        counts["unacked"] = int(channel.client.hlen(channel.unacked_key))
        return counts
    except (*connection.connection_errors, *connection.channel_errors) as error:
        raise CommandError(f"The command cannot check the {role} broker: {error}") from error
    finally:
        channel.close()
