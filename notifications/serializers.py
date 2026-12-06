from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination

from .models import Notification
from .preferences import settings_categories
from .registry import DELIVERY_CHANNEL_LABELS, DELIVERY_CHANNELS, IN_APP, get_spec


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
        if obj.actor is None:
            return None
        return NotificationActorSerializer(obj.actor, context=self.context).data


class NotificationPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class ChannelsByTypeSerializer(serializers.Serializer):
    """A change to some types' Delivery channels: ``{"channels_by_type": {"like": [], "comment": ["in_app"]}}``.

    Types left out keep their current choice.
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
            if len(set(channels)) != len(channels):
                errors[key] = "Each delivery channel can appear once."
            elif channels and IN_APP not in channels:
                errors[key] = "Another delivery channel needs the in-app notification."
            elif not channels and not spec.user_can_disable:
                errors[key] = "This notification cannot be turned off."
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
                        "user_can_disable": spec.user_can_disable,
                        "channels": list(preferences.channels_for(spec.key)),
                    }
                    for spec in specs
                ],
            }
            for category, specs in settings_categories()
        ],
    }
