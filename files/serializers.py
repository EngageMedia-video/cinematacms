from django.db.models import Max, Q
from django.urls import reverse
from django.utils.html import strip_tags
from rest_framework import serializers

from actions.models import MediaAction

from .community_impact_validators import (
    IMPACT_CATEGORY_FIELDS,
    IMPACT_DETAIL_FIELD_DEFAULTS,
    validate_impact_category_fields,
    validate_impact_year,
    validate_trusted_url,
)
from .methods import (
    can_manage_film_impact,
    can_view_private_impact_organiser,
    community_impact_viewer_flags,
    user_can_delete_comment,
    user_can_get_copies,
    user_can_get_upload,
    user_can_manage_media,
)
from .models import (
    Category,
    Comment,
    CommunityImpact,
    ContentSensitivity,
    EncodeProfile,
    HomepagePopup,
    IndexPageFeatured,
    Media,
    MediaLanguage,
    Playlist,
    PlaylistMedia,
    PrivateJournalNote,
    Tag,
    Topic,
    TopMessage,
)

# TODO: put them in a more DRY way


def details_needed_for_viewer(media, request):
    """Only the owner is asked to finish an upload whose details were never saved (#1010)."""
    viewer = getattr(request, "user", None)
    return media.metadata_saved_at is None and viewer is not None and viewer == media.user


class MediaSerializer(serializers.ModelSerializer):
    user = serializers.ReadOnlyField(source="user.username")
    summary = serializers.ReadOnlyField()
    url = serializers.SerializerMethodField()
    api_url = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()
    author_profile = serializers.SerializerMethodField()
    author_thumbnail = serializers.SerializerMethodField()
    details_needed = serializers.SerializerMethodField()

    def get_url(self, obj):
        return self.context["request"].build_absolute_uri(obj.get_absolute_url())

    def get_api_url(self, obj):
        return self.context["request"].build_absolute_uri(obj.get_absolute_url(api=True))

    def get_thumbnail_url(self, obj):
        if not obj.thumbnail_url:
            return None
        return self.context["request"].build_absolute_uri(obj.thumbnail_url)

    def get_author_profile(self, obj):
        return self.context["request"].build_absolute_uri(obj.author_profile())

    def get_author_thumbnail(self, obj):
        return self.context["request"].build_absolute_uri(obj.author_thumbnail())

    def get_details_needed(self, obj):
        return details_needed_for_viewer(obj, self.context.get("request"))

    class Meta:
        model = Media
        read_only_fields = (
            "uid",
            "analytics_revision",
            "friendly_token",
            "user",
            "add_date",
            "summary",
            "views",
            "media_type",
            "state",
            "duration",
            "encoding_status",
            "views",
            "likes",
            "dislikes",
            "reported_times",
            "size",
            "is_reviewed",
            "featured",
            "featured_date",
        )
        fields = (
            "uid",
            "analytics_revision",
            "friendly_token",
            "url",
            "api_url",
            "user",
            "title",
            "description",
            "summary",
            "add_date",
            "views",
            "media_type",
            "state",
            "duration",
            "thumbnail_url",
            "is_reviewed",
            "url",
            "api_url",
            "preview_url",
            "author_name",
            "author_profile",
            "author_thumbnail",
            "author_is_trusted",
            "author_is_manager",
            "encoding_status",
            "views",
            "likes",
            "dislikes",
            "reported_times",
            "featured",
            "featured_date",
            "user_featured",
            "size",
            "media_country_info",
            "categories_info",
            "year_produced",
            "details_needed",
        )


def encodings_for_viewer(media, viewer):
    """The encoded copies of a film, without their addresses when the viewer is not sent the files."""
    encodings_info = media.encodings_info
    if user_can_get_copies(viewer, media):
        return encodings_info
    return {
        resolution: {codec: {**info, "url": None} for codec, info in codecs.items()}
        for resolution, codecs in encodings_info.items()
    }


class HeroPlaybackSerializer(serializers.ModelSerializer):
    poster_url = serializers.SerializerMethodField()
    sprites_url = serializers.SerializerMethodField()
    preview_url = serializers.SerializerMethodField()
    encodings_info = serializers.SerializerMethodField()
    hls_info = serializers.SerializerMethodField()
    subtitles_info = serializers.SerializerMethodField()

    def _absolute_url(self, url):
        if not url:
            return url
        request = self.context.get("request")
        if not request:
            return url
        return request.build_absolute_uri(url)

    def _absolute_encoding_urls(self, value):
        if isinstance(value, dict):
            return {
                key: self._absolute_url(nested)
                if key == "url" and isinstance(nested, str)
                else self._absolute_encoding_urls(nested)
                for key, nested in value.items()
            }
        if isinstance(value, list):
            return [self._absolute_encoding_urls(item) for item in value]
        return value

    def get_poster_url(self, obj):
        return self._absolute_url(obj.poster_url)

    def get_sprites_url(self, obj):
        return self._absolute_url(obj.sprites_url)

    def get_preview_url(self, obj):
        return self._absolute_url(obj.preview_url)

    def get_encodings_info(self, obj):
        # The homepage keeps one answer for all visitors, so it is built for a visitor without a role.
        return self._absolute_encoding_urls(encodings_for_viewer(obj, None))

    def get_hls_info(self, obj):
        return {key: self._absolute_url(url) for key, url in obj.hls_info.items()}

    def get_subtitles_info(self, obj):
        return [
            {
                **subtitle,
                "src": self._absolute_url(subtitle.get("src")),
            }
            for subtitle in obj.subtitles_info
        ]

    class Meta:
        model = Media
        fields = (
            "uid",
            "duration",
            "poster_url",
            "sprites_url",
            "preview_url",
            "thumbnail_time",
            "encodings_info",
            "hls_info",
            "subtitles_info",
        )


class ManageUploadSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()
    details_needed = serializers.SerializerMethodField()

    def get_url(self, obj):
        return self.context["request"].build_absolute_uri(obj.get_absolute_url())

    def get_thumbnail_url(self, obj):
        if not obj.thumbnail_url:
            return None
        return self.context["request"].build_absolute_uri(obj.thumbnail_url)

    def get_details_needed(self, obj):
        return details_needed_for_viewer(obj, self.context.get("request"))

    class Meta:
        model = Media
        fields = (
            "friendly_token",
            "title",
            "url",
            "thumbnail_url",
            "add_date",
            "media_type",
            "encoding_status",
            "state",
            "views",
            "likes",
            "details_needed",
        )


class ManageCommunityImpactSerializer(serializers.ModelSerializer):
    WRITABLE_CATEGORIES = {
        CommunityImpact.SCREENING,
        CommunityImpact.ARTICLE,
        CommunityImpact.REFERENCED,
        CommunityImpact.AWARD,
        CommunityImpact.TEACHING,
        CommunityImpact.FEATURED,
        CommunityImpact.ACADEMIC,
    }

    category_label = serializers.CharField(source="get_category_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    country_label = serializers.CharField(source="get_country_display", read_only=True)
    medium_label = serializers.CharField(source="get_medium_display", read_only=True)
    award_result_label = serializers.CharField(source="get_award_result_display", read_only=True)
    year = serializers.IntegerField(required=False, allow_null=True, validators=[validate_impact_year])
    edit_url = serializers.SerializerMethodField()
    media = serializers.SerializerMethodField()
    user = serializers.SerializerMethodField()
    edited_by = serializers.SerializerMethodField()

    def get_edit_url(self, obj):
        url = reverse("manage_film_impact_edit", args=[obj.uid])
        request = self.context.get("request")
        if request:
            return request.build_absolute_uri(url)
        return url

    def get_media(self, obj):
        url = obj.media.get_absolute_url()
        request = self.context.get("request")
        return {
            "friendly_token": obj.media.friendly_token,
            "title": obj.media.title,
            "url": request.build_absolute_uri(url) if request else url,
        }

    def get_user(self, obj):
        return {
            "username": obj.user.username,
            "name": obj.user.name,
        }

    def get_edited_by(self, obj):
        if obj.edited_by is None:
            return None
        return {
            "username": obj.edited_by.username,
            "name": obj.edited_by.name,
        }

    def validate_details(self, value):
        if len(value.split()) > CommunityImpact.DETAILS_MAX_WORDS:
            raise serializers.ValidationError(f"Details cannot exceed {CommunityImpact.DETAILS_MAX_WORDS} words.")
        return value

    def validate_category(self, value):
        if value not in self.WRITABLE_CATEGORIES:
            raise serializers.ValidationError(f"Category must be one of: {sorted(self.WRITABLE_CATEGORIES)}.")
        return value

    def validate_status(self, value):
        status_options = {choice[0] for choice in CommunityImpact.STATUS_CHOICES}
        if value not in status_options:
            raise serializers.ValidationError(f"Status must be one of: {sorted(status_options)}.")
        return value

    def validate_url(self, value):
        return validate_trusted_url(value)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance is None:
            return attrs

        category = attrs.get("category", self.instance.category)
        # The manage page resends the unchanged category on every save, so only a new
        # category or a submitted detail field means the category fields need checking.
        changes_details = category != self.instance.category or any(
            field in attrs for field in IMPACT_DETAIL_FIELD_DEFAULTS
        )
        if changes_details and category in IMPACT_CATEGORY_FIELDS:
            current = {field: getattr(self.instance, field) for field in IMPACT_DETAIL_FIELD_DEFAULTS}
            cleaned = validate_impact_category_fields({**current, **attrs, "category": category})
            attrs.update({field: cleaned[field] for field in IMPACT_DETAIL_FIELD_DEFAULTS})

        # Legacy entries have no year, so their event date is the only date they have.
        year = attrs.get("year", self.instance.year)
        event_date = attrs.get("event_date", self.instance.event_date)
        if year is None and event_date is None:
            raise serializers.ValidationError({"event_date": ["This entry has no year, so it needs an event date."]})
        return attrs

    class Meta:
        model = CommunityImpact
        read_only_fields = (
            "uid",
            "category_label",
            "status_label",
            "country_label",
            "medium_label",
            "award_result_label",
            "media",
            "user",
            "add_date",
            "edit_date",
            "edited_by",
            "edit_url",
        )
        fields = (
            "uid",
            "title",
            "category",
            "category_label",
            "status",
            "status_label",
            "details",
            "media",
            "user",
            "event_date",
            "year",
            "is_online",
            "city",
            "country",
            "country_label",
            "organiser",
            "organiser_private",
            "creator",
            "term",
            "publication",
            "medium",
            "medium_label",
            "award_result",
            "award_result_label",
            "add_date",
            "edit_date",
            "edited_by",
            "url",
            "edit_url",
        )


# Spacing (seconds) at which sprite sheets were generated before Media.sprite_num_secs
# existed. Fixed by history (the old generator hardcoded a 10s fallback), so legacy rows
# must report this value regardless of the current SPRITE_NUM_SECS setting.
LEGACY_SPRITE_NUM_SECS = 10


class SingleMediaSerializer(serializers.ModelSerializer):
    user = serializers.ReadOnlyField(source="user.username")
    url = serializers.SerializerMethodField()
    user_has_liked = serializers.SerializerMethodField()
    user_has_reported = serializers.SerializerMethodField()
    user_has_disliked = serializers.SerializerMethodField()
    community_impacts = serializers.SerializerMethodField()
    sprite_num_secs = serializers.SerializerMethodField()
    analytics_revision = serializers.SerializerMethodField()
    hero_measurement_token = serializers.SerializerMethodField()
    page_measurement_token = serializers.SerializerMethodField()
    audience_group = serializers.SerializerMethodField()
    user_can_manage_media = serializers.SerializerMethodField()
    encodings_info = serializers.SerializerMethodField()
    original_media_url = serializers.SerializerMethodField()

    def _viewer(self):
        return getattr(self.context.get("request"), "user", None)

    def get_encodings_info(self, obj) -> dict:
        return encodings_for_viewer(obj, self._viewer())

    def get_original_media_url(self, obj) -> str | None:
        return obj.original_media_url if user_can_get_upload(self._viewer(), obj) else None

    def get_analytics_revision(self, obj):
        from django.conf import settings

        return str(obj.analytics_revision) if settings.ANALYTICS_ENABLED else None

    def get_hero_measurement_token(self, obj):
        from django.conf import settings

        if not settings.ANALYTICS_ENABLED:
            return None
        from cms.playback_analytics import measurement_token

        return measurement_token(obj, "hero")

    def get_page_measurement_token(self, obj):
        # Same grant view_media renders, for playlist items played in place.
        from django.conf import settings

        if not settings.ANALYTICS_ENABLED or obj.state == "private" or obj.media_type not in ("video", "audio"):
            return None
        from cms.playback_analytics import measurement_token

        return measurement_token(obj, "page")

    def get_audience_group(self, obj):
        # Same coarse audience group a public media page renders.
        from django.conf import settings

        if not settings.ANALYTICS_ENABLED or obj.state != "public":
            return None
        from cms.analytics import visitor_segment

        request = self.context.get("request")
        return visitor_segment(request.user) if request else None

    def get_user_can_manage_media(self, obj):
        request = self.context.get("request")
        return user_can_manage_media(getattr(request, "user", None), obj)

    def get_url(self, obj):
        return self.context["request"].build_absolute_uri(obj.get_absolute_url())

    def get_sprite_num_secs(self, obj):
        # Seconds between consecutive sprite-sheet frames. The thumbnail selector needs
        # this to map a chosen tile back to its exact timestamp (tile i -> i * value),
        # which must match how files/sprites.py extracted the tiles for THIS media. Long
        # videos use a widened interval, so this is stored per-media.
        #
        # Legacy rows created before sprite_num_secs existed have a null field. Their
        # sheets were ALWAYS generated at a fixed 10s (the old code used a hardcoded
        # getattr(settings, "SPRITE_NUM_SECS", 10) and the setting was never defined), so
        # we fall back to the historical constant 10 — NOT the live setting. Using the
        # current setting would remap those legacy sheets to the wrong timestamps if an
        # admin ever changes SPRITE_NUM_SECS.
        return obj.sprite_num_secs or LEGACY_SPRITE_NUM_SECS

    def get_user_has_liked(self, obj):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            return MediaAction.objects.filter(media=obj, user=request.user, action="like").exists()
        return False

    def get_user_has_reported(self, obj):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            return MediaAction.objects.filter(media=obj, user=request.user, action="report").exists()
        return False

    def get_user_has_disliked(self, obj):
        request = self.context.get("request")
        if request and request.user.is_authenticated:
            return MediaAction.objects.filter(media=obj, user=request.user, action="dislike").exists()
        return False

    def get_community_impacts(self, obj):
        request = self.context.get("request")
        viewer = getattr(request, "user", None)
        authenticated = bool(viewer is not None and viewer.is_authenticated)

        # Everyone sees approved entries. A waiting entry is shown to its author, the
        # film's owner, and film impact managers, who can act on it from the film page.
        visible = Q(status=CommunityImpact.APPROVED)
        if authenticated and (can_manage_film_impact(viewer) or obj.user_id == viewer.id):
            visible |= Q(status=CommunityImpact.WAITING_APPROVAL)
        elif authenticated:
            visible |= Q(status=CommunityImpact.WAITING_APPROVAL, user_id=viewer.id)

        entries = obj.community_impacts.select_related("user").filter(visible)
        grouped = {key: [] for key, _label in CommunityImpact.CATEGORY_CHOICES}
        for entry in entries:
            if entry.category == CommunityImpact.SAVES:
                continue
            data = CommunityImpactSerializer(entry, context=self.context).data
            data.update(community_impact_viewer_flags(viewer, entry, obj.user_id))
            grouped[entry.category].append(data)

        playlist_items = PlaylistMedia.objects.filter(media=obj)
        latest_save = playlist_items.aggregate(latest=Max("action_date"))["latest"]
        grouped[CommunityImpact.SAVES] = {
            "entries": [],
            "lastEventAt": latest_save.isoformat() if latest_save else "",
            "totalCount": {
                "saves": playlist_items.values("playlist__user").distinct().count(),
                "playlists": playlist_items.values("playlist_id").distinct().count(),
            },
            "playlists": self._community_impact_playlists(playlist_items),
        }
        return grouped

    # Playlists have no privacy setting, so every playlist holding the film is listed.
    COMMUNITY_IMPACT_PLAYLIST_LIMIT = 50

    def _community_impact_playlists(self, playlist_items):
        playlists = (
            Playlist.objects.filter(id__in=playlist_items.values("playlist_id"))
            .select_related("user")
            .order_by("-add_date")[: self.COMMUNITY_IMPACT_PLAYLIST_LIMIT]
        )
        return [
            {
                "friendly_token": playlist.friendly_token,
                "title": playlist.title,
                "url": playlist.get_absolute_url(),
                "add_date": playlist.add_date.isoformat(),
                "curator_name": playlist.user.name or playlist.user.username,
                "curator_url": playlist.user.get_absolute_url(),
            }
            for playlist in playlists
        ]

    class Meta:
        model = Media
        read_only_fields = (
            "uid",
            "friendly_token",
            "user",
            "add_date",
            "views",
            "media_type",
            "state",
            "duration",
            "encoding_status",
            "views",
            "likes",
            "dislikes",
            "reported_times",
            "size",
            "video_height",
            "is_reviewed",
        )
        fields = (
            "uid",
            "analytics_revision",
            "hero_measurement_token",
            "page_measurement_token",
            "audience_group",
            "user_can_manage_media",
            "url",
            "user",
            "title",
            "description",
            "summary",
            "add_date",
            "edit_date",
            "media_type",
            "state",
            "duration",
            "thumbnail_url",
            "poster_url",
            "thumbnail_time",
            "url",
            "sprites_url",
            "sprite_num_secs",
            "preview_url",
            "author_name",
            "author_profile",
            "author_thumbnail",
            "author_is_trusted",
            "author_is_manager",
            "encodings_info",
            "encoding_status",
            "views",
            "likes",
            "dislikes",
            "reported_times",
            "user_featured",
            "original_media_url",
            "size",
            "video_height",
            "enable_comments",
            "categories_info",
            "topics_info",
            "is_reviewed",
            "company",
            "website",
            "add_subtitle_url",
            "edit_url",
            "media_country_info",
            "media_language_info",
            "license_info",
            "tags_info",
            "content_sensitivity_info",
            "hls_info",
            "is_encrypted",
            "subtitles_info",
            "ratings_info",
            "community_impacts",
            "allow_download",
            "year_produced",
            "user_has_liked",
            "user_has_reported",
            "user_has_disliked",
        )


class MediaSearchSerializer(serializers.ModelSerializer):
    url = serializers.SerializerMethodField()

    def get_url(self, obj):
        return self.context["request"].build_absolute_uri(obj.get_absolute_url())

    class Meta:
        model = Media
        fields = (
            "title",
            "summary",
            "author_name",
            "author_profile",
            "thumbnail_url",
            "add_date",
            "views",
            "friendly_token",
            "duration",
            "url",
            "media_type",
            "preview_url",
            "media_country_info",
            "categories_info",
        )


class EncodeProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = EncodeProfile
        fields = ("name", "extension", "resolution", "codec", "description")


class CategorySerializer(serializers.ModelSerializer):
    user = serializers.ReadOnlyField(source="user.username")

    class Meta:
        model = Category
        fields = (
            "title",
            "description",
            "is_global",
            "media_count",
            "user",
            "thumbnail_url",
            "color",
        )


class TopicSerializer(serializers.ModelSerializer):
    class Meta:
        model = Topic
        fields = ("title", "media_count", "thumbnail_url")


class ContentSensitivitySerializer(serializers.ModelSerializer):
    class Meta:
        model = ContentSensitivity
        fields = ("title", "media_count")


class MediaLanguageSerializer(serializers.ModelSerializer):
    class Meta:
        model = MediaLanguage
        fields = ("title", "thumbnail_url", "media_count")


class TagSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tag
        fields = ("title", "media_count", "thumbnail_url")


class PlaylistViewerFieldsMixin(serializers.Serializer):
    """Count and cover limited to the media the requesting viewer can see."""

    media_count = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()

    def _viewer(self):
        request = self.context.get("request")
        return request.user if request else None

    def get_media_count(self, obj):
        return obj.visible_media_count(self._viewer())

    def get_thumbnail_url(self, obj):
        return obj.visible_thumbnail_url(self._viewer())


class PlaylistSerializer(PlaylistViewerFieldsMixin, serializers.ModelSerializer):
    user = serializers.ReadOnlyField(source="user.username")

    class Meta:
        model = Playlist
        read_only_fields = ("add_date", "user", "uid")
        fields = (
            "uid",
            "add_date",
            "title",
            "description",
            "user",
            "media_count",
            "url",
            "api_url",
            "thumbnail_url",
        )


class PlaylistDetailSerializer(PlaylistViewerFieldsMixin, serializers.ModelSerializer):
    user = serializers.ReadOnlyField(source="user.username")
    user_display_name = serializers.ReadOnlyField(source="user.name")
    user_bionote = serializers.ReadOnlyField(source="user.description")
    author_is_trusted = serializers.ReadOnlyField(source="user.advancedUser")
    author_is_manager = serializers.SerializerMethodField()

    def get_author_is_manager(self, obj):
        return obj.user.is_superuser or obj.user.is_manager

    class Meta:
        model = Playlist
        read_only_fields = ("add_date", "user", "uid")
        fields = (
            "uid",
            "title",
            "add_date",
            "user_thumbnail_url",
            "description",
            "user",
            "user_display_name",
            "user_bionote",
            "author_is_trusted",
            "author_is_manager",
            "media_count",
            "url",
            "thumbnail_url",
            "composite_thumbnail_url",
        )


class PlaylistEntrySerializer(serializers.Serializer):
    playlist_media_id = serializers.IntegerField()


class CommentSerializer(serializers.ModelSerializer):
    author_profile = serializers.ReadOnlyField(source="user.get_absolute_url")
    author_name = serializers.ReadOnlyField(source="user.name")
    author_thumbnail_url = serializers.ReadOnlyField(source="user.thumbnail_url")
    author_is_trusted = serializers.ReadOnlyField(source="user.advancedUser")
    author_is_manager = serializers.SerializerMethodField()
    can_delete = serializers.SerializerMethodField()

    def get_author_is_manager(self, obj):
        return obj.user.is_superuser or obj.user.is_manager

    def get_can_delete(self, obj):
        # The UI shows its delete control from this flag, so it has to come from
        # the same rule the delete endpoint enforces.
        request = self.context.get("request")
        return user_can_delete_comment(getattr(request, "user", None), obj)

    class Meta:
        model = Comment
        read_only_fields = ("add_date", "uid")
        fields = (
            "add_date",
            "text",
            "parent",
            "author_thumbnail_url",
            "author_profile",
            "author_name",
            "author_is_trusted",
            "author_is_manager",
            "can_delete",
            "media_url",
            "uid",
        )


class PrivateJournalNoteSerializer(serializers.ModelSerializer):
    timestamp_seconds = serializers.FloatField(min_value=0, required=False, default=0)

    class Meta:
        model = PrivateJournalNote
        read_only_fields = ("uid", "add_date", "edit_date")
        fields = (
            "uid",
            "text",
            "timestamp_seconds",
            "add_date",
            "edit_date",
        )

    def validate_text(self, value):
        text = strip_tags(value or "").strip()
        if not text:
            raise serializers.ValidationError("This field may not be blank.")
        return text


class CommunityImpactSerializer(serializers.ModelSerializer):
    author_name = serializers.ReadOnlyField(source="user.name")
    author_username = serializers.ReadOnlyField(source="user.username")
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    category_label = serializers.CharField(source="get_category_display", read_only=True)
    country_label = serializers.CharField(source="get_country_display", read_only=True)
    medium_label = serializers.CharField(source="get_medium_display", read_only=True)
    award_result_label = serializers.CharField(source="get_award_result_display", read_only=True)
    year = serializers.IntegerField(required=False, allow_null=True, validators=[validate_impact_year])

    WRITABLE_CATEGORIES = {
        CommunityImpact.SCREENING,
        CommunityImpact.ARTICLE,
        CommunityImpact.REFERENCED,
        CommunityImpact.AWARD,
        CommunityImpact.TEACHING,
    }

    class Meta:
        model = CommunityImpact
        read_only_fields = (
            "uid",
            "add_date",
            "edit_date",
            "author_name",
            "author_username",
            "status",
            "status_label",
            "category_label",
            "country_label",
            "medium_label",
            "award_result_label",
        )
        fields = (
            "uid",
            "category",
            "category_label",
            "status",
            "status_label",
            "title",
            "details",
            "event_date",
            "year",
            "is_online",
            "city",
            "country",
            "country_label",
            "organiser",
            "organiser_private",
            "creator",
            "term",
            "publication",
            "medium",
            "medium_label",
            "award_result",
            "award_result_label",
            "url",
            "add_date",
            "edit_date",
            "author_name",
            "author_username",
        )

    def validate_details(self, value):
        if len(value.split()) > CommunityImpact.DETAILS_MAX_WORDS:
            raise serializers.ValidationError(f"Details cannot exceed {CommunityImpact.DETAILS_MAX_WORDS} words.")
        return value

    def validate_category(self, value):
        if value not in self.WRITABLE_CATEGORIES:
            raise serializers.ValidationError(f"Category must be one of: {sorted(self.WRITABLE_CATEGORIES)}.")
        return value

    def validate_url(self, value):
        return validate_trusted_url(value)

    def validate(self, attrs):
        return validate_impact_category_fields(super().validate(attrs))

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        viewer = getattr(request, "user", None)
        if instance.organiser_private and not can_view_private_impact_organiser(viewer, instance):
            data["organiser"] = ""
        return data


class CommunityImpactEditSerializer(CommunityImpactSerializer):
    """Partial edit of an entry from the film page. The category stays fixed, and the
    category fields are checked on the merged entry, as moderation edits are."""

    def validate_category(self, value):
        if value != self.instance.category:
            raise serializers.ValidationError("The category cannot be changed.")
        return value

    def validate(self, attrs):
        attrs = serializers.ModelSerializer.validate(self, attrs)
        attrs.pop("category", None)
        category = self.instance.category
        if category in IMPACT_CATEGORY_FIELDS:
            current = {field: getattr(self.instance, field) for field in IMPACT_DETAIL_FIELD_DEFAULTS}
            cleaned = validate_impact_category_fields({**current, **attrs, "category": category})
            attrs.update({field: cleaned[field] for field in IMPACT_DETAIL_FIELD_DEFAULTS})
        return attrs


class TopMessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = TopMessage
        fields = ("add_date", "text", "active")


class HomepagePopupSerializer(serializers.ModelSerializer):
    class Meta:
        model = HomepagePopup
        fields = ("popup_image_url", "url")


class IndexPageFeaturedSerializer(serializers.ModelSerializer):
    api_url = serializers.SerializerMethodField()
    url = serializers.SerializerMethodField()

    def get_api_url(self, obj):
        return self.context["request"].build_absolute_uri(obj.api_url)

    def get_url(self, obj):
        return self.context["request"].build_absolute_uri(obj.url)

    class Meta:
        model = IndexPageFeatured
        fields = ("title", "url", "api_url", "ordering", "active", "text")
