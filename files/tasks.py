import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta

import django.db
import requests
from celery import Task
from celery import shared_task as task
from celery.exceptions import SoftTimeLimitExceeded
from celery.signals import task_revoked, worker_shutting_down
from celery.utils.log import get_task_logger
from django.conf import settings
from django.core.files import File
from django.db import IntegrityError, router, transaction
from django.db.models import F, Q
from django.db.models.signals import post_save
from django.urls import reverse
from django.utils import timezone

from actions.models import USER_MEDIA_ACTIONS, MediaAction, recount_reported_times
from cms.cache_telemetry import owned_cache
from cms.error_tracking import capture_unexpected_exception
from cms.observability import inject_trace_headers, media_reference, start_span
from users.models import User

from .backends import FFmpegBackend
from .exceptions import VideoEncodingError
from .helpers import (
    calculate_seconds,
    create_temp_file,
    get_file_name,
    get_file_type,
    get_media_stream_maps,
    get_whisper_command,
    media_file_info,
    produce_ffmpeg_commands,
    produce_friendly_token,
    rm_file,
    run_command,
)
from .methods import notify_users, pre_save_action
from .metrics import observe_media_pipeline, record_domain_outcome, record_stale_encoding
from .models import (
    Category,
    ChunkMergeError,
    EncodeProfile,
    Encoding,
    Language,
    Media,
    MediaCountry,
    MediaLanguage,
    Subtitle,
    Tag,
    Topic,
    TranscriptionRequest,
    chunk_finalisation_cache,
    chunk_finalize_lock_key,
    chunk_groups_awaiting_merge,
    encode_priority,
    finalize_chunk_group,
    remove_stale_chunk_merge_dirs,
    schedule_chunk_file_cleanup,
    transcription_dispatch_cache,
)
from .query_cache import invalidate_media_cache
from .sprites import generate_sprite_for_media

hls_coordination_cache = owned_cache.bind("hls_coordination")
popular_media_cache = owned_cache.bind("popular_media")
report_notification_cache = owned_cache.bind("report_notification")
scheduled_task_lock_cache = owned_cache.bind("scheduled_task_lock")

logger = get_task_logger(__name__)

# Each re-encoded media may start a full split of its source, so one run of
# check_running_states replaces at most this many and leaves the rest for later runs.
STALE_ENCODING_MEDIA_PER_RUN = 10
# Outlives one media's recovery so a merge cannot start on a group being rebuilt.
STALE_ENCODING_LOCK_SECONDS = 300

# How long mp4hls may remux before the worker discards the partial output.
MP4HLS_SUBPROCESS_TIMEOUT = 600
# Keep the per-media create_hls lock longer than the subprocess timeout so a
# valid near-timeout run can still save and clean up while holding its token.
HLS_LOCK_TIMEOUT = MP4HLS_SUBPROCESS_TIMEOUT + 120
HLS_PENDING_RETRY_TIMEOUT = HLS_LOCK_TIMEOUT * 2
# A subprocess timeout is often deterministic (input too large for the ceiling).
# Retry it a bounded number of times with a delay instead of the immediate
# overlap retry used for lock contention, so a bad input cannot loop a worker
# for MP4HLS_SUBPROCESS_TIMEOUT seconds indefinitely.
HLS_TIMEOUT_MAX_RETRIES = 2
HLS_TIMEOUT_RETRY_DELAY = 60
HLS_TIMEOUT_RETRY_KEY_TIMEOUT = HLS_PENDING_RETRY_TIMEOUT

VALID_USER_ACTIONS = [action for action, name in USER_MEDIA_ACTIONS]

ERRORS_LIST = [
    "Output file is empty, nothing was encoded",
    "Invalid data found when processing input",
    "Unable to find a suitable output format for",
]

# ffmpeg handles SIGTERM itself: it finalises the output, which can be a valid
# but truncated file, and exits with this status instead of dying by the signal.
FFMPEG_EXIT_AFTER_SIGNAL = 255

# ffmpeg writes no frame, and no file, when -ss lands at or past the last
# frame, so media no longer than this start their preview from the beginning.
PREVIEW_SEEK_SECONDS = 3


def _check_media_exists_or_cleanup(media_id, encoding_id, context=""):
    """Check if a media object still exists; if not, delete the orphaned encoding.

    Returns True if media exists, False if it was deleted.
    When media is gone, logs a warning and deletes the orphaned Encoding row.
    """
    if not Media.objects.filter(pk=media_id).exists():
        logger.warning(f"Media {media_id} deleted during encoding {encoding_id}. Context: {context}")
        Encoding.objects.filter(id=encoding_id).delete()
        return False
    return True


def mask_email(email):
    """
    Mask an email address for safe logging (PII protection).

    Returns a deterministic masked representation that allows correlation
    without exposing the full email address.

    Examples:
        "user@example.com" -> "us***@ex***.com"
        "ab@test.org" -> "ab***@te***.org"
        "invalid" -> "inv***@***.***"

    Args:
        email: Email address to mask

    Returns:
        str: Masked email representation
    """
    if not email or not isinstance(email, str):
        return "***@***.***"

    try:
        if "@" not in email:
            # Invalid email format - show first 3 chars only
            prefix = email[:3] if len(email) >= 3 else email
            return f"{prefix}***@***.***"

        local, domain = email.rsplit("@", 1)

        # Mask local part: show first 2 chars
        masked_local = local[:2] + "***" if len(local) >= 2 else local + "***"

        # Mask domain: show first 2 chars of domain name + TLD
        if "." in domain:
            domain_name, tld = domain.rsplit(".", 1)
            masked_domain = domain_name[:2] + "***." + tld if len(domain_name) >= 2 else domain_name + "***." + tld
        else:
            masked_domain = domain[:2] + "***" if len(domain) >= 2 else domain + "***"

        return f"{masked_local}@{masked_domain}"

    except Exception:
        # Fallback for any unexpected format
        return "***@***.***"


@task(name="chunkize_media", bind=True, queue="short_tasks", soft_time_limit=60 * 30)
def chunkize_media(self, friendly_token, profiles, force=True):
    profiles = [EncodeProfile.objects.get(id=profile) for profile in profiles]
    media = Media.objects.get(friendly_token=friendly_token)
    cwd = os.path.dirname(os.path.realpath(media.media_file.path))
    file_name = media.media_file.path.split("/")[-1]
    random_prefix = produce_friendly_token()
    file_format = f"{random_prefix}_{file_name}"
    chunks_file_name = f"%02d_{file_format}"
    chunks_file_name += ".mkv"  # EXPERIMENT # WERNER Speaking!!!
    cmd = [
        settings.FFMPEG_COMMAND,
        "-y",
        "-threads",
        "1",
        "-i",
        media.media_file.path,
        *get_media_stream_maps(json.loads(media.media_info or "{}")),
        "-c",
        "copy",
        "-f",
        "segment",
        "-segment_time",
        str(settings.VIDEO_CHUNKS_DURATION),
        chunks_file_name,
    ]
    chunks = []
    ret = run_command(cmd, cwd=cwd)
    # means ffmpeg resulted in running without fail - output is on stderr
    if "out" in ret:
        for line in ret.get("error").split("\n"):
            ch = re.findall(r"Opening \'([\W\w]+)\' for writing", line)
            if ch:
                chunks.append(ch[0])
    if not chunks:
        # command completely failed to segment file.putting to normal encode
        logger.info(f"Failed to break file {friendly_token} in chunks. Putting to normal encode queue")
        for profile in profiles:
            if media.video_height and media.video_height < profile.resolution:
                if profile.resolution not in settings.MINIMUM_RESOLUTIONS_TO_ENCODE:
                    continue
            encoding = Encoding(media=media, profile=profile, task_dispatched=False)
            encoding.save()
            media._dispatch_encoding(encoding, profile, force, priority=encode_priority(profile))
        return False

    chunks = [os.path.join(cwd, ch) for ch in chunks]
    to_profiles = []
    chunks_dict = {}
    try:
        # calculate once md5sums
        for chunk in chunks:
            cmd = ["md5sum", chunk]
            stdout = run_command(cmd).get("out")
            md5sum = stdout.strip().split()[0]
            chunks_dict[chunk] = md5sum
    except Exception:
        logger.exception("Failed to prepare chunk encodings for %s", friendly_token)
        schedule_chunk_file_cleanup(chunks)
        raise

    encodings_to_dispatch = []
    try:
        with transaction.atomic():
            media = Media.objects.select_for_update().get(pk=media.pk)
            for profile in profiles:
                if media.video_height and media.video_height < profile.resolution:
                    if profile.resolution not in settings.MINIMUM_RESOLUTIONS_TO_ENCODE:
                        continue
                to_profiles.append(profile)

                for chunk in chunks:
                    encoding = Encoding(
                        media=media,
                        profile=profile,
                        chunk_file_path=chunk,
                        chunk=True,
                        chunks_info=json.dumps(chunks_dict),
                        md5sum=chunks_dict[chunk],
                        task_dispatched=False,
                    )
                    encoding.save()
                    encodings_to_dispatch.append((encoding, profile, chunk, encode_priority(profile)))

            for encoding, profile, chunk, priority in encodings_to_dispatch:
                transaction.on_commit(
                    lambda encoding=encoding, profile=profile, chunk=chunk, priority=priority: media._dispatch_encoding(
                        encoding,
                        profile,
                        force,
                        priority=priority,
                        chunk=True,
                        chunk_file_path=chunk,
                    )
                )
    except Media.DoesNotExist:
        logger.info("Media %s was deleted while publishing chunk encodings", friendly_token)
        schedule_chunk_file_cleanup(chunks)
        return False
    except django.db.DatabaseError:
        logger.exception("Failed to publish chunk encodings for %s", friendly_token)
        schedule_chunk_file_cleanup(chunks)
        return False

    if not encodings_to_dispatch:
        logger.info("No eligible encoding profiles for chunked media %s", friendly_token)
        schedule_chunk_file_cleanup(chunks)
        return False

    logger.info(f"got {len(chunks)} chunks and will encode to {to_profiles} profiles")
    return True


def _claim_encoding(encoding_id, task_id, retries):
    """Mark the row running for this delivery and return it, or None when the row is gone or another delivery owns it.

    Each dispatch records the id of the task it sends, so only that message starts the row. Once the
    row runs, the same id carries on only as the task's own retry, which counts more retries than the
    row records and is sent after the FFmpeg of the earlier attempt stopped. Every other copy of the
    message leaves the row alone, a broker redelivery included: nothing outside the first worker can
    prove that it is dead, so the row of a dead worker stays running until check_running_states
    replaces it. A dispatched pending row with no task id was sent before dispatch recorded ids.

    A queue wait can outlast RUNNING_STATE_STALE, so the claim restarts the heartbeat that
    check_running_states reads. A rate-limited dispatch can mark a row deferred after the
    drain sent it, so the claim also makes the running row count toward the rate limits.
    """
    claimable = Q(status="pending", task_dispatched=True, task_id="")
    if task_id:
        claimable |= Q(status="pending", task_id=task_id)
        claimable |= Q(status="running", task_id=task_id, retries__lt=retries)
    owner = {"task_id": task_id or "", "retries": retries}
    claimed = Encoding.objects.filter(claimable, id=encoding_id).update(
        status="running", task_dispatched=True, worker="localhost", update_date=timezone.now(), **owner
    )
    if not claimed:
        return None
    try:
        return Encoding.objects.get(id=encoding_id, status="running", **owner)
    except Encoding.DoesNotExist:
        return None


def _write_if_owned(encoding, *fields, held_status="running"):
    """Write these fields of the row if the delivery that claimed it still owns it, and return whether it did.

    The delivery owns the row while the row records the task id and the retry count of its claim in
    the status the delivery last wrote. The write restarts the heartbeat that check_running_states
    reads. It sends no post_save signal.
    """
    values = {field: getattr(encoding, field) for field in fields}
    return bool(
        Encoding.objects.filter(
            id=encoding.id, status=held_status, task_id=encoding.task_id, retries=encoding.retries
        ).update(update_date=timezone.now(), **values)
    )


def _heartbeat_if_owned(encoding, *fields):
    """Write the heartbeat and return whether this delivery still owns the row.

    A write that fails says nothing about the owner, so the encode carries on.
    """
    try:
        return _write_if_owned(encoding, *fields)
    except django.db.Error:
        logger.warning("Failed to save the heartbeat of encoding %s", encoding.id, exc_info=True)
        return True


def _finish_if_owned(encoding, *fields, held_status="running"):
    """Write the final state of the row if this delivery still owns it, and return whether it did.

    The conditional write ends the ownership, and nothing claims a finished row. The save that
    follows repeats the write for the post_save receivers, and cannot insert a row deleted in between.
    """
    if not _write_if_owned(encoding, *fields, held_status=held_status):
        _log_lost_ownership(encoding)
        return False
    encoding.save(update_fields=list(fields))
    return True


def _publish_output_if_owned(encoding, output, name, *fields):
    """Store the verified output as the rendition of the profile if this delivery still owns the row.

    One conditional write records the rendition with all of its metadata. The post_save receivers then
    run its follow-ups, as the save that published a rendition always did, with no second write that
    could fail between the two. Output whose write matched no row is removed, because no row points at
    it. A write that raised may have committed before its reply was lost, so its output stays.
    """
    encoding.media_file.save(content=output, name=name, save=False)
    encoding.set_file_metadata()
    encoding.status = "success"
    published_fields = ("status", "media_file", "filename", "size", *fields)
    if not _write_if_owned(encoding, *published_fields):
        encoding.media_file.delete(save=False)
        encoding.media_file = ""
        encoding.status = "running"
        _log_lost_ownership(encoding)
        return False
    post_save.send(
        sender=Encoding,
        instance=encoding,
        created=False,
        update_fields=frozenset(published_fields),
        raw=False,
        using=router.db_for_write(Encoding),
    )
    return True


def _log_lost_ownership(encoding):
    logger.info(
        "encoding=%s task=%s retries=%s operation=write result=skipped reason=row_not_owned",
        encoding.id,
        encoding.task_id,
        encoding.retries,
    )


class EncodingTask(Task):
    def on_failure(self, exc, task_id, args, kwargs, einfo):
        # mainly used to run some post failure steps
        # we get here if a task is revoked
        try:
            if hasattr(self, "encoding"):
                self._fail_encoding(self.encoding)
        except Exception as e:
            logger.error(f"Error in EncodingTask.on_failure for task {task_id}: {e}")
        return False

    @staticmethod
    def _fail_encoding(encoding):
        kill_ffmpeg_process(encoding.temp_file)
        # The instance holds what the task meant to write, so the stored row says whether it published
        published = Encoding.objects.filter(
            id=encoding.id, status="success", task_id=encoding.task_id, retries=encoding.retries
        ).exists()
        if published and not encoding.chunk:
            # The rendition is stored, so it stays; only the steps after its save failed
            encoding.media.post_encode_actions()
            return
        # A published chunk fails here when its merge failed, which fails the group
        encoding.status = "fail"
        if _finish_if_owned(encoding, "status", held_status="success" if published else "running"):
            encoding.media.post_encode_actions()


@task(
    name="encode_media",
    base=EncodingTask,
    bind=True,
    queue="long_tasks",
    soft_time_limit=settings.CELERY_SOFT_TIME_LIMIT,
    acks_late=True,
    reject_on_worker_lost=True,
)
def encode_media(
    self,
    friendly_token,
    profile_id,
    encoding_id,
    encoding_url,
    force=True,
    chunk=False,
    chunk_file_path="",
):
    logger.info(f"Encode Media started, friendly token {friendly_token}, profile id {profile_id}, force {force}")
    # Celery reuses the task object, and on_failure fails the row it still holds from an earlier encode
    vars(self).pop("encoding", None)

    # Track queue wait time for monitoring
    enqueued_at = (self.request.headers or {}).get("enqueued_at")
    if enqueued_at:
        from .metrics import ENCODING_QUEUE_WAIT_SECONDS

        queue_wait = time.time() - enqueued_at
        try:
            ENCODING_QUEUE_WAIT_SECONDS.observe(queue_wait)
        except Exception:
            logger.warning("Failed to record queue wait metric (metrics dir may have been recycled)")
        if queue_wait > settings.MAX_QUEUE_WAIT_SECONDS:
            logger.warning(
                "Task for %s (profile %s) waited %.1fs in queue (threshold: %ds)",
                friendly_token,
                profile_id,
                queue_wait,
                settings.MAX_QUEUE_WAIT_SECONDS,
            )

    # TODO: if called as function, not as task, what is the value for this?
    task_id = self.request.id or None
    redelivered = bool((self.request.delivery_info or {}).get("redelivered"))
    try:
        media = Media.objects.get(friendly_token=friendly_token)
        profile = EncodeProfile.objects.get(id=profile_id)
    except Media.DoesNotExist, EncodeProfile.DoesNotExist:
        Encoding.objects.filter(id=encoding_id).delete()
        return False

    outcome_recorded = False

    def record_encoding_outcome(success):
        nonlocal outcome_recorded
        if outcome_recorded:
            return
        outcome_recorded = True
        observe_media_pipeline(media, profile, "success" if success else "fail")

    def record_encoding_failure(reason):
        logger.error(f"Encoding {encoding_id} failed: {reason}")
        record_encoding_outcome(False)

    # Only the delivery that owns the row may change it or its siblings
    encoding = _claim_encoding(encoding_id, task_id, self.request.retries)
    if encoding is None:
        logger.info(
            "encoding=%s task=%s retries=%s redelivered=%s operation=claim result=skipped reason=gone_or_not_owned",
            encoding_id,
            task_id,
            self.request.retries,
            redelivered,
        )
        return False
    # on_failure fails the claimed row when anything below raises
    self.encoding = encoding
    # A sibling another delivery encodes keeps its row, as a dead worker's row does not
    encoded_by_another_delivery = Q(
        status="running", update_date__gte=timezone.now() - timedelta(seconds=settings.RUNNING_STATE_STALE)
    )

    # break logic with chunk True/False
    if chunk:
        # TODO: in case a video is chunkized and this enters here many times
        # it will always run since chunk_file_path is always different
        # thus find a better way for this check
        if (
            Encoding.objects.filter(media=media, profile=profile, chunk_file_path=chunk_file_path).count() > 1
            and not force
        ):
            Encoding.objects.filter(id=encoding_id).delete()
            record_encoding_failure("duplicate chunk encoding")
            return False
        Encoding.objects.filter(
            media=media,
            profile=profile,
            chunk=True,
            chunk_file_path=chunk_file_path,
        ).exclude(id=encoding_id).delete()
    else:
        if Encoding.objects.filter(media=media, profile=profile).count() > 1 and force is False:
            Encoding.objects.filter(id=encoding_id).delete()
            record_encoding_failure("duplicate encoding")
            return False
        Encoding.objects.filter(media=media, profile=profile).exclude(encoded_by_another_delivery).exclude(
            id=encoding_id
        ).delete()

    if profile.extension == "gif":
        tf = create_temp_file(suffix=".gif")
        preview_start = PREVIEW_SEEK_SECONDS if media.duration > PREVIEW_SEEK_SECONDS else 0
        command = [
            settings.FFMPEG_COMMAND,
            "-y",
            "-threads",
            "1",
            "-ss",
            str(preview_start),
            "-i",
            media.media_file.path,
            "-hide_banner",
            "-vf",
            "scale=344:-1:flags=lanczos,fps=1",
            "-t",
            "25",
            "-f",
            "gif",
            tf,
        ]
        ret = run_command(command)
        stopped_by_signal = ret["returncode"] < 0 or ret["returncode"] == FFMPEG_EXIT_AFTER_SIGNAL
        if stopped_by_signal and self.request.retries < 1:
            rm_file(tf)
            raise self.retry(countdown=5, max_retries=1)
        if ret["returncode"] == 0 and os.path.exists(tf) and get_file_type(tf) == "image":
            try:
                with open(tf, "rb") as f:
                    published = _publish_output_if_owned(encoding, File(f), tf)
            finally:
                rm_file(tf)
            if published:
                record_encoding_outcome(True)
            return published
        rm_file(tf)
        encoding.logs = ret.get("error", "")
        encoding.status = "fail"
        if _finish_if_owned(encoding, "status", "logs"):
            record_encoding_failure("preview did not produce an image")
        return False
    original_media_path = chunk_file_path if chunk else media.media_file.path

    if not media.duration:
        encoding.status = "fail"
        if _finish_if_owned(encoding, "status"):
            record_encoding_failure("media has no duration")
        return False

    with tempfile.TemporaryDirectory(dir=settings.TEMP_DIRECTORY) as temp_dir:
        tf = create_temp_file(suffix=f".{profile.extension}", dir=temp_dir)
        tfpass = create_temp_file(suffix=f".{profile.extension}", dir=temp_dir)
        ffmpeg_commands = produce_ffmpeg_commands(
            original_media_path,
            media.media_info,
            resolution=profile.resolution,
            codec=profile.codec,
            output_filename=tf,
            pass_file=tfpass,
            chunk=chunk,
        )
        if not ffmpeg_commands:
            encoding.status = "fail"
            if _finish_if_owned(encoding, "status"):
                record_encoding_failure("no FFmpeg commands for this profile")
            return False

        encoding.temp_file = tf
        encoding.commands = str(ffmpeg_commands)
        if not _write_if_owned(encoding, "temp_file", "commands"):
            _log_lost_ownership(encoding)
            return False

        # can be one-pass or two-pass
        for ffmpeg_command in ffmpeg_commands:
            ffmpeg_command = [str(s) for s in ffmpeg_command]
            encoding_backend = FFmpegBackend()
            try:

                def encoding_output(backend=encoding_backend, command=ffmpeg_command):
                    with start_span(
                        "media.encode.ffmpeg.start",
                        {
                            "media.type": media.media_type,
                            "cinematacms.media_ref": media_reference(friendly_token),
                            "encoding.profile_id": profile.id,
                            "encoding.resolution": profile.resolution,
                            "encoding.codec": profile.codec,
                            "encoding.extension": profile.extension,
                        },
                    ):
                        yield from backend.encode(command)

                encoding_command = encoding_output()
                _duration, n_times = 0, 0
                output = ""
                start_time = time.time()
                last_progress_time = start_time
                last_duration = -1  # Initialize with a value lower than any possible duration
                iteration_limit = 50000
                no_progress_timeout = 1800  # 30 minutes

                while encoding_command:
                    try:
                        output = next(encoding_command)
                        duration_str = calculate_seconds(output)
                        current_time = time.time()
                        n_times += 1  # Always increment

                        if duration_str is not None:
                            try:
                                new_duration = float(duration_str)
                                if new_duration > last_duration:
                                    last_progress_time = current_time  # Reset timeout on progress
                                    last_duration = new_duration

                                    percent = new_duration * 100 / media.duration
                                    if n_times % 20 == 0:
                                        if not _check_media_exists_or_cleanup(media.pk, encoding.id, "progress_save"):
                                            encoding_backend.terminate_process()
                                            record_encoding_failure("media deleted during encoding")
                                            return False
                                        encoding.progress = percent
                                        if not _heartbeat_if_owned(encoding, "progress"):
                                            encoding_backend.terminate_process()
                                            _log_lost_ownership(encoding)
                                            return False
                                        logger.info(f"Saved {round(percent, 2)}% (iteration {n_times})")
                            except ValueError, TypeError:
                                # Could not parse duration, treat as no progress
                                pass
                        else:
                            # Log unparseable output for debugging
                            if n_times % 100 == 0:
                                if not _check_media_exists_or_cleanup(media.pk, encoding.id, "heartbeat_save"):
                                    encoding_backend.terminate_process()
                                    record_encoding_failure("media deleted during encoding")
                                    return False
                                if not _heartbeat_if_owned(encoding):
                                    encoding_backend.terminate_process()
                                    _log_lost_ownership(encoding)
                                    return False
                                logger.info(
                                    "Processing iteration {}, no duration parsed. Output sample: {}".format(
                                        n_times, output[:100] if output else "No output"
                                    )
                                )

                        # Safety nets
                        if n_times > iteration_limit:
                            logger.error(f"Encoding iteration limit ({iteration_limit}) exceeded")
                            encoding_backend.terminate_process()
                            encoding_command.close()
                            break

                        if time.time() - last_progress_time > no_progress_timeout:
                            logger.error(f"No progress for {no_progress_timeout} seconds, likely stuck")
                            encoding_backend.terminate_process()
                            encoding_command.close()
                            break

                    except StopIteration:
                        break
                    except VideoEncodingError:
                        # ffmpeg error, or ffmpeg was killed
                        raise
            except Exception as e:
                # A retry claims the row, so the FFmpeg of this attempt must not outlive it
                encoding_backend.terminate_process()
                try:
                    # output is empty, fail message is on the exception
                    output = e.message
                except AttributeError:
                    output = ""
                if isinstance(e, SoftTimeLimitExceeded):
                    kill_ffmpeg_process(encoding.temp_file)
                encoding.logs = output
                # if this is an ffmpeg's valid error
                # no need for the task to be re-run
                # otherwise rerun task...
                retryable = not any(error_msg.lower() in output.lower() for error_msg in ERRORS_LIST)
                if retryable:
                    if self.request.retries < 1:
                        raise self.retry(exc=e, countdown=5, max_retries=1)
                    encoding.status = "fail"
                    if _finish_if_owned(encoding, "status", "logs"):
                        record_encoding_failure("FFmpeg did not finish after its retry")
                    raise self.retry(exc=e, countdown=5, max_retries=1)

        encoding.logs = output
        encoding.progress = 100

        # Check media still exists before final save
        if not _check_media_exists_or_cleanup(media.pk, encoding.id, "final_save"):
            record_encoding_failure("media deleted during encoding")
            return False

        output_info = media_file_info(tf) if os.path.exists(tf) and os.path.getsize(tf) != 0 else {}
        if not (output_info.get("is_video") or output_info.get("is_audio")):
            encoding.status = "fail"
            if _finish_if_owned(encoding, "status", "logs", "progress"):
                record_encoding_outcome(False)
            return False

        encoding.total_run_time = (timezone.now() - encoding.add_date).seconds
        with open(tf, "rb") as f:
            output_name = f"{get_file_name(original_media_path)}.{profile.extension}"
            published = _publish_output_if_owned(encoding, File(f), output_name, "logs", "progress", "total_run_time")
        if published:
            record_encoding_outcome(True)
        return published


WHISPER_SKIPPED_MEDIA_GONE = {"outcome": "skipped", "reason_code": "media_not_found"}
WHISPER_SKIPPED_ALREADY_REQUESTED = {"outcome": "skipped", "reason_code": "lock_held"}


def _claim_transcription_request(media, translate):
    """Record the request for this media and flag, or return None when one is already in place.

    Concurrent tasks queue up on the media row, so the second one sees the first one's request.
    """
    with transaction.atomic():
        if not Media.objects.select_for_update().filter(pk=media.pk).exists():
            return None
        if TranscriptionRequest.objects.filter(media=media, translate_to_english=translate).exists():
            return None
        return TranscriptionRequest.objects.create(media=media, translate_to_english=translate)


@task(name="whisper_transcribe", queue="whisper_tasks")
def whisper_transcribe(friendly_token, translate=False, notify=True):
    """
    Transcribe media using Whisper.cpp
    """
    try:
        return _whisper_transcribe(friendly_token, translate, notify)
    finally:
        transcription_dispatch_cache.delete(Media.transcription_dispatch_key(friendly_token, translate))


def _whisper_transcribe(friendly_token, translate, notify):
    logger.info(f"Starting whisper_transcribe for {friendly_token}, translate={translate}")

    logger.info(f"Whisper command path: {settings.WHISPER_CPP_COMMAND}")
    logger.info(f"Whisper model path: {settings.WHISPER_CPP_MODEL}")

    if not os.path.exists(settings.WHISPER_CPP_COMMAND):
        logger.error(f"Whisper command not found at: {settings.WHISPER_CPP_COMMAND}")
        return False

    if not os.path.exists(settings.WHISPER_CPP_MODEL):
        logger.error(f"Whisper model not found at: {settings.WHISPER_CPP_MODEL}")
        return False

    try:
        media = Media.objects.get(friendly_token=friendly_token)
    except Media.DoesNotExist:
        logger.info(f"Skipping whisper_transcribe, media is gone: {friendly_token}")
        return WHISPER_SKIPPED_MEDIA_GONE

    if not os.path.exists(media.media_file.path):
        logger.error(f"Media file not found at: {media.media_file.path}")
        return False

    language_code = "automatic-translation" if translate else "automatic"
    language = Language.objects.filter(code=language_code).first()

    if not language:
        logger.error(f"Language '{language_code}' not found in database")
        return False

    # Keep the request for cleanup on failure
    transcription_request = _claim_transcription_request(media, translate)
    if transcription_request is None:
        logger.info(f"Transcription request (translate={translate}) already exists or media is gone: {friendly_token}")
        return WHISPER_SKIPPED_ALREADY_REQUESTED
    logger.info(f"Created transcription request for {friendly_token}")

    try:
        with tempfile.TemporaryDirectory(dir=settings.TEMP_DIRECTORY) as tmpdirname:
            video_file_path = get_file_name(media.media_file.name)
            video_file_path = ".".join(video_file_path.split(".")[:-1])  # needed by whisper without the extension
            subtitle_name = f"{video_file_path}"
            output_name = f"{tmpdirname}/{subtitle_name}"  # whisper.cpp will add the .vtt
            output_name_with_vtt_ending = f"{output_name}.vtt"
            wav_file = f"{tmpdirname}/{subtitle_name}.wav"

            logger.info(f"Video file path: {video_file_path}")
            logger.info(f"Output name: {output_name}")
            logger.info(f"WAV file: {wav_file}")

            # Build ffmpeg command as list to avoid shell injection and handle spaces
            ffmpeg_cmd = [
                settings.FFMPEG_COMMAND,
                "-threads",
                "1",
                "-i",
                media.media_file.path,
                "-ar",
                "16000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                wav_file,
            ]
            logger.info(f"Running ffmpeg command: {' '.join(ffmpeg_cmd)}")

            with start_span(
                "media.whisper.ffmpeg_extract",
                {
                    "media.type": media.media_type,
                    "cinematacms.media_ref": media_reference(media.friendly_token),
                },
            ):
                try:
                    ret = subprocess.run(ffmpeg_cmd, capture_output=True, shell=False)
                    logger.info(f"ffmpeg return code: {ret.returncode}")

                    if ret.returncode != 0:
                        stderr = ret.stderr.decode("utf-8")
                        logger.error(f"ffmpeg error: {stderr}")
                        transcription_request.delete()
                        return False

                    if not os.path.exists(wav_file):
                        logger.error(f"WAV file not created at: {wav_file}")
                        transcription_request.delete()
                        return False

                    logger.info(f"WAV file created successfully: {os.path.getsize(wav_file)} bytes")
                except Exception as e:
                    logger.error(f"Exception running ffmpeg: {str(e)}")
                    transcription_request.delete()
                    return False

            whisper_cmd = get_whisper_command(wav_file, output_name, translate=translate)

            cmd_str = " ".join(whisper_cmd)
            logger.info(f"Running whisper command: {cmd_str}")

            with start_span(
                "media.whisper.transcribe",
                {
                    "media.type": media.media_type,
                    "translate": translate,
                    "cinematacms.media_ref": media_reference(media.friendly_token),
                },
            ):
                try:
                    ret = subprocess.run(whisper_cmd, capture_output=True)
                    logger.info(f"Whisper return code: {ret.returncode}")

                    stdout = ret.stdout.decode("utf-8")
                    stderr = ret.stderr.decode("utf-8")

                    if stdout:
                        logger.info(f"Whisper stdout: {stdout}")

                    if stderr:
                        logger.error(f"Whisper stderr: {stderr}")

                    if ret.returncode != 0:
                        logger.error(f"Whisper command failed with return code {ret.returncode}")
                        transcription_request.delete()
                        return False

                    if not os.path.exists(output_name_with_vtt_ending):
                        logger.error(f"Output VTT file not created at: {output_name_with_vtt_ending}")
                        transcription_request.delete()
                        return False

                    logger.info(f"VTT file created successfully: {os.path.getsize(output_name_with_vtt_ending)} bytes")
                except Exception as e:
                    logger.error(f"Exception running whisper: {str(e)}")
                    transcription_request.delete()
                    return False

            # Create the subtitle entry in the database
            subtitle = None
            try:
                subtitle = Subtitle.objects.create(media=media, user=media.user, language=language)

                with open(output_name_with_vtt_ending, "rb") as f:
                    subtitle.subtitle_file.save(subtitle_name, File(f))

                logger.info("Subtitle created and saved to database")

                if notify:
                    extra_info = ""
                    if translate:
                        extra_info = "translation"
                    notify_users(
                        friendly_token=media.friendly_token,
                        action="media_auto_transcription",
                        extra=extra_info,
                    )
                    logger.info(f"Notification sent for {friendly_token}")

                # Success! Keep the transcription request
                return True
            except Exception as e:
                logger.error(f"Exception saving subtitle: {str(e)}")

                # Clean up orphaned subtitle if it was created
                if subtitle is not None:
                    try:
                        # Delete the subtitle file from storage if it exists
                        if subtitle.subtitle_file:
                            subtitle.subtitle_file.delete(save=False)
                        # Delete the subtitle database record
                        subtitle.delete()
                        logger.info("Cleaned up orphaned subtitle record and file")
                    except Exception as cleanup_error:
                        logger.error(f"Error cleaning up subtitle: {str(cleanup_error)}")

                transcription_request.delete()
                return False
    except Exception as e:
        # Catch any unexpected errors in the entire pipeline
        logger.error(f"Unexpected error in transcription pipeline: {str(e)}")
        transcription_request.delete()
        return False


@task(name="produce_sprite_from_video", queue="long_tasks")
def produce_sprite_from_video(friendly_token):
    """Produces a sprites file for a video, uses ffmpeg"""

    try:
        media = Media.objects.get(friendly_token=friendly_token)
    except Media.DoesNotExist:
        logger.info("failed to get media with friendly_token %s" % friendly_token)
        return {"ok": False, "reason": "media_not_found", "friendly_token": friendly_token}

    with start_span(
        "media.sprite.generate",
        {
            "media.type": media.media_type,
            "cinematacms.media_ref": media_reference(media.friendly_token),
        },
    ):
        result = generate_sprite_for_media(media)
        if not result["ok"]:
            logger.error(
                "Failed to generate sprite for media %s: %s%s",
                friendly_token,
                result["reason"],
                f" ({result['error']})" if result.get("error") else "",
            )
    return result


@task(name="create_hls", queue="long_tasks")
def create_hls(friendly_token):
    if not hasattr(settings, "MP4HLS_COMMAND"):
        logger.error("Bento4 mp4hls command is missing from configuration")
        record_domain_outcome("hls", "failed", "configuration_error")
        return False

    mp4hls_path = settings.MP4HLS_COMMAND
    if not os.path.exists(mp4hls_path):
        logger.error(f"Bento4 mp4hls command not found at: {mp4hls_path}")
        record_domain_outcome("hls", "failed", "configuration_error")
        return False

    try:
        media = Media.objects.get(friendly_token=friendly_token)
    except:
        logger.info("failed to get media with friendly_token %s" % friendly_token)
        record_domain_outcome("hls", "failed", "media_not_found")
        return False

    p = media.uid.hex
    uid_dir = os.path.join(settings.HLS_DIR, p)
    encodings = media.encodings.filter(profile__extension="mp4", status="success", chunk=False, profile__codec="h264")
    if not encodings:
        record_domain_outcome("hls", "skipped", "no_h264_encoding")
        return True

    # Serialize regeneration per media: create_hls.delay fires once per
    # successful h264 profile and again on encryption toggle, so overlapping
    # runs for the same media are routine, not rare. Only the lock holder
    # writes output, updates hls_file, and runs cleanup.
    lock_key = f"create_hls_lock_{p}"
    pending_key = f"create_hls_pending_{p}"
    timeout_retry_key = f"create_hls_timeout_retries_{p}"
    lock_token = produce_friendly_token()
    if not hls_coordination_cache.add(lock_key, lock_token, timeout=HLS_LOCK_TIMEOUT):
        hls_coordination_cache.set(pending_key, "1", timeout=HLS_PENDING_RETRY_TIMEOUT)
        logger.info("create_hls already running for media %s, queued follow-up run", friendly_token)
        record_domain_outcome("hls", "retried", "lock_held")
        return True

    try:
        version = produce_friendly_token()
        output_dir = os.path.join(uid_dir, version)
        # mp4hls creates output_dir itself with os.mkdir and exits 1 if it
        # already exists (unless --force), so only the parent may be created here.
        os.makedirs(uid_dir, exist_ok=True)

        files = [f.media_file.path for f in encodings if f.media_file]
        encryption_flags = []
        new_encryption_key = None
        if media.is_encrypted:
            key_hex = media.encryption_key
            if not key_hex:
                # The encrypted HLS output must be usable before its new key is
                # published. If this task is interrupted, leave the row eligible
                # for a later regeneration instead of persisting an unusable key.
                key_hex = secrets.token_hex(16)
                new_encryption_key = key_hex
            # Root-relative URI so the key resolves against whatever origin
            # served the playlist (works in dev, prod, and copied artifacts).
            key_uri = reverse("api_get_media_key", kwargs={"friendly_token": media.friendly_token})
            encryption_flags = [
                f"--encryption-key={key_hex}",
                f"--encryption-key-uri={key_uri}",
                "--encryption-mode=AES-128",
            ]
        cmd = [
            settings.MP4HLS_COMMAND,
            "--segment-duration=4",
            f"--output-dir={output_dir}",
            *encryption_flags,
            *files,
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, timeout=MP4HLS_SUBPROCESS_TIMEOUT)
        except subprocess.TimeoutExpired:
            logger.error("mp4hls timed out for media %s, discarding partial output", friendly_token)
            shutil.rmtree(output_dir, ignore_errors=True)
            # Timeouts are usually deterministic, so bound the retries and delay
            # them instead of the immediate overlap retry used for lock
            # contention. This avoids looping a worker for
            # MP4HLS_SUBPROCESS_TIMEOUT seconds on an input that never fits.
            attempts = (hls_coordination_cache.get(timeout_retry_key) or 0) + 1
            if attempts <= HLS_TIMEOUT_MAX_RETRIES:
                hls_coordination_cache.set(timeout_retry_key, attempts, timeout=HLS_TIMEOUT_RETRY_KEY_TIMEOUT)
                logger.info(
                    "scheduling bounded timeout retry %s/%s for media %s in %ss",
                    attempts,
                    HLS_TIMEOUT_MAX_RETRIES,
                    friendly_token,
                    HLS_TIMEOUT_RETRY_DELAY,
                )
                create_hls.apply_async(args=[friendly_token], countdown=HLS_TIMEOUT_RETRY_DELAY)
                record_domain_outcome("hls", "retried", "subprocess_timeout")
            else:
                hls_coordination_cache.delete(timeout_retry_key)
                logger.error(
                    "mp4hls timed out %s times for media %s, giving up and preserving last known-good hls_file",
                    HLS_TIMEOUT_MAX_RETRIES,
                    friendly_token,
                )
                record_domain_outcome("hls", "failed", "subprocess_timeout")
            return True

        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace") if result.stderr else ""
            logger.error(
                "mp4hls failed for media %s with return code %s, discarding partial output: %s",
                friendly_token,
                result.returncode,
                stderr,
            )
            shutil.rmtree(output_dir, ignore_errors=True)
            record_domain_outcome("hls", "failed", "subprocess_failed")
            return True

        pp = os.path.join(output_dir, "master.m3u8")
        if not os.path.exists(pp):
            logger.error("mp4hls produced no master.m3u8 for media %s, discarding partial output", friendly_token)
            shutil.rmtree(output_dir, ignore_errors=True)
            record_domain_outcome("hls", "failed", "missing_playlist")
            return True

        if media.is_encrypted:
            playlists = [
                os.path.join(root, filename)
                for root, _directories, filenames in os.walk(output_dir)
                for filename in filenames
                if filename.endswith(".m3u8")
            ]
            encrypted = False
            for playlist in playlists:
                try:
                    with open(playlist, encoding="utf-8") as stream:
                        if "#EXT-X-KEY" in stream.read():
                            encrypted = True
                            break
                except OSError:
                    continue
            if not encrypted:
                logger.error("mp4hls produced an unencrypted playlist for encrypted media %s", friendly_token)
                shutil.rmtree(output_dir, ignore_errors=True)
                record_domain_outcome("hls", "failed", "encryption_bypass")
                return True

        if hls_coordination_cache.get(lock_key) != lock_token:
            logger.warning("create_hls lock expired for media %s, discarding stale output", friendly_token)
            shutil.rmtree(output_dir, ignore_errors=True)
            hls_coordination_cache.set(pending_key, "1", timeout=HLS_PENDING_RETRY_TIMEOUT)
            record_domain_outcome("hls", "cancelled", "lock_expired")
            return True

        # New URLs every regeneration: hls_file always changes, so the
        # post_save signal on Media always fires the storage usage refresh.
        # Stored MEDIA_ROOT-relative so the row survives a MEDIA_ROOT move (#789).
        media.hls_file = os.path.relpath(pp, settings.MEDIA_ROOT)
        update_fields = ["hls_file"]
        if new_encryption_key:
            media.encryption_key = new_encryption_key
            update_fields.append("encryption_key")
        media.save(update_fields=update_fields)

        # Remove stale output: never delete the directory hls_file currently
        # references (guards against a concurrently-committed newer run),
        # but clear every other version directory plus legacy flat siblings.
        current_dir = os.path.dirname(pp)
        if os.path.isdir(uid_dir):
            for entry in os.listdir(uid_dir):
                entry_path = os.path.join(uid_dir, entry)
                if entry_path == current_dir:
                    continue
                if os.path.isdir(entry_path):
                    shutil.rmtree(entry_path, ignore_errors=True)
                else:
                    try:
                        os.remove(entry_path)
                    except OSError:
                        pass

        # A successful regeneration clears any prior timeout backoff so a media
        # that once timed out (e.g. transient load) starts fresh next time.
        hls_coordination_cache.delete(timeout_retry_key)
        record_domain_outcome("hls", "succeeded", "none")
    except Exception:
        record_domain_outcome("hls", "failed", "task_exception")
        raise
    finally:
        released_lock = False
        if hls_coordination_cache.get(lock_key) == lock_token:
            hls_coordination_cache.delete(lock_key)
            released_lock = True
        if hls_coordination_cache.get(pending_key) and (released_lock or hls_coordination_cache.get(lock_key) is None):
            hls_coordination_cache.delete(pending_key)
            create_hls.apply_async(args=[friendly_token])

    return True


@task(name="media_init", queue="short_tasks")
def media_init(friendly_token):
    # run media init async
    try:
        media = Media.objects.get(friendly_token=friendly_token)
    except:
        logger.info("failed to get media with friendly_token %s" % friendly_token)
        return False
    media.media_init()

    return True


@task(name="refresh_media_storage_usage", queue="short_tasks")
def refresh_media_storage_usage_task(media_id):
    from .storage_usage import refresh_media_storage_usage

    try:
        refresh_media_storage_usage(media_id)
    except Exception:
        logger.warning("Failed to refresh storage usage for media %s", media_id, exc_info=True)
    return True


@task(name="check_running_states", queue="short_tasks")
def check_running_states():
    """Re-encode profiles whose worker died mid-encode.

    A running encode saves update_date as a heartbeat, so a row silent for
    RUNNING_STATE_STALE belongs to a dead worker. When a whole worker dies, the
    broker redelivers its message only after the visibility timeout, so without
    this the row stays 'running' for a day and holds one of its owner's
    MAX_USER_CONCURRENT_ENCODES slots.
    """
    stale_cutoff = timezone.now() - timedelta(seconds=settings.RUNNING_STATE_STALE)
    stale_pairs = (
        Encoding.objects.filter(status="running", update_date__lt=stale_cutoff)
        .order_by("update_date")
        .values_list("media_id", "profile_id")
    )
    stale_profile_ids_by_media = {}
    for media_id, profile_id in stale_pairs:
        stale_profile_ids_by_media.setdefault(media_id, set()).add(profile_id)

    processed = changed = failed = 0
    for media_id, profile_ids in stale_profile_ids_by_media.items():
        if changed + failed == STALE_ENCODING_MEDIA_PER_RUN:
            break
        processed += 1
        try:
            changed += _reencode_dead_profiles(media_id, profile_ids, stale_cutoff)
        except Exception as error:
            logger.exception("Could not re-encode stale profiles of media %s", media_id)
            capture_unexpected_exception(error)
            failed += 1

    return {
        "outcome": "failed" if failed else "succeeded",
        "reason_code": "item_errors" if failed else "none",
        "processed": processed,
        "changed": changed,
        "failed": failed,
    }


def _reencode_dead_profiles(media_id, profile_ids, stale_cutoff):
    """Replace the dead encodes of one media, and return whether any were replaced or retired.

    A profile is skipped while its chunk group is being merged, or while any of its
    encodes still has a heartbeat. A dead encode older than a published rendition of its
    profile is deleted without an encode in its place. Media.encode runs before the dead rows are deleted:
    if splitting a long media cannot be queued it raises and the rows stay for the next
    run; an unqueued plain encode is kept as a deferred row that the drain task sends.
    """
    media = Media.objects.get(pk=media_id)
    held_locks = []
    try:
        dead_profiles = []
        dead_encodings = []
        dead_encoding_ids = []
        for profile in EncodeProfile.objects.filter(id__in=profile_ids):
            lock_key = chunk_finalize_lock_key(media.id, profile.id)
            lock_token = uuid.uuid4().hex
            if not chunk_finalisation_cache.add(
                lock_key, lock_token, timeout=STALE_ENCODING_LOCK_SECONDS, raise_on_error=True
            ):
                continue
            held_locks.append((lock_key, lock_token))

            profile_encodings = Encoding.objects.filter(media=media, profile=profile)
            running = profile_encodings.filter(status="running")
            if running.filter(update_date__gte=stale_cutoff).exists():
                continue
            stale_encodings = list(running.filter(update_date__lt=stale_cutoff).select_related("profile"))
            if not stale_encodings:
                continue
            dead_encodings.extend(stale_encodings)
            # A forced encode that starts keeps a running sibling it cannot tell from a live one.
            # Once that encode published, the dead row it kept needs no replacement.
            replaced_by_a_newer_rendition = (
                not any(encoding.chunk for encoding in stale_encodings)
                and profile_encodings.filter(
                    status="success", chunk=False, add_date__gt=max(encoding.add_date for encoding in stale_encodings)
                ).exists()
            )
            if replaced_by_a_newer_rendition:
                dead_encoding_ids.extend(encoding.id for encoding in stale_encodings)
                continue
            # A chunk group cannot finish once one chunk is lost, so the whole profile is rebuilt
            chunk_ids = profile_encodings.filter(chunk=True).values_list("id", flat=True)
            dead_encoding_ids.extend({encoding.id for encoding in stale_encodings}.union(chunk_ids))
            dead_profiles.append(profile)

        if not dead_encodings:
            return False
        if dead_profiles:
            media.encode(profiles=dead_profiles)
            logger.info(
                "Re-encoding stale profiles %s for media %s",
                ", ".join(profile.name for profile in dead_profiles),
                media.friendly_token,
            )
        Encoding.objects.filter(id__in=dead_encoding_ids).delete()
        for encoding in dead_encodings:
            record_stale_encoding(encoding)
        return True
    finally:
        for lock_key, lock_token in held_locks:
            if chunk_finalisation_cache.get(lock_key) == lock_token:
                chunk_finalisation_cache.delete(lock_key)


@task(name="clear_sessions", queue="short_tasks")
def clear_sessions():
    try:
        from importlib import import_module

        from django.conf import settings

        engine = import_module(settings.SESSION_ENGINE)
        engine.SessionStore.clear_expired()
    except:
        return {"outcome": "failed", "reason_code": "cleanup_failed", "failed": 1}
    return {"outcome": "succeeded"}


def _claim_report_notification(user, session_key, media):
    """Return True when this report should email moderators.

    A viewer can withdraw a report and send it again, and each stored report
    would otherwise email every moderator. The claim outlives the withdrawal,
    so one viewer triggers one email per media per window.
    """
    reporter = f"user:{user.pk}" if user else f"session:{session_key}"
    key = f"report-notified:{media.friendly_token}:{reporter}"
    try:
        return report_notification_cache.add(
            key, 1, timeout=settings.REPORT_NOTIFICATION_WINDOW_SECONDS, raise_on_error=True
        )
    except Exception as error:
        # An unreachable cache must not hide a report from moderators.
        logger.warning("Report notification claim failed for media %s", media.friendly_token)
        capture_unexpected_exception(error)
        return True


@task(name="save_user_action", queue="short_tasks")
def save_user_action(user_or_session, friendly_token=None, action="watch", extra_info=None):
    if action not in VALID_USER_ACTIONS:
        return False

    try:
        media = Media.objects.get(friendly_token=friendly_token)
    except:
        return False

    user = user_or_session.get("user_id")
    session_key = user_or_session.get("user_session")
    remote_ip = user_or_session.get("remote_ip_addr")

    if user:
        try:
            user = User.objects.get(id=user)
        except:
            return False

    if (not user) and (not session_key):
        return False

    if not pre_save_action(
        media=media,
        user=user,
        session_key=session_key,
        action=action,
        remote_ip=remote_ip,
    ):
        return False

    if action == "watch":
        if user:
            MediaAction.objects.filter(user=user, media=media, action="watch").delete()
        else:
            MediaAction.objects.filter(session_key=session_key, media=media, action="watch").delete()
    ma = MediaAction(
        user=user,
        session_key=session_key,
        media=media,
        action=action,
        extra_info=extra_info,
        remote_ip=remote_ip,
    )
    try:
        with transaction.atomic():
            ma.save()
    except IntegrityError:
        # A racing request from the same Reporter already stored the Report.
        return False

    if action == "watch":
        Media.objects.filter(friendly_token=media.friendly_token).update(views=F("views") + 1)
    elif action == "report":
        recount_reported_times([media.pk])
        # Need to refresh to check the threshold
        media.refresh_from_db()
        if media.reported_times >= settings.REPORTED_TIMES_THRESHOLD:
            media.state = "private"
            media.save(update_fields=["state"])

        if _claim_report_notification(user, session_key, media):
            notify_users(
                friendly_token=media.friendly_token,
                action="media_reported",
                extra=extra_info,
            )
    elif action == "like":
        Media.objects.filter(friendly_token=media.friendly_token).update(likes=F("likes") + 1)
    elif action == "dislike":
        Media.objects.filter(friendly_token=media.friendly_token).update(dislikes=F("dislikes") + 1)

    # QuerySet.update() bypasses Django signals, so the post_save cache
    # invalidation handler never fires.  Invalidate explicitly so the next
    # API request returns fresh counters.
    invalidate_media_cache(media.friendly_token)

    return True


@task(name="get_list_of_popular_media", queue="long_tasks")
def get_list_of_popular_media():
    # calculate and return the top 50 popular media, based on two rules
    # X = the top 25 videos that have the most views during the last week
    # Y = the most recent 25 videos that have been liked over the last 6 months

    valid_media_x = {}
    valid_media_y = {}
    basic_query = Q(state="public", is_reviewed=True, encoding_status="success")
    media_x = Media.objects.filter(basic_query).values("friendly_token")

    period_x = datetime.now() - timedelta(days=7)
    period_y = datetime.now() - timedelta(days=30 * 6)

    for media in media_x:
        ft = media["friendly_token"]
        num = MediaAction.objects.filter(action_date__gte=period_x, action="watch", media__friendly_token=ft).count()
        if num:
            valid_media_x[ft] = num
        num = MediaAction.objects.filter(action_date__gte=period_y, action="like", media__friendly_token=ft).count()
        if num:
            valid_media_y[ft] = num

    x = sorted(valid_media_x.items(), key=lambda kv: kv[1], reverse=True)[:25]
    y = sorted(valid_media_y.items(), key=lambda kv: kv[1], reverse=True)[:25]

    media_ids = [a[0] for a in x]
    media_ids.extend([a[0] for a in y])
    media_ids = list(set(media_ids))
    popular_media_cache.set("popular_media_ids", media_ids, 60 * 60 * 12)
    logger.info("saved popular media ids")

    return media_ids


@task(name="update_listings_thumbnails", queue="long_tasks")
def update_listings_thumbnails():
    """
    Updates thumbnails and media counts for categories, tags, topics, languages, and countries.
    Runs periodically to keep listings fresh.
    """
    from .lists import video_countries
    from .models import Language

    total_changed = 0
    # Categories
    used_media = []
    saved = 0
    qs = Category.objects.filter().order_by("-media_count")
    for object in qs:
        media = (
            Media.objects.exclude(friendly_token__in=used_media)
            .filter(category=object, state="public", is_reviewed=True)
            .order_by("-views")
            .first()
        )
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
    logger.info(f"updated {saved} categories")
    total_changed += saved

    # Tags
    used_media = []
    saved = 0
    qs = Tag.objects.filter().order_by("-media_count")
    for object in qs:
        media = (
            Media.objects.exclude(friendly_token__in=used_media)
            .filter(tags=object, state="public", is_reviewed=True)
            .order_by("-views")
            .first()
        )
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
    logger.info(f"updated {saved} tags")
    total_changed += saved

    # Topics
    used_media = []
    saved = 0
    qs = Topic.objects.filter().order_by("title")
    for object in qs:
        media = (
            Media.objects.exclude(friendly_token__in=used_media)
            .filter(topics=object, state="public", is_reviewed=True)
            .order_by("-views")
            .first()
        )
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
    logger.info(f"updated {saved} topics")
    total_changed += saved

    # Language
    used_media = []
    saved = 0
    updated_counts = 0
    # Get language code mapping from Language model
    language_code_dict = dict(
        Language.objects.exclude(code__in=["automatic", "automatic-translation"]).values_list("title", "code")
    )

    qs = MediaLanguage.objects.filter().order_by("-media_count")
    for object in qs:
        # Update media count
        object.update_language_media()
        updated_counts += 1

        # Update thumbnail
        language_code = language_code_dict.get(object.title)
        if not language_code:
            continue
        media = (
            Media.objects.exclude(friendly_token__in=used_media)
            .filter(media_language=language_code, state="public", is_reviewed=True)
            .order_by("-views")
            .first()
        )
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
    logger.info(f"updated {saved} language thumbnails and {updated_counts} language counts")
    total_changed += saved + updated_counts

    # Country
    used_media = []
    saved = 0
    updated_counts = 0
    # Get country code mapping from lists
    video_countries_dict = {value: key for (key, value) in video_countries}
    qs = MediaCountry.objects.filter().order_by("-media_count")
    for object in qs:
        # Update media count
        object.update_country_media()
        updated_counts += 1

        # Update thumbnail
        country_code = video_countries_dict.get(object.title)
        if not country_code:
            continue
        media = (
            Media.objects.exclude(friendly_token__in=used_media)
            .filter(media_country=country_code, state="public", is_reviewed=True)
            .order_by("-views")
            .first()
        )
        if media:
            object.listings_thumbnail = media.thumbnail_url
            object.save(update_fields=["listings_thumbnail"])
            used_media.append(media.friendly_token)
            saved += 1
    logger.info(f"updated {saved} country thumbnails and {updated_counts} country counts")
    total_changed += saved + updated_counts

    return {"outcome": "succeeded", "processed": total_changed, "changed": total_changed}


@task(name="sum_two_numbers_two", queue="long_tasks")
def add_two(x, y):
    return x + y


@task_revoked.connect
def task_revoked_handler(sender=None, request=None, **kwargs):
    """Handle revoked encoding tasks.

    When an encode_media task is revoked, kill its ffmpeg subprocess
    and delete the Encoding object. The temp_file must be read
    BEFORE deleting the Encoding record.
    """
    try:
        if not request:
            return True
        uid = request.id
        if not uid:
            return True

        try:
            encoding = Encoding.objects.get(task_id=uid)
        except Encoding.DoesNotExist:
            logger.info(f"No Encoding found for revoked task {uid}")
            return True

        # Read temp_file BEFORE deleting the encoding
        temp_file = encoding.temp_file
        encoding.delete()
        logger.info(f"Deleted Encoding object for revoked task {uid}")

        if temp_file:
            kill_ffmpeg_process(temp_file)

    except Exception as e:
        logger.error(f"Error handling revoked task: {e}")

    return True


@worker_shutting_down.connect
def worker_shutdown_handler(sender=None, **kwargs):
    """Kill the ffmpeg processes in this worker's session when it shuts down.

    Fires once in the main process (not per-fork). Each worker runs in its
    own session: systemd starts every unit with setsid(), and
    `celery worker --detach` calls it. ffmpeg keeps that session after its
    prefork child dies and init adopts it, so orphans are found too, while
    other workers' encoders run in other sessions and keep running.

    Processes match by executable name, not command line, because the
    worker's own argv can contain "ffmpeg" (`-n long@ffmpeg-node`).

    A task that is still preparing when shutdown begins starts its ffmpeg
    later, and the warm shutdown waits for that task. A daemon thread keeps
    stopping such encoders until the worker exits, so the task can retry
    before systemd's stop timeout kills it with its message already acked.
    Celery runs this handler again on a second SIGTERM; one thread is enough.
    """
    global _shutdown_sweep_started
    worker_session = os.getsid(0)
    owned = _session_encoders()
    logger.info(f"Worker shutting down, stopping {len(owned)} ffmpeg processes in session {worker_session}")
    for pid in owned:
        _graceful_kill(pid, label="(worker shutdown)")
    if not _shutdown_sweep_started:
        _shutdown_sweep_started = True
        threading.Thread(target=_stop_encoders_until_exit, name="ffmpeg-shutdown-sweep", daemon=True).start()


_shutdown_sweep_started = False
SHUTDOWN_SWEEP_INTERVAL_SECONDS = 0.5


def _stop_encoders_until_exit():
    while True:
        time.sleep(SHUTDOWN_SWEEP_INTERVAL_SECONDS)
        for pid in _session_encoders():
            logger.info(f"Worker shutting down, stopping ffmpeg {pid} started after shutdown began")
            _graceful_kill(pid, label="(worker shutdown)")


def _session_encoders():
    """PIDs of the ffmpeg processes in this worker's session."""
    worker_pid = os.getpid()
    worker_session = os.getsid(0)
    encoder_name = os.path.basename(settings.FFMPEG_COMMAND)
    candidates = subprocess.run(["pgrep", "-x", encoder_name], capture_output=True, text=True).stdout.split()
    owned = []
    for pid in candidates:
        if int(pid) == worker_pid:
            continue
        try:
            if os.getsid(int(pid)) == worker_session:
                owned.append(pid)
        except ProcessLookupError, PermissionError:
            continue
    return owned


def _graceful_kill(pid, label=""):
    """Send SIGTERM first, then SIGKILL if the process doesn't exit.

    Gives ffmpeg up to 3 seconds to flush output and clean up temp files
    before escalating to SIGKILL.
    """
    import signal

    pid_int = int(pid)
    try:
        os.kill(pid_int, signal.SIGTERM)
    except ProcessLookupError:
        return  # already gone
    except Exception as e:
        logger.error(f"Error sending SIGTERM to {pid} {label}: {e}")
        return

    # Wait up to 3 seconds for graceful exit
    for _ in range(6):
        time.sleep(0.5)
        try:
            os.kill(pid_int, 0)  # check if still alive
        except ProcessLookupError:
            logger.info(f"ffmpeg process {pid} exited after SIGTERM {label}")
            return
        except Exception:
            return  # permissions error or similar, stop polling

    # Still alive — escalate to SIGKILL
    try:
        os.kill(pid_int, signal.SIGKILL)
        logger.info(f"Sent SIGKILL to ffmpeg process {pid} {label}")
    except ProcessLookupError:
        pass  # exited between check and kill
    except Exception as e:
        logger.error(f"Error sending SIGKILL to {pid} {label}: {e}")


def kill_ffmpeg_process(filepath):
    """Kill all ffmpeg processes matching the given filepath.

    Sends SIGTERM first, then SIGKILL after a short timeout.
    pgrep can return multiple PIDs (one per line), so we split
    and kill each individually.
    """
    if not filepath:
        return None
    try:
        result = subprocess.run(
            ["pgrep", "-f", f"ffmpeg.*{re.escape(filepath)}"],
            capture_output=True,
        )
        output = result.stdout.decode("utf-8").strip()
        if not output:
            return None
        pids = output.split("\n")
        for pid in pids:
            pid = pid.strip()
            if pid:
                _graceful_kill(pid, label=f"for {filepath}")
        return result
    except Exception as e:
        logger.error(f"Error finding ffmpeg processes for {filepath}: {e}")
    return None


# TODO LIST
# 1 chunks are deleted from original server when file is fully encoded.
# however need to enter this logic in cases of fail as well
# 2 script to delete chunks in fail status
# (and check for their encdings, and delete them as well, along with
# all chunks)
# 3 beat task, remove chunks


@task(name="purge_playback_summaries", queue="short_tasks")
def purge_playback_summaries():
    from files.management.commands.purge_playback_summaries import twelve_month_cutoff
    from files.models import DailySegmentMetric, PlaybackSummary

    cutoff = twelve_month_cutoff(timezone.now())
    snapshots, _ = PlaybackSummary.objects.filter(started_at__lt=cutoff).delete()
    segments, _ = DailySegmentMetric.objects.filter(day__lt=cutoff.date()).delete()
    return {"outcome": "succeeded", "processed": snapshots + segments, "changed": snapshots + segments}


@task(name="cleanup_orphaned_uploads", queue="short_tasks")
def cleanup_orphaned_uploads():
    """
    Periodic task to clean up orphaned upload files.

    Cleans up:
    1. Incomplete chunks from cancelled uploads in CHUNKS_DIR
    2. Complete temp files from uploads that were never saved in UPLOAD_DIR
    3. Upload sessions (uploader.UploadSession) and the chunks they still hold

    Files, directories and sessions older than ORPHANED_UPLOAD_CLEANUP_HOURS are removed.
    """
    logger = get_task_logger(__name__)

    # Configurable: How old (in hours) before considering files orphaned
    cleanup_age_hours = getattr(settings, "ORPHANED_UPLOAD_CLEANUP_HOURS", 24)
    cleanup_age_seconds = cleanup_age_hours * 3600
    current_time = time.time()

    chunks_cleaned = 0
    uploads_cleaned = 0
    errors = []

    # Clean up CHUNKS_DIR (incomplete/cancelled uploads)
    chunks_dir = os.path.join(settings.MEDIA_ROOT, settings.CHUNKS_DIR)
    if os.path.exists(chunks_dir):
        try:
            for uuid_dir in os.listdir(chunks_dir):
                dir_path = os.path.join(chunks_dir, uuid_dir)

                # Only process directories
                if not os.path.isdir(dir_path):
                    continue

                # Check if directory is old enough to be considered orphaned
                try:
                    dir_mtime = os.path.getmtime(dir_path)
                    if (current_time - dir_mtime) > cleanup_age_seconds:
                        logger.info(f"Removing orphaned chunks directory: {uuid_dir}")
                        shutil.rmtree(dir_path)
                        chunks_cleaned += 1
                except Exception as e:
                    error_msg = f"Error removing chunks directory {uuid_dir}: {e}"
                    logger.error(error_msg)
                    errors.append(error_msg)
        except Exception as e:
            error_msg = f"Error listing chunks directory: {e}"
            logger.error(error_msg)
            errors.append(error_msg)

    # Clean up UPLOAD_DIR (completed but unsaved uploads)
    upload_dir = os.path.join(settings.MEDIA_ROOT, settings.UPLOAD_DIR)
    if os.path.exists(upload_dir):
        try:
            for uuid_dir in os.listdir(upload_dir):
                dir_path = os.path.join(upload_dir, uuid_dir)

                # Only process directories
                if not os.path.isdir(dir_path):
                    continue

                # Check if directory is old enough to be considered orphaned
                try:
                    dir_mtime = os.path.getmtime(dir_path)
                    if (current_time - dir_mtime) > cleanup_age_seconds:
                        logger.info(f"Removing orphaned upload directory: {uuid_dir}")
                        shutil.rmtree(dir_path)
                        uploads_cleaned += 1
                except Exception as e:
                    error_msg = f"Error removing upload directory {uuid_dir}: {e}"
                    logger.error(error_msg)
                    errors.append(error_msg)
        except Exception as e:
            error_msg = f"Error listing upload directory: {e}"
            logger.error(error_msg)
            errors.append(error_msg)

    # Upload sessions past the same retention can no longer resume or answer a repeated completion
    from uploader.sessions import delete_stale_sessions

    sessions_deleted = 0
    try:
        sessions_deleted = delete_stale_sessions()
    except Exception as e:
        error_msg = f"Error deleting stale upload sessions: {e}"
        logger.error(error_msg)
        errors.append(error_msg)

    cleaned = chunks_cleaned + uploads_cleaned + sessions_deleted
    result = {
        "chunks_cleaned": chunks_cleaned,
        "uploads_cleaned": uploads_cleaned,
        "sessions_deleted": sessions_deleted,
        "errors": errors,
        "outcome": "failed" if errors else "succeeded",
        "reason_code": "item_errors" if errors else "none",
        "processed": cleaned + len(errors),
        "changed": cleaned,
        "failed": len(errors),
    }

    logger.info(f"Cleanup completed: {chunks_cleaned} chunk dirs, {uploads_cleaned} upload dirs removed")

    return result


@task(name="cleanup_orphaned_draft_media", queue="short_tasks")
def cleanup_orphaned_draft_media():
    """Delete stale media rows whose upload completed but metadata was never saved."""
    cleanup_age_hours = getattr(settings, "ORPHANED_DRAFT_CLEANUP_HOURS", 168)
    cutoff = timezone.now() - timedelta(hours=cleanup_age_hours)

    # Cap rows deleted per run so an upstream bug that mass-creates unsaved rows
    # can't make one daily run exceed the short_tasks soft time limit mid-sweep
    # (each delete fires the post_delete file/HLS cascade). The next run drains
    # the remainder.
    batch_size = getattr(settings, "ORPHANED_DRAFT_CLEANUP_BATCH_SIZE", 2000)
    # Oldest first (overriding Media.Meta.ordering of -add_date) so a backlog
    # larger than one batch drains from the tail instead of starving the oldest
    # orphans across runs.
    orphaned_media = Media.objects.filter(metadata_saved_at__isnull=True, add_date__lt=cutoff).order_by("add_date")[
        :batch_size
    ]
    deleted = 0
    errors = []

    for media in orphaned_media.iterator():
        token = media.friendly_token
        try:
            media.delete()
            deleted += 1
        except Exception as exc:
            error_msg = f"Failed to delete orphaned draft media {token}: {exc}"
            logger.error(error_msg, exc_info=True)
            capture_unexpected_exception(exc)
            errors.append(error_msg)

    logger.info("cleanup_orphaned_draft_media removed %s orphaned media rows", deleted)
    return {
        "drafts_deleted": deleted,
        "errors": errors,
        "outcome": "failed" if errors else "succeeded",
        "reason_code": "item_errors" if errors else "none",
        "processed": deleted + len(errors),
        "changed": deleted,
        "failed": len(errors),
    }


@task(name="subscribe_user", queue="short_tasks")
def subscribe_user(email, name, country=None):
    """
    Subscribe user to Cinemata newsletter via WordPress Newsletter Plugin API

    Args:
        email: User's email address
        name: User's name/username
        country: User's country code (optional, for tracking)

    Returns:
        bool: True if subscription successful, False otherwise
    """
    api_url = getattr(settings, "NEWSLETTER_API_URL", None)

    if not api_url:
        logger.warning("Newsletter subscription skipped for %s: NEWSLETTER_API_URL not configured", mask_email(email))
        return False

    # Build subscriber data for WordPress Newsletter Plugin /subscribe endpoint
    subscriber_data = {
        "email": email,
        "name": name,
        "lists": getattr(settings, "NEWSLETTER_LIST_IDS", [2]),
        "attribute004": country if country else "",
        "send_emails": True,  # Trigger confirmation email
    }

    headers = {
        "Content-Type": "application/json",
    }

    try:
        response = requests.post(api_url, json=subscriber_data, headers=headers, timeout=10)

        if response.status_code == 200:
            try:
                response_data = response.json()
            except json.JSONDecodeError, ValueError:
                logger.error(
                    f"Newsletter subscription for {mask_email(email)}: failed to parse JSON response. "
                    f"Response content: {response.text[:200]}"
                )
                return False
            # Check if this was a new subscription or existing
            if response_data.get("_new"):
                logger.info(f"Newsletter subscription successful for {mask_email(email)} (Country: {country})")
            else:
                logger.info(f"Newsletter subscriber already exists: {mask_email(email)}")
            return True
        else:
            logger.warning(
                f"Newsletter subscription failed for {mask_email(email)}. "
                f"Status: {response.status_code}, Response: {response.text[:200]}"
            )
            return False

    except requests.exceptions.Timeout:
        logger.exception("Newsletter subscription timeout for %s", mask_email(email))
        return False
    except requests.exceptions.RequestException:
        logger.exception("Newsletter subscription error for %s", mask_email(email))
        return False


@task(name="dispatch_deferred_encodings", queue="short_tasks")
def dispatch_deferred_encodings():
    """Dispatch encoding tasks that were deferred by rate limiting.

    Picks up Encoding rows with status='pending' and task_dispatched=False,
    checks global and per-user limits, and dispatches if capacity is available.

    Uses a singleton cache lock so only one worker executes the drain at a time.
    """
    lock_key = "dispatch_deferred_encodings_lock"
    lock_timeout = getattr(settings, "ENCODING_DRAIN_LOCK_TIMEOUT", 120)

    if not scheduled_task_lock_cache.add(lock_key, "locked", lock_timeout):
        logger.debug("Drain task skipped: another worker holds the lock")
        return {"outcome": "skipped", "reason_code": "lock_held"}

    try:
        dispatched = _dispatch_deferred_encodings_inner()
        return {"outcome": "succeeded", "processed": dispatched, "changed": dispatched}
    finally:
        scheduled_task_lock_cache.delete(lock_key)


def _fail_unmergeable_chunk_group(chunk):
    try:
        chunk.status = "fail"
        chunk.save(update_fields=["status"])
        chunk.media.post_encode_actions()
    except Exception as error:
        logger.exception("Could not fail chunk group of encoding %s after its merge was rejected", chunk.id)
        capture_unexpected_exception(error)


@task(name="recover_stalled_chunk_groups", queue="long_tasks", soft_time_limit=settings.CELERY_SOFT_TIME_LIMIT)
def recover_stalled_chunk_groups():
    """Merge chunk groups whose finaliser died mid-merge.

    A killed worker's task is not redelivered, so nothing else would call the merge again.
    The dead worker's claim blocks this until it expires, and a live merge keeps its group.
    It also removes the work directories that killed merges left behind, and fails a group whose
    merge is rejected for its chunk files instead of retrying it.
    """
    removed_work_dirs = remove_stale_chunk_merge_dirs()
    if removed_work_dirs:
        logger.info("Removed %s stale chunk merge directories", removed_work_dirs)
    groups = chunk_groups_awaiting_merge()
    merged = failed = 0
    for chunk in groups:
        try:
            merged += finalize_chunk_group(chunk, list(json.loads(chunk.chunks_info)))
        except SoftTimeLimitExceeded:
            raise
        except ChunkMergeError as error:
            failed += 1
            # A retryable rejection waits for the next run inside the recovery window. Any other
            # would only repeat, so fail the group as EncodingTask.on_failure does in the encode task.
            if not error.retryable:
                _fail_unmergeable_chunk_group(chunk)
        except Exception:
            # finalize_chunk_group logged the cause, and the next run retries inside the recovery window.
            failed += 1
    return {
        "outcome": "failed" if failed else "succeeded",
        "reason_code": "item_errors" if failed else "none",
        "processed": len(groups),
        "changed": merged,
        "failed": failed,
    }


@task(name="apply_visibility_schedules", queue="short_tasks")
def apply_visibility_schedules():
    """Apply scheduled media visibility windows.

    Uses a singleton cache lock so only one worker updates visibility at a time.
    The lock value is a unique token so the finally block only deletes the lock
    this invocation set, not one a newer worker may have already claimed.
    """
    import uuid

    lock_key = "apply_visibility_schedules_lock"
    lock_timeout = getattr(settings, "VISIBILITY_SCHEDULE_LOCK_TIMEOUT", 120)
    lock_token = str(uuid.uuid4())

    if not scheduled_task_lock_cache.add(lock_key, lock_token, lock_timeout):
        logger.debug("Visibility schedule task skipped: another worker holds the lock")
        return {"outcome": "skipped", "reason_code": "lock_held"}

    try:
        changed, failed = _apply_visibility_schedules_inner()
        return {
            "outcome": "failed" if failed else "succeeded",
            "reason_code": "item_errors" if failed else "none",
            "processed": changed + failed,
            "changed": changed,
            "failed": failed,
        }
    finally:
        # Only release the lock if we still own it — guards against a slow run
        # where the TTL expired and a new worker already claimed the key.
        if scheduled_task_lock_cache.get(lock_key) == lock_token:
            scheduled_task_lock_cache.delete(lock_key)


def _apply_visibility_schedules_inner():
    now = timezone.now()
    # Load full rows (no .only()): the candidate set is small (only scheduled
    # media), and each row is saved. Media.save() and the track_featured_change
    # pre_save signal read many columns, and a deferred column costs its own
    # query when read.
    scheduled_media = Media.objects.filter(
        Q(visibility_start_date__isnull=False) | Q(visibility_expires_at__isnull=False)
    ).order_by("id")

    transition_count = 0
    failure_count = 0
    # Collect tokens that transition to public so we can notify after all row
    # locks are released — notify_users() sends email synchronously and must
    # not run while a DB row lock and transaction are still open.
    tokens_to_notify = []
    # Windows that closed this run: (token, expires_at, new state). The expiry is
    # captured here because the settled branch below clears it.
    ended_windows = []

    for media in scheduled_media.iterator():
        try:
            went_public = False
            window_ended = None
            with transaction.atomic():
                # Re-fetch under a row lock so a concurrent user edit that arrived
                # between the queryset evaluation and this point isn't overwritten.
                try:
                    media = Media.objects.select_for_update().get(pk=media.pk)
                except Media.DoesNotExist:
                    continue

                expected = media.expected_visibility_state(now)
                # Once a schedule has fully settled (past expiry and now in the
                # after-expiry state) clear the datetime fields so this row no
                # longer appears in future scans and accumulates unnecessary locks.
                # This holds even when the state already matches: saving the edit
                # form after the end date applies the after-expiry state itself.
                settled = bool(
                    media.visibility_expires_at
                    and now >= media.visibility_expires_at
                    and expected == (media.visibility_after_expiry or "private")
                )
                if media.state == expected and not settled:
                    continue

                update_fields = []
                if media.state != expected:
                    logger.info(
                        "Applying visibility schedule for media %s: %s -> %s",
                        media.friendly_token,
                        media.state,
                        expected,
                    )
                    went_public = expected == "public"
                    media.state = expected
                    update_fields.append("state")
                # Keep Media.save() from interpreting this state-only transition as a
                # thumbnail-time edit and dispatching encoding work.
                media._Media__original_thumbnail_time = media.thumbnail_time

                if settled:
                    window_ended = (media.friendly_token, media.visibility_expires_at, expected)
                    media.visibility_start_date = None
                    media.visibility_expires_at = None
                    media.visibility_after_expiry = None
                    media.visibility_window_state = None
                    update_fields += [
                        "visibility_start_date",
                        "visibility_expires_at",
                        "visibility_after_expiry",
                        "visibility_window_state",
                    ]

                media.save(update_fields=update_fields)

            transition_count += 1
            if went_public:
                tokens_to_notify.append(media.friendly_token)
            if window_ended:
                ended_windows.append(window_ended)
        except Exception as error:
            failure_count += 1
            logger.exception("Failed to apply visibility schedule for media %s", getattr(media, "pk", "unknown"))
            capture_unexpected_exception(error)

    # Send publish notifications after all row locks are released so SMTP
    # round-trips don't hold the DB transaction open.
    for token in tokens_to_notify:
        try:
            notify_users(friendly_token=token, action="media_published")
        except Exception as error:
            failure_count += 1
            logger.exception("Failed to send publish notification for media %s", token)
            capture_unexpected_exception(error)

    for token, expires_at, state in ended_windows:
        try:
            notify_users(
                friendly_token=token,
                action="media_visibility_ended",
                extra={"expires_at": expires_at, "state": state},
            )
        except Exception as error:
            failure_count += 1
            logger.exception("Failed to send visibility-ended notification for media %s", token)
            capture_unexpected_exception(error)

    if transition_count:
        logger.info("Applied %d visibility schedule transitions", transition_count)
    return transition_count, failure_count


def _dispatch_deferred_encodings_inner():
    from .models import Encoding

    active_statuses = ["pending", "running"]
    deferred = (
        Encoding.objects.filter(status="pending", task_dispatched=False)
        .select_related("media", "media__user", "profile")
        .order_by("add_date")
    )

    if not deferred.exists():
        return 0

    dispatched_count = 0
    for encoding in deferred:
        # Only count dispatched encodings (not deferred ones waiting in queue)
        active = Encoding.objects.filter(
            status__in=active_statuses,
            task_dispatched=True,
        )

        # Re-check global limit
        global_count = active.count()
        if global_count >= settings.MAX_ENCODING_QUEUE_DEPTH:
            logger.info(
                "Drain task stopping: global queue depth %d reached limit %d",
                global_count,
                settings.MAX_ENCODING_QUEUE_DEPTH,
            )
            break

        # Re-check per-user limit
        user_count = active.filter(media__user=encoding.media.user).count()
        if user_count >= settings.MAX_USER_CONCURRENT_ENCODES:
            logger.debug(
                "Drain task skipping encoding %d: user %s at limit (%d/%d)",
                encoding.id,
                encoding.media.user,
                user_count,
                settings.MAX_USER_CONCURRENT_ENCODES,
            )
            continue

        # Atomically claim the row before dispatching to prevent duplicate dispatch
        task_id = str(uuid.uuid4())
        claimed = Encoding.objects.filter(id=encoding.id, task_dispatched=False).update(
            task_dispatched=True, task_id=task_id, update_date=timezone.now()
        )
        if not claimed:
            continue

        enc_url = settings.SSL_FRONTEND_HOST + encoding.get_absolute_url()
        task_kwargs = {"force": True}
        if encoding.chunk and encoding.chunk_file_path:
            task_kwargs["chunk"] = True
            task_kwargs["chunk_file_path"] = encoding.chunk_file_path
        try:
            encode_media.apply_async(
                args=[encoding.media.friendly_token, encoding.profile.id, encoding.id, enc_url],
                kwargs=task_kwargs,
                task_id=task_id,
                priority=encode_priority(encoding.profile),
                headers=inject_trace_headers({"enqueued_at": time.time()}),
            )
        except Exception as error:
            logger.exception(
                "Drain task failed to dispatch encoding %d for %s, rolling back claim",
                encoding.id,
                encoding.media.friendly_token,
            )
            capture_unexpected_exception(error)
            # The send can raise after the message left, so only a row this dispatch still owns goes back
            Encoding.objects.filter(id=encoding.id, status="pending", task_id=task_id).update(
                task_dispatched=False, task_id=""
            )
            continue
        dispatched_count += 1

    if dispatched_count:
        logger.info("Drain task dispatched %d deferred encodings", dispatched_count)
    return dispatched_count
