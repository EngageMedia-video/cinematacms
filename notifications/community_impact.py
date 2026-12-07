"""Community impact notifications: who hears about a change to an impact entry.

``files/community_impact_events.py`` records each change as a ``community_impact.*`` Domain event. The handlers in
``notifications/event_handlers.py`` find the entry and call one function here after the change commits. The text of
each notification lives in its ``render`` function in ``notifications/catalog.py``.
"""

from datetime import timedelta

from django.utils import timezone

from .catalog import ImpactEvent
from .models import Notification
from .services import notify_many

# The same person hears about the same event on the same entry from the same Actor once inside this window while
# the notification is unread, so a burst of saves sends one notification. Once read, the event is news again.
IMPACT_THROTTLE_WINDOW = timedelta(minutes=5)


def _source_key(domain_event, impact, event) -> str:
    """The domain fact: one change to one entry. A handler that runs twice for it notifies once."""

    return f"community_impact:{impact.uid}:{event}:{domain_event.id}"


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


def _notify(notification_type, recipients, domain_event, impact, event, **context):
    actor = domain_event.actor
    recipients = list(recipients)
    notified = _recently_notified(recipients, actor, notification_type, impact, event)
    return notify_many(
        notification_type,
        [recipient for recipient in recipients if recipient.pk not in notified],
        actor=actor,
        target=impact,
        source_key=_source_key(domain_event, impact, event),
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


def _notify_owner(notification_type, domain_event, impact, event):
    """Tell the film's owner, unless they added the entry; they hear about it as its contributor."""

    if impact.media.user_id == impact.user_id:
        return []
    return _notify(notification_type, [impact.media.user], domain_event, impact, event)


def resolve_impact_review(impact_uid):
    """Mark moderators' "ready for your review" notifications read once the entry no longer waits."""

    Notification.objects.filter(
        notification_type="impact_moderation",
        metadata__impact_uid=str(impact_uid),
        metadata__event__in=[ImpactEvent.SUBMITTED, ImpactEvent.RESUBMITTED],
        is_read=False,
    ).update(is_read=True, read_at=timezone.now())


def on_impact_submitted(domain_event, impact):
    """An entry waits for review: every moderator hears about it.

    A resubmitted entry is a published one that an edit sent back to review.
    """

    from files.models import CommunityImpact

    # A moderator may have reviewed the entry before this handler ran.
    if impact.status != CommunityImpact.WAITING_APPROVAL:
        return
    if not domain_event.payload["resubmitted"]:
        _notify("impact_moderation", _moderators(), domain_event, impact, ImpactEvent.SUBMITTED)
        return
    _notify(
        "impact_moderation",
        _moderators(),
        domain_event,
        impact,
        ImpactEvent.RESUBMITTED,
        by_owner=domain_event.actor_id == impact.media.user_id,
    )


def on_impact_approved(domain_event, impact):
    """The entry is published: its contributor and the film's owner hear about it."""

    event = ImpactEvent.APPROVED_WITH_EDITS if domain_event.payload["with_edits"] else ImpactEvent.APPROVED
    resolve_impact_review(impact.uid)
    _notify_owner("impact_on_film", domain_event, impact, event)
    _notify("impact_reviewed", [impact.user], domain_event, impact, event)


def on_impact_rejected(domain_event, impact):
    resolve_impact_review(impact.uid)
    _notify("impact_reviewed", [impact.user], domain_event, impact, ImpactEvent.REJECTED)


def on_impact_edited(domain_event, impact):
    """A published entry was edited and stays published.

    A moderator's edit reaches the film's owner and the contributor. The film owner's edit reaches the moderators
    and the contributor, under the owner's name.
    """

    if domain_event.payload["by_owner"]:
        _notify("impact_moderation", _moderators(), domain_event, impact, ImpactEvent.EDITED)
        _notify("impact_reviewed", [impact.user], domain_event, impact, ImpactEvent.EDITED, by_owner=True)
        return
    _notify_owner("impact_film_change", domain_event, impact, ImpactEvent.EDITED)
    _notify("impact_reviewed", [impact.user], domain_event, impact, ImpactEvent.EDITED)


def on_impact_deleted(domain_event):
    """An entry was deleted. A moderator who removed a published one tells its contributor and the film's owner.

    The entry is gone, so the notifications render from an unsaved copy built from the event's snapshot.
    """

    from django.contrib.auth import get_user_model

    from files.models import CommunityImpact, Media

    payload = domain_event.payload
    resolve_impact_review(payload["impact_uid"])
    if not payload["removed_by_moderator"]:
        return
    media = Media.objects.select_related("user").filter(pk=payload["media_id"]).first()
    contributor = get_user_model().objects.filter(pk=payload["contributor_id"]).first()
    if media is None or contributor is None:
        return
    impact = CommunityImpact(uid=payload["impact_uid"], media=media, user=contributor, category=payload["category"])
    _notify_owner("impact_film_change", domain_event, impact, ImpactEvent.REMOVED)
    _notify("impact_removed", [contributor], domain_event, impact, ImpactEvent.REMOVED)


def on_impact_thanked(domain_event, impact):
    """The film's owner thanked the contributor for a published entry. An entry is thanked once."""

    _notify("impact_thanked", [impact.user], domain_event, impact, ImpactEvent.THANKED)
