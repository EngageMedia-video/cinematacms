"""Decide which notifications a change to a community impact entry sends.

The views capture the entry's state before they save it, then call one of the
``notify_*`` functions below. ``NotificationService`` holds the copy and the
recipients. A failed notification is logged and never fails the request.
"""

import logging

from cms.error_tracking import capture_unexpected_exception

from .methods import can_manage_film_impact
from .models import CommunityImpact

logger = logging.getLogger(__name__)

# Fields whose change counts as an edit of the entry's content.
CONTENT_FIELDS = (
    "category",
    "title",
    "details",
    "event_date",
    "year",
    "is_online",
    "city",
    "country",
    "organiser",
    "organiser_private",
    "creator",
    "term",
    "publication",
    "medium",
    "award_result",
    "url",
)


def impact_content(impact):
    """A snapshot of the entry's content, to compare before and after a save."""
    return {field: getattr(impact, field) for field in CONTENT_FIELDS}


def _set_edited_by_moderator(impact, value):
    if impact.edited_by_moderator == value:
        return
    # update() skips save(), so the media cache stays warm; the flag is not shown anywhere.
    CommunityImpact.objects.filter(pk=impact.pk).update(edited_by_moderator=value)
    impact.edited_by_moderator = value


def _report_failure(impact):
    logger.exception("Community impact notification failed for %s", impact.uid)


def notify_impact_created(actor, impact):
    """A new entry was saved from the film page."""
    from notifications.services import NotificationService

    try:
        if impact.status == CommunityImpact.WAITING_APPROVAL:
            NotificationService.on_impact_submitted(actor, impact)
        elif impact.status == CommunityImpact.APPROVED and can_manage_film_impact(actor):
            # A moderator's entry is published at once; the film's owner hears about it.
            NotificationService.on_impact_approved(actor, impact)
    except Exception as error:
        _report_failure(impact)
        capture_unexpected_exception(error)


def notify_impact_updated(actor, impact, previous_status, previous_content):
    """An entry was saved, from the film page or the review page."""
    from notifications.services import NotificationService

    try:
        content_changed = impact_content(impact) != previous_content
        by_moderator = can_manage_film_impact(actor)
        by_owner = actor.pk == impact.media.user_id

        if impact.status == CommunityImpact.APPROVED and previous_status != CommunityImpact.APPROVED:
            with_edits = impact.edited_by_moderator or (by_moderator and content_changed)
            _set_edited_by_moderator(impact, False)
            NotificationService.on_impact_approved(actor, impact, with_edits=with_edits)
        elif impact.status == CommunityImpact.REJECTED and previous_status != CommunityImpact.REJECTED:
            _set_edited_by_moderator(impact, False)
            NotificationService.on_impact_rejected(actor, impact)
        elif impact.status == CommunityImpact.WAITING_APPROVAL:
            if previous_status == CommunityImpact.APPROVED and not by_moderator:
                # The edit sent a published entry back to review; a new review starts.
                _set_edited_by_moderator(impact, False)
                NotificationService.on_impact_resubmitted(actor, impact, by_owner=by_owner)
            elif by_moderator and content_changed:
                _set_edited_by_moderator(impact, True)
        elif impact.status == CommunityImpact.APPROVED and content_changed:
            if by_moderator:
                NotificationService.on_impact_edited(actor, impact, by_owner=False)
            elif by_owner:
                NotificationService.on_impact_edited(actor, impact, by_owner=True)
    except Exception as error:
        _report_failure(impact)
        capture_unexpected_exception(error)


def notify_impact_deleted(actor, impact):
    """An entry was deleted. ``impact`` is the deleted instance, still in memory."""
    from notifications.services import NotificationService

    try:
        NotificationService.resolve_impact_review(impact.uid)
        # Deletes by the film's owner or the contributor tell no one.
        if impact.status == CommunityImpact.APPROVED and can_manage_film_impact(actor):
            NotificationService.on_impact_removed(actor, impact)
    except Exception as error:
        _report_failure(impact)
        capture_unexpected_exception(error)


def notify_impact_thanked(actor, impact):
    """The film's owner thanked the entry's contributor."""
    from notifications.services import NotificationService

    try:
        NotificationService.on_impact_thanked(actor, impact)
    except Exception as error:
        _report_failure(impact)
        capture_unexpected_exception(error)
