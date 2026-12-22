"""Encoding tasks: chunking, encoding, sprites, stale-encoding recovery, and the worker's ffmpeg cleanup."""

import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import timedelta

import django.db
from celery import Task
from celery import shared_task as task
from celery.exceptions import SoftTimeLimitExceeded
from celery.signals import task_revoked, worker_shutting_down
from celery.utils.log import get_task_logger
from django.conf import settings
from django.core.files import File
from django.db import transaction
from django.utils import timezone

from cms.error_tracking import capture_unexpected_exception
from cms.observability import inject_trace_headers, media_reference, start_span

from ..backends import FFmpegBackend
from ..exceptions import VideoEncodingError
from ..helpers import (
    calculate_seconds,
    create_temp_file,
    get_file_name,
    get_file_type,
    get_media_stream_maps,
    media_file_info,
    produce_ffmpeg_commands,
    produce_friendly_token,
    rm_file,
    run_command,
)
from ..metrics import observe_media_pipeline, record_stale_encoding
from ..models import (
    ChunkMergeError,
    EncodeProfile,
    Encoding,
    Media,
    _retire_superseded_encodings,
    chunk_finalisation_cache,
    chunk_finalize_lock_key,
    chunk_groups_awaiting_merge,
    encode_priority,
    finalize_chunk_group,
    remove_stale_chunk_merge_dirs,
    schedule_chunk_file_cleanup,
)
from ..sprites import generate_sprite_for_media
from .shared import scheduled_task_lock_cache

logger = get_task_logger("files.tasks")


# Each re-encoded media may start a full split of its source, so one run of
# check_running_states replaces at most this many and leaves the rest for later runs.
STALE_ENCODING_MEDIA_PER_RUN = 10
# Outlives one media's recovery so a merge cannot start on a group being rebuilt.
STALE_ENCODING_LOCK_SECONDS = 300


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


class EncodingTask(Task):
    def on_failure(self, exc, task_id, args, kwargs, einfo):
        # mainly used to run some post failure steps
        # we get here if a task is revoked
        try:
            if hasattr(self, "encoding"):
                self.encoding.status = "fail"
                self.encoding.save(update_fields=["status"])
                kill_ffmpeg_process(self.encoding.temp_file)
                if hasattr(self.encoding, "media"):
                    self.encoding.media.post_encode_actions()
        except Exception as e:
            logger.error(f"Error in EncodingTask.on_failure for task {task_id}: {e}")
        return False


@task(
    name="encode_media",
    base=EncodingTask,
    bind=True,
    queue="long_tasks",
    soft_time_limit=settings.CELERY_SOFT_TIME_LIMIT,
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

    # Track queue wait time for monitoring
    enqueued_at = (self.request.headers or {}).get("enqueued_at")
    if enqueued_at:
        from ..metrics import ENCODING_QUEUE_WAIT_SECONDS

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
        else:
            try:
                encoding = Encoding.objects.get(id=encoding_id)
                encoding.status = "running"
                Encoding.objects.filter(
                    media=media,
                    profile=profile,
                    chunk=True,
                    chunk_file_path=chunk_file_path,
                ).exclude(id=encoding_id).delete()
            except Encoding.DoesNotExist:
                logger.info("Chunk encoding %s no longer exists; skipping task", encoding_id)
                return False
    else:
        if Encoding.objects.filter(media=media, profile=profile).count() > 1 and force is False:
            Encoding.objects.filter(id=encoding_id).delete()
            record_encoding_failure("duplicate encoding")
            return False
        else:
            try:
                encoding = Encoding.objects.get(id=encoding_id)
                encoding.status = "running"
                replaced = Encoding.objects.filter(media=media, profile=profile).exclude(id=encoding_id)
                if profile.extension != "gif":
                    # Keep the playable rendition until this encode succeeds, so the media stays Listed meanwhile.
                    replaced = replaced.exclude(status="success")
                replaced.delete()
            except Encoding.DoesNotExist:
                encoding = Encoding(media=media, profile=profile, status="running")

    if task_id:
        encoding.task_id = task_id
    encoding.worker = "localhost"
    encoding.retries = self.request.retries
    encoding.save()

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
            with open(tf, "rb") as f:
                myfile = File(f)
                encoding.status = "success"
                encoding.media_file.save(content=myfile, name=tf)
                rm_file(tf)
                record_encoding_outcome(True)
                return True
        rm_file(tf)
        encoding.logs = ret.get("error", "")
        encoding.status = "fail"
        encoding.save(update_fields=["status", "logs"])
        record_encoding_failure("preview did not produce an image")
        return False
    original_media_path = chunk_file_path if chunk else media.media_file.path

    if not media.duration:
        encoding.status = "fail"
        encoding.save(update_fields=["status"])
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
            encoding.save(update_fields=["status"])
            record_encoding_failure("no FFmpeg commands for this profile")
            return False

        encoding.temp_file = tf
        encoding.commands = str(ffmpeg_commands)

        encoding.save(update_fields=["temp_file", "commands", "task_id"])

        # binding these, so they are available on on_failure
        self.encoding = encoding
        self.media = media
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
                                        try:
                                            encoding.save(update_fields=["progress", "update_date"])
                                            logger.info(f"Saved {round(percent, 2)}% (iteration {n_times})")
                                        except Exception as e:
                                            logger.warning(f"Failed to save encoding progress: {e}")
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
                                try:
                                    encoding.save(update_fields=["update_date"])
                                    logger.info(
                                        "Processing iteration {}, no duration parsed. Output sample: {}".format(
                                            n_times, output[:100] if output else "No output"
                                        )
                                    )
                                except Exception as e:
                                    logger.warning(f"Failed to save encoding heartbeat: {e}")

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
                    encoding.save(update_fields=["status", "logs"])
                    record_encoding_failure("FFmpeg did not finish after its retry")
                    raise self.retry(exc=e, countdown=5, max_retries=1)

        encoding.logs = output
        encoding.progress = 100

        # Check media still exists before final save
        if not _check_media_exists_or_cleanup(media.pk, encoding.id, "final_save"):
            record_encoding_failure("media deleted during encoding")
            return False

        success = False
        encoding.status = "fail"
        update_fields = ["status", "logs", "progress", "total_run_time", "update_date"]
        if os.path.exists(tf) and os.path.getsize(tf) != 0:
            ret = media_file_info(tf)
            if ret.get("is_video") or ret.get("is_audio"):
                encoding.status = "success"
                success = True

                with open(tf, "rb") as f:
                    myfile = File(f)
                    output_name = f"{get_file_name(original_media_path)}.{profile.extension}"
                    encoding.media_file.save(content=myfile, name=output_name, save=False)
                encoding.total_run_time = max(  # pyright: ignore[reportAttributeAccessIssue]
                    0,
                    int((timezone.now() - encoding.add_date).total_seconds()),  # pyright: ignore[reportOperatorIssue]
                )
                update_fields.extend(["media_file", "filename", "size"])

        try:
            encoding.save(update_fields=update_fields)
        except (Encoding.DoesNotExist, django.db.DatabaseError) as e:
            stored = Encoding.objects.filter(pk=encoding_id)  # pyright: ignore[reportAttributeAccessIssue]
            stored_status = stored.values_list("status", flat=True).first()
            if stored_status != encoding.status:
                record_encoding_failure(f"could not save the final encoding state: {e}")
                if success:
                    # No row names this file, so nothing else removes it.
                    encoding.media_file.delete(save=False)  # pyright: ignore[reportAttributeAccessIssue]
                if stored_status is None:
                    return False  # deleted with its media
                raise  # on_failure marks the encoding failed
            logger.warning(f"Encoding {encoding_id} is saved, but a step that runs after the save failed: {e}")
        if success and not chunk:
            _retire_superseded_encodings(encoding)

        record_encoding_outcome(success)
        return success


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


@task(name="check_running_states", queue="short_tasks")
def check_running_states():
    """Re-encode profiles whose worker died mid-encode.

    A running encode saves update_date as a heartbeat, so a row silent for
    RUNNING_STATE_STALE belongs to a dead worker. Celery acks early and does not
    redeliver the task, so without this the row stays 'running' and holds one of
    its owner's MAX_USER_CONCURRENT_ENCODES slots for good.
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
    """Replace the dead encodes of one media, and return whether any were replaced.

    A profile is skipped while its chunk group is being merged, or while any of its
    encodes still has a heartbeat. Media.encode runs before the dead rows are deleted:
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
            # A chunk group cannot finish once one chunk is lost, so the whole profile is rebuilt
            chunk_ids = profile_encodings.filter(chunk=True).values_list("id", flat=True)
            dead_encoding_ids.extend({encoding.id for encoding in stale_encodings}.union(chunk_ids))
            dead_profiles.append(profile)

        if not dead_profiles:
            return False
        media.encode(profiles=dead_profiles)
        Encoding.objects.filter(id__in=dead_encoding_ids).delete()
        for encoding in dead_encodings:
            record_stale_encoding(encoding)
        logger.info(
            "Re-encoding stale profiles %s for media %s",
            ", ".join(profile.name for profile in dead_profiles),
            media.friendly_token,
        )
        return True
    finally:
        for lock_key, lock_token in held_locks:
            if chunk_finalisation_cache.get(lock_key) == lock_token:
                chunk_finalisation_cache.delete(lock_key)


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


def _dispatch_deferred_encodings_inner():
    from ..models import Encoding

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
        claimed = Encoding.objects.filter(id=encoding.id, task_dispatched=False).update(task_dispatched=True)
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
            Encoding.objects.filter(id=encoding.id).update(task_dispatched=False)
            continue
        dispatched_count += 1

    if dispatched_count:
        logger.info("Drain task dispatched %d deferred encodings", dispatched_count)
    return dispatched_count
