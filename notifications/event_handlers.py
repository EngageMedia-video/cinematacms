"""The notification handler: turn each Domain event into notification types and Recipients.

Each handler finds its subject, returns quietly when the subject is gone, and calls ``notify()``. The
``source_key`` comes from the domain fact, so a handler that runs twice for one event notifies once.
"""

from events.registry import handles

from . import community_impact
from .catalog import STAFF_ROLE_FIELDS
from .models import Notification
from .services import Outcome, notify, notify_many


def staff_members():
    """The Staff who hear about uploads, reports and signups: active managers and editors.

    ``catalog.is_staff_member()`` is the same rule for one user, which the settings page uses for these types.
    """

    from functools import reduce
    from operator import or_

    from django.db.models import Q

    from users.models import User

    any_staff_role = reduce(or_, (Q(**{field: True}) for field in STAFF_ROLE_FIELDS))
    return User.objects.filter(any_staff_role, is_active=True).order_by("pk")


def _media(media_id):
    from files.models import Media

    return Media.objects.select_related("user").filter(pk=media_id).first()


def comment_recipients(*, actor, owner, parent_author, mentioned) -> list[tuple[object, tuple[str, ...]]]:
    """Who hears about a comment, and the types to try for each, most specific first.

    Precedence is mention, then reply, then comment on the owner's media, so each person gets at most one
    notification. A person who turned the first type off falls through to the next one that applies.
    """

    def same(user, other):
        return user is not None and other is not None and user.pk == other.pk

    recipients = []
    seen = set()
    for user in [*mentioned, parent_author, owner]:
        if user is None or user.pk in seen or same(user, actor):
            continue
        seen.add(user.pk)
        types = []
        if any(same(user, person) for person in mentioned):
            types.append("mention")
        if same(user, parent_author):
            types.append("reply")
        if same(user, owner):
            types.append("comment")
        recipients.append((user, tuple(types)))
    return recipients


@handles("comment.posted")
def notify_comment_posted(event):
    from files.mentions import resolve_mentioned_users
    from files.models import Comment

    comment = (
        Comment.objects.select_related("media__user", "parent__user").filter(pk=event.payload["comment_id"]).first()
    )
    if comment is None:
        return
    actor = event.actor
    source_key = f"comment:{comment.pk}"
    recipients = comment_recipients(
        actor=actor,
        owner=comment.media.user,
        parent_author=comment.parent.user if comment.parent else None,
        mentioned=resolve_mentioned_users(comment.text, exclude=actor),
    )
    # The duplicate check in notify() is per type. A retry after the Recipient changed a preference would pick
    # another type for the same comment, so anyone already notified about this comment, by any type, is skipped.
    notified = set(
        Notification.objects.filter(
            source_key=source_key, recipient_id__in=[recipient.pk for recipient, _ in recipients]
        ).values_list("recipient_id", flat=True)
    )
    for recipient, types in recipients:
        if recipient.pk in notified:
            continue
        for notification_type in types:
            result = notify(notification_type, recipient, actor=actor, target=comment, source_key=source_key)
            if result.outcome != Outcome.OFF:
                break


@handles("media.liked")
def notify_media_liked(event):
    from files.models import Media

    media = Media.objects.select_related("user").filter(pk=event.payload["media_id"]).first()
    if media is None:
        return
    notify(
        "like",
        media.user,
        actor=event.actor,
        target=media,
        source_key=f"media_action:{event.payload['media_action_id']}",
    )


@handles("media.added_to_playlist")
def notify_media_added_to_playlist(event):
    from files.models import Media, Playlist

    media = Media.objects.select_related("user").filter(pk=event.payload["media_id"]).first()
    playlist = Playlist.objects.filter(pk=event.payload["playlist_id"]).first()
    if media is None or playlist is None:
        return
    notify(
        "added_to_playlist",
        media.user,
        actor=event.actor,
        target=media,
        source_key=f"playlist_media:{event.payload['playlist_media_id']}",
        context={"playlist": playlist},
    )


@handles("media.uploaded")
def notify_media_uploaded(event):
    media = _media(event.payload["media_id"])
    if media is None:
        return
    source_key = f"media:{media.pk}:uploaded"
    notify_many("media_uploaded", staff_members(), actor=event.actor, target=media, source_key=source_key)
    notify("upload_received", media.user, actor=event.actor, target=media, source_key=source_key)


@handles("media.published")
def notify_media_published(event):
    media = _media(event.payload["media_id"])
    if media is None:
        return
    # An owner who completed the publish themselves is the Actor, so notify() skips them.
    notify("media_published", media.user, actor=event.actor, target=media, source_key=f"media:{media.pk}:published")


@handles("media.visibility_changed")
def notify_visibility_changed(event):
    # The change that first made the Media Listed reaches the owner as media_published instead.
    if event.payload["published"]:
        return
    media = _media(event.payload["media_id"])
    if media is None:
        return
    notify(
        "visibility_changed",
        media.user,
        actor=event.actor,
        target=media,
        # One key per change, so a later change of the same Media is never taken for a repeat.
        source_key=f"media:{media.pk}:visibility:{event.occurred_at.isoformat()}",
        context={"new_state": event.payload["new_state"], "reason": event.payload["reason"]},
    )


@handles("media.reported")
def notify_media_reported(event):
    media = _media(event.payload["media_id"])
    if media is None:
        return
    notify_many(
        "media_reported",
        staff_members(),
        actor=event.actor,
        target=media,
        source_key=f"media_action:{event.payload['media_action_id']}",
        context={"reason": event.payload["reason"]},
    )


@handles("subtitle.generated")
def notify_subtitle_generated(event):
    from files.models import Subtitle

    subtitle = Subtitle.objects.select_related("media__user").filter(pk=event.payload["subtitle_id"]).first()
    if subtitle is None:
        return
    notify(
        "subtitle_generated",
        subtitle.media.user,
        actor=event.actor,
        target=subtitle.media,
        source_key=f"subtitle:{subtitle.pk}",
        context={"translated": event.payload["translated"]},
    )


@handles("user.role_changed")
def notify_role_upgraded(event):
    from users.models import User

    added = event.payload["added_roles"]
    if not added:
        return
    user = User.objects.filter(pk=event.payload["user_id"]).first()
    if user is None:
        return
    notify(
        "role_upgraded",
        user,
        actor=event.actor,
        target=user,
        source_key=f"user:{user.pk}:role_change:{event.id}",
        context={"roles": added},
    )


@handles("user.registered")
def notify_user_registered(event):
    from users.models import User

    user = User.objects.filter(pk=event.payload["user_id"]).first()
    if user is None:
        return
    notify_many(
        "user_registered", staff_members(), actor=event.actor, target=user, source_key=f"user:{user.pk}:registered"
    )


def _community_impact(event):
    from files.models import CommunityImpact

    return CommunityImpact.objects.select_related("media__user", "user").filter(pk=event.payload["impact_id"]).first()


def _on_community_impact(event, notify_about):
    impact = _community_impact(event)
    if impact is None:
        return
    notify_about(event, impact)


@handles("community_impact.submitted")
def notify_impact_submitted(event):
    _on_community_impact(event, community_impact.on_impact_submitted)


@handles("community_impact.approved")
def notify_impact_approved(event):
    _on_community_impact(event, community_impact.on_impact_approved)


@handles("community_impact.rejected")
def notify_impact_rejected(event):
    _on_community_impact(event, community_impact.on_impact_rejected)


@handles("community_impact.edited")
def notify_impact_edited(event):
    _on_community_impact(event, community_impact.on_impact_edited)


@handles("community_impact.deleted")
def notify_impact_deleted(event):
    community_impact.on_impact_deleted(event)


@handles("community_impact.thanked")
def notify_impact_thanked(event):
    _on_community_impact(event, community_impact.on_impact_thanked)
