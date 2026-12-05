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
