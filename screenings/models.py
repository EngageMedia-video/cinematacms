import secrets
import uuid
from zoneinfo import available_timezones

from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from imagekit.models import ProcessedImageField
from imagekit.processors import ResizeToFit

from files.models import MEDIA_STATES, Media

CROCKFORD_BASE32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
INVITE_TOKEN_SALT = "screenings.invite-link"
# Visibilities that need no approval from the filmmaker.
OPEN_VISIBILITIES = ("public", "unlisted")


def validate_timezone(name):
    if name not in available_timezones():
        raise ValidationError("%(name)s is not an IANA time zone name.", params={"name": name})


def generate_stream_key():
    return secrets.token_urlsafe(24)


def generate_viewing_code():
    code = "".join(secrets.choice(CROCKFORD_BASE32) for _ in range(8))
    return f"{code[:4]}-{code[4:]}"


class ScreeningStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    PUBLISHED = "published", "Published"


class DoorsOpen(models.IntegerChoices):
    AT_START = 0, "At the start"
    MINUTES_15 = 15, "15 minutes before"
    MINUTES_30 = 30, "30 minutes before"


class CoverCrop(models.TextChoices):
    LEFT = "left", "Left"
    CENTER = "center", "Center"
    RIGHT = "right", "Right"


class PostEventChat(models.TextChoices):
    READ_ONLY = "read_only", "Read only"
    CLOSED = "closed", "Closed"


class Screening(models.Model):
    title = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    pinned_note = models.TextField(blank=True)
    starts_at = models.DateTimeField()
    timezone = models.CharField(max_length=64, validators=[validate_timezone])
    doors_open_minutes = models.PositiveSmallIntegerField(choices=DoorsOpen, default=DoorsOpen.MINUTES_15)
    seat_cap = models.PositiveIntegerField(default=50)
    cover_image = ProcessedImageField(
        upload_to="screening-covers/%Y/%m/%d",
        processors=[ResizeToFit(width=1280, height=None)],
        format="JPEG",
        options={"quality": 85},
        blank=True,
    )
    cover_crop = models.CharField(max_length=8, choices=CoverCrop, default=CoverCrop.LEFT)
    post_event_chat = models.CharField(max_length=16, choices=PostEventChat, default=PostEventChat.READ_ONLY)
    status = models.CharField(max_length=16, choices=ScreeningStatus, default=ScreeningStatus.DRAFT)
    published_at = models.DateTimeField(null=True, blank=True)
    # Unpublished edits to a published Screening. Null when there are none.
    pending_edits = models.JSONField(null=True, blank=True)
    # A secret: whoever holds it can broadcast into the room. Not editable, so the admin never shows it.
    stream_key = models.CharField(max_length=64, unique=True, default=generate_stream_key, editable=False)
    stream_tested_at = models.DateTimeField(null=True, blank=True)
    # Only create_invite_batch() raises this, so the number of a deleted batch is never reused.
    # save() writes it only when update_fields names it.
    last_batch_number = models.PositiveIntegerField(default=0, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(doors_open_minutes__in=DoorsOpen.values), name="screening_valid_doors_open"
            ),
            models.CheckConstraint(condition=models.Q(seat_cap__gte=1), name="screening_seat_cap_positive"),
            models.CheckConstraint(
                condition=models.Q(status=ScreeningStatus.DRAFT, published_at__isnull=True)
                | models.Q(status=ScreeningStatus.PUBLISHED, published_at__isnull=False),
                name="screening_published_at_matches_status",
            ),
        ]

    def __str__(self):
        return self.title

    def save(self, **kwargs):
        # An instance loaded before a batch was created still holds the old counter, and a full save
        # would write it back. So a save of a stored Screening leaves the counter out unless it is named.
        if kwargs.get("update_fields") is None and not self._state.adding and not kwargs.get("force_insert"):
            kwargs["update_fields"] = [
                field.name
                for field in self._meta.concrete_fields
                if not field.primary_key and field.name != "last_batch_number"
            ]
        super().save(**kwargs)

    def clean(self):
        # Each place already taken is promised to one person. seat_cap is None when its own validation failed.
        if self._state.adding or self.seat_cap is None:
            return
        allocated = self.places_allocated
        if self.seat_cap < allocated:
            message = "%(allocated)d places are already taken. The seat cap cannot be lower than that."
            raise ValidationError({"seat_cap": ValidationError(message, params={"allocated": allocated})})

    @property
    def seats_occupied(self):
        # A removed participant holds no seat, even before the seat is released.
        # A deleted account leaves a Participant with neither an account nor a link. Its seat is empty too.
        return (
            Seat.objects.filter(
                participant__screening=self,
                participant__role=ParticipantRole.VIEWER,
                participant__removed_at__isnull=True,
                released_at__isnull=True,
            )
            .filter(models.Q(participant__user__isnull=False) | models.Q(participant__invite_link__isnull=False))
            .count()
        )

    @property
    def places_allocated(self):
        accounts = self.participants.filter(
            role=ParticipantRole.VIEWER, user__isnull=False, removed_at__isnull=True
        ).count()
        # A redeemed link keeps its place when its batch is revoked, and gives it up when its guest is removed.
        links = (
            InviteLink.objects.filter(batch__screening=self)
            .filter(
                models.Q(participant__isnull=True, batch__revoked_at__isnull=True)
                | models.Q(participant__role=ParticipantRole.VIEWER, participant__removed_at__isnull=True)
            )
            .count()
        )
        return accounts + links

    @property
    def free_places(self):
        return self.seat_cap - self.places_allocated


class SegmentKind(models.TextChoices):
    FILM = "film", "Film"
    HOST = "host", "Host"


class ProgrammeSegment(models.Model):
    screening = models.ForeignKey(Screening, on_delete=models.CASCADE, related_name="segments")
    position = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=8, choices=SegmentKind)
    media = models.ForeignKey(Media, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    title = models.CharField(max_length=100, blank=True)
    speaker = models.CharField(max_length=100, blank=True)
    # Host segments only. A film's length is read from its Media.
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    shift_minutes = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            # Deferred, so two segments can swap positions inside one transaction.
            models.UniqueConstraint(
                fields=["screening", "position"],
                deferrable=models.Deferrable.DEFERRED,
                name="programme_segment_unique_position",
            ),
            models.UniqueConstraint(
                fields=["screening", "media"],
                condition=models.Q(media__isnull=False),
                name="programme_segment_unique_film",
            ),
            # duration_seconds__isnull=False is not redundant: PostgreSQL accepts a row whose check is NULL.
            models.CheckConstraint(
                condition=models.Q(kind=SegmentKind.FILM, media__isnull=False, duration_seconds__isnull=True)
                | (
                    models.Q(
                        kind=SegmentKind.HOST,
                        media__isnull=True,
                        duration_seconds__isnull=False,
                        duration_seconds__gte=1,
                    )
                    & ~models.Q(title="")
                ),
                name="programme_segment_film_or_host",
            ),
        ]

    def __str__(self):
        return f"{self.position}. {self.title or self.get_kind_display()}"


class FilmPermission(models.Model):
    screening = models.ForeignKey(Screening, on_delete=models.CASCADE, related_name="film_permissions")
    media = models.ForeignKey(Media, on_delete=models.CASCADE, related_name="+")
    # The Visibility the film had when it was approved, or empty. event_handlers.end_approvals() empties
    # the approval after a change of Visibility; until it has run, is_approval_current compares the two.
    approved_visibility = models.CharField(max_length=20, choices=MEDIA_STATES, blank=True)
    # Null once the approver's account is deleted. The approval itself stays.
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    downloads_disabled = models.BooleanField(default=True)
    replay_permitted = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["screening", "media"], name="film_permission_unique"),
            models.CheckConstraint(
                condition=models.Q(approved_visibility="", approved_by__isnull=True, approved_at__isnull=True)
                | (models.Q(approved_at__isnull=False) & ~models.Q(approved_visibility="")),
                name="film_permission_approval_complete",
            ),
        ]

    def __str__(self):
        return f"Permission for media {self.media_id} in screening {self.screening_id}"

    @property
    def is_approval_current(self):
        """Whether the film may be screened at its present Visibility."""
        return self.media.state in OPEN_VISIBILITIES or self.approved_visibility == self.media.state

    @property
    def is_replay_eligible(self):
        return self.media.state == "public" and self.replay_permitted


class InviteBatch(models.Model):
    screening = models.ForeignKey(Screening, on_delete=models.CASCADE, related_name="invite_batches")
    number = models.PositiveIntegerField()
    label = models.CharField(max_length=100, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name_plural = "invite batches"
        constraints = [
            models.UniqueConstraint(fields=["screening", "number"], name="invite_batch_unique_number"),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="invite_batch_number_positive"),
        ]

    def __str__(self):
        return self.label or f"Single-seat batch {self.number}"

    @property
    def retained_count(self):
        """How many places the batch still holds once it is revoked: one for each guest who is a viewer and not removed."""
        return self.links.filter(participant__role=ParticipantRole.VIEWER, participant__removed_at__isnull=True).count()

    def revoke(self, by):
        InviteBatch.objects.filter(pk=self.pk, revoked_at__isnull=True).update(revoked_at=timezone.now(), revoked_by=by)
        self.refresh_from_db(fields=["revoked_at", "revoked_by"])


class InviteLink(models.Model):
    """One invitation for one guest.

    The token is signed from the id and never stored, so the links can be downloaded again and a copy
    of the database does not contain a usable one.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(InviteBatch, on_delete=models.CASCADE, related_name="links")
    viewing_code = models.CharField(max_length=9, unique=True, default=generate_viewing_code, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.viewing_code

    @property
    def token(self):
        return signing.Signer(salt=INVITE_TOKEN_SALT).sign(self.pk.hex)

    @classmethod
    def from_token(cls, token):
        """Return the link that a token was made for, or None."""
        try:
            link_id = signing.Signer(salt=INVITE_TOKEN_SALT).unsign(token)
        except signing.BadSignature:
            return None
        return cls.objects.filter(pk=link_id).first()

    @property
    def is_usable(self):
        # An unredeemed link stops working when its batch is revoked, so a guest here came before that.
        guest = getattr(self, "participant", None)
        if guest:
            return guest.removed_at is None
        return self.batch.revoked_at is None


class ParticipantRole(models.TextChoices):
    VIEWER = "viewer", "Viewer"
    MODERATOR = "moderator", "Moderator"
    HOST = "host", "Host"


class Participant(models.Model):
    screening = models.ForeignKey(Screening, on_delete=models.CASCADE, related_name="participants")
    # An account or an Invite link. Null for both once the account is deleted, which keeps the chat history.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="screening_participants",
    )
    invite_link = models.OneToOneField(
        InviteLink, null=True, blank=True, on_delete=models.RESTRICT, related_name="participant"
    )
    role = models.CharField(max_length=16, choices=ParticipantRole, default=ParticipantRole.VIEWER)
    display_name = models.CharField(max_length=64, blank=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["screening", "user"],
                condition=models.Q(user__isnull=False),
                name="participant_unique_account",
            ),
            models.CheckConstraint(
                condition=models.Q(user__isnull=True) | models.Q(invite_link__isnull=True),
                name="participant_account_or_link",
            ),
        ]

    def __str__(self):
        return self.display_name or f"Participant {self.pk}"


class SeatReleaseReason(models.TextChoices):
    LEFT = "left", "Left"
    IDLE = "idle", "Away too long"
    MODERATOR = "moderator", "Released by a moderator"
    REMOVED = "removed", "Removed from the screening"


class Seat(models.Model):
    participant = models.ForeignKey(Participant, on_delete=models.CASCADE, related_name="seats")
    claimed_at = models.DateTimeField(default=timezone.now)
    released_at = models.DateTimeField(null=True, blank=True)
    release_reason = models.CharField(max_length=16, choices=SeatReleaseReason, blank=True)
    device_digest = models.CharField(max_length=64)
    # Raised when a newer device takes the seat over, so the older device can tell that it lost the seat.
    generation = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["participant"], condition=models.Q(released_at__isnull=True), name="seat_one_held_per_person"
            ),
            models.CheckConstraint(
                condition=models.Q(released_at__isnull=True, release_reason="")
                | (models.Q(released_at__isnull=False) & ~models.Q(release_reason="")),
                name="seat_release_complete",
            ),
        ]

    def __str__(self):
        return f"Seat {self.pk} of participant {self.participant_id}"


class ChatMessage(models.Model):
    # The author's Screening, stored here so that a room's chat is read through one index.
    screening = models.ForeignKey(Screening, on_delete=models.CASCADE, related_name="chat_messages", db_index=False)
    author = models.ForeignKey(Participant, on_delete=models.CASCADE, related_name="chat_messages")
    # The role when the message was sent. The author's role can change later.
    author_role = models.CharField(max_length=16, choices=ParticipantRole)
    body = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        indexes = [
            models.Index(fields=["screening", "created_at"], name="chat_message_room_time_idx"),
            models.Index(fields=["author", "created_at"], name="chat_message_author_time_idx"),
        ]

    def __str__(self):
        return f"Message {self.pk} from participant {self.author_id}"

    def save(self, **kwargs):
        if self._state.adding:
            self.screening_id = self.author.screening_id
        super().save(**kwargs)


class ReactionEmoji(models.TextChoices):
    LOVE = "❤️", "Love"
    APPLAUSE = "👏", "Applause"
    SADNESS = "😢", "Sadness"
    EXCITEMENT = "🔥", "Excitement"
    SURPRISE = "😮", "Surprise"
    SOLIDARITY = "✊", "Solidarity"
    LAUGHTER = "😂", "Laughter"
    THANKS = "🙏", "Thanks"
    FULL_AGREEMENT = "💯", "Full agreement"


class Reaction(models.Model):
    participant = models.ForeignKey(Participant, on_delete=models.CASCADE, related_name="reactions")
    emoji = models.CharField(max_length=8, choices=ReactionEmoji)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(emoji__in=ReactionEmoji.values), name="reaction_valid_emoji"),
        ]

    def __str__(self):
        return f"{self.emoji} from participant {self.participant_id}"


class ModerationAction(models.TextChoices):
    KEEP_MESSAGE = "keep_message", "Keep message"
    DELETE_MESSAGE = "delete_message", "Delete message"
    MUTE = "mute", "Mute"
    RELEASE_SEAT = "release_seat", "Release seat"
    REMOVE = "remove", "Remove viewer"
    SLOW_MODE = "slow_mode", "Slow mode"
    PIN = "pin", "Pin"
    UNPIN = "unpin", "Unpin"
    CLOSE_CHAT = "close_chat", "Close chat"
    OPEN_CHAT = "open_chat", "Open chat"
    EXTEND = "extend", "Add 5 minutes"
    HOLD = "hold", "Hold"
    RESUME = "resume", "Resume"
    START_NEXT = "start_next", "Start next now"


class ModerationLogEntry(models.Model):
    screening = models.ForeignKey(Screening, on_delete=models.CASCADE, related_name="moderation_log", db_index=False)
    actor = models.ForeignKey(Participant, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=32, choices=ModerationAction)
    target_participant = models.ForeignKey(
        Participant, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    target_message = models.ForeignKey(ChatMessage, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "moderation log entries"
        # Both tables are read one room at a time, in order of time. These indexes also serve the foreign key.
        indexes = [models.Index(fields=["screening", "created_at"], name="moderation_log_room_time_idx")]

    def __str__(self):
        return f"{self.get_action_display()} in screening {self.screening_id}"
