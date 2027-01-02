from django.contrib import admin

from .models import (
    ChatMessage,
    FilmPermission,
    InviteBatch,
    InviteLink,
    ModerationLogEntry,
    Participant,
    ProgrammeSegment,
    Reaction,
    Screening,
    Seat,
)


@admin.register(Screening)
class ScreeningAdmin(admin.ModelAdmin):
    list_display = ["title", "starts_at", "timezone", "status", "seat_cap", "created_by"]
    list_filter = ["status", "starts_at"]
    list_select_related = ["created_by"]
    search_fields = ["title"]
    raw_id_fields = ["created_by"]
    readonly_fields = ["last_batch_number", "created_at", "updated_at"]


@admin.register(ProgrammeSegment)
class ProgrammeSegmentAdmin(admin.ModelAdmin):
    list_display = ["screening", "position", "kind", "media", "title", "shift_minutes"]
    list_select_related = ["screening", "media"]
    search_fields = ["screening__title", "title", "media__title"]
    raw_id_fields = ["screening", "media"]


@admin.register(FilmPermission)
class FilmPermissionAdmin(admin.ModelAdmin):
    list_display = [
        "screening",
        "media",
        "approved_visibility",
        "approved_by",
        "downloads_disabled",
        "replay_permitted",
    ]
    list_select_related = ["screening", "media", "approved_by"]
    search_fields = ["screening__title", "media__title"]
    raw_id_fields = ["screening", "media", "approved_by"]

    def get_readonly_fields(self, request, obj=None):
        # An approval is for one film in one Screening, so a saved row keeps both.
        return ["screening", "media"] if obj else []


@admin.register(Participant)
class ParticipantAdmin(admin.ModelAdmin):
    list_display = ["display_name", "screening", "user", "role", "removed_at"]
    list_filter = ["role"]
    list_select_related = ["screening", "user"]
    search_fields = ["display_name", "user__username", "screening__title"]
    raw_id_fields = ["screening", "user", "invite_link", "invited_by", "removed_by"]

    def get_readonly_fields(self, request, obj=None):
        # Chat, seats and the place a guest's link holds all belong to the Screening the person joined.
        return ["screening", "invite_link"] if obj else []

    def has_delete_permission(self, request, obj=None):
        # A redeemed Invite link is spent only while its Participant exists. Set removed_at to remove someone.
        return False


@admin.register(InviteBatch)
class InviteBatchAdmin(admin.ModelAdmin):
    list_display = ["screening", "number", "label", "created_by", "created_at", "revoked_at"]
    list_select_related = ["screening", "created_by"]
    search_fields = ["screening__title", "label"]
    raw_id_fields = ["created_by", "revoked_by"]

    def get_readonly_fields(self, request, obj=None):
        # The number counts within one Screening, so a batch stays in the Screening that numbered it.
        fields = ["screening", "number"]
        if obj and obj.revoked_at:
            # Revoking frees the places of the unused links, and another batch may have taken them since.
            fields += ["revoked_at", "revoked_by"]
        return fields

    def has_add_permission(self, request):
        # create_invite_batch() assigns the number and checks the free places.
        return False


@admin.register(InviteLink)
class InviteLinkAdmin(admin.ModelAdmin):
    list_display = ["viewing_code", "batch", "created_at"]
    list_select_related = ["batch"]
    search_fields = ["viewing_code"]
    # A link is revoked, and holds its place, through its batch.
    readonly_fields = ["batch", "viewing_code"]

    def has_add_permission(self, request):
        return False


@admin.register(Seat)
class SeatAdmin(admin.ModelAdmin):
    list_display = ["participant", "claimed_at", "released_at", "release_reason"]
    list_filter = ["release_reason"]
    list_select_related = ["participant"]
    raw_id_fields = ["participant"]


@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ["author", "screening", "author_role", "body", "created_at", "deleted_at"]
    list_select_related = ["author", "screening"]
    search_fields = ["body", "author__display_name"]
    raw_id_fields = ["author", "deleted_by"]

    def get_readonly_fields(self, request, obj=None):
        # Always the author's Screening. ChatMessage.save() fills it in when the message is stored,
        # so a stored message keeps its author.
        return ["screening", "author"] if obj else ["screening"]


@admin.register(Reaction)
class ReactionAdmin(admin.ModelAdmin):
    list_display = ["emoji", "participant", "created_at"]
    list_filter = ["emoji"]
    list_select_related = ["participant"]
    raw_id_fields = ["participant"]


@admin.register(ModerationLogEntry)
class ModerationLogEntryAdmin(admin.ModelAdmin):
    list_display = ["created_at", "screening", "action", "actor", "target_participant"]
    list_filter = ["action"]
    list_select_related = ["screening", "actor", "target_participant"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
