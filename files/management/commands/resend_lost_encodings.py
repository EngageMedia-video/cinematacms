"""Resend the dispatched encodes whose message a broker purge or a Redis failure removed."""

import os
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from cms import celery_app
from cms.redis_telemetry import observability_redis
from files.models import Encoding, encode_priority

PUBLISHERS_STOPPED_FLAG = "--web-beat-and-workers-stopped"
WORKER_PING_TIMEOUT_SECONDS = 2
# A dispatch records its task id just before it sends the message, so a row dispatched this recently
# may still have its message on the way. A send that hangs longer is not ruled out, so this only
# narrows the window that stopping every publisher closes.
RECENT_DISPATCH_SECONDS = 5 * 60


class Command(BaseCommand):
    help = (
        "In a maintenance window, once the workers emptied every Celery queue and the web application, Celery "
        "beat and every Celery worker are stopped, list or resend the encodes that are pending and dispatched. "
        "With the broker empty, none of them has a message. The command refuses while any queue or the unacked "
        "hash holds a message. Known limits: a web application, beat or worker that still runs can send an "
        "encode the command also resends, or create rows a resent encode deletes. A dropped lost encode keeps "
        "the rendition that plays, which is of the old file when the source was replaced. "
        "A lost encode beside a deferred encode of the same profile is "
        "skipped and stays pending until the deferred one runs. The lost row still holds a rate-limit slot, so "
        "when that slot keeps the deferred one waiting, neither ever runs; main has the same stall. A lost "
        "whole-file encode whose profile has pending, running or finished chunks is skipped and stays pending "
        "until those chunks are merged or removed. A message that a worker took when Redis restarted or the "
        "worker was killed stays in the unacked hash for one day, and the command refuses until it is gone."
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

        # Rows are read before the broker: a dispatch marks its row before it publishes, so a message
        # published after the broker check belongs to a row this command already saw.
        lost = list(
            Encoding.objects.filter(status="pending", task_dispatched=True)
            .select_related("media", "profile")
            .order_by("add_date", "id")
        )
        # A waiting message can still create rows a resent encode deletes, such as the chunks of a
        # chunkize_media, and a waiting or unacknowledged encode would run beside a resent copy.
        held = _messages_at_the_broker()
        if held:
            counts = ", ".join(f"{key}={count}" for key, count in held.items())
            raise CommandError(
                f"The broker still holds messages ({counts}). Let the workers empty every queue before you stop "
                "them, then run this command again."
            )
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
        # whose profile already plays is dropped instead of sent. A finished row whose file is gone, such as
        # one a rolled-back media delete unlinked, plays nothing.
        profiles_that_play = {
            (rendition.media_id, rendition.profile_id)
            for rendition in Encoding.objects.filter(
                status="success", chunk=False, media_id__in=media_with_a_lost_encode
            ).only("media_id", "profile_id", "media_file")
            if rendition.media_file and os.path.exists(rendition.media_file.path)
        }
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


def _messages_at_the_broker():
    """Count the messages each Celery queue and the unacked hash hold, keeping the keys that hold any."""
    counts = {queue: observability_redis.queue_depth(queue) for queue in settings.OBSERVABILITY_CELERY_QUEUES}
    counts["unacked"] = observability_redis.unacknowledged_count()
    return {key: count for key, count in counts.items() if count}
