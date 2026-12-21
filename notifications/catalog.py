"""Every notification type, with its defaults and its text.

``render`` receives the Recipient, the Actor (or ``None`` for the system), the target object and a context dict.
It returns plain English text; there is no locale yet. Never put data in a message that the Recipient may not see.
"""

from django.conf import settings

from .registry import EMAIL, IN_APP, NotificationCategory, NotificationSpec, Rendered, define, define_category

COMMENTS = define_category(NotificationCategory("comments", "Comments")).key
ACTIVITY = define_category(NotificationCategory("activity", "Activity")).key
FOLLOWING = define_category(NotificationCategory("following", "Following")).key
# The code and GLOSSARY.md call these users Staff. The settings page heading says "Moderators" until the site-wide
# terms review (#1019) settles the word users see.
STAFF = define_category(NotificationCategory("staff", "Moderators")).key
ACCOUNT = define_category(NotificationCategory("account", "Account")).key
MY_MEDIA = define_category(NotificationCategory("my_media", "My media")).key
COMMUNITY_IMPACT = define_category(NotificationCategory("community_impact", "Community Impact")).key

# What each role lets the user do, for role_upgraded. Keys are the ``users.models.ROLE_FIELDS``.
ROLE_DESCRIPTIONS = {
    "advancedUser": (
        "Trusted User",
        "You can now upload and publish videos, and enjoy all platform features without content review.",
    ),
    "is_editor": (
        "Editor",
        "You can now moderate, edit, and publish content submitted by other users on the platform.",
    ),
    "is_manager": (
        "Manager",
        "You can now manage site content, user accounts, and comments to help oversee platform operations.",
    ),
    "is_curator": (
        "Curator",
        "You can now view all videos regardless of publication status and contact filmmakers for curatorial programs.",
    ),
}

# What each Visibility means for the owner, for visibility_changed.
VISIBILITY_DESCRIPTIONS = {
    "public": "anyone can find and watch it",
    "private": "it is hidden from public view",
    "unlisted": "only people with the link can see it",
    "restricted": "only people with the password can see it",
}


def _actor_name(actor) -> str:
    return actor.username if actor is not None else "Someone"


def _media_url(media) -> str:
    return f"/view?m={media.friendly_token}"


def _media_metadata(media, **extra) -> dict:
    return {"media_id": media.id, "friendly_token": media.friendly_token, **extra}


def rendered(
    recipient, message: str, action_url: str = "", metadata: dict | None = None, details: str = ""
) -> Rendered:
    """The in-app text plus the standard email for it. ``details`` adds paragraphs to the email only."""

    site_url = getattr(settings, "SSL_FRONTEND_HOST", "")
    portal_name = getattr(settings, "PORTAL_NAME", "CinemataCMS")
    # Community impact messages are full sentences that end with their own punctuation.
    closing = "" if message.endswith((".", "!", "?")) else "."
    body = f"Hi {recipient.username},\n\n{message}{closing}"
    if details:
        body += f"\n\n{details}"
    if action_url:
        body += f"\n\nView it here: {site_url}{action_url}"
    body += f"\n\n---\nUpdate your notification preferences: {site_url}/notifications/#preferences\n"
    return Rendered(
        message=message,
        action_url=action_url,
        metadata=metadata or {},
        # A title may hold a line break, which an email subject cannot. The body keeps the message as it is.
        email_subject=f"[{portal_name}] {' '.join(message.splitlines()).rstrip('.')}",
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
    details = f"Reason: {context.get('reason') or 'none given'}\nTimes reported: {target.reported_times}"
    return rendered(
        recipient, f"'{target.title}' was reported", _media_url(target), _media_metadata(target), details=details
    )


def render_upload_received(*, recipient, actor, target, context):
    return rendered(
        recipient,
        f"Your upload '{target.title}' was received and is being processed",
        _media_url(target),
        _media_metadata(target),
    )


def render_media_published(*, recipient, actor, target, context):
    portal_name = getattr(settings, "PORTAL_NAME", "CinemataCMS")
    details = (
        "It is now visible on the homepage and in search results, and can be shared with anyone. "
        "Thank you for contributing to our community!"
    )
    if not getattr(recipient, "advancedUser", False):
        details += (
            "\n\nWant to publish videos directly without review? Apply for Trusted User status to unlock "
            f"self-publishing. Write to {settings.CURATOR_CONTACT_EMAIL} to learn more."
        )
    return rendered(
        recipient,
        f"'{target.title}' is now published on {portal_name}",
        _media_url(target),
        _media_metadata(target),
        details=details,
    )


def render_visibility_changed(*, recipient, actor, target, context):
    state = context["new_state"]
    reason = context.get("reason", "")
    if reason == "schedule":
        message = f"Your visibility schedule made '{target.title}' {state}"
    elif reason == "reports":
        message = f"'{target.title}' was made {state} after several reports"
    else:
        message = f"'{target.title}' is now {state}"
    details = f"This means {VISIBILITY_DESCRIPTIONS.get(state, state)}."
    details += (
        " To change it, open the film's edit page. "
        f"If you have questions, write to us at {settings.CURATOR_CONTACT_EMAIL}."
    )
    return rendered(
        recipient, message, _media_url(target), _media_metadata(target, state=state, reason=reason), details=details
    )


def render_subtitle_generated(*, recipient, actor, target, context):
    kind = "English translation" if context.get("translated") else "transcription"
    return rendered(
        recipient,
        f"The automatic {kind} of '{target.title}' is ready",
        _media_url(target),
        _media_metadata(target),
        details=(
            f"You can now view and review it. For questions about it, write to us at {settings.CURATOR_CONTACT_EMAIL}."
        ),
    )


def render_role_upgraded(*, recipient, actor, target, context):
    roles = [ROLE_DESCRIPTIONS[role] for role in context["roles"] if role in ROLE_DESCRIPTIONS]
    names = ", ".join(name for name, _ in roles)
    details = "\n\n".join(f"{name}: {capability}" for name, capability in roles)
    site_url = getattr(settings, "SSL_FRONTEND_HOST", "")
    details += f"\n\nFor guidance on your new capabilities, visit {site_url}/help"
    return rendered(recipient, f"You now have the {names} role", details=details)


def render_user_registered(*, recipient, actor, target, context):
    return rendered(recipient, f"{target.username} created an account", target.get_absolute_url())


class ImpactEvent:
    """What happened to a community impact entry, stored in each notification's metadata."""

    SUBMITTED = "submitted"
    RESUBMITTED = "resubmitted"
    APPROVED = "approved"
    APPROVED_WITH_EDITS = "approved_with_edits"
    REJECTED = "rejected"
    EDITED = "edited"
    REMOVED = "removed"
    THANKED = "thanked"


class ImpactSender:
    """Who a community impact notification shows as its sender.

    Moderation results come from Cinemata, so the notification hides which moderator acted.
    """

    CINEMATA = "cinemata"
    ACTOR = "actor"


def _impact_names(impact):
    """The contributor's display name and the film's title, as the notifications show them.

    A full name may hold 250 characters; cut it so every message fits the 500-character column.
    """

    contributor = (impact.user.name or impact.user.username)[:100]
    return contributor, impact.media.title


def impact_film_url(impact) -> str:
    return f"/view?m={impact.media.friendly_token}&tab=impact"


def _impact_review_url(impact) -> str:
    from django.urls import reverse

    return reverse("manage_film_impact_review", args=[impact.uid])


def _impact_rendered(recipient, impact, message, action_url, event, sender, emphasis) -> Rendered:
    return rendered(
        recipient,
        message,
        action_url,
        {
            "event": event,
            "impact_uid": str(impact.uid),
            "impact_category": impact.category,
            "media_id": impact.media_id,
            "friendly_token": impact.media.friendly_token,
            "sender": sender,
            # Names the notification shows in bold.
            "emphasis": [name for name in emphasis if name],
        },
    )


def render_impact_moderation(*, recipient, actor, target, context):
    """For moderators: an entry waits for review, or the film's owner edited a published one."""

    contributor, film = _impact_names(target)
    event = context["event"]
    if event == ImpactEvent.SUBMITTED:
        message = f"{contributor} added a new impact story to {film}. It\u2019s ready for your review."
        return _impact_rendered(
            recipient, target, message, _impact_review_url(target), event, ImpactSender.ACTOR, [contributor, film]
        )
    if event == ImpactEvent.RESUBMITTED:
        if context.get("by_owner"):
            message = (
                f"An impact story on {film} has been edited by the owner of the film. It\u2019s ready for your review."
            )
            emphasis = [film]
        else:
            message = f"{contributor} edited their impact story on {film}. It\u2019s ready for your review."
            emphasis = [contributor, film]
        return _impact_rendered(
            recipient, target, message, _impact_review_url(target), event, ImpactSender.ACTOR, emphasis
        )
    message = f"An impact story on {film} has been edited by the owner of the film."
    return _impact_rendered(recipient, target, message, impact_film_url(target), event, ImpactSender.ACTOR, [film])


def render_impact_on_film(*, recipient, actor, target, context):
    """For the film's owner: an entry from someone else is published on their film."""

    contributor, film = _impact_names(target)
    event = context["event"]
    if event == ImpactEvent.APPROVED_WITH_EDITS:
        message = (
            f"A new impact story from {contributor} has been approved with minor edits by a moderator. "
            f"It is now published on {film}."
        )
    else:
        message = f"A new impact story from {contributor} has been approved and is now published on {film}."
    return _impact_rendered(
        recipient, target, message, impact_film_url(target), event, ImpactSender.CINEMATA, [contributor, film]
    )


def render_impact_film_change(*, recipient, actor, target, context):
    """For the film's owner: a moderator edited or removed a published entry on their film."""

    contributor, film = _impact_names(target)
    event = context["event"]
    if event == ImpactEvent.REMOVED:
        message = (
            f"{contributor}\u2019s impact story on {film} was removed by a moderator. "
            "It\u2019s no longer visible on your film\u2019s page. Contact support if you have questions."
        )
        emphasis = [contributor, film]
    else:
        message = (
            f"An impact story on {film} has been edited by a moderator. "
            "It\u2019s still published on your film\u2019s page."
        )
        emphasis = [film]
    return _impact_rendered(recipient, target, message, impact_film_url(target), event, ImpactSender.CINEMATA, emphasis)


def render_impact_reviewed(*, recipient, actor, target, context):
    """For the contributor: their entry was approved, rejected or edited by someone else."""

    _, film = _impact_names(target)
    event = context["event"]
    sender = ImpactSender.CINEMATA
    if event == ImpactEvent.APPROVED_WITH_EDITS:
        message = f"Your impact story on {film} has been approved with minor edits by a moderator."
    elif event == ImpactEvent.APPROVED:
        message = f"Your impact story on {film} has been approved by a moderator. It is now published."
    elif event == ImpactEvent.REJECTED:
        message = (
            f"Your impact story on {film} wasn\u2019t approved. Check the helper texts for guidance. "
            "Feel free to try again."
        )
    elif context.get("by_owner"):
        message = (
            f"The owner of the film edited your impact story on {film}. "
            "It\u2019s still published on the film\u2019s page."
        )
        sender = ImpactSender.ACTOR
    else:
        message = f"A moderator edited your impact story on {film}. It\u2019s still published on the film\u2019s page."
    return _impact_rendered(recipient, target, message, impact_film_url(target), event, sender, [film])


def render_impact_removed(*, recipient, actor, target, context):
    _, film = _impact_names(target)
    message = f"Your impact story on {film} was removed by a moderator. Contact support if you have questions."
    return _impact_rendered(
        recipient, target, message, impact_film_url(target), ImpactEvent.REMOVED, ImpactSender.CINEMATA, [film]
    )


def render_impact_thanked(*, recipient, actor, target, context):
    _, film = _impact_names(target)
    owner = (actor.name or actor.username)[:100]
    message = f"{owner} appreciated your impact story on {film}. Thanks for your help!"
    return _impact_rendered(
        recipient, target, message, impact_film_url(target), ImpactEvent.THANKED, ImpactSender.ACTOR, [owner, film]
    )


IN_APP_AND_EMAIL = (IN_APP, EMAIL)
IN_APP_ONLY = (IN_APP,)

# The settings page's subheadings inside Community Impact.
IMPACT_ON_YOUR_FILM = "Your film"
IMPACT_YOU_ADDED = "Impact story you added"


def _reviews_impact_as_admin(user) -> bool:
    """Admins and editors run the impact review queue, so their settings page leaves out the film owner's rows."""

    return user.is_superuser or user.is_manager or user.is_editor


def _owns_films_on_settings_page(user) -> bool:
    return not _reviews_impact_as_admin(user)


def _no_settings_row(user) -> bool:
    return False


# Staff (GLOSSARY.md): active users with the manager or editor role. ``staff_members()`` selects the same users.
STAFF_ROLE_FIELDS = ("is_manager", "is_editor")


def is_staff_member(user) -> bool:
    """Whether ``user`` is Staff, so receives the Staff types and sees their settings rows."""

    return bool(user.is_active and any(getattr(user, field) for field in STAFF_ROLE_FIELDS))


COMMENT = define(NotificationSpec("comment", "New comment on your media", COMMENTS, IN_APP_AND_EMAIL, render_comment))
# No screen posts a reply to a comment, so the settings page leaves this type out. The comment API still accepts a
# parent, and a reply posted through it still notifies the parent comment's author.
REPLY = define(
    NotificationSpec(
        "reply", "Reply to your comment", COMMENTS, IN_APP_AND_EMAIL, render_reply, shown_to=_no_settings_row
    )
)
LIKE = define(NotificationSpec("like", "Someone liked your media", ACTIVITY, IN_APP_ONLY, render_like))
# Nothing sends follow or new_media until the follow API exists (#863), so the settings page leaves them out.
FOLLOW = define(
    NotificationSpec(
        "follow", "Someone followed you", FOLLOWING, IN_APP_AND_EMAIL, render_follow, shown_to=_no_settings_row
    )
)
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
    NotificationSpec(
        "new_media",
        "New upload from someone you follow",
        FOLLOWING,
        IN_APP_ONLY,
        render_new_media,
        shown_to=_no_settings_row,
    )
)
ADDED_TO_PLAYLIST = define(
    NotificationSpec(
        "added_to_playlist", "Your media was added to a playlist", ACTIVITY, IN_APP_ONLY, render_added_to_playlist
    )
)
# Staff need these two to run the review queue and handle reports. Only Staff receive the Staff types, so only
# Staff see their rows.
MEDIA_UPLOADED = define(
    NotificationSpec(
        "media_uploaded",
        "New media uploaded",
        STAFF,
        IN_APP_AND_EMAIL,
        render_media_uploaded,
        user_can_disable=False,
        shown_to=is_staff_member,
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
        shown_to=is_staff_member,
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
        # A role notice has no target page, so the throttle would take two upgrades for one.
        throttle_window=None,
    )
)
USER_REGISTERED = define(
    NotificationSpec(
        "user_registered",
        "New user registered",
        STAFF,
        IN_APP_AND_EMAIL,
        render_user_registered,
        shown_to=is_staff_member,
    )
)
# The owner's own upload: the one notification an Actor gets about their own change.
UPLOAD_RECEIVED = define(
    NotificationSpec(
        "upload_received",
        "Your upload was received",
        MY_MEDIA,
        IN_APP_AND_EMAIL,
        render_upload_received,
        is_confirmation=True,
    )
)
# The owner hears about a publish or a visibility change only when someone else, or the system, made it. Each
# change is its own fact, so neither type is throttled.
MEDIA_PUBLISHED = define(
    NotificationSpec(
        "media_published",
        "Your media was published",
        MY_MEDIA,
        IN_APP_AND_EMAIL,
        render_media_published,
        throttle_window=None,
    )
)
VISIBILITY_CHANGED = define(
    NotificationSpec(
        "visibility_changed",
        "Your media's visibility changed",
        MY_MEDIA,
        IN_APP_AND_EMAIL,
        render_visibility_changed,
        throttle_window=None,
    )
)
SUBTITLE_GENERATED = define(
    NotificationSpec(
        "subtitle_generated",
        "Automatic subtitles are ready",
        MY_MEDIA,
        IN_APP_AND_EMAIL,
        render_subtitle_generated,
    )
)
# Community impact. Several entries share a film's link, so the action_url throttle would hide one entry's
# notification behind another's; notifications.community_impact keys its own throttle on the entry instead.
# Moderators need the review notice to run the review queue, so it has no preference and always arrives in-app and
# by email. A thank-you is a small courtesy, so it stays in-app unless the contributor turns on email.
# The settings page shows admins and editors only the rows about impact they added, and nobody the review notice.
IMPACT_MODERATION = define(
    NotificationSpec(
        "impact_moderation",
        "An impact story needs a moderator",
        COMMUNITY_IMPACT,
        IN_APP_AND_EMAIL,
        render_impact_moderation,
        user_can_disable=False,
        throttle_window=None,
        shown_to=_no_settings_row,
    )
)
IMPACT_ON_FILM = define(
    NotificationSpec(
        "impact_on_film",
        "Impact added to your film",
        COMMUNITY_IMPACT,
        IN_APP_AND_EMAIL,
        render_impact_on_film,
        throttle_window=None,
        description="Live or waiting for review, and when someone else\u2019s entry is approved.",
        group=IMPACT_ON_YOUR_FILM,
        shown_to=_owns_films_on_settings_page,
    )
)
IMPACT_FILM_CHANGE = define(
    NotificationSpec(
        "impact_film_change",
        "Changes to impact on your film",
        COMMUNITY_IMPACT,
        IN_APP_AND_EMAIL,
        render_impact_film_change,
        throttle_window=None,
        description="When a Moderator or Curator edits an entry on your film.",
        group=IMPACT_ON_YOUR_FILM,
        shown_to=_owns_films_on_settings_page,
    )
)
IMPACT_REVIEWED = define(
    NotificationSpec(
        "impact_reviewed",
        "Impact you added was reviewed",
        COMMUNITY_IMPACT,
        IN_APP_AND_EMAIL,
        render_impact_reviewed,
        throttle_window=None,
        description="Approved or not approved, with the reviewer\u2019s note if there is one.",
        group=IMPACT_YOU_ADDED,
    )
)
IMPACT_REMOVED = define(
    NotificationSpec(
        "impact_removed",
        "Impact you added was deleted",
        COMMUNITY_IMPACT,
        IN_APP_AND_EMAIL,
        render_impact_removed,
        throttle_window=None,
        description="When a moderator deleted an impact that was previously approved.",
        group=IMPACT_YOU_ADDED,
        shown_to=_owns_films_on_settings_page,
    )
)
IMPACT_THANKED = define(
    NotificationSpec(
        "impact_thanked",
        "Thanks for impact you added",
        COMMUNITY_IMPACT,
        IN_APP_ONLY,
        render_impact_thanked,
        throttle_window=None,
        description="When a filmmaker thanks you for adding impact.",
        group=IMPACT_YOU_ADDED,
    )
)
