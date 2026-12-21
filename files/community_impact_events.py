"""Record what happened to a community impact entry as Domain events.

The views capture the entry's state before they save it, then call one of the ``record_*`` functions below inside
the transaction that saves it, so the change and its event commit together. ``notifications/event_handlers.py``
turns each event into notifications after the commit.
"""

from events.service import emit

from .methods import can_manage_film_impact
from .models import CommunityImpact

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


def _emit(event_type, actor, impact, **fields):
    emit(f"community_impact.{event_type}", actor=actor, payload={"impact_id": impact.pk, **fields})


def record_impact_created(actor, impact):
    """A new entry was saved from the film page."""

    if impact.status == CommunityImpact.WAITING_APPROVAL:
        _emit("submitted", actor, impact, resubmitted=False)
    elif impact.status == CommunityImpact.APPROVED and can_manage_film_impact(actor):
        # A moderator's entry is published at once; the film's owner hears about it.
        _emit("approved", actor, impact, with_edits=False)


def record_impact_updated(actor, impact, previous_status, previous_content):
    """An entry was saved, from the film page or the review page."""

    content_changed = impact_content(impact) != previous_content
    by_moderator = can_manage_film_impact(actor)
    by_owner = actor.pk == impact.media.user_id

    if impact.status == CommunityImpact.APPROVED and previous_status != CommunityImpact.APPROVED:
        with_edits = impact.edited_by_moderator or (by_moderator and content_changed)
        _set_edited_by_moderator(impact, False)
        _emit("approved", actor, impact, with_edits=with_edits)
    elif impact.status == CommunityImpact.REJECTED and previous_status != CommunityImpact.REJECTED:
        _set_edited_by_moderator(impact, False)
        _emit("rejected", actor, impact)
    elif impact.status == CommunityImpact.WAITING_APPROVAL:
        if previous_status == CommunityImpact.APPROVED and not by_moderator:
            # The edit sent a published entry back to review; a new review starts.
            _set_edited_by_moderator(impact, False)
            _emit("submitted", actor, impact, resubmitted=True)
        elif by_moderator and content_changed:
            _set_edited_by_moderator(impact, True)
    elif impact.status == CommunityImpact.APPROVED and content_changed and (by_moderator or by_owner):
        # A moderator who owns the film edits as a moderator.
        _emit("edited", actor, impact, by_owner=not by_moderator)


def record_impact_deleted(actor, impact):
    """An entry was deleted. ``impact`` is the deleted instance, still in memory."""

    emit(
        "community_impact.deleted",
        actor=actor,
        payload={
            "impact_uid": str(impact.uid),
            "media_id": impact.media_id,
            "contributor_id": impact.user_id,
            "category": impact.category,
            # Deletes by the film's owner or the contributor tell no one.
            "removed_by_moderator": impact.status == CommunityImpact.APPROVED and can_manage_film_impact(actor),
        },
    )


def record_impact_thanked(actor, impact):
    """The film's owner thanked the entry's contributor."""

    _emit("thanked", actor, impact)
