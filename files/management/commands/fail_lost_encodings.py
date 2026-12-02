"""Mark failed the dispatched encodes whose message a broker purge or a Redis failure removed."""

import errno
import json
import os
import re

from celery.app.routes import MapRoute, prepare
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import F, TextField, Value
from django.db.models.functions import Concat
from django.utils import timezone
from kombu.transport.redis import Channel as RedisChannel
from kombu.utils.encoding import bytes_to_str

from cms import celery_app
from files.models import Encoding

PUBLISHERS_STOPPED_FLAG = "--web-beat-and-workers-stopped"
WORKER_PING_TIMEOUT_SECONDS = 2
# The command adds this line to the log of every row it marks failed. A later run finds those rows by it.
FAILED_AS_LOST_LOG = "fail_lost_encodings: the broker lost this encode's message before a worker started it.\n"
REDIS_GLOB_SPECIAL_CHARACTERS = re.compile(r"([*?\[\]\\])")
# The broker can share its Redis database with the cache and sessions, so the binding scan walks many keys
SCAN_BATCH_SIZE = 1000


class Command(BaseCommand):
    help = (
        "In a maintenance window, once the workers emptied every Celery queue and the web application, Celery "
        "beat and every Celery worker are stopped, list or mark failed the encodes that are pending and "
        "dispatched. With the broker empty, none of them has a message. The command refuses while any queue "
        "that Celery could use, at any priority, or the unacked hash holds a message on the read or the write "
        "broker, and when it cannot check a broker. A failed encode frees its rate-limit slot, so an editor can "
        "encode the media again from its page. The command lists the profiles to encode again for every row it "
        "marked failed, in this run or an earlier one, until an encode of that profile replaces the row. It "
        "sends no task and deletes no row or file."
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
            .order_by("media_id", "add_date", "id")
        )
        held = _messages_at_the_broker()
        if held:
            counts = ", ".join(f"{key}={count}" for key, count in held.items())
            raise CommandError(
                f"The broker still holds messages ({counts}). Let the workers empty every queue before you stop "
                "them, then run this command again."
            )

        apply = options["apply"]
        results = {}
        for rows in _by_media(lost):
            if apply:
                results.update(_fail_rows_of_one_media(rows))
            else:
                results.update((encoding.id, "would_fail") for encoding in rows)
            for encoding in rows:
                self.stdout.write(
                    f"encoding={encoding.id} media={encoding.media.friendly_token} "
                    f"profile={encoding.profile.name} result={results[encoding.id]}"
                )

        failed_as_lost = list(_failed_as_lost())
        failed_now = {encoding_id for encoding_id, result in results.items() if result == "failed"}
        failed_earlier = [encoding for encoding in failed_as_lost if encoding.id not in failed_now]
        self.stdout.write(
            f"lost={len(lost)} failed={len(failed_now)} "
            f"changed_since_read={list(results.values()).count('changed_since_read')} "
            f"failed_earlier={len(failed_earlier)} mode={'apply' if apply else 'dry_run'}"
        )
        self._report_profiles_to_encode_again(failed_as_lost if apply else failed_as_lost + lost)

    def _report_profiles_to_encode_again(self, encodings):
        profiles_by_media = {}
        for encoding in encodings:
            profiles_by_media.setdefault(encoding.media_id, (encoding.media, set()))[1].add(encoding.profile_id)
        encode_again, already_plays, unknown = [], [], []
        for media, profile_ids in profiles_by_media.values():
            url = f"{settings.SSL_FRONTEND_HOST}{media.get_absolute_url()}"
            without_rendition = []
            for profile_id in sorted(profile_ids):
                state, detail = _rendition_state(media, profile_id)
                line = f"media={media.friendly_token} encoding_profile={profile_id} rendition={state}"
                if state == "missing":
                    without_rendition.append(profile_id)
                elif state == "plays":
                    already_plays.append(f"{line} url={url}")
                else:
                    unknown.append(f"{line} {detail} url={url}")
            if without_rendition:
                encode_again.append(
                    f"media={media.friendly_token} encoding_profiles={json.dumps(without_rendition)} url={url}"
                )

        sections = (
            ("Encode these media again through the media API, as an editor or manager:", encode_again),
            (
                "These profiles already play from an earlier encode. A re-encode can delete that rendition "
                "before the new encode succeeds, so encode them again only if you decide to replace it:",
                already_plays,
            ),
            (
                "The command could not check the rendition of these profiles. Check the file before you encode "
                "them again; a re-encode can delete it before the new encode succeeds:",
                unknown,
            ),
        )
        for heading, lines in sections:
            if lines:
                self.stdout.write(heading)
                for line in lines:
                    self.stdout.write(line)


def _by_media(encodings):
    """Split encodings ordered by media into one list per media."""
    groups = {}
    for encoding in encodings:
        groups.setdefault(encoding.media_id, []).append(encoding)
    return groups.values()


def _fail_rows_of_one_media(rows):
    """Mark the lost rows of one media failed and refresh its encoding status in one transaction.

    A run that stops part way leaves each media either as it was or with its rows and its status both
    changed, so a rerun finds the rows it did not change and lists the ones it did.
    """
    with transaction.atomic():
        results = {encoding.id: "failed" if _mark_failed(encoding) else "changed_since_read" for encoding in rows}
        if "failed" in results.values():
            # A failed encode sets its media's encoding status, as the encode task's failure does
            rows[0].media.post_encode_actions()
    return results


def _mark_failed(encoding):
    """Mark a lost row failed only while it holds what the command read.

    The UPDATE locks the row and checks these conditions again once it holds the lock, so a row that a
    worker started, or that any process saved, in the meantime is left as it is.
    """
    return Encoding.objects.filter(
        id=encoding.id,
        status="pending",
        task_dispatched=True,
        update_date=encoding.update_date,
    ).update(
        status="fail",
        logs=Concat(Value(FAILED_AS_LOST_LOG), F("logs"), output_field=TextField()),
        update_date=timezone.now(),
    )


def _failed_as_lost():
    """Every failed row whose log holds this command's line, in this run or an earlier one.

    That is a row this command marked failed, or the failed row that the chunk cleanup writes for a group
    holding such a chunk, with the chunks' logs. A row stays here until an encode of its profile deletes it.
    """
    return (
        Encoding.objects.filter(status="fail", logs__contains=FAILED_AS_LOST_LOG)
        .select_related("media")
        .order_by("media_id", "add_date", "id")
    )


def _rendition_state(media, profile_id):
    """Say whether a finished whole-file encode of the profile still has its file.

    Returns "plays", "missing", or "unknown" with the file and the error that kept the command from
    checking it.
    """
    unreadable = None
    finished = Encoding.objects.filter(media=media, profile_id=profile_id, chunk=False, status="success").exclude(
        media_file=""
    )
    for rendition in finished:
        try:
            os.stat(rendition.media_file.path)
        except FileNotFoundError:
            continue
        except OSError as error:
            unreadable = unreadable or (
                f"file={rendition.media_file.name} error={errno.errorcode.get(error.errno, error.errno)}"
            )
            continue
        return "plays", None
    if unreadable:
        return "unknown", unreadable
    return "missing", None


def _messages_at_the_broker():
    """Count the messages in every queue Celery could use and in the unacked hash, on the read and write brokers.

    Each count goes through the channel the Celery app opens, so the key names follow the effective
    transport options: the global key prefix, the priority separator and steps, and the unacked key.
    """
    configured_queues = _configured_queues()
    held = {}
    connections = {"read": celery_app.connection_for_read(), "write": celery_app.connection_for_write()}
    for role, connection in connections.items():
        with connection:
            counts = _messages_on(role, connection, configured_queues)
            held.update((f"{role}:{key}", count) for key, count in counts.items() if count)
    return held


def _configured_queues():
    """Name the queues that the Celery settings, the task routes and the registered tasks send to."""
    celery_app.loader.import_default_modules()
    queues = set(celery_app.amqp.queues)
    queues.update(task.queue for task in celery_app.tasks.values() if getattr(task, "queue", None))
    for router in prepare(celery_app.conf.task_routes):
        if not isinstance(router, MapRoute):
            raise CommandError(
                f"The command cannot list the queues that the task router {router!r} chooses. Name each queue in "
                "a task_routes mapping instead."
            )
        for destination in (*router.map.values(), *router.patterns.values()):
            queue = destination.get("queue") if isinstance(destination, dict) else destination
            if queue:
                queues.add(getattr(queue, "name", queue))
    return queues


def _messages_on(role, connection, configured_queues):
    if len(connection.alt) > 1:
        raise CommandError(f"The command cannot check a {role} broker with failover URLs.")
    try:
        channel = connection.channel()
    except (*connection.connection_errors, *connection.channel_errors) as error:
        raise CommandError(f"The command cannot check the {role} broker: {error}") from error
    try:
        if not isinstance(channel, RedisChannel):
            raise CommandError(f"The command cannot check the {role} broker; it reads Redis brokers only.")
        queues = configured_queues | _bound_queues(role, channel)
        counts = {
            queue: sum(int(channel.client.llen(channel._q_for_pri(queue, step))) for step in channel.priority_steps)
            for queue in sorted(queues)
        }
        counts["unacked"] = int(channel.client.hlen(channel.unacked_key))
        return counts
    except (*connection.connection_errors, *connection.channel_errors) as error:
        raise CommandError(f"The command cannot check the {role} broker: {error}") from error
    finally:
        channel.close()


def _bound_queues(role, channel):
    """Name every queue that Kombu bound to an exchange on this broker.

    Declaring a queue adds it to the `_kombu.binding.<exchange>` set, which also covers a queue that a
    worker or a sender named outside the settings.
    """
    prefix = channel.global_keyprefix
    pattern = REDIS_GLOB_SPECIAL_CHARACTERS.sub(r"\\\1", prefix) + channel.keyprefix_queue % "*"
    queues = set()
    for key in channel.client.scan_iter(match=pattern, count=SCAN_BATCH_SIZE):
        # SCAN returns the full key, but the client adds the prefix to SMEMBERS itself
        bindings_key = bytes_to_str(key)[len(prefix) :]
        for binding in channel.client.smembers(bindings_key):
            fields = bytes_to_str(binding).split(channel.sep)
            if len(fields) != 3:
                raise CommandError(
                    f"The command cannot read the binding {binding!r} in {bindings_key} on the {role} broker."
                )
            if fields[2]:
                queues.add(fields[2])
    return queues
