"""Create notifications: ``notify()`` for one Recipient and ``notify_many()`` for many.

Call them from a notification handler in ``notifications/event_handlers.py``, never from a view: domain code
emits a Domain event instead. Every notification passes the same rules, in this order:

1. No notification to the Actor about their own change, except a Confirmation.
2. Nothing for a type the Recipient turned off.
3. Nothing when the Recipient already has this type for this ``source_key``, so a repeated run is harmless.
4. The throttle: nothing when the Recipient got this type from this Actor about the same target inside the
   type's window. The target is identified by the notification's ``action_url``.

A notification that passes is stored and handed to every Delivery channel the Recipient chose. The stored row is
the in-app notification. When the Recipient chose email only, the row is kept out of the in-app list but still
backs the duplicate check, the throttle and the email's send-time check.
"""

import enum
from dataclasses import dataclass
from itertools import islice

from django.utils import timezone

from .channels import CHANNELS
from .models import Notification
from .preferences import channels_by_user
from .registry import EMAIL, IN_APP, NotificationSpec, get_spec

# Recipients handled per round of queries in notify_many(). Fan-out to followers will move batches to tasks.
NOTIFY_BATCH_SIZE = 500


class Outcome(enum.StrEnum):
    CREATED = "created"
    SELF = "self"
    OFF = "off"
    DUPLICATE = "duplicate"
    THROTTLED = "throttled"


@dataclass(frozen=True)
class NotifyResult:
    outcome: Outcome
    notification: Notification | None = None


def notify(notification_type, recipient, *, actor, target, source_key: str, context=None) -> NotifyResult:
    """Notify one Recipient. ``actor`` is ``None`` for a change the system made."""

    spec = get_spec(notification_type)
    return _notify_batch(spec, [recipient], actor=actor, target=target, source_key=source_key, context=context)[
        recipient.pk
    ]


def notify_many(notification_type, recipients, *, actor, target, source_key: str, context=None) -> list[Notification]:
    """Notify many Recipients with the same rules as ``notify()``, and return the notifications created."""

    spec = get_spec(notification_type)
    unique = list({recipient.pk: recipient for recipient in recipients}.values())
    created = []
    batches = iter(unique)
    while batch := list(islice(batches, NOTIFY_BATCH_SIZE)):
        results = _notify_batch(spec, batch, actor=actor, target=target, source_key=source_key, context=context)
        created.extend(result.notification for result in results.values() if result.outcome == Outcome.CREATED)
    return created


def _notify_batch(spec: NotificationSpec, recipients, *, actor, target, source_key, context) -> dict:
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    context = context or {}
    results: dict[int, NotifyResult] = {}

    candidates = []
    for recipient in recipients:
        if actor is not None and recipient.pk == actor.pk and not spec.is_confirmation:
            results[recipient.pk] = NotifyResult(Outcome.SELF)
        else:
            candidates.append(recipient)

    channels = channels_by_user(candidates, spec.key)
    for recipient in candidates:
        # Email cannot reach a Recipient without an address, so it does not count as a chosen channel.
        if not recipient.email:
            channels[recipient.pk] = tuple(channel for channel in channels[recipient.pk] if channel != EMAIL)
        if not channels[recipient.pk]:
            results[recipient.pk] = NotifyResult(Outcome.OFF)
    candidates = [recipient for recipient in candidates if channels[recipient.pk]]

    existing = set(
        Notification.objects.filter(
            notification_type=spec.key, source_key=source_key, recipient__in=[r.pk for r in candidates]
        ).values_list("recipient_id", flat=True)
    )
    for recipient_id in existing:
        results[recipient_id] = NotifyResult(Outcome.DUPLICATE)
    candidates = [recipient for recipient in candidates if recipient.pk not in existing]

    rendered = {
        recipient.pk: spec.render(recipient=recipient, actor=actor, target=target, context=context)
        for recipient in candidates
    }
    if actor is not None and spec.throttle_window is not None and candidates:
        recent = set(
            Notification.objects.filter(
                recipient__in=[r.pk for r in candidates],
                actor=actor,
                notification_type=spec.key,
                action_url__in={r.action_url for r in rendered.values()},
                created_at__gte=timezone.now() - spec.throttle_window,
            ).values_list("recipient_id", "action_url")
        )
        throttled = {r.pk for r in candidates if (r.pk, rendered[r.pk].action_url) in recent}
        for recipient_id in throttled:
            results[recipient_id] = NotifyResult(Outcome.THROTTLED)
        candidates = [recipient for recipient in candidates if recipient.pk not in throttled]

    if not candidates:
        return results

    Notification.objects.bulk_create(
        [
            Notification(
                recipient=recipient,
                actor=actor,
                notification_type=spec.key,
                message=rendered[recipient.pk].message,
                action_url=rendered[recipient.pk].action_url,
                metadata=rendered[recipient.pk].metadata,
                source_key=source_key,
                in_app=IN_APP in channels[recipient.pk],
            )
            for recipient in candidates
        ],
        ignore_conflicts=True,
    )
    by_recipient = {recipient.pk: recipient for recipient in candidates}
    stored = Notification.objects.filter(
        notification_type=spec.key, source_key=source_key, recipient__in=list(by_recipient)
    )
    for notification in stored:
        # Reuse the loaded user, so a channel does not query the Recipient again.
        notification.recipient = by_recipient[notification.recipient_id]
        results[notification.recipient_id] = NotifyResult(Outcome.CREATED, notification)
        for channel in channels[notification.recipient_id]:
            CHANNELS[channel].deliver(notification, rendered[notification.recipient_id])
    return results
