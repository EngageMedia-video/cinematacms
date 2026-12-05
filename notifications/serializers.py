from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination

from .models import Notification, NotificationPreference


class NotificationActorSerializer(serializers.Serializer):
    username = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)
    thumbnail_url = serializers.SerializerMethodField()
    url = serializers.SerializerMethodField()

    def get_thumbnail_url(self, obj):
        thumb = obj.thumbnail_url()
        if thumb and "request" in self.context:
            return self.context["request"].build_absolute_uri(thumb)
        return None

    def get_url(self, obj):
        return obj.get_absolute_url()


class NotificationSerializer(serializers.ModelSerializer):
    actor = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = [
            "id",
            "notification_type",
            "message",
            "action_url",
            "is_read",
            "actor",
            "metadata",
            "created_at",
            "read_at",
        ]

    def get_actor(self, obj):
        # A moderation result comes from Cinemata; it does not say which moderator acted.
        if obj.actor is None or obj.metadata.get("sender") == "cinemata":
            return None
        return NotificationActorSerializer(obj.actor, context=self.context).data


class NotificationPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class NotificationPreferenceSerializer(serializers.ModelSerializer):
    # Admins (managers) and superadmins see the admin layout of the Community Impact
    # settings; everyone else, editors and curators included, sees the regular one.
    is_admin = serializers.SerializerMethodField()

    class Meta:
        model = NotificationPreference
        fields = [
            "on_comment",
            "on_reply",
            "on_like",
            "on_follow",
            "on_mention",
            "on_new_media_from_following",
            "on_added_to_playlist",
            "on_impact_added_to_film",
            "on_impact_changed_on_film",
            "on_impact_reviewed",
            "on_impact_deleted",
            "on_impact_thanked",
            "is_admin",
        ]

    def get_is_admin(self, obj):
        from files.methods import is_mediacms_manager

        return is_mediacms_manager(obj.user)
