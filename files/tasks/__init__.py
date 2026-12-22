"""Celery tasks of the files app.

Each task sets its registered name with name=, so moving it between these modules does not change
the name that queued messages carry. files/tests/test_task_names.py pins the names. This module
re-exports every task and helper under its old files.tasks path."""

from .encoding import ERRORS_LIST as ERRORS_LIST
from .encoding import FFMPEG_EXIT_AFTER_SIGNAL as FFMPEG_EXIT_AFTER_SIGNAL
from .encoding import PREVIEW_SEEK_SECONDS as PREVIEW_SEEK_SECONDS
from .encoding import SHUTDOWN_SWEEP_INTERVAL_SECONDS as SHUTDOWN_SWEEP_INTERVAL_SECONDS
from .encoding import STALE_ENCODING_LOCK_SECONDS as STALE_ENCODING_LOCK_SECONDS
from .encoding import STALE_ENCODING_MEDIA_PER_RUN as STALE_ENCODING_MEDIA_PER_RUN
from .encoding import EncodingTask as EncodingTask
from .encoding import _check_media_exists_or_cleanup as _check_media_exists_or_cleanup
from .encoding import _dispatch_deferred_encodings_inner as _dispatch_deferred_encodings_inner
from .encoding import _fail_unmergeable_chunk_group as _fail_unmergeable_chunk_group
from .encoding import _graceful_kill as _graceful_kill
from .encoding import _reencode_dead_profiles as _reencode_dead_profiles
from .encoding import _session_encoders as _session_encoders
from .encoding import _stop_encoders_until_exit as _stop_encoders_until_exit
from .encoding import check_running_states as check_running_states
from .encoding import chunkize_media as chunkize_media
from .encoding import dispatch_deferred_encodings as dispatch_deferred_encodings
from .encoding import encode_media as encode_media
from .encoding import kill_ffmpeg_process as kill_ffmpeg_process
from .encoding import logger as logger
from .encoding import media_init as media_init
from .encoding import produce_sprite_from_video as produce_sprite_from_video
from .encoding import recover_stalled_chunk_groups as recover_stalled_chunk_groups
from .encoding import task_revoked_handler as task_revoked_handler
from .encoding import worker_shutdown_handler as worker_shutdown_handler
from .hls import HLS_LOCK_TIMEOUT as HLS_LOCK_TIMEOUT
from .hls import HLS_PENDING_RETRY_TIMEOUT as HLS_PENDING_RETRY_TIMEOUT
from .hls import HLS_TIMEOUT_MAX_RETRIES as HLS_TIMEOUT_MAX_RETRIES
from .hls import HLS_TIMEOUT_RETRY_DELAY as HLS_TIMEOUT_RETRY_DELAY
from .hls import HLS_TIMEOUT_RETRY_KEY_TIMEOUT as HLS_TIMEOUT_RETRY_KEY_TIMEOUT
from .hls import MP4HLS_SUBPROCESS_TIMEOUT as MP4HLS_SUBPROCESS_TIMEOUT
from .hls import create_hls as create_hls
from .hls import hls_coordination_cache as hls_coordination_cache
from .maintenance import POPULAR_MEDIA_CACHE_SECONDS as POPULAR_MEDIA_CACHE_SECONDS
from .maintenance import VALID_USER_ACTIONS as VALID_USER_ACTIONS
from .maintenance import _apply_visibility_schedules_inner as _apply_visibility_schedules_inner
from .maintenance import _claim_report_notification as _claim_report_notification
from .maintenance import _release_report_notification as _release_report_notification
from .maintenance import _report_notification_key as _report_notification_key
from .maintenance import add_two as add_two
from .maintenance import apply_visibility_schedules as apply_visibility_schedules
from .maintenance import clear_sessions as clear_sessions
from .maintenance import get_list_of_popular_media as get_list_of_popular_media
from .maintenance import mask_email as mask_email
from .maintenance import popular_media_cache as popular_media_cache
from .maintenance import report_notification_cache as report_notification_cache
from .maintenance import save_user_action as save_user_action
from .maintenance import subscribe_user as subscribe_user
from .maintenance import update_listings_thumbnails as update_listings_thumbnails
from .media_cleanup import cleanup_orphaned_draft_media as cleanup_orphaned_draft_media
from .media_cleanup import cleanup_orphaned_uploads as cleanup_orphaned_uploads
from .media_cleanup import purge_playback_summaries as purge_playback_summaries
from .media_cleanup import refresh_media_storage_usage_task as refresh_media_storage_usage_task
from .shared import (
    scheduled_task_lock_cache as scheduled_task_lock_cache,
)
from .transcription import WHISPER_SKIPPED_ALREADY_REQUESTED as WHISPER_SKIPPED_ALREADY_REQUESTED
from .transcription import WHISPER_SKIPPED_MEDIA_GONE as WHISPER_SKIPPED_MEDIA_GONE
from .transcription import _claim_transcription_request as _claim_transcription_request
from .transcription import _whisper_transcribe as _whisper_transcribe
from .transcription import whisper_transcribe as whisper_transcribe
