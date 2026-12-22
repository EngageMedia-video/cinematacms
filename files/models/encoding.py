"""Encode profiles, encodings, subtitles and the files they store: chunk groups, chunk cleanup and
the storage usage refresh after a file is written or deleted."""

import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from contextvars import ContextVar
from datetime import timedelta

from django.conf import settings
from django.core.files import File
from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone

from cms.cache_telemetry import owned_cache
from cms.observability import media_reference, start_span

from .. import helpers
from .media import MEDIA_ENCODING_STATUS, Media
from .taxonomy import Language

logger = logging.getLogger("files.models")

chunk_finalisation_cache = owned_cache.bind("chunk_finalisation")
RE_TIMECODE = re.compile(r"(\d+:\d+:\d+.\d+)")
CHUNK_ACTIVE_STATUSES = {"pending", "running"}
# A group that keeps failing to merge stops being retried after this long. A claim must expire well inside it.
CHUNK_RECOVERY_WINDOW = timedelta(days=1)
# Tells a merge's work directories from everything else in TEMP_DIRECTORY, which other users can write to.
CHUNK_MERGE_DIRECTORY_PREFIX = "cinematacms-chunk-merge-"
# ffmpeg's concat demuxer logs this for a chunk it cannot open, then skips the chunk and exits 0.
CONCAT_SKIPPED_INPUT_MESSAGE = "Impossible to open"
# Media.duration is rounded to whole seconds and chunk boundaries fall on keyframes, so a complete
# merge can come out slightly shorter than it. Every chunk but the last is VIDEO_CHUNKS_DURATION long.
CHUNK_MERGE_DURATION_TOLERANCE_SECONDS = 2
CHUNK_MERGE_LOG_TAIL_CHARS = 2000
_suppress_chunk_cleanup_scheduling = ContextVar("suppress_chunk_cleanup_scheduling", default=False)
# Celery's Redis transport consumes priority 0 first and 9 last, the reverse of RabbitMQ.
# Unprioritised tasks such as create_hls also land in 0, so later encodes yield to them.
ENCODE_PRIORITY_FIRST = 0
ENCODE_PRIORITY_LATER = 6


def encode_priority(profile):
    """Queue the resolutions every media needs before the larger ones."""
    if profile.resolution in settings.MINIMUM_RESOLUTIONS_TO_ENCODE:
        return ENCODE_PRIORITY_FIRST
    return ENCODE_PRIORITY_LATER


ENCODE_EXTENSIONS = (
    ("mp4", "mp4"),
    ("webm", "webm"),
    ("gif", "gif"),
)
ENCODE_RESOLUTIONS = (
    (2160, "2160"),
    (1440, "1440"),
    (1080, "1080"),
    (720, "720"),
    (480, "480"),
    (360, "360"),
    (240, "240"),
)
CODECS = (
    ("h265", "h265"),
    ("h264", "h264"),
    ("vp9", "vp9"),
)
ENCODE_RESOLUTIONS_KEYS = [resolution for resolution, name in ENCODE_RESOLUTIONS]


def encoding_media_file_path(instance, filename):
    file_name = f"{instance.media.uid.hex}.{helpers.get_file_name(filename)}"
    return settings.MEDIA_ENCODING_DIR + f"{instance.profile.id}/{instance.media.user.username}/{file_name}"


def _resolve_media_storage_path(path):
    if not os.path.isabs(path):
        path = os.path.join(settings.MEDIA_ROOT, path)
    return os.path.realpath(path)


def _chunk_path_is_within_media_root(chunk_file_path):
    try:
        return os.path.commonpath(
            [_resolve_media_storage_path(chunk_file_path), _resolve_media_storage_path(settings.MEDIA_ROOT)]
        ) == _resolve_media_storage_path(settings.MEDIA_ROOT)
    except ValueError:
        return False


def _record_chunk_cleanup_outcome(outcome, reason_code="none"):
    try:
        from ..metrics import record_domain_outcome

        record_domain_outcome("storage_maintenance", outcome, reason_code)
    except Exception:
        logger.debug("Could not record chunk cleanup outcome", exc_info=True)


def _storage_path_values(paths):
    media_root = _resolve_media_storage_path(settings.MEDIA_ROOT)
    values = set(paths)
    for path in paths:
        if _chunk_path_is_within_media_root(path):
            values.add(os.path.relpath(path, media_root))
    return values


def _remove_unused_chunk_files(chunk_file_paths):
    stored_paths = {chunk_file_path for chunk_file_path in chunk_file_paths if chunk_file_path}
    requested_paths = {_resolve_media_storage_path(chunk_file_path) for chunk_file_path in stored_paths}
    removable_paths = {path for path in requested_paths if _chunk_path_is_within_media_root(path)}
    if not removable_paths:
        _record_chunk_cleanup_outcome("skipped")
        return False

    storage_path_values = _storage_path_values(removable_paths) | stored_paths
    with transaction.atomic():
        active_paths = {
            _resolve_media_storage_path(chunk_file_path)
            for chunk_file_path, status in (
                Encoding.objects.select_for_update()
                .filter(
                    chunk=True,
                    chunk_file_path__in=storage_path_values,
                )
                .values_list("chunk_file_path", "status")
            )
            if status in CHUNK_ACTIVE_STATUSES
        }
        original_paths = {
            _resolve_media_storage_path(media_file)
            for media_file in (
                Media.objects.select_for_update()
                .filter(media_file__in=storage_path_values)
                .values_list("media_file", flat=True)
            )
        }
        removable_paths.difference_update(active_paths, original_paths)

    if not removable_paths:
        _record_chunk_cleanup_outcome("skipped")
        return False

    cleanup_failed = False
    for chunk_file_path in removable_paths:
        if not helpers.rm_file(chunk_file_path) and os.path.exists(chunk_file_path):
            cleanup_failed = True
            logger.error("Failed to remove unused chunk file")

    if cleanup_failed:
        _record_chunk_cleanup_outcome("failed", "cleanup_failed")
        return False

    _record_chunk_cleanup_outcome("succeeded")
    return True


def _pending_chunk_cleanup_callback(connection):
    savepoint_ids = frozenset(connection.savepoint_ids)
    for _callback_savepoint_ids, callback, _robust in connection.run_on_commit:
        if getattr(callback, "chunk_cleanup_savepoint_ids", None) == savepoint_ids:
            return callback
    return None


def _promote_nested_chunk_cleanup_callbacks(connection):
    savepoint_ids = frozenset(connection.savepoint_ids)
    nested_callbacks = [
        callback
        for callback_savepoint_ids, callback, _robust in connection.run_on_commit
        if getattr(callback, "chunk_cleanup_savepoint_ids", frozenset()) > savepoint_ids
    ]
    if not nested_callbacks:
        return None

    callback = _pending_chunk_cleanup_callback(connection)
    if callback is None:
        return None

    for nested_callback in nested_callbacks:
        callback.chunk_file_paths.update(nested_callback.chunk_file_paths)
    connection.run_on_commit[:] = [entry for entry in connection.run_on_commit if entry[1] not in nested_callbacks]
    return callback


def schedule_chunk_file_cleanup(chunk_file_paths):
    paths = {chunk_file_path for chunk_file_path in chunk_file_paths if chunk_file_path}
    if not paths:
        return

    connection = transaction.get_connection()
    callback = _promote_nested_chunk_cleanup_callbacks(connection)
    if callback is None:
        callback = _pending_chunk_cleanup_callback(connection)
    if callback is not None:
        callback.chunk_file_paths.update(paths)
        return

    def cleanup_callback():
        _remove_unused_chunk_files(cleanup_callback.chunk_file_paths)

    cleanup_callback.chunk_cleanup_savepoint_ids = frozenset(connection.savepoint_ids)
    cleanup_callback.chunk_file_paths = paths
    transaction.on_commit(cleanup_callback)


def subtitles_file_path(instance, filename):
    return settings.SUBTITLES_UPLOAD_DIR + f"user/{instance.media.user.username}/{filename}"


class EncodeProfile(models.Model):
    "Encode Profiles"

    name = models.CharField(max_length=90)
    extension = models.CharField(max_length=10, choices=ENCODE_EXTENSIONS)
    resolution = models.IntegerField(choices=ENCODE_RESOLUTIONS, blank=True, null=True)
    codec = models.CharField(max_length=10, choices=CODECS, blank=True, null=True)
    description = models.TextField(blank=True, help_text="description")
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["resolution"]


class Encoding(models.Model):
    "Encoding Media Instances"

    logs = models.TextField(blank=True)
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="encodings")
    profile = models.ForeignKey(EncodeProfile, on_delete=models.CASCADE)
    status = models.CharField(max_length=20, choices=MEDIA_ENCODING_STATUS, default="pending")
    media_file = models.FileField("encoding file", upload_to=encoding_media_file_path, blank=True, max_length=500)
    filename = models.CharField(
        max_length=255, blank=True, db_index=True, help_text="Extracted filename from media_file for faster lookups"
    )
    progress = models.PositiveSmallIntegerField(default=0)
    add_date = models.DateTimeField(auto_now_add=True)
    update_date = models.DateTimeField(auto_now=True)
    temp_file = models.CharField(max_length=400, blank=True)
    task_id = models.CharField(max_length=100, blank=True)
    size = models.CharField(max_length=20, blank=True)
    commands = models.TextField(blank=True, help_text="commands run")
    total_run_time = models.IntegerField(default=0)
    retries = models.IntegerField(default=0)
    worker = models.CharField(max_length=100, blank=True)
    chunk = models.BooleanField(default=False, db_index=True, help_text="is chunk?")
    chunk_file_path = models.CharField(max_length=400, blank=True)
    chunks_info = models.TextField(blank=True)
    md5sum = models.CharField(max_length=50, blank=True, null=True)
    task_dispatched = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Whether the Celery task has been dispatched. False when deferred by rate limiting.",
    )

    class Meta:
        indexes = [
            models.Index(
                fields=["status", "task_dispatched", "add_date"],
                name="encoding_drain_idx",
            ),
        ]

    @property
    def media_encoding_url(self):
        if self.media_file:
            # Use .name to get relative path from MEDIA_ROOT
            base_url = helpers.url_from_path(self.media_file.name)
            return helpers.build_versioned_url(base_url, self.media.media_version)
        return None

    @property
    def media_chunk_url(self):
        if self.chunk_file_path:
            base_url = helpers.url_from_path(self.chunk_file_path)
            return helpers.build_versioned_url(base_url, self.media.media_version)
        return None

    def save(self, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = kwargs["update_fields"] = set(update_fields)
        # Auto-populate filename from media_file for faster lookups
        if self.media_file:
            self.filename = os.path.basename(self.media_file.name)

            # Use cross-platform method to get file size
            try:
                if os.path.exists(self.media_file.path):
                    size = os.path.getsize(self.media_file.path)
                    self.size = helpers.show_file_size(size)
            except (OSError, ValueError) as e:
                logger.warning(f"Failed to get size for encoding {self.id}: {e}")
            if update_fields is not None and "media_file" in update_fields:
                update_fields |= {"filename", "size"}
        if self.chunk_file_path and not self.md5sum:
            cmd = ["md5sum", self.chunk_file_path]
            stdout = helpers.run_command(cmd).get("out")
            if stdout:
                md5sum = stdout.strip().split()[0]
                self.md5sum = md5sum
        super(Encoding, self).save(**kwargs)
        if update_fields is not None and not update_fields:
            # Model.save() writes nothing for an empty update_fields.
            return
        encoding_file_save(self)
        _schedule_storage_usage_after_write(self, update_fields, {"media_file", "chunk_file_path", "status"})

    def __str__(self):
        return f"{self.profile.name}-{self.media.title}"

    def get_absolute_url(self):
        return reverse("api_get_encoding", kwargs={"encoding_id": self.id})


class Subtitle(models.Model):
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="subtitles")
    language = models.ForeignKey(Language, on_delete=models.CASCADE)
    subtitle_file = models.FileField(
        "Subtitle/CC file",
        help_text="File has to be WebVTT format",
        upload_to=subtitles_file_path,
        max_length=500,
    )
    user = models.ForeignKey("users.User", on_delete=models.CASCADE)

    class Meta:
        ordering = ["language__title"]

    def __str__(self):
        return f"{self.media.title}-{self.language.title}"

    def save(self, **kwargs):
        super().save(**kwargs)
        _schedule_storage_usage_after_write(self, kwargs.get("update_fields"), {"subtitle_file"})

    def get_absolute_url(self):
        return f"{reverse('edit_subtitle')}?id={self.id}"

    @property
    def url(self):
        return self.get_absolute_url()

    def convert_to_vtt(self):
        """
        Convert uploaded subtitle files to VTT format for web playback.
        Uses FFmpeg (already available in CinemataCMS) instead of pysubs2.
        Accepts both SRT and VTT input formats.
        SAFETY: This method is ONLY called on NEW subtitle uploads, never on existing files.
        Existing subtitles in Cinemata.org remain completely untouched.
        """
        input_path = self.subtitle_file.path
        # Validate file exists
        if not os.path.exists(input_path):
            raise Exception("Subtitle file not found")
        # Check file extension
        file_lower = input_path.lower()
        if not (file_lower.endswith(".srt") or file_lower.endswith(".vtt")):
            raise Exception("Invalid subtitle format. Use SubRip (.srt) and WebVTT (.vtt) files.")
        # If already VTT, no conversion needed
        if file_lower.endswith(".vtt"):
            return True
        logger.info(f"Converting new subtitle upload: {input_path}")
        # Convert SRT to VTT using FFmpeg (already configured in CinemataCMS)
        with tempfile.TemporaryDirectory(dir=settings.TEMP_DIRECTORY) as tmpdirname:
            temp_vtt = os.path.join(tmpdirname, "converted.vtt")
            cmd = [
                settings.FFMPEG_COMMAND,  # Already configured in CinemataCMS
                "-i",
                input_path,
                "-c:s",
                "webvtt",
                temp_vtt,
            ]
            try:
                ret = helpers.run_command(cmd)
                if ret and ret.get("returncode", 0) != 0:
                    logger.error(f"FFmpeg failed with code {ret.get('returncode')}: {ret.get('err')}")
                    raise Exception("FFmpeg conversion failed")
                if os.path.exists(temp_vtt) and os.path.getsize(temp_vtt) > 0:
                    # Replace original file with VTT version
                    shutil.copy2(temp_vtt, input_path)
                    logger.info(f"Successfully converted subtitle to VTT: {input_path}")
                    # Update file extension to .vtt if it was .srt
                    if file_lower.endswith(".srt"):
                        new_path = input_path.replace(".srt", ".vtt").replace(".SRT", ".vtt")
                        if new_path != input_path:
                            os.rename(input_path, new_path)
                            # Update the FileField to point to new path
                            self.subtitle_file.name = self.subtitle_file.name.replace(".srt", ".vtt").replace(
                                ".SRT", ".vtt"
                            )
                            self.save(update_fields=["subtitle_file"])
                            logger.info(f"Renamed subtitle file from .srt to .vtt: {new_path}")
                else:
                    raise Exception("FFmpeg conversion failed - no output file created")
            except Exception as e:
                logger.error(f"Subtitle conversion failed for {input_path}: {str(e)}")
                raise Exception(f"Could not convert SRT file to VTT format: {str(e)}")
            return True


def _schedule_storage_usage_refresh_for_media(media_id):
    try:
        from ..storage_usage import schedule_refresh_media_storage_usage
    except ImportError:
        logger.warning("storage_usage module not available; skipping refresh for media %s", media_id)
        return
    try:
        schedule_refresh_media_storage_usage(media_id)
    except Exception:
        logger.warning("Failed to schedule storage usage refresh for media %s", media_id, exc_info=True)


def _schedule_storage_usage_after_media_write(instance, update_fields):
    file_fields = {
        "media_file",
        "thumbnail",
        "poster",
        "uploaded_thumbnail",
        "uploaded_poster",
        "sprites",
        "hls_file",
    }
    if update_fields is not None and not file_fields.intersection(set(update_fields)):
        return
    _schedule_storage_usage_refresh_for_media(instance.id)


def _finalize_failed_chunk_group(instance):
    if not instance.chunks_info:
        return False

    with transaction.atomic():
        chunks = list(
            Encoding.objects.select_for_update()
            .filter(
                media=instance.media,
                profile=instance.profile,
                chunks_info=instance.chunks_info,
                chunk=True,
            )
            .order_by("add_date")
        )
        if not chunks or any(chunk.status in CHUNK_ACTIVE_STATUSES for chunk in chunks):
            return False
        if not any(chunk.status == "fail" for chunk in chunks):
            return False

        # A merge that already published this group outranks a chunk that fails afterwards, on a task retry.
        published = _published_encoding_of_group(instance)
        aggregate_exists = (
            Encoding.objects.select_for_update()
            .filter(
                media=instance.media,
                profile=instance.profile,
                chunk=False,
                status="fail",
                chunks_info=instance.chunks_info,
            )
            .exists()
        )
        if published is None and not aggregate_exists:
            chunks_paths = [chunk.media_file.path for chunk in chunks if chunk.media_file]
            all_logs = "\n".join(chunk.logs for chunk in chunks)
            aggregate = Encoding(
                media=instance.media,
                profile=instance.profile,
                status="fail",
                progress=100,
                chunks_info=instance.chunks_info,
            )
            aggregate.logs = f"{chunks_paths}\n{all_logs}"
            aggregate.worker = json.dumps({"workers": list({chunk.worker for chunk in chunks})})
            aggregate.total_run_time = (
                max(chunk.update_date for chunk in chunks) - min(chunk.add_date for chunk in chunks)
            ).seconds
            aggregate.save()

        chunk_file_paths = [chunk.chunk_file_path for chunk in chunks if chunk.chunk_file_path]
        cleanup_suppression = _suppress_chunk_cleanup_scheduling.set(True)
        try:
            Encoding.objects.filter(pk__in=[chunk.pk for chunk in chunks]).delete()
        finally:
            _suppress_chunk_cleanup_scheduling.reset(cleanup_suppression)
    schedule_chunk_file_cleanup(chunk_file_paths)
    if published is not None:
        # The merge published and then raised before its cleanup. With the chunks gone, no later
        # callback reaches the group, so the older renditions are retired here, after the commit
        # because deleting them also removes their files.
        _retire_superseded_encodings(published)
    return True


def _encoded_chunks_when_complete(instance, expected_chunk_paths):
    """Return the encoded chunks of the group once every expected chunk has its file, else None."""
    chunks = list(
        Encoding.objects.filter(
            media=instance.media,
            profile=instance.profile,
            chunks_info=instance.chunks_info,
            chunk=True,
        ).order_by("add_date")
    )
    present_paths = {chunk.chunk_file_path for chunk in chunks}
    if not all(path in present_paths for path in expected_chunk_paths):
        return None
    if not all(chunk.media_file and chunk.media_file.path for chunk in chunks):
        return None
    return chunks


def _chunk_group_awaits_merge(chunk):
    chunks = _encoded_chunks_when_complete(chunk, json.loads(chunk.chunks_info))
    if chunks is None or any(member.status != "success" for member in chunks):
        return False
    # A merge deletes every other encoding of its profile, and that would include a newer group in progress.
    return not Encoding.objects.filter(
        media=chunk.media, profile=chunk.profile, status__in=CHUNK_ACTIVE_STATUSES
    ).exists()


def chunk_groups_awaiting_merge():
    """Return one chunk of each group that finished encoding and was never merged."""
    recent_chunks = (
        Encoding.objects.filter(chunk=True, status="success", update_date__gte=timezone.now() - CHUNK_RECOVERY_WINDOW)
        .exclude(media_file="")
        .exclude(chunks_info="")
        .select_related("media", "profile")
    )
    groups = {(chunk.media_id, chunk.profile_id, chunk.chunks_info): chunk for chunk in recent_chunks}
    return [chunk for chunk in groups.values() if _chunk_group_awaits_merge(chunk)]


def _log_chunk_finalisation(outcome, reason_code="none", **fields):
    logger.info(
        "cinematacms.media.pipeline",
        extra={"stage": "chunk_finalize", "outcome": outcome, "reason_code": reason_code, **fields},
    )


class ChunkMergeError(Exception):
    """The concat of a chunk group did not produce the full rendition, so the merge published nothing.

    The message is a fixed reason code, safe to log; ffmpeg's output, which names files, goes to
    the chunk's logs instead.
    """

    @property
    def retryable(self):
        # ffmpeg can exit non-zero because of the worker, such as a full temp disk. Every other
        # reason comes from the chunk files or the merged output, which another run reads again.
        return str(self) == "concat_failed"


def _published_encoding_of_group(chunk):
    """Return the merged encoding published from this chunk's group, or None.

    A merged encoding keeps its group's chunks_info, which no other group shares, so a callback
    that arrives after publication can tell its group is done even while chunks are left over.
    """
    return (
        Encoding.objects.filter(
            media=chunk.media,
            profile=chunk.profile,
            chunk=False,
            status="success",
            chunks_info=chunk.chunks_info,
        )
        .exclude(media_file="")
        .order_by("-pk")
        .first()
    )


def _retire_superseded_encodings(encoding):
    """Delete the chunks and the older encodings of the profile that a published merge replaces.

    Only encodings created before this one are deleted, so when two merges overlap the later one
    stays instead of each deleting the other's result.
    """
    superseded = Encoding.objects.filter(media=encoding.media, profile=encoding.profile, pk__lt=encoding.pk)
    print(
        f"{encoding.media.friendly_token} Deleting",
        [enco.id for enco in superseded],
        encoding.id,
    )
    superseded.delete()


def _merge_rejection_reason(merged_path, concat_result, expected_duration):
    """Return why the merged file must not be published, or None when it is the full rendition."""
    if "out" not in concat_result:  # run_command sets "out" only when the command exits with status 0
        return "concat_failed"
    # concat skips a chunk it cannot open and still exits 0 with a shorter file
    if CONCAT_SKIPPED_INPUT_MESSAGE in concat_result.get("error", ""):
        return "chunk_unreadable"
    if not os.path.isfile(merged_path) or os.path.getsize(merged_path) == 0:
        return "empty_output"
    info = helpers.media_file_info(merged_path)
    if not (info.get("is_video") or info.get("is_audio")):
        return "not_playable"
    duration = float(
        info.get("video_duration") or info.get("audio_duration") or info.get("audio_info", {}).get("duration") or 0
    )
    if expected_duration and duration < expected_duration - CHUNK_MERGE_DURATION_TOLERANCE_SECONDS:
        return "too_short"
    return None


def _record_merge_rejection(chunk, reason, concat_result):
    """Append the rejection and the end of ffmpeg's output to the chunk's logs, for the failed aggregate."""
    ffmpeg_tail = concat_result.get("error", "")[-CHUNK_MERGE_LOG_TAIL_CHARS:]
    Encoding.objects.filter(pk=chunk.pk).update(logs=f"{chunk.logs}\nChunk merge rejected: {reason}\n{ffmpeg_tail}")


def chunk_finalize_lock_key(media_id, profile_id):
    """Cache key that whoever merges or rebuilds a media's chunk group for one profile must hold."""
    return f"chunk_finalize_lock_{media_id}_{profile_id}"


def finalize_chunk_group(instance, expected_chunk_paths):
    """Merge a complete group of encoded chunks into one Encoding, exactly once per media and profile.

    Every chunk completion reaches this point, and the last chunks can complete at the same
    time. The first caller claims the group; a concurrent caller backs off, and a caller that
    claims after the merge finished finds the chunks gone and backs off too. A caller that finds
    the group published with chunks left over finishes the cleanup instead of merging again.

    Return whether this caller merged the group.
    """
    lock_key = chunk_finalize_lock_key(instance.media_id, instance.profile_id)
    lock_token = uuid.uuid4().hex
    log_fields = {"profile_id": instance.profile_id, "chunk_count": len(expected_chunk_paths)}
    with start_span(
        "media.encode.finalize",
        {
            "cinematacms.media_ref": media_reference(instance.media.friendly_token),
            "encoding.profile_id": instance.profile_id,
        },
    ):
        try:
            claimed = chunk_finalisation_cache.add(
                lock_key, lock_token, timeout=settings.CELERY_SOFT_TIME_LIMIT, raise_on_error=True
            )
        except Exception:
            logger.exception(
                "cinematacms.media.pipeline",
                extra={
                    "stage": "chunk_finalize",
                    "outcome": "failed",
                    "reason_code": "dependency_unavailable",
                    **log_fields,
                },
            )
            _record_chunk_finalisation_outcome("failed", "dependency_unavailable")
            raise
        if not claimed:
            _log_chunk_finalisation("skipped", "lock_held", **log_fields)
            _record_chunk_finalisation_outcome("skipped", "lock_held")
            return False
        try:
            published = _published_encoding_of_group(instance)
            if published is not None:
                _retire_superseded_encodings(published)
                _log_chunk_finalisation("skipped", "already_finalised", **log_fields)
                return False
            chunks = _encoded_chunks_when_complete(instance, expected_chunk_paths)
            if chunks is None:
                _log_chunk_finalisation("skipped", "already_finalised", **log_fields)
                return False
            _log_chunk_finalisation("claimed", **log_fields)
            _merge_chunks(instance, chunks)
            _log_chunk_finalisation("succeeded", **log_fields)
            return True
        except ChunkMergeError:
            logger.exception(
                "cinematacms.media.pipeline",
                extra={"stage": "chunk_finalize", "outcome": "failed", "reason_code": "encoding_failed", **log_fields},
            )
            _record_chunk_finalisation_outcome("failed", "encoding_failed")
            raise
        except Exception:
            logger.exception(
                "cinematacms.media.pipeline",
                extra={"stage": "chunk_finalize", "outcome": "failed", **log_fields},
            )
            raise
        finally:
            if chunk_finalisation_cache.get(lock_key) == lock_token:
                chunk_finalisation_cache.delete(lock_key)


def _record_chunk_finalisation_outcome(outcome, reason_code):
    try:
        from ..metrics import record_domain_outcome

        record_domain_outcome("chunking", outcome, reason_code)
    except Exception:
        logger.debug("Could not record chunk finalisation outcome", exc_info=True)


def remove_stale_chunk_merge_dirs():
    """Remove the work directories of merges that were killed before they could clean up.

    A merge runs inside a task bound by CELERY_SOFT_TIME_LIMIT, and its claim expires after the
    same time, so a directory untouched for longer than that belongs to no live merge.
    """
    try:
        entries = list(os.scandir(settings.TEMP_DIRECTORY))
    except OSError:
        logger.warning("Could not list %s for stale chunk merge directories", settings.TEMP_DIRECTORY, exc_info=True)
        return 0
    stale_before = time.time() - settings.CELERY_SOFT_TIME_LIMIT
    removed = 0
    for entry in entries:
        if not entry.name.startswith(CHUNK_MERGE_DIRECTORY_PREFIX) or entry.is_symlink() or not entry.is_dir():
            continue
        try:
            if entry.stat().st_mtime > stale_before:
                continue
            shutil.rmtree(entry.path)
        except FileNotFoundError:
            continue  # the merge finished and removed its own directory
        except OSError:
            logger.warning("Could not remove stale chunk merge directory %s", entry.path, exc_info=True)
            continue
        removed += 1
    return removed


def _merge_chunks(instance, chunks):
    chunks_paths = [f.media_file.path for f in chunks]
    with tempfile.TemporaryDirectory(prefix=CHUNK_MERGE_DIRECTORY_PREFIX, dir=settings.TEMP_DIRECTORY) as temp_dir:
        seg_file = helpers.create_temp_file(suffix=".txt", dir=temp_dir)
        tf = helpers.create_temp_file(suffix=f".{instance.profile.extension}", dir=temp_dir)
        with open(seg_file, "w") as ff:
            for f in chunks_paths:
                ff.write(f"file {f}\n")
        cmd = [
            settings.FFMPEG_COMMAND,
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            seg_file,
            "-c",
            "copy",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "faststart",
            tf,
        ]
        stdout = helpers.run_command(cmd)
        # Nothing is published or deleted until the output is the full rendition, so a failed concat
        # leaves the profile's current encoding in place.
        rejection = _merge_rejection_reason(tf, stdout, instance.media.duration)
        if rejection:
            _record_merge_rejection(instance, rejection, stdout)
            raise ChunkMergeError(rejection)
        encoding = Encoding(
            media=instance.media,
            profile=instance.profile,
            status="success",
            progress=100,
            chunks_info=instance.chunks_info,
        )
        all_logs = "\n".join([st.logs for st in chunks])
        encoding.logs = f"{chunks_paths}\n{stdout}\n{all_logs}"
        workers = list({st.worker for st in chunks})
        encoding.worker = json.dumps({"workers": workers})
        start_date = min([st.add_date for st in chunks])
        end_date = max([st.update_date for st in chunks])
        encoding.total_run_time = (end_date - start_date).seconds
        # Store the file first, so the row is never visible as a success without its file.
        with open(tf, "rb") as f:
            myfile = File(f)
            output_name = f"{helpers.get_file_name(instance.media.media_file.path)}.{instance.profile.extension}"
            encoding.media_file.save(content=myfile, name=output_name, save=False)
        try:
            encoding.save()
        except Exception:
            if encoding.pk is None:  # no row points at the stored file
                encoding.media_file.delete(save=False)
            raise
        _retire_superseded_encodings(encoding)
        instance.media.post_encode_actions(encoding=instance, action="add")


def encoding_file_save(instance):
    """Finish what a written Encoding row completes: its chunk group, or the media's encoding."""
    if instance.chunk and instance.status in {"fail", "success"}:
        if instance.chunk_file_path:
            schedule_chunk_file_cleanup([instance.chunk_file_path])
        if _finalize_failed_chunk_group(instance):
            return
        if instance.status == "fail":
            return

    if instance.chunk and instance.status == "success":
        # check if all chunks are OK
        # then concatenate to new Encoding - and remove chunks
        # this should run only once!
        # in this case means a encoded chunk is complete
        if instance.media_file:
            try:
                expected_chunk_paths = list(json.loads(instance.chunks_info).keys())
            except:
                instance.delete()
                return False
            if _encoded_chunks_when_complete(instance, expected_chunk_paths) is not None:
                try:
                    finalize_chunk_group(instance, expected_chunk_paths)
                except ChunkMergeError as error:
                    # The save that completed the group is the encode task's. Raising a failure that
                    # another run can clear, such as a worker shutdown stopping the concat, would let
                    # EncodingTask.on_failure fail the whole group; recover_stalled_chunk_groups merges it.
                    if not error.retryable:
                        raise
                    logger.warning("Merge of the chunk group of encoding %s failed; recovery retries it", instance.pk)
    else:
        if instance.status in ["fail", "success"]:
            instance.media.post_encode_actions(encoding=instance, action="add")
        encodings = {encoding.status for encoding in Encoding.objects.filter(media=instance.media)}
        if ("running" in encodings) or ("pending" in encodings):
            return


def _schedule_storage_usage_after_write(instance, update_fields, file_fields):
    """Refresh the storage usage of the instance's media when the write named one of file_fields."""
    if update_fields is None or file_fields & set(update_fields):
        _schedule_storage_usage_refresh_for_media(instance.media_id)


# Deleting a Media removes its Encoding, Subtitle and Comment rows through
# CASCADE, and QuerySet.delete() removes rows directly. Neither calls
# Model.delete(), so a post_delete receiver is the one place that sees every
# deleted row.
@receiver(post_delete, sender=Encoding)
def encoding_file_delete(sender, instance, **kwargs):
    """Remove the deleted Encoding's file and refresh its media's storage usage."""
    if instance.media_file:
        helpers.rm_file(instance.media_file.path)
        if not instance.chunk:
            instance.media.post_encode_actions(encoding=instance, action="delete")
    if instance.chunk and instance.chunk_file_path and not _suppress_chunk_cleanup_scheduling.get():
        schedule_chunk_file_cleanup([instance.chunk_file_path])
    _schedule_storage_usage_refresh_for_media(instance.media_id)


# CASCADE from the Media, as above encoding_file_delete.
@receiver(post_delete, sender=Subtitle)
def subtitle_file_delete(sender, instance, **kwargs):
    """Remove the deleted Subtitle's file and refresh its media's storage usage."""
    if instance.subtitle_file:
        helpers.rm_file(instance.subtitle_file.path)
    _schedule_storage_usage_refresh_for_media(instance.media_id)
