"""Resend the dispatched encodes whose message a deliberate broker purge removed."""

import base64
import json
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from cms import celery_app
from cms.redis_telemetry import BrokerSnapshotTooLarge, observability_redis
from files.models import Encoding, encode_priority
from files.tasks import encode_media

PUBLISHERS_STOPPED_FLAG = "--web-beat-and-workers-stopped"
# Every process that sends encodes is stopped, so the queue holds only what was sent before
BROKER_MESSAGES_READ = 10000
WORKER_PING_TIMEOUT_SECONDS = 2
ENCODING_ID_ARG = 2
# A dispatch records its task id just before it sends the message, so a row dispatched this recently
# may still have its message on the way. A send that hangs longer is not ruled out, so this only
# narrows the window that stopping every publisher closes.
RECENT_DISPATCH_SECONDS = 5 * 60


class Command(BaseCommand):
    help = (
        "With the web application, Celery beat and every Celery worker stopped after a broker purge, list or "
        "resend the dispatched encodes that have no message at the broker. Known limits: a message of an "
        "earlier dispatch of the same row that still waits at the broker under an older task id runs beside "
        "the resent encode, so the row is encoded twice. A lost encode beside a deferred encode of the same "
        "profile is skipped and stays pending until the deferred one runs. The lost row still holds a rate-limit "
        "slot, so when that slot keeps the deferred one waiting, neither ever runs; main has the same stall. "
        "A lost whole-file encode whose profile has pending, running or finished chunks is skipped and stays "
        "pending until those chunks are merged or removed."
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
            "--resend",
            action="store_true",
            help="Resend the lost encodes. Without this flag the command is a dry run.",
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

        # Rows are read before the broker: a dispatch records its task id before it publishes,
        # so a message published after the broker read belongs to a row this command already saw.
        dispatched = list(
            Encoding.objects.filter(status="pending", task_dispatched=True)
            .select_related("media", "profile")
            .order_by("add_date", "id")
        )
        queued_task_ids, queued_encoding_ids = _queued_encode_messages()
        # A row dispatched before dispatch recorded task ids can only be matched by the row id its message carries
        lost = [
            encoding
            for encoding in dispatched
            if (encoding.task_id not in queued_task_ids if encoding.task_id else encoding.id not in queued_encoding_ids)
        ]
        lost_by_target = {}
        for encoding in lost:
            lost_by_target.setdefault(_target(encoding), []).append(encoding)
        media_with_a_lost_encode = {encoding.media_id for encoding in lost}
        # The other encode publishes the target. Its message finds no row once a resent encode deleted it,
        # and a plain encode without a row publishes a second rendition.
        targets_another_encode_will_publish = {
            _target(encoding)
            for encoding in Encoding.objects.filter(
                status__in=["pending", "running"], media_id__in=media_with_a_lost_encode
            ).exclude(id__in=[encoding.id for encoding in lost])
        }
        # A resent encode runs with force, which deletes the other rows of its profile, so a lost encode
        # whose profile already plays is dropped instead of sent
        profiles_that_play = set(
            Encoding.objects.filter(status="success", chunk=False, media_id__in=media_with_a_lost_encode).values_list(
                "media_id", "profile_id"
            )
        )
        # A resent whole-file encode deletes the chunks of its profile too, and a concatenation still needs them
        profiles_with_chunks = set(
            Encoding.objects.filter(
                chunk=True, status__in=["pending", "running", "success"], media_id__in=media_with_a_lost_encode
            ).values_list("media_id", "profile_id")
        )
        recently_dispatched = timezone.now() - timedelta(seconds=RECENT_DISPATCH_SECONDS)

        to_skip = []
        to_drop = []
        to_resend = []
        for target, encodings in lost_by_target.items():
            if any(encoding.update_date >= recently_dispatched for encoding in encodings):
                to_skip.extend((encoding, "dispatched_recently") for encoding in encodings)
                continue
            if target in targets_another_encode_will_publish:
                to_skip.extend((encoding, "another_encode_active") for encoding in encodings)
                continue
            media_id, profile_id, chunk, _ = target
            if not chunk and (media_id, profile_id) in profiles_with_chunks:
                to_skip.extend((encoding, "profile_has_chunks") for encoding in encodings)
                continue
            # Each resent encode of one target would delete the others when it starts, so only the newest goes
            *older, newest = encodings
            to_drop.extend((encoding, "newer_lost_encode") for encoding in older)
            if not newest.chunk and (newest.media_id, newest.profile_id) in profiles_that_play:
                to_drop.append((newest, "rendition_plays"))
            else:
                to_resend.append(newest)

        for encoding, reason in to_skip:
            self.stdout.write(
                f"encoding={encoding.id} media={encoding.media.friendly_token} action=skip "
                f"reason={reason} result=skipped"
            )

        if not options["resend"]:
            for encoding, reason in to_drop:
                self.stdout.write(
                    f"encoding={encoding.id} media={encoding.media.friendly_token} action=would_drop "
                    f"reason={reason} result=dry_run"
                )
            for encoding in to_resend:
                self.stdout.write(
                    f"encoding={encoding.id} media={encoding.media.friendly_token} action=would_resend result=dry_run"
                )
            self.stdout.write(f"lost={len(lost)} dropped=0 resent=0 deferred=0 skipped={len(to_skip)} mode=dry_run")
            return

        dropped = 0
        for encoding, reason in to_drop:
            deleted, _ = Encoding.objects.filter(
                id=encoding.id, status="pending", task_dispatched=True, task_id=encoding.task_id
            ).delete()
            dropped += bool(deleted)
            self.stdout.write(
                f"encoding={encoding.id} media={encoding.media.friendly_token} action=drop reason={reason} "
                f"result={'dropped' if deleted else 'skipped'}"
            )

        # Lost rows still count toward the rate limits, so every one is released before any is sent
        released = [
            encoding
            for encoding in to_resend
            if Encoding.objects.filter(
                id=encoding.id, status="pending", task_dispatched=True, task_id=encoding.task_id
            ).update(task_dispatched=False, task_id="")
        ]
        resent = 0
        for encoding in released:
            chunk_kwargs = (
                {"chunk": True, "chunk_file_path": encoding.chunk_file_path}
                if encoding.chunk and encoding.chunk_file_path
                else {}
            )
            sent = encoding.media._dispatch_encoding(
                encoding, encoding.profile, force=True, priority=encode_priority(encoding.profile), **chunk_kwargs
            )
            resent += sent
            result = "resent" if sent else "deferred"
            self.stdout.write(
                f"encoding={encoding.id} media={encoding.media.friendly_token} action=resend result={result}"
            )
        self.stdout.write(
            f"lost={len(lost)} dropped={dropped} resent={resent} deferred={len(released) - resent} "
            f"skipped={len(to_skip)} mode=resend"
        )


def _target(encoding):
    """Identify what an encode produces: one profile of a media, or one chunk of it."""
    return (encoding.media_id, encoding.profile_id, encoding.chunk, encoding.chunk_file_path)


def _queued_encode_messages():
    """Return the task ids and encoding ids of the encode_media messages queued or delivered but unacknowledged."""
    try:
        payloads = observability_redis.unacknowledged_messages(encode_media.queue, BROKER_MESSAGES_READ)
    except BrokerSnapshotTooLarge as error:
        raise CommandError(str(error)) from error
    task_ids = set()
    encoding_ids = set()
    for payload in payloads:
        if payload["headers"].get("task") != encode_media.name:
            continue
        task_ids.add(payload["headers"]["id"])
        encode_args = json.loads(base64.b64decode(payload["body"]))[0]
        encoding_ids.add(encode_args[ENCODING_ID_ARG])
    return task_ids, encoding_ids
