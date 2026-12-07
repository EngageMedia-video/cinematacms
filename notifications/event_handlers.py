"""The notification handler: turn each Domain event into notification types and Recipients.

Each handler finds its subject, returns quietly when the subject is gone, and calls ``notify()``. The
``source_key`` comes from the domain fact, so a handler that runs twice for one event notifies once.
"""

from events.registry import handles

from .models import Notification
from .services import Outcome, notify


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
