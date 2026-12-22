"""Tasks that remove orphaned uploads and drafts, purge playback summaries and refresh storage usage."""

import os
import shutil
import time
from datetime import timedelta

from celery import shared_task as task
from celery.utils.log import get_task_logger
from django.conf import settings
from django.utils import timezone

from cms.error_tracking import capture_unexpected_exception

from ..models import Media

logger = get_task_logger("files.tasks")


@task(name="refresh_media_storage_usage", queue="short_tasks")
def refresh_media_storage_usage_task(media_id):
    from ..storage_usage import refresh_media_storage_usage

    try:
        refresh_media_storage_usage(media_id)
    except Exception:
        logger.warning("Failed to refresh storage usage for media %s", media_id, exc_info=True)
    return True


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
    logger = get_task_logger("files.tasks")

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
