"""Community impact notifications: who hears about a change to an impact entry.

``files/community_impact_notifications.py`` decides what happened to the entry and calls one function here. The
text of each notification lives in its ``render`` function in ``notifications/catalog.py``. Community impact has no
Domain event yet, so these functions call ``notify_many()`` during the request.
"""

from datetime import timedelta

from django.utils import timezone

from .catalog import ImpactEvent
from .models import Notification
from .services import notify_many

# The same person hears about the same event on the same entry from the same Actor once inside this window while
# the notification is unread, so a burst of saves sends one notification. Once read, the event is news again.
IMPACT_THROTTLE_WINDOW = timedelta(minutes=5)


def _source_key(impact, event, occurred_at=None) -> str:
    """The domain fact: one event on one entry. Events that can happen again carry the save they came from."""

    key = f"community_impact:{impact.uid}:{event}"
    return f"{key}:{occurred_at.isoformat()}" if occurred_at else key


def _recently_notified(recipients, actor, notification_type, impact, event) -> set[int]:
    if actor is None:
        return set()
    return set(
        Notification.objects.filter(
            recipient__in=[recipient.pk for recipient in recipients],
            actor=actor,
            notification_type=notification_type,
            is_read=False,
            metadata__impact_uid=str(impact.uid),
            metadata__event=event,
            created_at__gte=timezone.now() - IMPACT_THROTTLE_WINDOW,
        ).values_list("recipient_id", flat=True)
    )


def _notify(notification_type, recipients, actor, impact, event, occurred_at=None, **context):
    recipients = list(recipients)
    notified = _recently_notified(recipients, actor, notification_type, impact, event)
    return notify_many(
        notification_type,
        [recipient for recipient in recipients if recipient.pk not in notified],
        actor=actor,
        target=impact,
        source_key=_source_key(impact, event, occurred_at),
        context={"event": event, **context},
    )


def _moderators():
    """Everyone who reviews community impact. ``notify_many()`` skips the Actor."""

    from django.contrib.auth import get_user_model
    from django.db.models import Q

    return get_user_model().objects.filter(
        Q(is_superuser=True) | Q(is_manager=True) | Q(is_editor=True) | Q(is_curator=True),
        is_active=True,
    )


def _notify_owner(notification_type, actor, impact, event, occurred_at=None):
    """Tell the film's owner, unless they added the entry; they hear about it as its contributor."""

    if impact.media.user_id == impact.user_id:
        return []
    return _notify(notification_type, [impact.media.user], actor, impact, event, occurred_at)


def resolve_impact_review(impact_uid):
    """Mark moderators' "ready for your review" notifications read once the entry no longer waits."""

    Notification.objects.filter(
        notification_type="impact_moderation",
        metadata__impact_uid=str(impact_uid),
        metadata__event__in=[ImpactEvent.SUBMITTED, ImpactEvent.RESUBMITTED],
        is_read=False,
    ).update(is_read=True, read_at=timezone.now())


def on_impact_submitted(actor, impact):
    """A new entry waits for review: every moderator hears about it."""

    _notify("impact_moderation", _moderators(), actor, impact, ImpactEvent.SUBMITTED, impact.add_date)


def on_impact_resubmitted(actor, impact, by_owner):
    """An edit sent an approved entry back to review: every moderator hears about it."""

    _notify(
        "impact_moderation",
        _moderators(),
        actor,
        impact,
        ImpactEvent.RESUBMITTED,
        impact.edit_date,
        by_owner=by_owner,
    )


def on_impact_approved(actor, impact, with_edits=False):
    """The entry is published: its contributor and the film's owner hear about it."""

    event = ImpactEvent.APPROVED_WITH_EDITS if with_edits else ImpactEvent.APPROVED
    resolve_impact_review(impact.uid)
    _notify_owner("impact_on_film", actor, impact, event, impact.edit_date)
    _notify("impact_reviewed", [impact.user], actor, impact, event, impact.edit_date)


def on_impact_rejected(actor, impact):
    resolve_impact_review(impact.uid)
    _notify("impact_reviewed", [impact.user], actor, impact, ImpactEvent.REJECTED, impact.edit_date)


def on_impact_edited(actor, impact, by_owner):
    """A published entry was edited and stays published.

    A moderator's edit reaches the film's owner and the contributor. The film owner's edit reaches the moderators
    and the contributor, under the owner's name.
    """

    if by_owner:
        _notify("impact_moderation", _moderators(), actor, impact, ImpactEvent.EDITED, impact.edit_date)
        _notify("impact_reviewed", [impact.user], actor, impact, ImpactEvent.EDITED, impact.edit_date, by_owner=True)
        return
    _notify_owner("impact_film_change", actor, impact, ImpactEvent.EDITED, impact.edit_date)
    _notify("impact_reviewed", [impact.user], actor, impact, ImpactEvent.EDITED, impact.edit_date)


def on_impact_removed(actor, impact):
    """A moderator deleted a published entry: its contributor and the film's owner hear about it."""

    _notify_owner("impact_film_change", actor, impact, ImpactEvent.REMOVED)
    _notify("impact_removed", [impact.user], actor, impact, ImpactEvent.REMOVED)


def on_impact_thanked(actor, impact):
    """The film's owner thanked the contributor for a published entry. An entry is thanked once."""

    _notify("impact_thanked", [impact.user], actor, impact, ImpactEvent.THANKED)
