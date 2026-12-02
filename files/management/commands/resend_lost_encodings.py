"""Resend the dispatched encodes whose message a broker purge or a Redis failure removed."""

import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from cms import celery_app
from cms.redis_telemetry import observability_redis
from files.models import Encoding, encode_priority

PUBLISHERS_STOPPED_FLAG = "--web-beat-and-workers-stopped"
WORKER_PING_TIMEOUT_SECONDS = 2
UNFINISHED_STATUSES = ("pending", "running")
RENDITION_PLAYS = "plays"
RENDITION_UNREADABLE = "unreadable"


class Command(BaseCommand):
    help = (
        "In a maintenance window, once the workers emptied every Celery queue and the web application, Celery "
        "beat and every Celery worker are stopped, list or resend the encodes that are pending and dispatched. "
        "With the broker empty, none of them has a message. The command refuses while any queue or the unacked "
        "hash holds a message. Known limits: a web application, beat or worker that still runs can send an "
        "encode the command also resends, or create rows a resent encode deletes. A dropped lost encode keeps "
        "the rendition that plays, which is of the old file when the source was replaced. A lost encode beside "
        "a deferred encode of the same profile is skipped and stays pending until the deferred one runs. The "
        "lost row still holds a rate-limit slot, so when that slot keeps the deferred one waiting, neither ever "
        "runs; main has the same stall. The lost encodes of a profile whose unfinished encodes form more than "
        "one group (several chunk groups, chunks beside a whole-file encode, or a deferred or running "
        "whole-file encode beside a lost one) are skipped and stay pending until the other groups end. A lost "
        "whole-file encode whose finished rendition cannot be checked, because reading the file raised an error "
        "other than a missing file, is skipped and stays pending. Every skipped row keeps its rate-limit slot, "
        "as every lost row does on main, so an uploader whose skipped rows reach the limit gets no further "
        "encode, a re-encode included. A message that a worker took when Redis restarted or the worker was "
        "killed stays in the unacked hash for one day, and the command refuses until it is gone."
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
        lost_ids = {encoding.id for encoding in lost}
        rows_of_media_with_a_lost_encode = list(
            Encoding.objects.filter(media_id__in={encoding.media_id for encoding in lost}).only(
                "media_id", "profile_id", "status", "chunk", "chunk_file_path", "chunks_info", "media_file"
            )
        )
        # The other encode publishes the target. Its message finds no row once a resent encode deleted it,
        # and a plain encode without a row publishes a second rendition.
        targets_another_encode_will_publish = {
            _target(row)
            for row in rows_of_media_with_a_lost_encode
            if row.status in UNFINISHED_STATUSES and row.id not in lost_ids
        }
        renditions = _renditions_by_profile(rows_of_media_with_a_lost_encode)
        profiles_with_several_unfinished_groups = _profiles_with_several_unfinished_groups(
            rows_of_media_with_a_lost_encode, lost_ids
        )

        to_skip = []
        to_drop = []
        to_resend = []
        for target, encodings in lost_by_target.items():
            if target in targets_another_encode_will_publish:
                to_skip.extend((encoding, "another_encode_active") for encoding in encodings)
                continue
            media_id, profile_id, chunk, _ = target
            if (media_id, profile_id) in profiles_with_several_unfinished_groups:
                to_skip.extend((encoding, "several_unfinished_groups") for encoding in encodings)
                continue
            # A resent encode runs with force, which deletes the other rows of its profile, so a lost encode
            # whose profile already plays is dropped instead of sent, and one whose rendition cannot be
            # checked is left alone.
            rendition = None if chunk else renditions.get((media_id, profile_id))
            if rendition == RENDITION_UNREADABLE:
                to_skip.extend((encoding, "rendition_unreadable") for encoding in encodings)
                continue
            # Each resent encode of one target would delete the others when it starts, so only the newest goes
            *older, newest = encodings
            to_drop.extend((encoding, "newer_lost_encode") for encoding in older)
            if rendition == RENDITION_PLAYS:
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
            deleted, _ = _unchanged_since_read(encoding).delete()
            dropped += bool(deleted)
            self.stdout.write(
                f"encoding={encoding.id} media={encoding.media.friendly_token} action=drop reason={reason} "
                f"result={'dropped' if deleted else 'skipped'}"
            )

        # Lost rows still count toward the rate limits, so every one is released before any is sent
        released = []
        for encoding in to_resend:
            if _unchanged_since_read(encoding).update(task_dispatched=False):
                released.append(encoding)
            else:
                self.stdout.write(
                    f"encoding={encoding.id} media={encoding.media.friendly_token} action=resend result=skipped"
                )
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
        changed_since_read = len(to_drop) - dropped + len(to_resend) - len(released)
        self.stdout.write(
            f"lost={len(lost)} dropped={dropped} resent={resent} deferred={len(released) - resent} "
            f"skipped={len(to_skip) + changed_since_read} mode=resend"
        )


def _unchanged_since_read(encoding):
    """Select a lost row only while it holds what the command read. A worker's save moves its update_date."""
    return Encoding.objects.filter(
        id=encoding.id,
        status="pending",
        task_dispatched=True,
        update_date=encoding.update_date,
    )


def _renditions_by_profile(rows):
    """Tell, for each media and profile, whether a finished rendition plays or cannot be checked.

    A rendition plays when its success row's output file exists. A file that is gone, such as one a
    rolled-back media delete unlinked, plays nothing. Any other error leaves the file's state unknown.
    """
    renditions = {}
    for row in rows:
        if row.status != "success" or row.chunk or not row.media_file:
            continue
        try:
            os.stat(row.media_file.path)
        except FileNotFoundError:
            continue
        except OSError:
            renditions.setdefault((row.media_id, row.profile_id), RENDITION_UNREADABLE)
            continue
        renditions[(row.media_id, row.profile_id)] = RENDITION_PLAYS
    return renditions


def _profiles_with_several_unfinished_groups(rows, lost_ids):
    """Find each media and profile whose unfinished encodes belong to more than one group.

    A merge deletes every older row of its profile, and a forced whole-file encode deletes every other
    row, so resending one group can delete another group's rows and chunk files. A chunk group is
    unfinished until its merge publishes. The lost whole-file rows of a profile form one group, because
    each encodes the media's current file. Any other pending or running whole-file row is a group of its own.
    """
    published_chunk_groups = {
        (row.media_id, row.profile_id, row.chunks_info)
        for row in rows
        if not row.chunk and row.status == "success" and row.chunks_info and row.media_file
    }
    groups_by_profile = {}
    for row in rows:
        if row.chunk:
            if (row.media_id, row.profile_id, row.chunks_info) in published_chunk_groups:
                continue
            group = ("chunks", row.chunks_info)
        elif row.id in lost_ids:
            group = ("lost_whole_file",)
        elif row.status in UNFINISHED_STATUSES:
            group = ("whole_file", row.id)
        else:
            continue
        groups_by_profile.setdefault((row.media_id, row.profile_id), set()).add(group)
    return {profile for profile, groups in groups_by_profile.items() if len(groups) > 1}


def _target(encoding):
    """Identify what an encode produces: one profile of a media, or one chunk of it."""
    return (encoding.media_id, encoding.profile_id, encoding.chunk, encoding.chunk_file_path)


def _messages_at_the_broker():
    """Count the messages each Celery queue and the unacked hash hold, keeping the keys that hold any."""
    counts = {queue: observability_redis.queue_depth(queue) for queue in settings.OBSERVABILITY_CELERY_QUEUES}
    counts["unacked"] = observability_redis.unacknowledged_count()
    return {key: count for key, count in counts.items() if count}
