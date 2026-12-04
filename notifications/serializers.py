from django.db import models
from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination

from .models import Notification
from .registry import EMAIL, IN_APP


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


class NotificationChannel(models.TextChoices):
    """The v1 preferences API's value for one type. Part 4 (#1150) replaces it with a list of channels."""

    IN_APP = "in_app", "In-App Only"
    EMAIL = "email", "In-App + Email"
    NONE = "none", "Disabled"


# v1 field name -> notification type
V1_PREFERENCE_FIELDS = {
    "on_comment": "comment",
    "on_reply": "reply",
    "on_like": "like",
    "on_follow": "follow",
    "on_mention": "mention",
    "on_new_media_from_following": "new_media",
    "on_added_to_playlist": "added_to_playlist",
}

_V1_TO_CHANNELS = {
    NotificationChannel.NONE: [],
    NotificationChannel.IN_APP: [IN_APP],
    NotificationChannel.EMAIL: [IN_APP, EMAIL],
}


def v1_channel(channels) -> str:
    if not channels:
        return NotificationChannel.NONE
    return NotificationChannel.EMAIL if EMAIL in channels else NotificationChannel.IN_APP


class NotificationPreferenceSerializer(serializers.Serializer):
    """The v1 shape, one field per type, read from and written to ``channels_by_type``."""

    on_comment = serializers.ChoiceField(choices=NotificationChannel.choices)
    on_reply = serializers.ChoiceField(choices=NotificationChannel.choices)
    on_like = serializers.ChoiceField(choices=NotificationChannel.choices)
    on_follow = serializers.ChoiceField(choices=NotificationChannel.choices)
    on_mention = serializers.ChoiceField(choices=NotificationChannel.choices)
    on_new_media_from_following = serializers.ChoiceField(choices=NotificationChannel.choices)
    on_added_to_playlist = serializers.ChoiceField(choices=NotificationChannel.choices)

    def to_representation(self, instance):
        return {
            field: v1_channel(instance.channels_for(notification_type))
            for field, notification_type in V1_PREFERENCE_FIELDS.items()
        }

    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            instance.set_channels(V1_PREFERENCE_FIELDS[field], _V1_TO_CHANNELS[value])
        instance.save(update_fields=["channels_by_type", "updated_at"])
        return instance
