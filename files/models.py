import json
import logging
import os
import random
import re
import shutil
import tempfile
import time
import uuid
from contextvars import ContextVar
from datetime import timedelta
from functools import partial
from types import MappingProxyType
from urllib.parse import quote

import m3u8
import waffle
from django.apps import apps
from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.core.files import File
from django.core.validators import RegexValidator
from django.db import DatabaseError, connection, models, transaction
from django.db.models import F, Q
from django.db.models.functions import Coalesce, ExtractYear
from django.db.models.signals import (
    m2m_changed,
    post_delete,
    pre_delete,
)
from django.dispatch import receiver
from django.template.defaultfilters import slugify
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.html import strip_tags
from imagekit.models import ProcessedImageField
from imagekit.models.fields.files import ProcessedImageFieldFile
from imagekit.processors import ResizeToFit
from mptt.models import MPTTModel, TreeForeignKey

from cms.cache_telemetry import owned_cache
from cms.error_tracking import capture_unexpected_exception
from cms.observability import inject_trace_headers, media_reference, start_span
from users.validators import validate_internal_html

from . import helpers, lists
from .cache_utils import clear_media_permission_cache
from .methods import is_media_allowed_type
from .query_cache import (
    invalidate_media_cache,
    invalidate_media_list_cache,
    invalidate_playlist_cache,
)
from .stop_words import STOP_WORDS

# Import at module level to avoid circular import
# Note: This will be imported lazily when needed
_invalidate_media_path_cache = None


def get_invalidate_media_path_cache():
    """Lazy import to avoid circular dependency."""
    global _invalidate_media_path_cache
    if _invalidate_media_path_cache is None:
        from .secure_media_views import invalidate_media_path_cache

        _invalidate_media_path_cache = invalidate_media_path_cache
    return _invalidate_media_path_cache


logger = logging.getLogger(__name__)

chunk_finalisation_cache = owned_cache.bind("chunk_finalisation")
transcription_dispatch_cache = owned_cache.bind("whisper_dispatch")
WHISPER_FLAG_FIELDS = frozenset({"allow_whisper_transcribe", "allow_whisper_transcribe_and_translate"})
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


# the final state of a media, and also encoded medias
MEDIA_ENCODING_STATUS = (
    ("pending", "Pending"),
    ("running", "Running"),
    ("fail", "Fail"),
    ("success", "Success"),
)
# this is set by default according to the portal workflow
MEDIA_STATES = (
    ("private", "Private"),
    ("public", "Public"),
    ("restricted", "Restricted"),
    ("unlisted", "Unlisted"),
)
VISIBILITY_AFTER_EXPIRY_STATES = (
    ("private", "Private"),
    ("unlisted", "Unlisted"),
)
MEDIA_TYPES_SUPPORTED = (
    ("video", "Video"),
    ("image", "Image"),
    ("pdf", "Pdf"),
    ("audio", "Audio"),
)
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


def original_media_file_path(instance, filename):
    file_name = f"{instance.uid.hex}.{helpers.get_file_name(filename)}"
    return settings.MEDIA_UPLOAD_DIR + f"user/{instance.user.username}/{file_name}"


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
        from .metrics import record_domain_outcome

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


def original_thumbnail_file_path(instance, filename):
    return settings.THUMBNAIL_UPLOAD_DIR + f"user/{instance.user.username}/{filename}"


def subtitles_file_path(instance, filename):
    return settings.SUBTITLES_UPLOAD_DIR + f"user/{instance.media.user.username}/{filename}"


def category_thumb_path(instance, filename):
    file_name = f"{instance.uid.hex}.{helpers.get_file_name(filename)}"
    return settings.MEDIA_UPLOAD_DIR + f"categories/{file_name}"


def _generate_unique_slug(model_class, title, pk, prefix):
    """Generate a unique slug for a model instance, appending -N suffixes on collision."""
    base = (slugify(title) or f"{prefix}-{pk or 'new'}")[:100]
    slug = base
    n = 1
    while model_class.objects.filter(slug=slug).exclude(pk=pk).exists():
        suffix = f"-{n}"
        slug = f"{base[: 100 - len(suffix)]}{suffix}"
        n += 1
    return slug


def topic_thumb_path(instance, filename):
    friendly_token = helpers.produce_friendly_token()
    file_name = f"{friendly_token}.{helpers.get_file_name(filename)}"
    return settings.MEDIA_UPLOAD_DIR + f"topics/{file_name}"


def get_language_choices():
    """Get language choices dynamically to avoid database access during model import"""
    from django.core.exceptions import AppRegistryNotReady
    from django.db.utils import OperationalError, ProgrammingError

    try:
        return Language.objects.exclude(code__in=["automatic", "automatic-translation"]).values_list("code", "title")
    except OperationalError, ProgrammingError, AppRegistryNotReady:
        # Return empty choices if database is not ready (during migrations)
        return []


class Language(models.Model):
    code = models.CharField(max_length=100, unique=True, help_text="language code")
    title = models.CharField(max_length=100, help_text="language title")

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title


class ScopedFieldFileMixin:
    """Scope a FieldFile's save=True paths to the column being written.

    Django's FieldFile.save() and .delete() both end in a bare
    ``self.instance.save()``: a full-row write of every in-memory column. On
    Media that is a lost update, because the encoding pipeline holds instances
    across long tasks (#841). Call sites here pass save=False and persist
    explicitly, but this makes the safe behaviour the default so a forgotten
    save=False degrades to a scoped write rather than a silent revert.

    This is a mixin rather than a FieldFile subclass so each field keeps its own
    attr_class behaviour: ProcessedImageField's file class runs the processors,
    picks the output format and fixes the extension in its own save(), so
    replacing it outright would silently store raw unprocessed uploads.
    """

    def _scoped(self, operation, *args, **kwargs):
        previous = self.instance._file_field_save_in_progress
        self.instance._file_field_save_in_progress = self.field.name
        try:
            return operation(*args, **kwargs)
        finally:
            self.instance._file_field_save_in_progress = previous

    def save(self, name, content, save=True):
        return self._scoped(super().save, name, content, save=save)

    def delete(self, save=True):
        # delete() clears the column and then saves exactly as save() does, so it
        # needs the same scoping or it replays the whole stale instance.
        return self._scoped(super().delete, save=save)

    def replace(self, name, content):
        """Store new content without saving the row. Return the name of the file it replaces.

        FieldFile.save() never deletes the file the field pointed at, and storage gives the
        new file a fresh name, so the old one would stay on disk with nothing to reach it.
        The caller removes it with Media._remove_replaced_files() once the row holds the new
        name: until then the row still points at the old file.
        """
        previous_name = self.name
        self.save(name, content, save=False)
        return previous_name if previous_name and previous_name != self.name else None


class ScopedFieldFile(ScopedFieldFileMixin, models.fields.files.FieldFile):
    pass


class ScopedProcessedImageFieldFile(ScopedFieldFileMixin, ProcessedImageFieldFile):
    """Keeps imagekit's processing, adds the scoping."""


class ScopedFileField(models.FileField):
    attr_class = ScopedFieldFile


class ScopedProcessedImageField(ProcessedImageField):
    attr_class = ScopedProcessedImageFieldFile


LISTED_CONDITION = {"state": "public", "is_reviewed": True, "encoding_status": "success"}


def listed_q(relation=None):
    """Return the Listed condition, optionally through a relation to Media."""
    prefix = f"{relation}__" if relation else ""
    return Q(**{f"{prefix}{field}": value for field, value in LISTED_CONDITION.items()})


class MediaQuerySet(models.QuerySet):
    def listed(self):
        return self.filter(listed_q())


class Media(models.Model):
    uid = models.UUIDField(unique=True, default=uuid.uuid4)
    analytics_revision = models.UUIDField(default=uuid.uuid4, editable=False)
    analytics_revisions = models.JSONField(default=list, editable=False)
    friendly_token = models.CharField(blank=True, max_length=12, db_index=True)
    title = models.CharField(max_length=100, blank=True, db_index=True)
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, db_index=True)
    category = models.ManyToManyField("Category", blank=True)
    topics = models.ManyToManyField("Topic", blank=True)
    tags = models.ManyToManyField("Tag", blank=True, help_text="select one or more out of the existing tags")
    content_sensitivity = models.ManyToManyField("ContentSensitivity", blank=True)
    channel = models.ForeignKey("users.Channel", on_delete=models.CASCADE, db_index=True, blank=True, null=True)
    description = models.TextField("More Information and Credits", blank=True)
    summary = models.TextField("Synopsis", help_text="Maximum 80 words")
    media_language = models.CharField(
        max_length=35,
        blank=True,
        null=True,
        default="en",
        # choices=Language.objects.exclude(code__in=['automatic', 'automatic-translation']).values_list("code", "title"),
        db_index=True,
    )
    media_country = models.CharField(
        max_length=5,
        blank=True,
        null=True,
        default=None,
        choices=lists.video_countries,
        db_index=True,
    )
    add_date = models.DateTimeField("Published on", blank=True, null=True, db_index=True)
    edit_date = models.DateTimeField(auto_now=True)
    media_file = ScopedFileField("media file", upload_to=original_media_file_path, max_length=500)
    filename = models.CharField(
        max_length=255, blank=True, db_index=True, help_text="Extracted filename from media_file for faster lookups"
    )
    thumbnail = ScopedProcessedImageField(
        upload_to=original_thumbnail_file_path,
        processors=[ResizeToFit(width=344, height=None)],
        format="JPEG",
        options={"quality": 95},
        blank=True,
        max_length=500,
    )
    poster = ScopedProcessedImageField(
        upload_to=original_thumbnail_file_path,
        processors=[ResizeToFit(width=1280, height=None)],
        format="JPEG",
        options={"quality": 95},
        blank=True,
        max_length=500,
    )
    uploaded_thumbnail = ScopedProcessedImageField(
        upload_to=original_thumbnail_file_path,
        processors=[ResizeToFit(width=344, height=None)],
        format="JPEG",
        options={"quality": 85},
        blank=True,
        max_length=500,
    )
    uploaded_poster = ScopedProcessedImageField(
        verbose_name="Upload image",
        help_text="Image will appear as poster",
        upload_to=original_thumbnail_file_path,
        processors=[ResizeToFit(width=720, height=None)],
        format="JPEG",
        options={"quality": 85},
        blank=True,
        max_length=500,
    )
    thumbnail_time = models.FloatField(
        blank=True,
        null=True,
        help_text="Time on video file that a thumbnail will be taken",
    )
    sprites = ScopedFileField(upload_to=original_thumbnail_file_path, blank=True, max_length=500)
    sprite_num_secs = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            "Seconds between consecutive tiles in the generated sprite sheet. Stored per "
            "media because long videos use a widened interval (see SPRITE_MAX_TILES). The "
            "thumbnail selector maps a chosen tile back to its timestamp as tile_index * "
            "this value, so it must match what files/sprites.py used to space the tiles. "
            "Null for legacy rows generated before this field existed; callers fall back "
            "to settings.SPRITE_NUM_SECS."
        ),
    )
    duration = models.IntegerField(default=0)
    views = models.IntegerField(default=1)
    likes = models.IntegerField(default=1)
    comment_count = models.IntegerField(default=0, db_index=True)
    dislikes = models.IntegerField(default=0)
    reported_times = models.IntegerField(default=0)
    state = models.CharField(
        max_length=20,
        choices=MEDIA_STATES,
        default=helpers.get_portal_workflow(),
        db_index=True,
    )
    visibility_start_date = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="When the film becomes visible at its chosen Status. Stored in UTC. Blank = immediate.",
    )
    visibility_expires_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="When visibility ends and the film flips to the after-expiry state. Stored in UTC. Blank = never.",
    )
    visibility_after_expiry = models.CharField(
        max_length=20,
        choices=VISIBILITY_AFTER_EXPIRY_STATES,
        null=True,
        blank=True,
        help_text="State the film flips to after the window ends.",
    )
    visibility_window_state = models.CharField(
        max_length=20,
        choices=MEDIA_STATES,
        null=True,
        blank=True,
        help_text="Chosen Status to restore while the visibility window is active. Set automatically.",
    )
    is_reviewed = models.BooleanField(
        "Reviewed",
        default=settings.MEDIA_IS_REVIEWED,
        db_index=True,
        help_text="Only reviewed films will appear in public listings.",
    )
    is_draft = models.BooleanField(
        default=False,
        help_text="Draft uploads are kept private and excluded from the admin review queue until submitted.",
    )
    metadata_saved_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Set when the user submits the metadata form as a draft or full submission. "
            "NULL means the upload completed but the form was never saved. "
            "CONTRACT: the cleanup_orphaned_draft_media reaper deletes any row left NULL "
            "past ORPHANED_DRAFT_CLEANUP_HOURS, so every Media creation path that is NOT "
            "an abandonable upload (admin, management commands, imports, new API paths) "
            "MUST stamp this field, or its rows will be silently reaped."
        ),
    )
    encoding_status = models.CharField(max_length=20, choices=MEDIA_ENCODING_STATUS, default="pending", db_index=True)
    # Published: the first time the media became Listed. files/media_operations.py sets both once.
    published_at = models.DateTimeField(null=True, blank=True, editable=False)
    published_by = models.ForeignKey(
        "users.User",
        null=True,
        blank=True,
        editable=False,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="The Actor whose change published the media. Blank for the system or a backfilled record.",
    )
    featured = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Videos to be featured on the homepage. Unchecking this removes the video from featured listings while preserving the featured_date for historical records.",
    )
    featured_date = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Date when this video was featured (auto-set by scheduling system)",
    )
    user_featured = models.BooleanField(default=False, db_index=True, help_text="Featured by the user")
    media_type = models.CharField(
        max_length=20,
        blank=True,
        choices=MEDIA_TYPES_SUPPORTED,
        db_index=True,
        default="video",
    )
    media_info = models.TextField(blank=True, help_text="automatically extracted info")
    video_height = models.IntegerField(default=1)
    md5sum = models.CharField(max_length=50, blank=True, null=True)
    size = models.CharField(max_length=20, blank=True, null=True)
    storage_usage_bytes = models.PositiveBigIntegerField(default=0)
    # set this here, so we don't perform extra query for it on media listing
    preview_file_path = models.CharField(max_length=501, blank=True)
    password = models.CharField(max_length=256, blank=True, help_text="when video is in restricted state")
    enable_comments = models.BooleanField(default=True, help_text="Whether comments will be allowed for this media")
    search = SearchVectorField(null=True)
    license = models.ForeignKey("License", on_delete=models.SET_NULL, db_index=True, blank=True, null=True)
    existing_urls = models.ManyToManyField(
        "ExistingURL",
        blank=True,
        help_text="In case existing URLs of media exist, for use in migrations",
    )
    hls_file = models.CharField(max_length=1000, blank=True)
    is_encrypted = models.BooleanField(default=False, help_text="Enable AES-128 encryption for HLS streaming")
    encryption_key = models.CharField(
        max_length=32,
        blank=True,
        validators=[
            RegexValidator(regex=r"^(?:[0-9A-Fa-f]{32})?$", message="Must be blank or exactly 32 hex characters")
        ],
        help_text="Hex-encoded AES-128 encryption key",
    )
    # keep track if media file has changed
    company = models.CharField("Production Company", max_length=300, blank=True, null=True)
    website = models.CharField("Website", max_length=300, blank=True, null=True)
    allow_download = models.BooleanField(default=True, help_text="Whether the  original media file can be downloaded")
    year_produced = models.IntegerField(help_text="Year media was produced", blank=True, null=True)
    allow_whisper_transcribe = models.BooleanField("Transcribe auto-detected language", default=False)
    allow_whisper_transcribe_and_translate = models.BooleanField("Translate to English", default=False)
    # The columns save() compares against their value at load time.
    _ORIGINAL_FIELDS = frozenset({"thumbnail_time", "uploaded_poster", "state", "password", "is_encrypted"})
    # The stored value of each recorded _ORIGINAL_FIELDS column. Replaced, never
    # changed in place, so a copy of an instance keeps its own record. Class-level
    # defaults cover an instance unpickled without running __init__.
    _originals = MappingProxyType({})
    _skipped_originals = frozenset()

    objects = MediaQuerySet.as_manager()

    class Meta:
        ordering = ["-add_date"]
        verbose_name_plural = "Media"
        indexes = [
            models.Index(fields=["state", "encoding_status", "is_reviewed"]),
            models.Index(fields=["state", "encoding_status", "is_reviewed", "title"]),
            models.Index(fields=["state", "encoding_status", "is_reviewed", "user"]),
            models.Index(fields=["views", "likes"]),
            GinIndex(fields=["search"]),
            # Query optimization indexes for API endpoints
            models.Index(
                fields=["state", "encoding_status", "is_reviewed", "-add_date"], name="idx_media_state_enc_rev_date"
            ),
            models.Index(fields=["featured", "state", "-add_date"], name="idx_media_featured_state_date"),
            # Thumbnail field indexes for SecureMediaView lookups (P2-003)
            # These improve exact path match queries from O(n) table scans to O(log n)
            models.Index(fields=["thumbnail"], name="idx_media_thumbnail"),
            models.Index(fields=["poster"], name="idx_media_poster"),
            models.Index(fields=["uploaded_thumbnail"], name="idx_media_uploaded_thumb"),
            models.Index(fields=["uploaded_poster"], name="idx_media_uploaded_poster"),
            models.Index(fields=["sprites"], name="idx_media_sprites"),
            # Support MyUploadsList: filter user, optional state/encoding_status, order -add_date.
            # Created by migration 0017_add_my_uploads_indexes; declared here so the model
            # matches the DB and makemigrations --check stays green.
            models.Index(fields=["user", "state", "add_date"], name="media_user_state_date_idx"),
            models.Index(fields=["user", "encoding_status"], name="media_user_encoding_idx"),
            # is_draft is False for almost every row and is only ever read as
            # `.exclude(is_draft=True)` on the admin review queue, so a partial
            # index over just the draft rows stays tiny and selective instead of
            # a full low-cardinality b-tree carried on every Media write.
            models.Index(fields=["is_draft"], name="idx_media_is_draft", condition=models.Q(is_draft=True)),
            models.Index(
                fields=["add_date"],
                name="idx_media_unsaved_meta",
                condition=models.Q(metadata_saved_at__isnull=True),
            ),
        ]

    def __str__(self):
        return self.title

    @property
    def is_listed(self):
        return all(getattr(self, field) == value for field, value in LISTED_CONDITION.items())

    def __init__(self, *args, **kwargs):
        super(Media, self).__init__(*args, **kwargs)
        # Reading a deferred field here loads it through refresh_from_db(), whose
        # .only() query builds another Media with the rest deferred, so the load
        # recursed until RecursionError (#1105). This is get_deferred_fields()'s
        # test limited to these columns, because every Media instance runs it.
        deferred = self._ORIGINAL_FIELDS.difference(self.__dict__)
        self._skipped_originals = deferred
        self._record_originals(self, self._ORIGINAL_FIELDS - deferred)

    def _record_originals(self, source, field_names):
        self._originals = {**self._originals, **{name: getattr(source, name) for name in field_names}}

    def mark_as_stored(self, *field_names):
        """Treat the current values of these columns as stored, so save() does not read them as edits."""
        self._record_originals(self, field_names)

    def _original(self, field_name):
        return self._originals.get(field_name)

    def expected_visibility_state(self, now=None):
        """Return the state this media should have for its visibility window."""
        if now is None:
            now = timezone.now()
        if self.visibility_start_date and now < self.visibility_start_date:
            return "private"
        if self.visibility_expires_at and now >= self.visibility_expires_at:
            return self.visibility_after_expiry or "private"
        return self.visibility_window_state or self.state

    def set_password(self, raw_password):
        """Hash and set the media password. Single entry point for password changes."""
        from django.contrib.auth.hashers import make_password

        if raw_password:
            self.password = make_password(raw_password)
        else:
            self.password = ""

    # FieldFile.save() calls instance.save() with no update_fields, which is a
    # full-row write of every in-memory column (#841). It is Django's own code,
    # so a call site cannot change it -- passing save=False at each call site
    # avoids it, but nothing stops the next contributor from forgetting. This
    # marker lets Media.save() recognise such a call and scope it to the file
    # column being written, so the safe behaviour is the default rather than
    # something every caller has to remember.
    _file_field_save_in_progress = None

    # The file columns media_version versions URLs for, through edit_date. hls_file
    # is a CharField with its own version (hls_version), so it is not listed.
    FILE_FIELDS = frozenset({"media_file", "thumbnail", "poster", "uploaded_thumbnail", "uploaded_poster", "sprites"})

    # Columns that only one writer changes: recount_reported_times() for the count,
    # files/media_operations.py for the Published record.
    _SINGLE_WRITER_COLUMNS = frozenset({"reported_times", "published_at", "published_by"})

    def _columns_for_full_save(self):
        """Name the loaded columns a full save writes, leaving out the single-writer columns.

        A full save from an instance loaded before that writer ran would write the old
        value back: an old report count, or an empty Published record that would let
        Published be recorded twice. Deferred columns stay out, as in Django's own
        deferred save.
        """
        deferred = self.get_deferred_fields()
        return frozenset(
            field.name
            for field in self._meta.concrete_fields
            if not field.primary_key and field.attname not in deferred and field.name not in self._SINGLE_WRITER_COLUMNS
        )

    def _updates_stored_row(self, force_insert):
        if force_insert or not self.pk:
            return False
        # Django updates the row with this pk if it exists and inserts otherwise,
        # whether the instance was loaded, built from stored values, or given a new pk.
        return Media.objects.filter(pk=self.pk).exists()

    def save(
        self,
        *,
        force_insert=False,
        force_update=False,
        using=None,
        update_fields=None,
        initial_state=None,
    ):
        # A deferred load left these originals unrecorded. The stored row holds
        # them; without it a publish would not notify and an unchanged state
        # would read as changed. They stay skipped until the lookup succeeds, so
        # a save retried after a failed lookup reads them again.
        if self._skipped_originals:
            skipped = self._skipped_originals
            stored = type(self)._base_manager.using(self._state.db).filter(pk=self.pk).only(*skipped).first()
            if stored is not None:
                self._record_originals(stored, skipped)
            self._skipped_originals = frozenset()

        # A FieldFile.save(save=True) reaches here with no update_fields. Scope it
        # to the field that triggered it instead of replaying the whole instance.
        # Only for an existing row: update_fields on an insert makes Django force
        # an UPDATE, which raises "Cannot force an update in save() with no
        # primary key." A new instance has no stale snapshot to clobber anyway.
        if update_fields is None and self._file_field_save_in_progress and not self._state.adding:
            update_fields = [self._file_field_save_in_progress]
            # filename is recomputed from media_file below, so a write of that
            # field has to carry it too. Without this the row keeps the previous
            # basename while media_file points at the new one, and filename is a
            # lookup column.
            if self._file_field_save_in_progress == "media_file":
                update_fields.append("filename")

        if not self.title:
            self.title = self.media_file.path.split("/")[-1]

        # Auto-populate filename from media_file for faster lookups. Cleared
        # alongside it: filename is a lookup column, so leaving the old basename
        # behind after media_file is cleared points searches at a file the row no
        # longer has. The edit form exposes media_file through a ClearableFileInput
        # for editors and advanced users, so this path is reachable.
        self.filename = os.path.basename(self.media_file.name) if self.media_file else ""

        strip_text_items = ["title", "summary", "description"]
        for item in strip_text_items:
            setattr(self, item, strip_tags(getattr(self, item, None)))
        self.title = self.title[:99]
        if self.thumbnail_time is not None:
            self.thumbnail_time = round(self.thumbnail_time, 1)
        if not self.add_date:
            self.add_date = timezone.now()
        if not self.friendly_token:
            while True:
                friendly_token = helpers.produce_friendly_token()
                if not Media.objects.filter(friendly_token=friendly_token):
                    self.friendly_token = friendly_token
                    break
        # TODO: regarding state. Allow a few transitions only
        # taking under consideration settings.PORTAL_WORKFLOW
        # media_file has its final path only once the row is written, so
        # _write_row() runs what depends on it after the write.
        # A hook may only act on a column this save actually persists. Under a
        # scoped save (a ScopedFieldFile write, or any caller-supplied
        # update_fields) an unrelated in-memory edit is never written, so firing
        # its side effect would announce a change the row never took (#841).
        # Materialize first: update_fields may be a one-shot generator, and the
        # membership tests below would otherwise exhaust it before Model.save()
        # ever sees it (#840).
        if update_fields is not None:
            update_fields = frozenset(update_fields)

        def persists(field):
            return update_fields is None or field in update_fields

        replaced_thumbnail_files = {}
        if self.pk:
            stored_analytics = None
            if persists("media_file") or update_fields is None:
                stored_analytics = (
                    Media.objects.filter(pk=self.pk)
                    .values("media_file", "analytics_revision", "analytics_revisions")
                    .first()
                )
                if stored_analytics:
                    self.analytics_revision = stored_analytics["analytics_revision"]
                    self.analytics_revisions = stored_analytics["analytics_revisions"]
            if persists("media_file") and stored_analytics and self.media_file.name != stored_analytics["media_file"]:
                self.analytics_revisions = [*self.analytics_revisions, str(self.analytics_revision)]
                self.analytics_revision = uuid.uuid4()
                if update_fields is not None:
                    update_fields = frozenset(update_fields) | {"analytics_revision", "analytics_revisions"}
                # media_init runs once this save has written the new file.
                from . import tasks

                tasks.media_init.apply_async(args=[self.friendly_token], countdown=5)
            thumbnail_time_changed = persists("thumbnail_time") and self.thumbnail_time != self._original(
                "thumbnail_time"
            )
            uploaded_poster_changed = self.uploaded_poster != self._original("uploaded_poster")
            if thumbnail_time_changed and self.thumbnail_time is not None and not uploaded_poster_changed:
                # A chosen video frame takes over from an uploaded poster. The columns are
                # cleared here and the files removed after the save, as for the thumbnail.
                replaced_uploaded_files = {
                    field_name: getattr(self, field_name).name
                    for field_name in ("uploaded_thumbnail", "uploaded_poster")
                    if getattr(self, field_name)
                }
                for field_name in replaced_uploaded_files:
                    setattr(self, field_name, None)
                self.mark_as_stored("uploaded_poster", "thumbnail_time")
                # save=False: this runs inside save(), so the super().save() below
                # already persists thumbnail/poster. Letting the FileField write the
                # row here would be a nested full-row save from the same instance.
                names_before = {"thumbnail": self.thumbnail.name, "poster": self.poster.name}
                self.set_thumbnail(force=True, save=False)
                replaced_thumbnail_files = replaced_uploaded_files | {
                    field_name: name
                    for field_name, name in names_before.items()
                    if getattr(self, field_name).name != name
                }
                # A scoped caller (save(update_fields=["thumbnail_time"])) would
                # otherwise drop what this branch just changed, so widen its list.
                # uploaded_thumbnail/uploaded_poster are included because they were
                # cleared in memory above and their files are removed once this save
                # commits, so leaving the columns unwritten would point the row at
                # files that no longer exist. Behaviour is unchanged for an unscoped save.
                if update_fields is not None:
                    update_fields = set(update_fields) | {
                        "thumbnail",
                        "poster",
                        "uploaded_thumbnail",
                        "uploaded_poster",
                    }
            elif thumbnail_time_changed:
                self.mark_as_stored("thumbnail_time")
        else:
            # A caller may insert a new row in a stricter state, as uploads do, so it
            # is never stored in the role default first. Others get the default.
            from .media_operations import prepare_new_media

            prepare_new_media(self, visibility=initial_state or helpers.get_default_state(user=self.user))
            self.license = License.objects.filter(id=10).first()
        # Defense-in-depth: hash plaintext passwords that bypassed set_password()
        if self.password:
            from files.password_utils import is_valid_password_hash

            if not is_valid_password_hash(self.password):
                from django.contrib.auth.hashers import make_password

                self.password = make_password(self.password)

        # Protect encryption_key from stale-instance lost updates (#840).
        # create_hls generates the key mid-pipeline, so an instance loaded before
        # that write still holds encryption_key="". A full-row save() writes every
        # column from memory, so that blank would overwrite the stored key while
        # is_encrypted stayed True. The key is the only copy, so the encrypted .ts
        # segments become undecryptable and playback breaks silently.
        # The stored value is re-read rather than trusted from memory because the web
        # and Celery workers are separate processes sharing only the row.
        # is_encrypted distinguishes an accidental blank from an intentional clear:
        # disabling encryption sets it False, so that blank still persists.
        # Django accepts any iterable for update_fields, and both the membership
        # test below and Model.save() itself consume it, so materialize it once
        # and hand the same collection on rather than an exhausted generator.
        if update_fields is not None:
            # A file write was a full save before #841, which advanced the auto_now
            # edit_date. File URLs are versioned off it (media_version), and feeds
            # and "last updated" sorting read it, so a scoped file write names it:
            # Django only sets auto_now on a field that update_fields includes.
            if self.FILE_FIELDS & set(update_fields):
                update_fields = frozenset(update_fields) | {"edit_date"}
            written_fields = update_fields
            inserts_row = False
        elif self._updates_stored_row(force_insert):
            written_fields = self._columns_for_full_save()
            inserts_row = False
        else:
            # A new row has no Reports and has never been Published, even when
            # copied from a loaded media.
            self.reported_times = 0
            self.published_at = None
            self.published_by = None
            written_fields = None
            inserts_row = True
        django_save_options = {
            "force_insert": force_insert,
            "force_update": force_update,
            "using": using,
            "update_fields": written_fields,
        }

        # ensure_encryption_key() can commit a key between an unlocked re-read and
        # this save, and the write would then still carry the stale blank. Take the
        # row lock and hold it across both, matching the lock that method already
        # uses, so the two orderings serialize instead of interleaving.
        #
        # is_encrypted is read from the locked row, not from memory, whenever this
        # save is not itself persisting that column: an in-memory False that is
        # never written leaves the row encrypted, so trusting it would clear the
        # key of a still-encrypted media. An intentional disable writes both
        # columns together, and is honoured by the persisted value below.
        persists_encryption_state = update_fields is None or "is_encrypted" in update_fields
        if (
            self.pk
            and not self.encryption_key
            and (update_fields is None or "encryption_key" in update_fields)
            and (self.is_encrypted or not persists_encryption_state)
        ):
            with transaction.atomic(using=self._state.db):
                stored = (
                    self.__class__.objects.select_for_update()
                    .filter(pk=self.pk)
                    .values("encryption_key", "is_encrypted")
                    .first()
                )
                stays_encrypted = self.is_encrypted if persists_encryption_state else (stored or {}).get("is_encrypted")
                if stored and stays_encrypted and stored["encryption_key"]:
                    self.encryption_key = stored["encryption_key"]
                self._write_row(inserts_row, **django_save_options)
        else:
            self._write_row(inserts_row, **django_save_options)
        self._remove_replaced_files(replaced_thumbnail_files)
        # Invalidate permission cache if state or password changed
        state_changed = persists("state") and self.state != self._original("state")
        password_changed = persists("password") and self.password != self._original("password")
        if self.pk and (state_changed or password_changed):
            self._invalidate_permission_cache()
            if state_changed:
                self.mark_as_stored("state")
            if password_changed:
                self.mark_as_stored("password")
        # Re-generate HLS if encryption was toggled (guard against None on first save)
        if (
            self.pk
            and persists("is_encrypted")
            and self._original("is_encrypted") is not None
            and self.is_encrypted != self._original("is_encrypted")
        ):
            self.mark_as_stored("is_encrypted")
            if self.encodings.filter(
                profile__extension="mp4", status="success", chunk=False, profile__codec="h264"
            ).exists():
                from . import tasks

                tasks.create_hls.delay(self.friendly_token)
        # has to save first for uploaded_poster path to exist
        if (
            persists("uploaded_poster")
            and self.uploaded_poster
            and self.uploaded_poster != self._original("uploaded_poster")
        ):
            replaced_poster = self._original("uploaded_poster")
            with open(self.uploaded_poster.path, "rb") as f:
                self.mark_as_stored("uploaded_poster")
                myfile = File(f)
                thumbnail_name = helpers.get_file_name(self.uploaded_poster.path)
                # save=False, then a scoped save of just this column (#841). The
                # super().save() above has already persisted the rest of the row;
                # a second full-row write here would replay the whole in-memory
                # snapshot, including anything another worker changed meanwhile.
                # edit_date for the same reason as the scoped saves above; this
                # write bypasses Media.save(), so it names the column itself.
                replaced_uploaded_thumbnail = self.uploaded_thumbnail.replace(thumbnail_name, myfile)
                self._write_row(False, update_fields=frozenset({"uploaded_thumbnail", "edit_date"}))
            self._remove_replaced_files(
                {
                    "uploaded_thumbnail": replaced_uploaded_thumbnail,
                    "uploaded_poster": replaced_poster.name if replaced_poster else None,
                }
            )

    def _write_row(self, inserts_row, **save_options):
        """Write the row with Model.save(), then update what is derived from it.

        save() writes the row twice when it processes an uploaded poster, and each
        write runs these with the columns it wrote. They are not post_save
        receivers, because Media rows are only written through save():
        QuerySet.update() and bulk_update() never sent post_save either.
        """
        update_fields = save_options.get("update_fields")
        if update_fields is not None and not update_fields:
            # Model.save() writes nothing for an empty update_fields.
            return
        turns_featured_on = self._featured_turns_on(update_fields)
        super().save(**save_options)
        _refresh_after_media_write(self, inserts_row, update_fields)
        _schedule_storage_usage_after_media_write(self, update_fields)
        _invalidate_playlists_after_media_write(self, inserts_row, update_fields)
        if turns_featured_on:
            _record_featured_from_frontend(self)

    def _featured_turns_on(self, update_fields):
        """Whether this write sets featured on a stored row that has it off.

        A write that leaves featured out cannot change it, so a stale instance
        still holding featured=True does not re-feature a media unfeatured since
        it was loaded (#841).
        """
        if not self.featured or not self.pk or (update_fields is not None and "featured" not in update_fields):
            return False
        return Media.objects.filter(pk=self.pk).values_list("featured", flat=True).first() is False

    def ensure_encryption_key(self):
        """Generate an AES-128 key if one doesn't exist. Returns hex string.

        Uses select_for_update to prevent concurrent workers from generating
        different keys for the same media.
        """
        if self.encryption_key:
            return self.encryption_key

        import secrets

        from django.db import transaction

        with transaction.atomic():
            locked = self.__class__.objects.select_for_update().get(pk=self.pk)
            if locked.encryption_key:
                self.encryption_key = locked.encryption_key
                return self.encryption_key

            self.encryption_key = secrets.token_hex(16)
            locked.encryption_key = self.encryption_key
            locked.save(update_fields=["encryption_key"])

        return self.encryption_key

    def transcribe_function(self):
        # After the commit, so the worker can read the row and a rollback requests nothing.
        if self.allow_whisper_transcribe:
            transaction.on_commit(lambda: self._dispatch_transcription(translate=False), using=self._state.db)
        if self.allow_whisper_transcribe_and_translate:
            transaction.on_commit(lambda: self._dispatch_transcription(translate=True), using=self._state.db)

    @staticmethod
    def transcription_dispatch_key(friendly_token, translate):
        return f"whisper_dispatch_{friendly_token}_{translate}"

    def _dispatch_transcription(self, translate):
        """Queue one Whisper task for this media and flag, unless one is done or already queued.

        The dispatch claim covers the time until the task finishes: the task releases it when it
        ends, and it expires on its own if the worker dies, so a failed request can be made again.
        """
        if TranscriptionRequest.objects.filter(media=self, translate_to_english=translate).exists():
            return
        claim_key = self.transcription_dispatch_key(self.friendly_token, translate)
        if not transcription_dispatch_cache.add(claim_key, "queued", settings.CELERY_SOFT_TIME_LIMIT):
            return

        from . import tasks

        try:
            tasks.whisper_transcribe.apply_async(
                args=[self.friendly_token],
                kwargs={"translate": True} if translate else {},
                headers=inject_trace_headers(),
            )
        except Exception:
            transcription_dispatch_cache.delete(claim_key)
            raise

    def update_search_vector(self):
        """
        Update SearchVector field of SearchModel using raw SQL
        :return:
        """
        db_table = self._meta.db_table
        # get the text for current SearchModel instance
        # that we are going to convert to tsvector
        if self.id:
            a_tags = " ".join([tag.title for tag in self.tags.all()])
            b_tags = " ".join([tag.title.replace("-", " ") for tag in self.tags.all()])
        else:
            a_tags = ""
            b_tags = ""
        # Weighted so relevance ranking can tell a title match apart from a
        # passing mention. A visitor searching a title must get that film ahead
        # of anything that merely names it in a description or a tag.
        weighted_items = [
            ("A", [self.title]),
            ("B", [self.summary, a_tags, b_tags]),
            ("C", [self.description]),
            (
                "D",
                [
                    self.user.username,
                    self.user.email,
                    self.user.name,
                    self.media_language,
                    self.media_country,
                    self.website,
                    self.company,
                ],
            ),
        ]

        expressions = []
        params = []
        for weight, group in weighted_items:
            text = " ".join([item for item in group if item])
            text = " ".join([token for token in text.lower().split(" ") if token not in STOP_WORDS])
            text = helpers.clean_query(text)
            expressions.append("setweight(to_tsvector(%s, %s), %s)")
            params.extend(["simple", text, weight])

        sql_code = "UPDATE {db_table} SET search = {vector} WHERE {db_table}.id = %s".format(
            db_table=db_table, vector=" || ".join(expressions)
        )
        params.append(self.id)
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql_code, params)
        except Exception:
            logger.warning("Failed to update search vector for media %s", self.id, exc_info=True)
            return False
        return True

    @property
    def uid_hex(self):
        """Return the uid as a hex string, for use with token utilities."""
        return self.uid.hex

    def _invalidate_permission_cache(self):
        """
        Invalidate cached permissions and access tokens when media permissions change.
        Called automatically when media state or password changes.
        """
        if getattr(settings, "ENABLE_PERMISSION_CACHE", True):
            try:
                clear_media_permission_cache(self.uid)
                logger.debug(f"Invalidated permission cache for media: {self.uid}")
            except Exception as e:
                logger.warning(f"Failed to invalidate permission cache for media {self.uid}: {e}")

        # Invalidate all active access tokens for this media
        try:
            from files.token_utils import invalidate_media_tokens

            invalidate_media_tokens(self.uid_hex)
        except Exception as e:
            logger.warning(f"Failed to invalidate tokens for media {self.uid}: {e}")

    def media_init(self):
        # new media file uploaded. Check if media type,
        # video duration, thumbnail etc. Re-encode
        self.set_media_type()
        if not is_media_allowed_type(self):
            helpers.rm_file(self.media_file.path)
            if self.state == "public":
                from .media_operations import change_visibility

                change_visibility(self, "unlisted", None)
            return False
        if self.media_type == "video":
            try:
                self.set_thumbnail(force=True)
            except:
                print("something bad just happened1")
            self.encode()
            self.produce_sprite_from_video()
        elif self.media_type == "image":
            try:
                self.set_thumbnail(force=True)
            except:
                print("something bad just happened2")
        return True

    def set_media_type(self, save=True):
        # ffprobe considers as videos images/text
        # will try with filetype lib first
        kind = helpers.get_file_type(self.media_file.path)
        if kind is not None:
            if kind == "image":
                self.media_type = "image"
            elif kind == "pdf":
                self.media_type = "pdf"
            elif kind == "audio":
                self.media_type = "audio"
            else:
                self.media_type = "video"
        # Inspection settles the encoding status of a file that needs no encode
        # (image, PDF, audio) or cannot be read. A video keeps its status.
        encoding_status = None
        if self.media_type in ["image", "pdf"]:
            encoding_status = "success"
        else:
            ret = helpers.media_file_info(self.media_file.path)
            if ret.get("fail"):
                self.media_type = ""
                encoding_status = "fail"
            elif ret.get("is_video") or ret.get("is_audio"):
                try:
                    self.media_info = json.dumps(ret)
                except TypeError:
                    self.media_info = ""
                self.md5sum = ret.get("md5sum")
                self.size = helpers.show_file_size(ret.get("file_size"))
            else:
                self.media_type = ""
                encoding_status = "fail"
            if ret.get("is_video"):
                self.media_type = "video"
                self.duration = int(round(float(ret.get("video_duration", 0))))
                self.video_height = int(ret.get("video_height"))
            elif ret.get("is_audio"):
                self.media_type = "audio"
                self.duration = int(float(ret.get("audio_info", {}).get("duration", 0)))
                encoding_status = "success"
        if save:
            from .media_operations import set_encoding_status

            with transaction.atomic(using=self._state.db):
                self.save(
                    update_fields=[
                        "media_type",
                        "duration",
                        "media_info",
                        "video_height",
                        "size",
                        "md5sum",
                    ]
                )
                if encoding_status is not None:
                    set_encoding_status(self, encoding_status)
        return True

    def set_thumbnail(self, force=False, save=True):
        """Produce thumbnail/poster. Pass save=False when an enclosing save() will persist them."""
        if force or (not self.thumbnail):
            if self.media_type == "video":
                self.produce_thumbnails_from_video(save=save)
            if self.media_type == "image":
                with open(self.media_file.path, "rb") as f:
                    myfile = File(f)
                    thumbnail_name = helpers.get_file_name(self.media_file.path) + ".jpg"
                    # save=False on both, then one scoped save (#841). A full-row
                    # write here would carry every other in-memory column back to
                    # the row, and this runs from media_init while other workers
                    # are updating the same media.
                    replaced = {
                        "thumbnail": self.thumbnail.replace(thumbnail_name, myfile),
                        "poster": self.poster.replace(thumbnail_name, myfile),
                    }
                    if save:
                        self.save(update_fields=["thumbnail", "poster"])
                        self._remove_replaced_files(replaced)
        return True

    def produce_thumbnails_from_video(self, save=True):
        """Extract a frame as thumbnail/poster. Pass save=False to let the caller persist."""
        if self.media_type != "video":
            return False
        if self.thumbnail_time is not None and 0 <= self.thumbnail_time < self.duration:
            thumbnail_time = self.thumbnail_time
        else:
            thumbnail_time = round(random.uniform(0, self.duration - 0.1), 1)
            self.thumbnail_time = thumbnail_time  # so that it gets saved
        tf = helpers.create_temp_file(suffix=".jpg")
        command = [
            settings.FFMPEG_COMMAND,
            "-ss",
            str(thumbnail_time),  # -ss need to be firt here otherwise time taken is huge
            "-i",
            self.media_file.path,
            "-vframes",
            "1",
            "-y",
            tf,
        ]
        helpers.run_command(command)
        if os.path.exists(tf) and helpers.get_file_type(tf) == "image":
            with open(tf, "rb") as f:
                myfile = File(f)
                thumbnail_name = helpers.get_file_name(self.media_file.path) + ".jpg"
                # save=False on both, then one scoped save (#841). thumbnail_time is
                # included because the random branch above assigns it here and it
                # would otherwise never reach the row.
                replaced = {
                    "thumbnail": self.thumbnail.replace(thumbnail_name, myfile),
                    "poster": self.poster.replace(thumbnail_name, myfile),
                }
                if save:
                    self.save(update_fields=["thumbnail", "poster", "thumbnail_time"])
                    self._remove_replaced_files(replaced)
        helpers.rm_file(tf)
        return True

    def _remove_replaced_files(self, replaced):
        """Delete files whose columns a save just moved to new names, once that save commits.

        ``replaced`` maps a file field to the name it held before. Call this only after the
        save that persisted those columns: a failed save or a rolled-back transaction then
        leaves the row pointing at a file that still exists.
        """
        for field_name, stored_name in replaced.items():
            if stored_name:
                storage = self._meta.get_field(field_name).storage
                transaction.on_commit(partial(storage.delete, stored_name), using=self._state.db)

    def produce_sprite_from_video(self):
        from . import tasks

        tasks.produce_sprite_from_video.apply_async(
            args=[self.friendly_token],
            headers=inject_trace_headers(),
        )
        return True

    def _is_encoding_rate_limited(self):
        """Check if encoding queue limits have been reached.

        Only counts dispatched encodings (task_dispatched=True) since
        deferred encodings aren't consuming worker/system resources.
        """
        active = Encoding.objects.filter(
            status__in=["pending", "running"],
            task_dispatched=True,
        )
        global_count = active.count()
        if global_count >= settings.MAX_ENCODING_QUEUE_DEPTH:
            logger.warning(
                "Encoding queue depth %d reached global limit %d, deferring encode for %s",
                global_count,
                settings.MAX_ENCODING_QUEUE_DEPTH,
                self.friendly_token,
            )
            return True
        user_count = active.filter(media__user=self.user).count()
        if user_count >= settings.MAX_USER_CONCURRENT_ENCODES:
            logger.warning(
                "User %s has %d active encodes (limit %d), deferring encode for %s",
                self.user,
                user_count,
                settings.MAX_USER_CONCURRENT_ENCODES,
                self.friendly_token,
            )
            return True
        return False

    def _dispatch_encoding(self, encoding, profile, force, priority=0, **extra_kwargs):
        """Dispatch an encoding task to Celery, or defer it if rate limited.

        Uses an atomic claim pattern to prevent TOCTOU races: the encoding
        row is claimed via UPDATE ... WHERE task_dispatched=False before
        dispatching to Celery, so concurrent uploads cannot both pass the
        rate-limit check and dispatch.
        """
        from . import tasks

        if self._is_encoding_rate_limited():
            encoding.task_dispatched = False
            encoding.save(update_fields=["task_dispatched"])
            return False

        # Atomically claim the row before dispatching
        claimed = Encoding.objects.filter(
            id=encoding.id,
            task_dispatched=False,
        ).update(task_dispatched=True)
        if not claimed:
            # Already claimed by another concurrent dispatch
            return False

        enc_url = settings.SSL_FRONTEND_HOST + encoding.get_absolute_url()
        task_kwargs = {"force": force}
        task_kwargs.update(extra_kwargs)
        try:
            tasks.encode_media.apply_async(
                args=[self.friendly_token, profile.id, encoding.id, enc_url],
                kwargs=task_kwargs,
                priority=priority,
                headers=inject_trace_headers({"enqueued_at": time.time()}),
            )
        except Exception as error:
            logger.exception(
                "Failed to dispatch encoding task for %s (encoding %d)",
                self.friendly_token,
                encoding.id,
            )
            capture_unexpected_exception(error)
            Encoding.objects.filter(id=encoding.id).update(task_dispatched=False)
            return False
        return True

    def encode(self, profiles=None, force=True, chunkize=True):
        if profiles is None:
            profiles = []
        if not profiles:
            profiles = EncodeProfile.objects.filter(active=True)
        profiles = list(profiles)
        from . import tasks

        if self.duration > settings.CHUNKIZE_VIDEO_DURATION and chunkize:
            for profile in profiles:
                if profile.extension == "gif":
                    encoding = Encoding(media=self, profile=profile, task_dispatched=False)
                    encoding.save()
                    self._dispatch_encoding(encoding, profile, force, priority=ENCODE_PRIORITY_FIRST)
            chunked_profile_ids = [p.id for p in profiles if p.extension != "gif"]
            if chunked_profile_ids:
                tasks.chunkize_media.delay(self.friendly_token, chunked_profile_ids, force=force)
        else:
            for profile in profiles:
                if profile.extension != "gif":
                    if self.video_height and self.video_height < profile.resolution:
                        if profile.resolution not in settings.MINIMUM_RESOLUTIONS_TO_ENCODE:
                            continue
                encoding = Encoding(media=self, profile=profile, task_dispatched=False)
                encoding.save()
                self._dispatch_encoding(encoding, profile, force, priority=encode_priority(profile))
        return True

    def post_encode_actions(self, encoding=None, action=None):
        # perform things after encode has run
        # (whether it has failed or succeeded)
        from .media_operations import set_encoding_status

        # set a preview url
        if encoding:
            if self.media_type == "video" and encoding.profile.extension == "gif":
                if action == "delete":
                    self.preview_file_path = ""
                else:
                    # Use .name to store relative path from MEDIA_ROOT
                    self.preview_file_path = encoding.media_file.name
                self.save(update_fields=["preview_file_path"])
        set_encoding_status(self, self.encoding_status_from_encodings())
        if encoding and encoding.status == "success" and encoding.profile.codec == "h264" and action == "add":
            from . import tasks

            # TODO: check that this will not run many times in a row
            tasks.create_hls.delay(self.friendly_token)
        return True

    def encoding_status_from_encodings(self):
        # success if at least 1mp4 exist
        # disregard a few encode profiles as preview
        mp4_statuses = {encoding.status for encoding in self.encodings.filter(profile__extension="mp4", chunk=False)}
        if not mp4_statuses:
            # media is just created, profiles were not created yet
            encoding_status = "pending"
        elif "success" in mp4_statuses:
            encoding_status = "success"
        elif "running" in mp4_statuses:
            encoding_status = "running"
        else:
            encoding_status = "fail"
        return encoding_status

    @property
    def encodings_info(self, full=False):
        ret = {}
        if self.media_type not in ["video"]:
            return ret
        for key in ENCODE_RESOLUTIONS_KEYS:
            ret[key] = {}
        for encoding in self.encodings.select_related("profile").filter(chunk=False):
            if encoding.profile.extension == "gif":
                continue
            resolution = encoding.profile.resolution
            current = ret[resolution].get(encoding.profile.codec)
            # A row that did not succeed, such as a failed re-encode, must not hide the rendition that still plays.
            if current and current["status"] == "success" and encoding.status != "success":
                continue
            ret[resolution][encoding.profile.codec] = self.get_encoding_info(encoding, full=full)
        # if a file is broken in chunks and they are being
        # encoded, the final encoding file won't appear until
        # they are finished. Thus, produce the info for these
        if full:
            extra = []
            for encoding in self.encodings.select_related("profile").filter(chunk=True):
                resolution = encoding.profile.resolution
                if not ret[resolution].get(encoding.profile.codec):
                    extra.append(encoding.profile.codec)
            for codec in extra:
                ret[resolution][codec] = {}
                v = self.encodings.filter(chunk=True, profile__codec=codec).values("progress")
                ret[resolution][codec]["progress"] = sum([p["progress"] for p in v]) / v.count()
                # TODO; status/logs/errors
        return ret

    def get_encoding_info(self, encoding, full=False):
        ep = {}
        ep["title"] = encoding.profile.name
        ep["url"] = encoding.media_encoding_url
        ep["progress"] = encoding.progress
        if full:
            ep["logs"] = encoding.logs
            ep["worker"] = encoding.worker
            ep["retries"] = encoding.retries
            if encoding.total_run_time:
                ep["total_run_time"] = encoding.total_run_time
            if encoding.commands:
                ep["commands"] = encoding.commands
            ep["time_started"] = encoding.add_date
            ep["updated_time"] = encoding.update_date
        ep["size"] = encoding.size
        ep["encoding_id"] = encoding.id
        ep["status"] = encoding.status
        return ep

    @property
    def categories_info(self):
        ret = []
        for cat in self.category.all():
            ret.append({"title": cat.title, "slug": cat.slug, "url": cat.get_absolute_url(), "color": cat.color})
        return ret

    @property
    def topics_info(self):
        ret = []
        for topic in self.topics.all():
            ret.append({"title": topic.title, "url": topic.get_absolute_url()})
        return ret

    @property
    def tags_info(self):
        ret = []
        for tag in self.tags.all():
            ret.append({"title": tag.title, "url": tag.get_absolute_url()})
        return ret

    @property
    def content_sensitivity_info(self):
        return [{"title": cs.title} for cs in self.content_sensitivity.all()]

    @property
    def license_info(self):
        ret = {}
        if self.license:
            ret["title"] = self.license.title
            ret["url"] = self.license.url
            ret["thumbnail"] = self.license.thumbnail_path
        return ret

    @property
    def media_country_info(self):
        ret = []
        country = dict(lists.video_countries).get(self.media_country, None) if self.media_country else None
        if country:
            ret = [
                {
                    "title": country,
                    "url": reverse("search") + f"?country={country}",
                }
            ]
        return ret

    @property
    def media_language_info(self):
        ret = []
        media_language = None
        if self.media_language:
            media_language = Language.objects.filter(code=self.media_language).values_list("title", flat=True).first()
        if media_language:
            ret = [
                {
                    "title": media_language,
                    "url": reverse("search") + f"?language={media_language}",
                }
            ]
        return ret

    @cached_property
    def media_version(self):
        """Get media version based on edit_date timestamp for URL versioning"""
        if self.edit_date:
            return int(self.edit_date.timestamp() * 1000)
        # Fallback to add_date if edit_date is not available
        if self.add_date:
            return int(self.add_date.timestamp() * 1000)
        # Final fallback: use hash of uid to ensure uniqueness
        return hash(str(self.uid)) & 0x7FFFFFFF  # Ensure positive 32-bit integer

    @property
    def original_media_url(self):
        if settings.SHOW_ORIGINAL_MEDIA:
            # Use .name to get relative path from MEDIA_ROOT
            base_url = helpers.url_from_path(self.media_file.name)
            return helpers.build_versioned_url(base_url, self.media_version)
        else:
            return None

    @property
    def thumbnail_url(self):
        if self.uploaded_thumbnail:
            # Use .name to get relative path from MEDIA_ROOT
            base_url = helpers.url_from_path(self.uploaded_thumbnail.name)
            return helpers.build_versioned_url(base_url, self.media_version)
        if self.thumbnail:
            # Use .name to get relative path from MEDIA_ROOT
            base_url = helpers.url_from_path(self.thumbnail.name)
            return helpers.build_versioned_url(base_url, self.media_version)
        return None

    @property
    def poster_url(self):
        if self.uploaded_poster:
            # Use .name to get relative path from MEDIA_ROOT
            base_url = helpers.url_from_path(self.uploaded_poster.name)
            return helpers.build_versioned_url(base_url, self.media_version)
        if self.poster:
            # Use .name to get relative path from MEDIA_ROOT
            base_url = helpers.url_from_path(self.poster.name)
            return helpers.build_versioned_url(base_url, self.media_version)
        return None

    @property
    def subtitles_info(self):
        ret = []
        for subtitle in self.subtitles.all():
            # Use .name to get relative path from MEDIA_ROOT
            base_url = helpers.url_from_path(subtitle.subtitle_file.name)
            ret.append(
                {
                    "src": helpers.build_versioned_url(base_url, self.media_version),
                    "srclang": subtitle.language.code,
                    "label": subtitle.language.title,
                }
            )
        return ret

    @property
    def sprites_url(self):
        if self.sprites:
            # Use .name to get relative path from MEDIA_ROOT
            base_url = helpers.url_from_path(self.sprites.name)
            return helpers.build_versioned_url(base_url, self.media_version)
        return None

    @property
    def preview_url(self):
        if self.preview_file_path:
            base_url = helpers.url_from_path(self.preview_file_path)
            return helpers.build_versioned_url(base_url, self.media_version)
        # get preview_file out of the encodings, since some times preview_file_path
        # is empty but there is the gif encoding!
        encodings = self.encodings.all()
        if "encodings" not in getattr(self, "_prefetched_objects_cache", {}):
            encodings = encodings.select_related("profile")
        preview_media = next((encoding for encoding in encodings if encoding.profile.extension == "gif"), None)
        if preview_media and preview_media.media_file:
            # Use .name instead of .path to get relative path from MEDIA_ROOT
            base_url = helpers.url_from_path(preview_media.media_file.name)
            return helpers.build_versioned_url(base_url, self.media_version)
        return None

    @property
    def hls_file_path(self):
        """Absolute filesystem path for hls_file.

        hls_file stores a MEDIA_ROOT-relative path (#789). Legacy rows may
        still hold an absolute path until the data migration has run, so both
        forms resolve here; never read hls_file directly for filesystem access.
        """
        if not self.hls_file:
            return ""
        if os.path.isabs(self.hls_file):
            return self.hls_file
        return os.path.join(settings.MEDIA_ROOT, self.hls_file)

    @cached_property
    def hls_version(self):
        """Version token for HLS URLs, taken from the per-generation output directory.

        create_hls writes every generation to HLS_DIR/<uid>/<version>/, so this changes
        exactly when the HLS output changes. media_version cannot be used here: it derives
        from edit_date, and create_hls saves hls_file with update_fields, which never
        writes the auto_now edit_date.
        """
        if not self.hls_file:
            return None
        return os.path.basename(os.path.dirname(self.hls_file))

    @cached_property
    def hls_info(self):
        res = {}
        if self.hls_file:
            hls_file = self.hls_file_path
            if os.path.exists(hls_file):
                p = os.path.dirname(hls_file)
                m3u8_obj = m3u8.load(hls_file)
                if os.path.exists(hls_file):
                    base_url = helpers.url_from_path(hls_file)
                    res["master_file"] = helpers.build_versioned_url(base_url, self.hls_version)
                    for iframe_playlist in m3u8_obj.iframe_playlists:
                        uri = os.path.join(p, iframe_playlist.uri)
                        if os.path.exists(uri):
                            resolution = iframe_playlist.iframe_stream_info.resolution[1]
                            base_url = helpers.url_from_path(uri)
                            res[f"{resolution}_iframe"] = helpers.build_versioned_url(base_url, self.hls_version)
                    for playlist in m3u8_obj.playlists:
                        uri = os.path.join(p, playlist.uri)
                        if os.path.exists(uri):
                            resolution = playlist.stream_info.resolution[1]
                            base_url = helpers.url_from_path(uri)
                            res[f"{resolution}_playlist"] = helpers.build_versioned_url(base_url, self.hls_version)
        return res

    @property
    def author_name(self):
        return self.user.name

    @property
    def author_username(self):
        return self.user.username

    def author_profile(self):
        return self.user.get_absolute_url()

    def author_thumbnail(self):
        # Use .name to get relative path from MEDIA_ROOT
        return helpers.url_from_path(self.user.logo.name)

    @property
    def author_is_trusted(self):
        return self.user.advancedUser

    @property
    def author_is_manager(self):
        return self.user.is_superuser or self.user.is_manager

    def get_absolute_url(self, api=False, edit=False):
        if edit:
            return reverse("edit_media") + f"?m={self.friendly_token}"
        if api:
            return reverse("api_get_media", kwargs={"friendly_token": self.friendly_token})
        else:
            return reverse("get_media") + f"?m={self.friendly_token}"

    @property
    def edit_url(self):
        return self.get_absolute_url(edit=True)

    @property
    def add_subtitle_url(self):
        return "/add_subtitle?m=%s" % self.friendly_token

    @property
    def ratings_info(self):
        # to be used if user ratings are allowed
        ret = []
        if apps.is_installed("waffle"):
            try:
                ratings_enabled = waffle.switch_is_active("allow_ratings")
            except DatabaseError:
                ratings_enabled = getattr(settings, "ALLOW_RATINGS", False)
        else:
            ratings_enabled = getattr(settings, "ALLOW_RATINGS", False)
        if not ratings_enabled:
            return []
        for category in self.category.all():
            ratings = RatingCategory.objects.filter(category=category, enabled=True)
            if ratings:
                ratings_info = []
                for rating in ratings:
                    ratings_info.append(
                        {
                            "rating_category_id": rating.id,
                            "rating_category_name": rating.title,
                            "score": -1,
                            # default score, means no score. In case user has already
                            # rated for this media, it will be populated
                        }
                    )
                ret.append(
                    {
                        "category_id": category.id,
                        "category_title": category.title,
                        "ratings": ratings_info,
                    }
                )
        return ret


class PlaybackSummary(models.Model):
    """Anonymous, replaceable snapshot for one play. No visitor or account key."""

    id = models.UUIDField(primary_key=True)
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="playback_summaries")
    revision = models.UUIDField()
    context = models.CharField(max_length=8)
    initiation = models.CharField(max_length=12)
    started_at = models.DateTimeField(db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    duration_ms = models.PositiveIntegerField()
    # Union of observed content positions, in milliseconds; replays never enlarge it.
    coverage = models.JSONField(default=list)
    # Cumulative qualified viewing milliseconds by UTC day; repeat snapshots use max().
    watch_days = models.JSONField(default=dict)

    class Meta:
        indexes = [models.Index(fields=["media", "started_at"])]


class DailySegmentMetric(models.Model):
    """Daily counts by broad visitor role, without a visitor or session key."""

    day = models.DateField()
    segment = models.CharField(max_length=12)
    scope = models.CharField(max_length=32)
    event = models.CharField(max_length=50)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["day", "segment", "scope", "event"], name="daily_segment_metric_unique")
        ]


class License(models.Model):
    # License for media
    title = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    allow_commercial = models.CharField(max_length=10, blank=True, null=True, choices=lists.license_options)
    allow_modifications = models.CharField(max_length=10, blank=True, null=True, choices=lists.license_options)
    url = models.CharField("Url", max_length=300, blank=True, null=True)
    thumbnail_path = models.CharField("Path for thumbnail", max_length=200, null=True, blank=True)

    def __str__(self):
        return self.title


class ExistingURL(models.Model):
    url = models.CharField(max_length=200, unique=True)

    def __str__(self):
        return self.url


class Category(models.Model):
    uid = models.UUIDField(unique=True, default=uuid.uuid4)
    add_date = models.DateTimeField(auto_now_add=True)
    title = models.CharField(max_length=100, unique=True, db_index=True)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    color = models.CharField(
        max_length=50,
        blank=True,
        default="",
        help_text="Badge color as a design token (e.g. cinemata-pacific-deep-600p) or hex (#1a3f61)",
    )
    description = models.TextField(blank=True)
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, blank=True, null=True)
    is_global = models.BooleanField(default=False)
    media_count = models.IntegerField(default=0)  # save number of videos
    thumbnail = ProcessedImageField(
        upload_to=category_thumb_path,
        processors=[ResizeToFit(width=344, height=None)],
        format="JPEG",
        options={"quality": 85},
        blank=True,
    )
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]
        verbose_name_plural = "Categories"

    def get_absolute_url(self):
        # The same escaping as encodeURIComponent, which the category links use.
        return reverse("search") + "?c=" + quote(self.title, safe="!*'()")

    def update_category_media(self):
        self.media_count = Media.objects.listed().filter(category=self).count()
        self.save(update_fields=["media_count"])
        return True

    @property
    def thumbnail_url(self):
        if self.thumbnail:
            # Use .name to get relative path from MEDIA_ROOT
            return helpers.url_from_path(self.thumbnail.name)
        if self.listings_thumbnail:
            return self.listings_thumbnail
        media = Media.objects.listed().filter(category=self).order_by("-views").first()
        if media:
            return media.thumbnail_url

        return None

    def save(self, **kwargs):
        strip_text_items = ["title", "description"]
        for item in strip_text_items:
            setattr(self, item, strip_tags(getattr(self, item, None)))
        if not self.slug:
            self.slug = _generate_unique_slug(Category, self.title, self.pk, "category")
        super(Category, self).save(**kwargs)


class Topic(models.Model):
    add_date = models.DateTimeField(auto_now_add=True)
    title = models.CharField(max_length=100, unique=True, db_index=True)
    slug = models.SlugField(max_length=100, unique=True, blank=True)
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )
    media_count = models.IntegerField(default=0)  # save number of videos
    thumbnail = ProcessedImageField(
        upload_to=topic_thumb_path,
        processors=[ResizeToFit(width=344, height=None)],
        format="JPEG",
        options={"quality": 85},
        blank=True,
    )

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]

    def get_absolute_url(self):
        return reverse("search") + f"?topic={self.title}"

    @property
    def thumbnail_url(self):
        if self.thumbnail:
            # Use .name to get relative path from MEDIA_ROOT
            return helpers.url_from_path(self.thumbnail.name)
        if self.listings_thumbnail:
            return self.listings_thumbnail
        return None

    def save(self, **kwargs):
        if not self.slug:
            self.slug = _generate_unique_slug(Topic, self.title, self.pk, "topic")
        super().save(**kwargs)

    def update_tag_media(self):
        self.media_count = Media.objects.listed().filter(topics=self).count()
        self.save(update_fields=["media_count"])
        return True


class ContentSensitivity(models.Model):
    title = models.CharField(max_length=100, unique=True, db_index=True)
    media_count = models.IntegerField(default=0)

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]
        verbose_name_plural = "content sensitivities"

    def update_sensitivity_media(self):
        self.media_count = Media.objects.listed().filter(content_sensitivity=self).count()
        self.save(update_fields=["media_count"])
        return True


class Tag(models.Model):
    title = models.CharField(max_length=100, unique=True, db_index=True)
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, blank=True, null=True)
    media_count = models.IntegerField(default=0)  # save number of videos
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]

    def get_absolute_url(self):
        return reverse("search") + f"?t={self.title}"

    def update_tag_media(self):
        self.media_count = Media.objects.listed().filter(tags=self).count()
        self.save(update_fields=["media_count"])
        return True

    def save(self, **kwargs):
        self.title = slugify(self.title[:99])
        strip_text_items = ["title"]
        for item in strip_text_items:
            setattr(self, item, strip_tags(getattr(self, item, None)))
        super(Tag, self).save(**kwargs)

    @property
    def thumbnail_url(self):
        if self.listings_thumbnail:
            return self.listings_thumbnail
        media = Media.objects.listed().filter(tags=self).order_by("-views").first()
        if media:
            return media.thumbnail_url
        return None


class MediaLanguage(models.Model):
    # TODO: to replace lists.media_language!
    add_date = models.DateTimeField(auto_now_add=True)
    title = models.CharField(max_length=100, unique=True, db_index=True)
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )
    media_count = models.IntegerField(default=0)  # save number of videos

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]

    def get_absolute_url(self):
        return reverse("search") + f"?language={self.title}"

    @property
    def thumbnail_url(self):
        if self.listings_thumbnail:
            return self.listings_thumbnail
        return None

    def update_language_media(self):
        try:
            language = Language.objects.values("code", "title").get(title=self.title)
            media_language = language["code"]
            self.media_count = Media.objects.listed().filter(media_language=media_language).count()
        except Language.DoesNotExist:
            # MediaLanguage exists but corresponding Language doesn't exist
            # Set count to 0 and log warning
            self.media_count = 0
            logger.warning(f"MediaLanguage '{self.title}' has no corresponding Language record. Media count set to 0.")
        self.save(update_fields=["media_count"])
        return True


class MediaCountry(models.Model):
    # TODO: to replace lists.media_country!
    add_date = models.DateTimeField(auto_now_add=True)
    title = models.CharField(max_length=100, unique=True, db_index=True)
    listings_thumbnail = models.CharField(
        max_length=400, blank=True, null=True, help_text="Thumbnail to show on listings"
    )
    media_count = models.IntegerField(default=0)  # save number of videos

    def __str__(self):
        return self.title

    class Meta:
        ordering = ["title"]

    def get_absolute_url(self):
        return reverse("search") + f"?country={self.title}"

    @property
    def thumbnail_url(self):
        if self.listings_thumbnail:
            return self.listings_thumbnail
        return None

    def update_country_media(self):
        country = {value: key for key, value in dict(lists.video_countries).items()}.get(self.title)
        if country:
            self.media_count = Media.objects.listed().filter(media_country=country).count()
        else:
            # MediaCountry exists but not found in video_countries list
            # Set count to 0 and log warning
            self.media_count = 0
            logger.warning(
                f"MediaCountry '{self.title}' has no corresponding entry in video_countries list. Media count set to 0."
            )
        self.save(update_fields=["media_count"])
        return True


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
            update_fields = kwargs.get("update_fields")
            if update_fields is not None and "media_file" in update_fields:
                kwargs["update_fields"] = list({*update_fields, "filename", "size"})
        if self.chunk_file_path and not self.md5sum:
            cmd = ["md5sum", self.chunk_file_path]
            stdout = helpers.run_command(cmd).get("out")
            if stdout:
                md5sum = stdout.strip().split()[0]
                self.md5sum = md5sum
        super(Encoding, self).save(**kwargs)
        update_fields = kwargs.get("update_fields")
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


class RatingCategory(models.Model):
    """Rating Category
    Facilitate user ratings.
    One or more rating categories per Category can exist
    will be shown to the media if they are enabled
    """

    title = models.CharField(max_length=200, unique=True, db_index=True)
    description = models.TextField(blank=True)
    enabled = models.BooleanField(default=True)
    category = models.ForeignKey(Category, on_delete=models.CASCADE)

    class Meta:
        verbose_name_plural = "Rating Categories"

    def __str__(self):
        return f"{self.title}, for category {self.category.title}"


class Rating(models.Model):
    """User Rating"""

    user = models.ForeignKey("users.User", on_delete=models.CASCADE)
    add_date = models.DateTimeField(auto_now_add=True)
    rating_category = models.ForeignKey(RatingCategory, on_delete=models.CASCADE)
    score = models.IntegerField()
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="ratings")

    class Meta:
        verbose_name_plural = "Ratings"
        indexes = [
            models.Index(fields=["user", "media"]),
        ]
        unique_together = ("user", "media", "rating_category")

    def __str__(self):
        return f"{self.user.username}, rate for {self.media.title} for category {self.rating_category.title}"


class Playlist(models.Model):
    uid = models.UUIDField(unique=True, default=uuid.uuid4)
    title = models.CharField(max_length=90, db_index=True)
    description = models.TextField(blank=True, help_text="description")
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, db_index=True, related_name="playlists")
    add_date = models.DateTimeField(auto_now_add=True, db_index=True)
    media = models.ManyToManyField(Media, through="playlistmedia", blank=True)
    friendly_token = models.CharField(blank=True, max_length=12)

    def __str__(self):
        return self.title

    @property
    def media_count(self):
        """Number of items an anonymous viewer sees; see `visible_media_count`."""
        return self.visible_media_count(None)

    def visible_playlist_media(self, user):
        """Return the PlaylistMedia rows `user` may see, in playlist order.

        Anonymous viewers see Listed media. Signed-in viewers see every media
        that is not private, as `helpers.can_user_see_video_in_playlist`
        allows. Rows are kept when media leaves the listings, so listing it
        again restores it in place.
        """
        playlist_media = self.playlistmedia_set.all()
        if user is not None and user.is_authenticated:
            return playlist_media.exclude(media__state="private")
        return playlist_media.filter(listed_q("media"))

    def visible_media_count(self, user):
        return self.visible_playlist_media(user).count()

    def get_absolute_url(self, api=False):
        if api:
            return reverse("api_get_playlist", kwargs={"friendly_token": self.friendly_token})
        else:
            return reverse("get_playlist", kwargs={"friendly_token": self.friendly_token})

    @property
    def url(self):
        return self.get_absolute_url()

    @property
    def api_url(self):
        return self.get_absolute_url(api=True)

    def user_thumbnail_url(self):
        if self.user.logo:
            # Use .name to get relative path from MEDIA_ROOT
            return helpers.url_from_path(self.user.logo.name)
        return None

    def save(self, **kwargs):
        #        strip_text_items = ['title', 'description']
        #       for item in strip_text_items:
        #          setattr(self, item, strip_tags(getattr(self, item, None)))
        #     self.title = slugify(self.title[:89])
        if not self.friendly_token:
            while True:
                friendly_token = helpers.produce_friendly_token()
                if not Playlist.objects.filter(friendly_token=friendly_token):
                    self.friendly_token = friendly_token
                    break
        super(Playlist, self).save(**kwargs)
        _invalidate_saved_playlist(self)

    @property
    def thumbnail_url(self):
        """Cover for an anonymous viewer, such as the Open Graph fallback image.

        Viewer-facing APIs use `visible_thumbnail_url` instead.
        """
        return self.visible_thumbnail_url(None)

    def visible_thumbnail_url(self, user):
        """Return the cover thumbnail from the first media `user` can load.

        Restricted media appears in a signed-in viewer's list, but its
        thumbnail is served only with a per-media token, so it never supplies
        the cover. Items without a thumbnail yet (still encoding) are skipped.
        Returns None when no candidate remains.
        """
        pm = (
            self.visible_playlist_media(user)
            .filter(media__state__in=("public", "unlisted"))
            .exclude(
                Q(media__uploaded_thumbnail="") | Q(media__uploaded_thumbnail__isnull=True),
                Q(media__thumbnail="") | Q(media__thumbnail__isnull=True),
            )
            .select_related("media")
            .first()
        )
        if pm:
            return pm.media.thumbnail_url
        return None

    @cached_property
    def composite_thumbnail_url(self):
        """Return the best-available share image URL for this playlist.

        Prefers a real 1280x720 composite grid (when the playlist has >=4
        public videos), falling back to the first *public* media's thumbnail.
        This is the "best effort" property consumed by the frontend share
        modal and API serializers that just need *some* image to show.

        Callers that need to distinguish a real composite from a fallback
        (e.g., the playlist.html template, which only wants to emit
        og:image:width/height=1280/720 when the real composite is in use)
        should check `has_composite_thumbnail` first.

        The composite URL includes a ``?v=<mtime>`` cache-buster so that
        browsers and social media crawlers fetch the new version after a
        playlist membership change triggers regeneration. This mirrors the
        ``build_versioned_url()`` pattern used by ``Media.thumbnail_url``.

        Cached per-instance via @cached_property so that templates referencing
        this property multiple times (og:image, twitter:image) don't repeat
        the disk stat or regeneration work.
        """
        if self.has_composite_thumbnail:
            relative_path = f"composite_thumbnails/{self.friendly_token}.jpg"
            base_url = helpers.url_from_path(relative_path)
            full_path = os.path.join(settings.MEDIA_ROOT, relative_path)
            try:
                version = int(os.path.getmtime(full_path))
            except OSError:
                version = 0
            return helpers.build_versioned_url(base_url, version)
        return self.thumbnail_url

    @cached_property
    def has_composite_thumbnail(self):
        """Return True iff a real composite JPEG exists on disk for this
        playlist, triggering generation on first access.

        Separate from `composite_thumbnail_url` so the template can decide
        whether to emit og:image:width/height=1280/720 — those dimensions
        must only be declared when the actual 1280x720 composite is served,
        not when we've fallen back to a single media thumbnail which is
        much smaller.

        Cached per-instance so the disk stat + generation runs at most once
        per request, even though the template checks this property alongside
        composite_thumbnail_url.
        """
        if not self.friendly_token:
            return False
        relative_path = f"composite_thumbnails/{self.friendly_token}.jpg"
        full_path = os.path.join(settings.MEDIA_ROOT, relative_path)
        if os.path.exists(full_path):
            return True
        result = helpers.generate_composite_thumbnail(self)
        return result is not None

    class Meta:
        ordering = ["-add_date"]  # This will show newest playlists first


class PlaylistMedia(models.Model):
    media = models.ForeignKey(Media, on_delete=models.CASCADE)
    playlist = models.ForeignKey(Playlist, on_delete=models.CASCADE)
    ordering = models.IntegerField(default=1)
    action_date = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["ordering", "-action_date"]
        indexes = [
            # Optimize playlist media queries with ordering
            models.Index(fields=["playlist", "ordering"], name="idx_playlistmedia_pl_order"),
        ]

    def save(self, **kwargs):
        super().save(**kwargs)
        _invalidate_playlist_entry(self)


class Comment(MPTTModel):
    uid = models.UUIDField(unique=True, default=uuid.uuid4)
    text = models.TextField(help_text="text")
    add_date = models.DateTimeField(auto_now_add=True)
    parent = TreeForeignKey("self", on_delete=models.CASCADE, null=True, blank=True, related_name="children")
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, db_index=True)
    media = models.ForeignKey(Media, on_delete=models.CASCADE, db_index=True, related_name="comments")

    class Meta:
        indexes = [
            # Optimize comment queries for pagination by media and date
            models.Index(fields=["media", "-add_date"], name="idx_comment_media_date"),
        ]

    class MPTTMeta:
        order_insertion_by = ["add_date"]

    def __str__(self):
        return f"On {self.media.title} by {self.user.username}"

    def save(self, **kwargs):
        strip_text_items = ["text"]
        for item in strip_text_items:
            setattr(self, item, strip_tags(getattr(self, item, None)))
        if self.text:
            self.text = self.text[: settings.MAX_CHARS_FOR_COMMENT]
        adding = self._state.adding
        super(Comment, self).save(**kwargs)
        # Model.save() clears adding once it inserts the row.
        if adding and not self._state.adding:
            _count_new_comment(self)
        if settings.UNLISTED_WORKFLOW_MAKE_PUBLIC_UPON_COMMENTARY_ADD:
            if self.media.state == "unlisted":
                from .media_operations import change_visibility

                # A rule of the site, not the commenter's choice, so the system made it.
                change_visibility(self.media, "public", None)

    def get_absolute_url(self):
        return reverse("get_media") + f"?m={self.media.friendly_token}"

    @property
    def media_url(self):
        return self.get_absolute_url()


class PrivateJournalNote(models.Model):
    uid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    text = models.TextField(help_text="text")
    timestamp_seconds = models.FloatField(default=0)
    add_date = models.DateTimeField(auto_now_add=True)
    edit_date = models.DateTimeField(auto_now=True)
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, db_index=True)
    media = models.ForeignKey(Media, on_delete=models.CASCADE, db_index=True, related_name="private_journal_notes")

    class Meta:
        ordering = ["-add_date"]
        indexes = [
            models.Index(fields=["media", "user", "-add_date"], name="idx_pjn_media_user_date"),
            models.Index(fields=["user", "-add_date"], name="idx_pjn_user_date"),
        ]

    def __str__(self):
        return f"Private journal note on {self.media.title} by {self.user.username}"

    def save(self, **kwargs):
        self.text = strip_tags(self.text or "")
        if self.text:
            self.text = self.text[: settings.MAX_CHARS_FOR_COMMENT]
        self.timestamp_seconds = max(0, float(self.timestamp_seconds or 0))
        super(PrivateJournalNote, self).save(**kwargs)


def community_impact_date_ordering(descending=True):
    """Order impacts by the year they happened, then by the exact day where one is known.

    Legacy entries have no year, so they sort by their event date's year. Entries
    with neither come last in both directions.
    """
    impact_year = Coalesce("year", ExtractYear("event_date"))
    if descending:
        return [impact_year.desc(nulls_last=True), F("event_date").desc(nulls_last=True), "-add_date"]
    return [impact_year.asc(nulls_last=True), F("event_date").asc(nulls_last=True), "-add_date"]


class CommunityImpact(models.Model):
    SCREENING = "screening"
    ARTICLE = "article"
    REFERENCED = "referenced"
    AWARD = "award"
    TEACHING = "teaching"
    FEATURED = "featured"
    SAVES = "saves"
    ACADEMIC = "academic"
    CURATED = "curated"
    WAITING_APPROVAL = "waiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"

    CATEGORY_CHOICES = [
        (SCREENING, "Screened In"),
        (ARTICLE, "Article or Review"),
        (REFERENCED, "Referenced in Another Work"),
        (AWARD, "Award"),
        (TEACHING, "Teaching or Research"),
        # Legacy categories: kept for existing entries, no longer offered by the submission form.
        (FEATURED, "Featured In"),
        (SAVES, "Saves & Playlists"),
        (ACADEMIC, "Academic Usage"),
        (CURATED, "Curated Into"),
    ]
    STATUS_CHOICES = [
        (WAITING_APPROVAL, "Waiting for approval"),
        (APPROVED, "Approved"),
        (REJECTED, "Rejected"),
    ]
    MEDIUM_CHOICES = [
        ("film", "Film"),
        ("artwork", "Artwork"),
        ("music", "Song or Music"),
        ("performance", "Performance"),
        ("writing", "Writing"),
        ("other", "Other"),
    ]
    AWARD_RESULT_CHOICES = [
        ("won", "Won"),
        ("nominated", "Nominated"),
        ("special_mention", "Special Mention"),
    ]
    DETAILS_MAX_WORDS = 80

    uid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="community_impacts")
    user = models.ForeignKey("users.User", on_delete=models.CASCADE)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=WAITING_APPROVAL, db_index=True)
    title = models.CharField(max_length=200)
    details = models.TextField(blank=True, default="")
    # ``year`` is when the impact happened; the submission form asks for nothing
    # finer. ``event_date`` is the exact day when it is known: legacy entries carry
    # one, and moderators can set it. It is never filled in from the submission day.
    event_date = models.DateField(null=True, blank=True)
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    is_online = models.BooleanField(default=False)
    city = models.CharField(max_length=100, blank=True, default="")
    country = models.CharField(max_length=5, blank=True, default="", choices=lists.video_countries)
    # Screening organiser, award giver, or the school or university that taught the film.
    organiser = models.CharField(max_length=200, blank=True, default="")
    organiser_private = models.BooleanField(default=False)
    # Article author, maker of a referencing work, or teacher.
    creator = models.CharField(max_length=200, blank=True, default="")
    # Teaching term, such as "1st semester".
    term = models.CharField(max_length=100, blank=True, default="")
    publication = models.CharField(max_length=200, blank=True, default="")
    medium = models.CharField(max_length=20, blank=True, default="", choices=MEDIUM_CHOICES)
    award_result = models.CharField(max_length=20, blank=True, default="", choices=AWARD_RESULT_CHOICES)
    url = models.URLField(blank=True, default="")
    # Set when a moderator changes the entry while it waits for review, so its
    # approval can say it was approved with minor edits.
    edited_by_moderator = models.BooleanField(default=False)
    # When the film's owner thanked the contributor; an entry can be thanked once.
    thanked_at = models.DateTimeField(null=True, blank=True)
    add_date = models.DateTimeField(auto_now_add=True)
    edit_date = models.DateTimeField(auto_now=True)
    # The last person to change the entry from the manage page.
    edited_by = models.ForeignKey("users.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        ordering = community_impact_date_ordering()
        indexes = [
            models.Index(fields=["media", "category"]),
            models.Index(fields=["status", "category"]),
        ]

    def __str__(self):
        return f"{self.get_category_display()} for {self.media.title}"

    def save(self, **kwargs):
        self.title = strip_tags(self.title)
        self.details = strip_tags(self.details)
        self.city = strip_tags(self.city)
        self.organiser = strip_tags(self.organiser)
        self.creator = strip_tags(self.creator)
        self.term = strip_tags(self.term)
        self.publication = strip_tags(self.publication)
        words = self.details.split()
        if len(words) > self.DETAILS_MAX_WORDS:
            self.details = " ".join(words[: self.DETAILS_MAX_WORDS])
        super(CommunityImpact, self).save(**kwargs)
        # community_impacts is exposed by SingleMediaSerializer, so the cached
        # media detail must be invalidated when an impact entry changes.
        invalidate_media_cache(self.media.friendly_token)

    def delete(self, *args, **kwargs):
        friendly_token = self.media.friendly_token
        super(CommunityImpact, self).delete(*args, **kwargs)
        invalidate_media_cache(friendly_token)


class Page(models.Model):
    slug = models.SlugField(max_length=200, unique=True)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    add_date = models.DateTimeField(auto_now_add=True)
    edit_date = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("get_page", args=[str(self.slug)])


class TopMessage(models.Model):
    # messages to appear on top of each page
    add_date = models.DateTimeField(auto_now_add=True)
    text = models.TextField("Text", help_text="add text or html")
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.text

    class Meta:
        ordering = ["-add_date"]


class HomepagePopup(models.Model):
    text = models.TextField("Pop-up name", blank=True, help_text="This will not appear on the pop-up")
    popup = models.FileField(
        "popup",
        upload_to="homepage-popups/",
        help_text="3:4 aspect ratio preferred. WebP under 200 KB recommended (JPEG/PNG accepted). Auto-resized to 540px width.",
        max_length=500,
    )
    url = models.CharField("URL", max_length=300)
    add_date = models.DateTimeField(auto_now_add=True)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-add_date"]
        verbose_name = "Homepage pop-up"
        verbose_name_plural = "Homepage pop-ups"

    def __str__(self):
        return self.text

    @property
    def popup_image_url(self):
        # Use .name to get relative path from MEDIA_ROOT
        return helpers.url_from_path(self.popup.name)


class IndexPageFeatured(models.Model):
    # listings that will appear on index page
    title = models.CharField(max_length=200)
    api_url = models.CharField(
        "API URL",
        help_text="has to be link to API listing here, eg /api/v1/playlists/rwrVixsnW",
        max_length=300,
    )
    url = models.CharField(
        "Link",
        help_text="has to be the url to link on more, eg /view?m=Pz14Nbkc7&pl=rwrVixsnW",
        max_length=300,
    )
    active = models.BooleanField(default=True)
    ordering = models.IntegerField(default=1, help_text="ordering, 1 comes first, 2 follows etc")
    text = models.TextField(
        blank=True,
        help_text="Description text. HTML links allowed for internal URLs only (e.g., /about, /blog-post)",
        validators=[validate_internal_html],
        null=True,
    )

    def __str__(self):
        return f"{self.title} - {self.url} - {self.ordering}"

    class Meta:
        ordering = ["ordering"]
        verbose_name = "Index page featured"
        verbose_name_plural = "Index page featured"


class TranscriptionRequest(models.Model):
    # helper model to assess whether a Whisper transcription request is already in place
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="transcriptionrequests")
    add_date = models.DateTimeField(auto_now_add=True)
    translate_to_english = models.BooleanField(default=False)


class TinyMCEMedia(models.Model):
    file = models.FileField(upload_to="tinymce_media/")
    uploaded_at = models.DateTimeField(auto_now_add=True)
    file_type = models.CharField(
        max_length=10,
        choices=(
            ("image", "Image"),
            ("media", "Media"),
        ),
    )
    original_filename = models.CharField(max_length=255)
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, null=True, blank=True)

    class Meta:
        verbose_name = "TinyMCE Media"
        verbose_name_plural = "TinyMCE Media"
        ordering = ["-uploaded_at"]

    def __str__(self):
        return f"{self.original_filename} ({self.file_type})"

    @property
    def url(self):
        return self.file.url


def media_save(sender, **kwargs):
    """Do nothing. Media._write_row() runs what this post_save receiver did.

    files/tests/test_encoding_simulation.py still disconnects and reconnects it
    by name, so the name stays until that test drops those lines.
    """


def media_storage_usage_save(sender, **kwargs):
    """Do nothing, for the same reason as media_save()."""


def _refresh_after_media_write(instance, created, update_fields):
    # media_file has its final path only once the row is written, so a new
    # media is inspected after its first write.
    if created:
        instance.media_init()

    # Invalidate query cache
    invalidate_media_cache(instance.friendly_token)
    invalidate_media_list_cache()  # New media affects listings

    # Invalidate media path cache (for secure file serving)
    invalidate_func = get_invalidate_media_path_cache()
    invalidate_func(instance.id)

    instance.user.update_user_media()
    if instance.category.all():
        # this won't catch when a category
        # is removed from a media, which is what we want...
        for category in instance.category.all():
            category.update_category_media()
    if instance.tags.all():
        for tag in instance.tags.all():
            tag.update_tag_media()
    if instance.topics.all():
        for topic in instance.topics.all():
            topic.update_tag_media()
    if instance.content_sensitivity.all():
        for cs in instance.content_sensitivity.all():
            cs.update_sensitivity_media()
    if instance.media_country:
        country = dict(lists.video_countries).get(instance.media_country)
        if country:
            cntry = MediaCountry.objects.filter(title=country).first()
            if cntry:
                cntry.update_country_media()
    if instance.media_language:
        language_title = dict(
            Language.objects.exclude(code__in=["automatic", "automatic-translation"]).values_list("code", "title")
        ).get(instance.media_language)
        if language_title:
            ml = MediaLanguage.objects.filter(title=language_title).first()
            if ml:
                ml.update_language_media()
    # The search vector is written by its own UPDATE, outside update_fields. A
    # scoped save leaves the other columns as stored, and those may be newer than
    # this instance, so index the stored row rather than the instance's stale
    # copy of it (#841). It is still rebuilt on every save: tags are added after
    # the edit form saves and only reach the index on the next one.
    indexed = instance
    if update_fields is not None:
        indexed = Media.objects.select_related("user").filter(pk=instance.pk).first() or instance
    indexed.update_search_vector()
    # A save that leaves the Whisper flags unwritten requests nothing: the encoding pipeline
    # saves a media many times, and Media.delete() saves one that is about to disappear.
    if update_fields is None or WHISPER_FLAG_FIELDS & set(update_fields):
        instance.transcribe_function()


def _schedule_storage_usage_refresh_for_media(media_id):
    try:
        from .storage_usage import schedule_refresh_media_storage_usage
    except ImportError:
        logger.warning("storage_usage module not available; skipping refresh for media %s", media_id)
        return
    try:
        schedule_refresh_media_storage_usage(media_id)
    except Exception:
        logger.warning("Failed to schedule storage usage refresh for media %s", media_id, exc_info=True)


def _invalidate_storage_usage_for_user(user_id):
    try:
        from .storage_usage import invalidate_storage_usage_cache
    except ImportError:
        logger.warning("storage_usage module not available; skipping cache invalidation for user %s", user_id)
        return
    try:
        invalidate_storage_usage_cache(user_id=user_id)
    except Exception:
        logger.warning("Failed to invalidate storage usage cache for user %s", user_id, exc_info=True)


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


def _revoke_encoding_tasks(media_instance):
    """Revoke all pending/running Celery encoding tasks for a media instance.

    Must be called BEFORE the Media is deleted, since CASCADE will
    remove the Encoding records (and their task_ids) from the database.

    Also kills ffmpeg subprocesses directly, because CASCADE may delete
    Encoding records before the revoke signal reaches the worker, leaving
    the task_revoked_handler unable to find the temp_file for cleanup.
    """
    from cms import celery_app

    from .tasks import kill_ffmpeg_process

    encodings = list(
        media_instance.encodings.filter(
            status__in=["pending", "running"],
            task_id__gt="",
        ).values_list("task_id", "temp_file")
    )
    if not encodings:
        return

    for task_id, temp_file in encodings:
        try:
            celery_app.control.revoke(task_id, terminate=True)
            logger.info(f"Revoked encoding task {task_id} for media {media_instance.friendly_token}")
        except Exception as e:
            logger.error(f"Failed to revoke encoding task {task_id} for media {media_instance.friendly_token}: {e}")

        # Kill ffmpeg subprocess directly — don't rely on task_revoked_handler
        # since CASCADE may delete the Encoding before the signal fires
        if temp_file:
            kill_ffmpeg_process(temp_file)


# Deleting a user removes their Media through QuerySet.delete() in
# users/models.py, and CASCADE from the user does the same. Neither calls
# Model.delete(), so the delete hooks of Media stay pre_delete and post_delete
# receivers.
@receiver(pre_delete, sender=Media)
def media_file_pre_delete(sender, instance, **kwargs):
    # Invalidate cache before deletion
    invalidate_media_cache(instance.friendly_token)
    invalidate_media_list_cache()
    _invalidate_storage_usage_for_user(instance.user_id)

    # Invalidate media path cache (for secure file serving)
    invalidate_func = get_invalidate_media_path_cache()
    invalidate_func(instance.id)

    # Revoke any active encoding tasks before CASCADE deletes Encoding records
    _revoke_encoding_tasks(instance)
    instance._chunk_file_paths = list(
        instance.encodings.filter(chunk=True).exclude(chunk_file_path="").values_list("chunk_file_path", flat=True)
    )

    if instance.category.all():
        for category in instance.category.all():
            instance.category.remove(category)
            category.update_category_media()
    if instance.tags.all():
        for tag in instance.tags.all():
            instance.tags.remove(tag)
            tag.update_tag_media()
    if instance.topics.all():
        for topic in instance.topics.all():
            instance.topics.remove(topic)
            topic.update_tag_media()
    if instance.content_sensitivity.all():
        for cs in instance.content_sensitivity.all():
            instance.content_sensitivity.remove(cs)
            cs.update_sensitivity_media()


# A receiver for the reason above media_file_pre_delete.
@receiver(post_delete, sender=Media)
def media_file_delete(sender, instance, **kwargs):
    """
    Deletes file from filesystem
    when corresponding `Media` object is deleted.
    """
    if instance.media_file:
        helpers.rm_file(instance.media_file.path)
    if instance.thumbnail:
        helpers.rm_file(instance.thumbnail.path)
    if instance.uploaded_thumbnail:
        helpers.rm_file(instance.uploaded_thumbnail.path)
    if instance.uploaded_poster:
        helpers.rm_file(instance.uploaded_poster.path)
    if instance.poster:
        helpers.rm_file(instance.poster.path)
    if instance.sprites:
        helpers.rm_file(instance.sprites.path)
    if instance.hls_file:
        helpers.rm_dir(os.path.dirname(instance.hls_file_path))
    # create_hls writes to HLS_DIR/<uid>/<version>/: the version directory above leaves
    # <uid>/ behind, and a failed run leaves output that hls_file never pointed at.
    helpers.rm_dir(os.path.join(settings.HLS_DIR, instance.uid.hex))
    schedule_chunk_file_cleanup(
        getattr(instance, "_chunk_file_paths", ()),
    )
    instance.user.update_user_media()


# A change to a many-to-many relation calls no model method, so the counts
# that depend on one follow m2m_changed.
@receiver(m2m_changed, sender=Media.category.through)
def media_m2m(sender, instance, **kwargs):
    if instance.category.all():
        for category in instance.category.all():
            category.update_category_media()
    if instance.tags.all():
        for tag in instance.tags.all():
            tag.update_tag_media()


# m2m_changed, as above media_m2m.
@receiver(m2m_changed, sender=Media.topics.through)
def media_topics_m2m(sender, instance, action, pk_set, **kwargs):
    # Update topic media counts when topics are added or removed
    if action in ["post_add", "post_remove", "post_clear"]:
        if pk_set:
            # Update specific topics that were added/removed
            topics = Topic.objects.filter(pk__in=pk_set)
            for topic in topics:
                topic.update_tag_media()
        elif action == "post_clear":
            # Update all topics that were associated with this media
            topics = Topic.objects.filter(media=instance)
            for topic in topics:
                topic.update_tag_media()


# m2m_changed, as above media_m2m.
@receiver(m2m_changed, sender=Media.content_sensitivity.through)
def media_content_sensitivity_m2m(sender, instance, action, pk_set, **kwargs):
    if action == "pre_clear":
        instance._cleared_cs_pks = list(
            Media.content_sensitivity.through.objects.filter(media_id=instance.pk).values_list(
                "contentsensitivity_id", flat=True
            )
        )
    elif action in ["post_add", "post_remove", "post_clear"]:
        if pk_set:
            sensitivities = ContentSensitivity.objects.filter(pk__in=pk_set)
            for cs in sensitivities:
                cs.update_sensitivity_media()
        elif action == "post_clear":
            cleared_pks = getattr(instance, "_cleared_cs_pks", [])
            if cleared_pks:
                for cs in ContentSensitivity.objects.filter(pk__in=cleared_pks):
                    cs.update_sensitivity_media()
                del instance._cleared_cs_pks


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
        from .metrics import record_domain_outcome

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


def _count_new_comment(comment):
    Media.objects.filter(pk=comment.media_id).update(comment_count=models.F("comment_count") + 1)
    invalidate_media_cache(comment.media.friendly_token)
    invalidate_media_list_cache()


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


# CASCADE from the Media, the author or the parent comment, as above encoding_file_delete.
@receiver(post_delete, sender=Comment)
def comment_delete(sender, instance, **kwargs):
    Media.objects.filter(pk=instance.media_id, comment_count__gt=0).update(comment_count=models.F("comment_count") - 1)
    invalidate_media_cache(instance.media.friendly_token)
    invalidate_media_list_cache()
    if instance.media.state == "public":
        if settings.UNLISTED_WORKFLOW_MAKE_PRIVATE_UPON_COMMENTARY_DELETE:
            if instance.media.comments.exclude(uid=instance.uid).count() == 0:
                from .media_operations import change_visibility

                change_visibility(instance.media, "unlisted", None)


def delete_composite_thumbnail(friendly_token):
    """Delete cached composite thumbnail so it regenerates on next access."""
    path = os.path.join(settings.MEDIA_ROOT, "composite_thumbnails", f"{friendly_token}.jpg")
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _invalidate_saved_playlist(playlist):
    # The composite thumbnail is kept: a title or description edit does not
    # change the media it tiles, and regenerating it would slow the next page load.
    invalidate_playlist_cache(playlist.friendly_token)


# CASCADE from the owner removes playlists without Playlist.delete().
@receiver(pre_delete, sender=Playlist)
def playlist_pre_delete(sender, instance, **kwargs):
    """Invalidate playlist cache when playlist is deleted."""
    invalidate_playlist_cache(instance.friendly_token)
    delete_composite_thumbnail(instance.friendly_token)


# The owner profile fields PlaylistDetailSerializer embeds in cached payloads:
# description → user_bionote, name → user_display_name, logo →
# user_thumbnail_url, advancedUser → author_is_trusted, is_manager /
# is_superuser → author_is_manager.
CACHED_PLAYLIST_PROFILE_FIELDS = {
    "description",
    "name",
    "logo",
    "advancedUser",
    "is_manager",
    "is_superuser",
}


def invalidate_user_playlists_on_profile_change(user, update_fields):
    """Invalidate cached playlist details when the owner's profile changes. User.save() calls it.

    Cached PlaylistDetail payloads embed owner profile data (bionote, display
    name, thumbnail, role flags), so profile edits must bump those entries.
    Targeted saves that touch none of those fields (e.g. Django's login-time
    `update_fields=["last_login"]`) skip the invalidation; full saves
    (`update_fields=None`) can't be classified, so they always invalidate.
    """
    if update_fields is not None and not (set(update_fields) & CACHED_PLAYLIST_PROFILE_FIELDS):
        return
    friendly_tokens = Playlist.objects.filter(user=user).values_list("friendly_token", flat=True)
    for friendly_token in friendly_tokens:
        invalidate_playlist_cache(friendly_token)


# CASCADE from the playlist or the media, and QuerySet.delete(), remove rows
# without PlaylistMedia.delete().
@receiver(pre_delete, sender=PlaylistMedia)
def playlist_media_delete(sender, instance, **kwargs):
    _invalidate_playlist_entry(instance)


def _invalidate_playlist_entry(entry):
    """Invalidate what shows a playlist entry, after it is written or before it is deleted."""
    invalidate_playlist_cache(entry.playlist.friendly_token)
    invalidate_media_cache(entry.media.friendly_token)
    delete_composite_thumbnail(entry.playlist.friendly_token)


def _invalidate_playlists_after_media_write(instance, created, update_fields):
    """Invalidate cached playlists that contain this media when its
    visibility state changes.

    Playlist payloads (visible items, count, and cover) depend on every state,
    so any transition invalidates them. The composite holds Listed media only
    (see `generate_composite_thumbnail` in files/helpers.py), so it is deleted
    only when the media transitions into or out of the public state. A change
    to review or encoding moves Media in or out of the listings without a
    state change; `media_operations` invalidates those.
    """
    if created:
        return
    # Same rule as the hooks in Media.save(): a scoped save that does not write
    # state leaves the stored state unchanged, whatever the instance holds (#841).
    if update_fields is not None and "state" not in update_fields:
        return
    original_state = instance._original("state")
    if original_state is None:
        return
    # Invalidate after commit so a concurrent read cannot re-cache the old
    # state. Capture the saved values now; the instance may change before then.
    original_states = {instance.pk: original_state}
    new_state = instance.state
    transaction.on_commit(
        lambda: invalidate_playlists_after_state_change(original_states, new_state),
        using=instance._state.db,
    )


def invalidate_playlists_after_state_change(original_states, new_state):
    """Invalidate cached playlists that contain media whose state changed.

    `original_states` maps a Media pk to its state before the change. See
    `_invalidate_playlists_after_media_write`.
    """
    changed = {pk for pk, state in original_states.items() if state != new_state}
    if not changed:
        return
    # The composite holds Listed media only, so it changes only when public is involved.
    composite_changed = {pk for pk in changed if "public" in (original_states[pk], new_state)}
    invalidate_playlists_containing(changed, composite_changed)


def invalidate_playlists_containing(media_ids, composite_media_ids):
    """Invalidate cached playlists that contain any of `media_ids`.

    A playlist that contains any of `composite_media_ids` also loses its composite.
    """
    tokens = {}
    for friendly_token, media_id in PlaylistMedia.objects.filter(media_id__in=media_ids).values_list(
        "playlist__friendly_token", "media_id"
    ):
        tokens[friendly_token] = tokens.get(friendly_token, False) or media_id in composite_media_ids
    for friendly_token, delete_composite in tokens.items():
        if delete_composite:
            delete_composite_thumbnail(friendly_token)
        invalidate_playlist_cache(friendly_token)


class FeaturedVideo(models.Model):
    """
    Tracks featured video scheduling and history.

    Priority logic (highest to lowest), see get_current_featured_media():
    1. Newest active scheduled entry (start_date <= now, end_date null or >= now)
    2. Most recent expired scheduled entry (fallback)
    3. Media.featured=True without a future schedule, newest featured_date first

    Steps 1 and 2 skip a row unless its media is featured, public, reviewed and
    encoded, so hiding or unfeaturing a scheduled media hands the hero back to
    the previous valid row.
    """

    media = models.ForeignKey(
        Media,
        on_delete=models.CASCADE,
        related_name="featured_schedules",
    )
    start_date = models.DateTimeField(help_text="When this video becomes featured. All times are in UTC.")
    end_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Leave empty for no end date (stays featured until replaced).",
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Uncheck to disable this schedule without deleting it. To remove a video from featured listings, uncheck 'Featured' on the Media page.",
    )

    # Audit fields
    created_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    add_date = models.DateTimeField(auto_now_add=True)

    # Track source of the entry
    SOURCE_CHOICES = [
        ("admin", "Django Admin"),
        ("frontend", "Edit Media Page"),
        ("api", "API"),
    ]
    source = models.CharField(
        max_length=20,
        choices=SOURCE_CHOICES,
        default="admin",
    )

    class Meta:
        ordering = ["-start_date"]
        verbose_name = "Featured Video Schedule"
        verbose_name_plural = "Featured Video Schedules"

    def __str__(self):
        return f"{self.media.title} ({self.start_date.strftime('%Y-%m-%d')})"

    def save(self, **kwargs):
        super().save(**kwargs)
        if self.is_active:
            _feature_scheduled_media(self)

    def clean(self):
        """Validate that end_date is after start_date."""
        from django.core.exceptions import ValidationError

        super().clean()

        if self.end_date and self.start_date and self.end_date <= self.start_date:
            raise ValidationError({"end_date": "End date must be after the start date."})


def _record_featured_from_frontend(instance):
    """Create a FeaturedVideo entry for a media whose featured was just turned on."""
    now = timezone.now()

    # Check if there's already an active schedule for this media
    active_schedule_exists = (
        FeaturedVideo.objects.filter(
            media=instance,
            is_active=True,
            start_date__lte=now,
        )
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=now))
        .exists()
    )

    if not active_schedule_exists:
        # Set featured_date directly on the instance so Django Admin displays it immediately
        instance.featured_date = now
        Media.objects.filter(pk=instance.pk).update(featured_date=now)

        FeaturedVideo.objects.create(
            media=instance,
            start_date=now,
            end_date=None,
            source="frontend",
            created_by=getattr(instance, "_current_user", None),
        )


def _feature_scheduled_media(schedule):
    """Put an active schedule's media in the Featured listings, ordered by the schedule's start."""
    Media.objects.filter(pk=schedule.media_id).update(featured=True, featured_date=schedule.start_date)
    invalidate_media_list_cache()
