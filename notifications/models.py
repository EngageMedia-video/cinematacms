from django.conf import settings
from django.db import models

from . import catalog  # noqa: F401  (defines every type before the choices are built)
from .registry import all_specs, get_spec

NotificationType = models.TextChoices(
    "NotificationType", [(spec.key.upper(), (spec.key, spec.label)) for spec in all_specs()]
)


class Notification(models.Model):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="received_notifications",
        db_index=True,
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="triggered_notifications",
        null=True,
        blank=True,
    )
    notification_type = models.CharField(
        max_length=20,
        choices=NotificationType,
        db_index=True,
    )
    message = models.CharField(max_length=500)
    action_url = models.CharField(max_length=500, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    # The domain fact this notification is about, such as ``comment:42``. Rows from before #1148 have none.
    source_key = models.CharField(max_length=200, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    # False when the Recipient gets this type by email only. The row still backs the duplicate check, the
    # throttle and the email's send-time check, but the in-app list and the unread count leave it out.
    in_app = models.BooleanField(default=True, db_default=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["recipient", "-created_at"],
                name="notif_recipient_created",
            ),
            models.Index(
                fields=["recipient", "is_read"],
                name="notif_recipient_read",
            ),
            models.Index(
                fields=["recipient", "actor", "notification_type"],
                name="notif_dedup_check",
            ),
        ]
        constraints = [
            # Makes notify() idempotent: a handler that runs twice for one event creates each notification once.
            models.UniqueConstraint(
                fields=["recipient", "notification_type", "source_key"],
                condition=models.Q(source_key__isnull=False),
                name="notif_unique_source",
            ),
        ]

    def __str__(self):
        return f"[{self.notification_type}] {self.message} → {self.recipient.username}"

    def mark_as_read(self):
        from django.utils import timezone

        Notification.objects.filter(pk=self.pk, is_read=False).update(is_read=True, read_at=timezone.now())
        self.refresh_from_db()


class NotificationPreference(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_preferences",
    )
    # The user's overrides, per type: a list of Delivery channels, such as {"comment": ["in_app", "email"]}.
    # An empty list means off. A type that is missing follows its registry default.
    channels_by_type = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"NotificationPreference for {self.user.username}"

    def channels_for(self, notification_type) -> tuple[str, ...]:
        return get_spec(notification_type).resolve_channels(self.channels_by_type.get(notification_type))

    def set_channels(self, notification_type, channels) -> None:
        get_spec(notification_type)
        self.channels_by_type = {**self.channels_by_type, notification_type: list(channels)}
