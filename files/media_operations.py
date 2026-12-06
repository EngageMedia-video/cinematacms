"""Change a Media's Visibility, review and encoding status (ADR 0002).

These operations are the only code that changes ``Media.state``,
``Media.is_reviewed`` and ``Media.encoding_status``.
``scripts/check_media_listing_writes.py`` fails on an assignment to those
fields anywhere else. Each operation takes the Actor explicitly, ``None`` for
a change the system makes, runs in one transaction, and records Published the
first time the Media becomes Listed.
"""

from contextlib import contextmanager
from contextvars import ContextVar

from django.db import transaction
from django.utils import timezone

from . import methods
from .models import LISTED_CONDITION, Media
from .query_cache import invalidate_media_cache, invalidate_media_list_cache

LISTING_FIELDS = tuple(LISTED_CONDITION)

# Inside one_edit(): the Media that became Listed during the edit, with the Actor of that change.
_became_listed = ContextVar("became_listed", default=None)


def change_visibility(media, visibility, actor, *, send_published_email=True):
    """Set the Media's Visibility. Return whether the stored value changed.

    ``send_published_email=False`` keeps the legacy "published" email from a
    change that never sent it, such as the ``/manage/uploads`` bulk change.
    """
    stored = _change(media, "state", visibility, actor)
    if stored is None:
        return False
    if send_published_email and stored != "public" and visibility == "public":
        methods.notify_users(friendly_token=media.friendly_token, action="media_published")
    return True


def review(media, approved, actor):
    """Record a review decision. Return whether the stored value changed."""
    return _change(media, "is_reviewed", bool(approved), actor) is not None


def set_encoding_status(media, status):
    """Set the encoding status. The system makes this change, so it has no Actor."""
    return _change(media, "encoding_status", status, None) is not None


def change_listing(media, actor, *, visibility=None, approved=None, encoding_status=None):
    """Apply the listing changes of one edit together. ``None`` leaves that field as it is.

    Changes that take the Media out of the listings run before changes that put it
    in, so an edit that ends unlisted never passes through Listed on the way and
    records no Published. Encoding is still a system change, so it has no Actor.
    """
    changes = []
    if visibility is not None:
        changes.append((visibility != LISTED_CONDITION["state"], lambda: change_visibility(media, visibility, actor)))
    if approved is not None:
        changes.append((bool(approved) != LISTED_CONDITION["is_reviewed"], lambda: review(media, approved, actor)))
    if encoding_status is not None:
        changes.append(
            (
                encoding_status != LISTED_CONDITION["encoding_status"],
                lambda: set_encoding_status(media, encoding_status),
            )
        )
    with transaction.atomic(using=media._state.db):
        for _, apply in sorted(changes, key=lambda change: not change[0]):
            apply()


@contextmanager
def one_edit():
    """Record Published for the changes inside as one edit, once they are all applied.

    A step of the edit may make the Media Listed for a moment, as media_init does
    when it settles an image's encoding before the editor's chosen status is
    applied. Published is recorded only for a Media that ends the edit Listed,
    with the Actor of the change that last made it Listed. A failure inside must
    end the edit: catching it there would keep the record of a rolled-back change.
    """
    if _became_listed.get() is not None:
        yield
        return
    became_listed = {}
    token = _became_listed.set(became_listed)
    try:
        with transaction.atomic():
            yield
            for media, actor in became_listed.values():
                stored = _locked_row(media)
                if _is_listed(stored) and stored["published_at"] is None:
                    _record_published(media, actor)
    finally:
        _became_listed.reset(token)


def prepare_new_media(media, *, visibility=None, reviewed=None):
    """Give a Media that has no row yet its starting Visibility or review, whichever is given.

    Creating a Media is not a change to it, so nothing is recorded. A new Media
    is never Listed: uploads start private and unencoded.
    """
    if media.pk is not None and not media._state.adding:
        raise ValueError("prepare_new_media() only applies before the Media is first saved")
    if visibility is not None:
        media.state = visibility
    if reviewed is not None:
        media.is_reviewed = bool(reviewed)


def _change(media, field, value, actor):
    """Write one listing field and record Published. Return the previous stored value, or None if unchanged."""
    with transaction.atomic(using=media._state.db):
        # The lock orders this change after any other in flight, so the Listed
        # check below sees the other two fields as committed.
        stored = _locked_row(media)
        if stored is None:
            raise Media.DoesNotExist(f"Media {media.pk} no longer exists")
        setattr(media, field, value)
        previous = stored[field]
        if previous == value:
            return None
        media.save(update_fields=[field])
        # The save's hooks cleared the caches before this transaction commits, so a
        # read in between may cache the old value again. Clear them once it is visible.
        friendly_token = media.friendly_token
        transaction.on_commit(lambda: _invalidate_caches(friendly_token), using=media._state.db)
        listed = _is_listed({**stored, field: value})
        became_listed = _became_listed.get()
        if became_listed is not None:
            key = (media._state.db, media.pk)
            if listed:
                became_listed[key] = (media, actor)
            else:
                became_listed.pop(key, None)
        elif listed and stored["published_at"] is None:
            _record_published(media, actor)
    return previous


def _invalidate_caches(friendly_token):
    invalidate_media_cache(friendly_token)
    invalidate_media_list_cache()


def _locked_row(media):
    return (
        Media.objects.using(media._state.db)
        .select_for_update()
        .filter(pk=media.pk)
        .values(*LISTING_FIELDS, "published_at")
        .first()
    )


def _is_listed(row):
    return all(row[name] == listed for name, listed in LISTED_CONDITION.items())


def _record_published(media, actor):
    if actor is not None and not getattr(actor, "is_authenticated", False):
        actor = None
    published_at = timezone.now()
    Media.objects.using(media._state.db).filter(pk=media.pk).update(published_at=published_at, published_by=actor)
    media.published_at = published_at
    media.published_by = actor
