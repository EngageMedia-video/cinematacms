"""Delivery channels: the ways a notification reaches its Recipient.

``notify()`` hands each new notification to every channel the Recipient chose. A channel outside the
database re-checks the preference when it sends. The name avoids ``users.Channel``, which holds followers.
"""

import logging

from django.core.exceptions import ValidationError

from .registry import EMAIL, IN_APP, Rendered

logger = logging.getLogger(__name__)


class DeliveryChannel:
    key: str

    def deliver(self, notification, rendered: Rendered) -> None:
        raise NotImplementedError


class InAppChannel(DeliveryChannel):
    """The ``Notification`` row, with ``in_app`` set, is the in-app notification, so there is nothing more to do."""

    key = IN_APP

    def deliver(self, notification, rendered):
        return None


class EmailChannel(DeliveryChannel):
    """Hand the rendered email to the ``email_delivery`` outbox, which sends it after the commit."""

    key = EMAIL

    def deliver(self, notification, rendered):
        from email_delivery.models import EmailKind
        from email_delivery.service import EmailEnvelope, enqueue

        address = notification.recipient.email
        if not address:
            return None
        try:
            return enqueue(
                EmailEnvelope(
                    recipient=address,
                    subject=rendered.email_subject,
                    text_body=rendered.email_body,
                    email_kind=EmailKind.ACTIVITY_NOTIFICATION,
                    # deliver_email skips the send when the Recipient turned email off in the meantime.
                    preference={"kind": "notification", "id": notification.id},
                )
            )
        except ValidationError:
            # A bad stored address must not roll back the in-app notification with it.
            logger.warning("Skipped the email for notification %s: the message is not valid", notification.id)
            return None


CHANNELS: dict[str, DeliveryChannel] = {channel.key: channel for channel in (InAppChannel(), EmailChannel())}


def email_allowed(notification_id) -> bool:
    """Whether the Recipient of this notification still wants it by email. Used at send time."""

    from .models import Notification
    from .preferences import channels_for

    notification = Notification.objects.select_related("recipient").filter(pk=notification_id).first()
    return bool(notification and EMAIL in channels_for(notification.recipient, notification.notification_type))
