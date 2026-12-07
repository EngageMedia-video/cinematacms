"""Every Domain event type that code may emit.

Define a type here only when a handler needs it, for example::

    MEDIA_PUBLISHED = define(EventSpec("media.published", 1, ("media_id", "owner_id")))

A payload holds IDs, plus the fields a handler needs once the subject is gone (for a delete: the title
and the owner id). It never holds an email address, a token or another secret. Changing the fields
bumps the version, and a handler must accept every version that is still inside the retention period.
"""

from .registry import EventSpec, define

# A comment or a reply was posted on a Media.
COMMENT_POSTED = define(EventSpec("comment.posted", 1, ("comment_id", "media_id")))
# A signed-in user liked a Media. ``media_action_id`` is the like's ``actions.MediaAction``.
MEDIA_LIKED = define(EventSpec("media.liked", 1, ("media_id", "media_action_id")))
# A Media was added to a playlist. ``playlist_media_id`` is the new ``files.PlaylistMedia`` row.
MEDIA_ADDED_TO_PLAYLIST = define(
    EventSpec("media.added_to_playlist", 1, ("media_id", "playlist_id", "playlist_media_id"))
)
# A Media was created from an upload. Media made by a management command emits nothing.
MEDIA_UPLOADED = define(EventSpec("media.uploaded", 1, ("media_id", "owner_id")))
# A Media became Listed for the first time. The event's actor completed the change, ``None`` for the system.
MEDIA_PUBLISHED = define(EventSpec("media.published", 1, ("media_id", "owner_id")))
# A Media's Visibility changed. ``reason`` is "schedule", "reports" or "" for a plain change. ``published`` is
# true when the same change also made the Media Published, which ``media.published`` reports on its own.
MEDIA_VISIBILITY_CHANGED = define(
    EventSpec("media.visibility_changed", 1, ("media_id", "owner_id", "old_state", "new_state", "reason", "published"))
)
# Someone reported a Media. ``media_action_id`` is the report's ``actions.MediaAction``. ``reason`` is the text the
# reporter gave, kept here because the reporter can withdraw the report before the handler runs.
MEDIA_REPORTED = define(EventSpec("media.reported", 1, ("media_id", "media_action_id", "reason")))
# Automatic transcription stored a subtitle. ``translated`` is true for an English translation.
SUBTITLE_GENERATED = define(EventSpec("subtitle.generated", 1, ("subtitle_id", "media_id", "translated")))
# A user's roles changed. The roles are ``users.User`` field names, such as ``is_editor``.
USER_ROLE_CHANGED = define(EventSpec("user.role_changed", 1, ("user_id", "added_roles", "removed_roles")))
# A visitor created an account through signup.
USER_REGISTERED = define(EventSpec("user.registered", 1, ("user_id",)))
