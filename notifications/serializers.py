from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination

from .models import Notification
from .preferences import settings_categories
from .registry import DELIVERY_CHANNEL_LABELS, DELIVERY_CHANNELS, get_spec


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

    @extend_schema_field(NotificationActorSerializer(allow_null=True))
    def get_actor(self, obj):
        # A moderation result comes from Cinemata; it does not say which moderator acted.
        if obj.actor is None or obj.metadata.get("sender") == "cinemata":
            return None
        return NotificationActorSerializer(obj.actor, context=self.context).data


class NotificationPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class ChannelsByTypeSerializer(serializers.Serializer):
    """A change to some types' Delivery channels: ``{"channels_by_type": {"like": [], "comment": ["email"]}}``.

    Types left out keep their current choice. The view passes the user in the context as ``user``.
    """

    channels_by_type = serializers.DictField(
        child=serializers.ListField(child=serializers.ChoiceField(choices=DELIVERY_CHANNELS)),
        allow_empty=False,
    )

    def validate_channels_by_type(self, value):
        errors = {}
        cleaned = {}
        for key, channels in value.items():
            try:
                spec = get_spec(key)
            except LookupError:
                errors[key] = "Unknown notification type."
                continue
            if not spec.is_shown_to(self.context["user"]):
                errors[key] = "This notification is not on your settings page."
            elif not spec.user_can_disable:
                errors[key] = "This notification cannot be changed."
            elif len(set(channels)) != len(channels):
                errors[key] = "Each delivery channel can appear once."
            else:
                cleaned[key] = [channel for channel in DELIVERY_CHANNELS if channel in channels]
        if errors:
            raise serializers.ValidationError(errors)
        return cleaned


def preferences_page(preferences) -> dict:
    """The settings page: the Delivery channels, then each type by category with the user's choice."""

    return {
        "delivery_channels": [
            {"key": channel, "label": DELIVERY_CHANNEL_LABELS[channel]} for channel in DELIVERY_CHANNELS
        ],
        "categories": [
            {
                "key": category.key,
                "label": category.label,
                "types": [
                    {
                        "key": spec.key,
                        "label": spec.label,
                        "description": spec.description,
                        "group": spec.group,
                        "user_can_disable": spec.user_can_disable,
                        "channels": list(preferences.channels_for(spec.key)),
                    }
                    for spec in specs
                ],
            }
            for category, specs in settings_categories(preferences.user)
        ],
    }
