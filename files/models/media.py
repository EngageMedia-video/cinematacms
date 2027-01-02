"""Media, the files and fields it stores, its write and delete hooks, and featured scheduling.

The modules that define a model with a foreign key to Media import this module when they load.
Media's methods use their models and helpers, which Python looks up only when a method runs, so
this module imports them at its end, after Media exists."""

import json
import logging
import os
import random
import time
import uuid
from functools import partial
from types import MappingProxyType

import m3u8
import waffle
from django.apps import apps
from django.conf import settings
from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVectorField
from django.core.files import File
from django.core.validators import RegexValidator
from django.db import DatabaseError, connection, models, transaction
from django.db.models import Q
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.html import strip_tags
from imagekit.models import ProcessedImageField
from imagekit.models.fields.files import ProcessedImageFieldFile
from imagekit.processors import ResizeToFit

from cms.cache_telemetry import owned_cache
from cms.error_tracking import capture_unexpected_exception
from cms.observability import inject_trace_headers

from .. import helpers, lists
from ..cache_utils import clear_media_permission_cache
from ..methods import is_media_allowed_type
from ..query_cache import (
    invalidate_media_cache,
    invalidate_media_list_cache,
)
from ..stop_words import STOP_WORDS

logger = logging.getLogger("files.models")

# Import at module level to avoid circular import
# Note: This will be imported lazily when needed
_invalidate_media_path_cache = None


def get_invalidate_media_path_cache():
    """Lazy import to avoid circular dependency."""
    global _invalidate_media_path_cache
    if _invalidate_media_path_cache is None:
        from ..secure_media_views import invalidate_media_path_cache

        _invalidate_media_path_cache = invalidate_media_path_cache
    return _invalidate_media_path_cache


transcription_dispatch_cache = owned_cache.bind("whisper_dispatch")
WHISPER_FLAG_FIELDS = frozenset({"allow_whisper_transcribe", "allow_whisper_transcribe_and_translate"})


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


def original_media_file_path(instance, filename):
    file_name = f"{instance.uid.hex}.{helpers.get_file_name(filename)}"
    return settings.MEDIA_UPLOAD_DIR + f"user/{instance.user.username}/{file_name}"


def original_thumbnail_file_path(instance, filename):
    return settings.THUMBNAIL_UPLOAD_DIR + f"user/{instance.user.username}/{filename}"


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
    _ORIGINAL_FIELDS = frozenset({"thumbnail_time", "uploaded_poster", "state", "password", "is_encrypted", "user_id"})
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

    def refresh_from_db(self, using=None, fields=None, from_queryset=None):
        """Reload columns, and record the reloaded values as the ones save() compares against.

        Django also loads a deferred column through this method. Both fields and
        from_queryset can leave a column out, and an edit to that column must still
        read as an edit. A placeholder marks which columns Django did not reload.
        """
        values = vars(self)
        before = {name: values[name] for name in self._ORIGINAL_FIELDS.intersection(values)}
        placeholder = object()
        values.update(dict.fromkeys(before, placeholder))
        try:
            super().refresh_from_db(using=using, fields=fields, from_queryset=from_queryset)
        finally:
            kept = {name: value for name, value in before.items() if values[name] is placeholder}
            values.update(kept)
        reloaded = self._ORIGINAL_FIELDS.intersection(values).difference(kept)
        self._record_originals(self, reloaded)
        self._skipped_originals -= reloaded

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
        deferred save. So does an owner this instance loaded and did not change, or
        the save would undo an owner change made since.
        """
        deferred = self.get_deferred_fields()
        # A deferred owner is left out below. Reading it here would load it.
        kept_owner = (
            not self._state.adding and "user_id" not in deferred and self.user_id == self._original("user_id")  # pyright: ignore[reportAttributeAccessIssue]
        )
        skipped = self._SINGLE_WRITER_COLUMNS | ({"user"} if kept_owner else set())
        return frozenset(
            field.name
            for field in self._meta.concrete_fields
            if not field.primary_key and field.attname not in deferred and field.name not in skipped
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
                from .. import tasks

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
            from ..media_operations import prepare_new_media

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
        # Invalidate permission cache if state, password or owner changed
        state_changed = persists("state") and self.state != self._original("state")
        password_changed = persists("password") and self.password != self._original("password")
        owner_id = self.user_id  # pyright: ignore[reportAttributeAccessIssue]
        owner_changed = (persists("user") or persists("user_id")) and owner_id != self._original("user_id")
        if self.pk and (state_changed or password_changed or owner_changed):
            self._invalidate_permission_cache()
            # Also run on commit.
            if transaction.get_connection().in_atomic_block:
                transaction.on_commit(self._invalidate_permission_cache)
            if state_changed:
                self.mark_as_stored("state")
            if password_changed:
                self.mark_as_stored("password")
            if owner_changed:
                self.mark_as_stored("user_id")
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
                from .. import tasks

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

        from .. import tasks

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
        Called automatically when media state, password or owner changes.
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
                from ..media_operations import change_visibility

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
            from ..media_operations import set_encoding_status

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
        from .. import tasks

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
        from .. import tasks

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

        task_kwargs = {"force": force}
        task_kwargs.update(extra_kwargs)
        try:
            tasks.encode_media.apply_async(
                args=[self.friendly_token, profile.id, encoding.id, ""],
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
        from .. import tasks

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
        from ..media_operations import set_encoding_status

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
            from .. import tasks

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


class ExistingURL(models.Model):
    url = models.CharField(max_length=200, unique=True)

    def __str__(self):
        return self.url


class TranscriptionRequest(models.Model):
    # helper model to assess whether a Whisper transcription request is already in place
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="transcriptionrequests")
    add_date = models.DateTimeField(auto_now_add=True)
    translate_to_english = models.BooleanField(default=False)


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


def _invalidate_storage_usage_for_user(user_id):
    try:
        from ..storage_usage import invalidate_storage_usage_cache
    except ImportError:
        logger.warning("storage_usage module not available; skipping cache invalidation for user %s", user_id)
        return
    try:
        invalidate_storage_usage_cache(user_id=user_id)
    except Exception:
        logger.warning("Failed to invalidate storage usage cache for user %s", user_id, exc_info=True)


def _revoke_encoding_tasks(media_instance):
    """Revoke all pending/running Celery encoding tasks for a media instance.

    Must be called BEFORE the Media is deleted, since CASCADE will
    remove the Encoding records (and their task_ids) from the database.

    Also kills ffmpeg subprocesses directly, because CASCADE may delete
    Encoding records before the revoke signal reaches the worker, leaving
    the task_revoked_handler unable to find the temp_file for cleanup.
    """
    from cms import celery_app

    from ..tasks import kill_ffmpeg_process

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


# Imported here, after Media exists: these modules import Media from this one when they load.
from .encoding import (  # noqa: E402
    ENCODE_PRIORITY_FIRST,
    ENCODE_RESOLUTIONS_KEYS,
    EncodeProfile,
    Encoding,
    _schedule_storage_usage_after_media_write,
    encode_priority,
    schedule_chunk_file_cleanup,
)
from .playlist import _invalidate_playlists_after_media_write  # noqa: E402
from .taxonomy import (  # noqa: E402
    Language,
    License,
    MediaCountry,
    MediaLanguage,
    RatingCategory,
)
