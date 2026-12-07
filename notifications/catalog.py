"""Every notification type, with its defaults and its text.

``render`` receives the Recipient, the Actor (or ``None`` for the system), the target object and a context dict.
It returns plain English text; there is no locale yet. Never put data in a message that the Recipient may not see.
"""

from django.conf import settings

from .registry import EMAIL, IN_APP, NotificationSpec, Rendered, define

COMMENTS = "comments"
ACTIVITY = "activity"
FOLLOWING = "following"
STAFF = "staff"
ACCOUNT = "account"


def _actor_name(actor) -> str:
    return actor.username if actor is not None else "Someone"


def _media_url(media) -> str:
    return f"/view?m={media.friendly_token}"


def _media_metadata(media, **extra) -> dict:
    return {"media_id": media.id, "friendly_token": media.friendly_token, **extra}


def rendered(recipient, message: str, action_url: str = "", metadata: dict | None = None) -> Rendered:
    """The in-app text plus the standard email for it."""

    site_url = getattr(settings, "SSL_FRONTEND_HOST", "")
    portal_name = getattr(settings, "PORTAL_NAME", "CinemataCMS")
    body = f"Hi {recipient.username},\n\n{message}."
    if action_url:
        body += f"\n\nView it here: {site_url}{action_url}"
    body += f"\n\n---\nUpdate your notification preferences: {site_url}/notifications/#preferences\n"
    return Rendered(
        message=message,
        action_url=action_url,
        metadata=metadata or {},
        email_subject=f"[{portal_name}] {message}",
        email_body=body,
    )


def render_comment(*, recipient, actor, target, context):
    media = target.media
    return rendered(
        recipient,
        f"{_actor_name(actor)} commented on '{media.title}'",
        _media_url(media),
        _media_metadata(media, comment_id=target.id),
    )


def render_reply(*, recipient, actor, target, context):
    from files.methods import can_user_view_media

    media = target.media
    # The parent comment's author may have lost access to the film since they commented.
    if can_user_view_media(recipient, media):
        message = f"{_actor_name(actor)} replied to your comment on '{media.title}'"
    else:
        message = f"{_actor_name(actor)} replied to your comment"
    return rendered(
        recipient,
        message,
        _media_url(media),
        _media_metadata(media, comment_id=target.id, parent_comment_id=target.parent_id),
    )


def render_mention(*, recipient, actor, target, context):
    from files.methods import can_user_view_media

    media = target.media
    # Anyone can be mentioned, so the title appears only for a Recipient who can see the film.
    if can_user_view_media(recipient, media):
        message = f"{_actor_name(actor)} mentioned you in a comment on '{media.title}'"
    else:
        message = f"{_actor_name(actor)} mentioned you in a comment"
    return rendered(recipient, message, _media_url(media), _media_metadata(media, comment_id=target.id))


def render_like(*, recipient, actor, target, context):
    return rendered(
        recipient, f"{_actor_name(actor)} liked '{target.title}'", _media_url(target), _media_metadata(target)
    )


def render_added_to_playlist(*, recipient, actor, target, context):
    playlist = context["playlist"]
    return rendered(
        recipient,
        f"{_actor_name(actor)} added '{target.title}' to playlist '{playlist.title}'",
        _media_url(target),
        _media_metadata(target, playlist_id=playlist.id, playlist_title=playlist.title),
    )


def render_follow(*, recipient, actor, target, context):
    return rendered(recipient, f"{_actor_name(actor)} followed you", actor.get_absolute_url() if actor else "")


def render_new_media(*, recipient, actor, target, context):
    return rendered(
        recipient, f"{_actor_name(actor)} uploaded '{target.title}'", _media_url(target), _media_metadata(target)
    )


def render_media_uploaded(*, recipient, actor, target, context):
    return rendered(
        recipient, f"{_actor_name(actor)} uploaded '{target.title}'", _media_url(target), _media_metadata(target)
    )


def render_media_reported(*, recipient, actor, target, context):
    return rendered(recipient, f"'{target.title}' was reported", _media_url(target), _media_metadata(target))


def render_role_upgraded(*, recipient, actor, target, context):
    return rendered(recipient, f"Your account role is now {context['role']}")


IN_APP_AND_EMAIL = (IN_APP, EMAIL)
IN_APP_ONLY = (IN_APP,)

COMMENT = define(NotificationSpec("comment", "New comment on your media", COMMENTS, IN_APP_AND_EMAIL, render_comment))
REPLY = define(NotificationSpec("reply", "Reply to your comment", COMMENTS, IN_APP_AND_EMAIL, render_reply))
LIKE = define(NotificationSpec("like", "Someone liked your media", ACTIVITY, IN_APP_ONLY, render_like))
FOLLOW = define(NotificationSpec("follow", "Someone followed you", FOLLOWING, IN_APP_AND_EMAIL, render_follow))
# Each mention is its own comment, so a second one minutes later must still reach the person.
MENTION = define(
    NotificationSpec(
        "mention",
        "You were mentioned in a comment",
        COMMENTS,
        IN_APP_AND_EMAIL,
        render_mention,
        throttle_window=None,
    )
)
NEW_MEDIA = define(
    NotificationSpec("new_media", "New upload from someone you follow", FOLLOWING, IN_APP_ONLY, render_new_media)
)
ADDED_TO_PLAYLIST = define(
    NotificationSpec(
        "added_to_playlist", "Your media was added to a playlist", ACTIVITY, IN_APP_ONLY, render_added_to_playlist
    )
)
# Staff need these two to run the review queue and handle reports. Their producers arrive in #1149.
MEDIA_UPLOADED = define(
    NotificationSpec(
        "media_uploaded",
        "New media uploaded",
        STAFF,
        IN_APP_AND_EMAIL,
        render_media_uploaded,
        user_can_disable=False,
    )
)
MEDIA_REPORTED = define(
    NotificationSpec(
        "media_reported",
        "Media was reported",
        STAFF,
        IN_APP_AND_EMAIL,
        render_media_reported,
        user_can_disable=False,
    )
)
ROLE_UPGRADED = define(
    NotificationSpec(
        "role_upgraded",
        "Your account role changed",
        ACCOUNT,
        IN_APP_AND_EMAIL,
        render_role_upgraded,
        user_can_disable=False,
    )
)
