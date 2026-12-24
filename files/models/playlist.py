"""Playlists, their entries, and the cache and composite thumbnail invalidation they need."""

import os
import uuid

from django.conf import settings
from django.db import models, transaction
from django.db.models import Q
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.urls import reverse
from django.utils.functional import cached_property

from .. import helpers
from ..methods import is_mediacms_editor
from ..query_cache import (
    invalidate_media_cache,
    invalidate_playlist_cache,
)
from .media import Media, listed_q


class Playlist(models.Model):
    uid = models.UUIDField(unique=True, default=uuid.uuid4)
    title = models.CharField(max_length=90, db_index=True)
    description = models.TextField(blank=True, help_text="description")
    user = models.ForeignKey("users.User", on_delete=models.CASCADE, db_index=True, related_name="playlists")
    add_date = models.DateTimeField(auto_now_add=True, db_index=True)
    media = models.ManyToManyField(Media, through="playlistmedia", blank=True)
    friendly_token = models.CharField(blank=True, max_length=12)

    def __str__(self):
        return self.title

    @property
    def media_count(self):
        """Number of items an anonymous viewer sees; see `visible_media_count`."""
        return self.visible_media_count(None)

    def visible_playlist_media(self, user):
        """Return the PlaylistMedia rows `user` may see, in playlist order.

        Anonymous viewers see Listed media. Signed-in viewers see public media,
        and their own unlisted and restricted media. The playlist owner and
        editors, who manage the entries, see every item that is not private.
        Rows are kept when media leaves the listings, so listing it again
        restores it in place.
        """
        playlist_media = self.playlistmedia_set.all()
        if user is None or not user.is_authenticated:
            return playlist_media.filter(listed_q("media"))
        playlist_media = playlist_media.exclude(media__state="private")
        if user == self.user or is_mediacms_editor(user):
            return playlist_media
        # listed-predicate-ok: a signed-in viewer also sees public media that is not Listed
        return playlist_media.filter(Q(media__state="public") | Q(media__user=user))

    def visible_media_count(self, user):
        return self.visible_playlist_media(user).count()

    def get_absolute_url(self, api=False):
        if api:
            return reverse("api_get_playlist", kwargs={"friendly_token": self.friendly_token})
        else:
            return reverse("get_playlist", kwargs={"friendly_token": self.friendly_token})

    @property
    def url(self):
        return self.get_absolute_url()

    @property
    def api_url(self):
        return self.get_absolute_url(api=True)

    def user_thumbnail_url(self):
        if self.user.logo:
            # Use .name to get relative path from MEDIA_ROOT
            return helpers.url_from_path(self.user.logo.name)
        return None

    def save(self, **kwargs):
        #        strip_text_items = ['title', 'description']
        #       for item in strip_text_items:
        #          setattr(self, item, strip_tags(getattr(self, item, None)))
        #     self.title = slugify(self.title[:89])
        if not self.friendly_token:
            while True:
                friendly_token = helpers.produce_friendly_token()
                if not Playlist.objects.filter(friendly_token=friendly_token):
                    self.friendly_token = friendly_token
                    break
        super(Playlist, self).save(**kwargs)
        _invalidate_saved_playlist(self)

    @property
    def thumbnail_url(self):
        """Cover for an anonymous viewer, such as the Open Graph fallback image.

        Viewer-facing APIs use `visible_thumbnail_url` instead.
        """
        return self.visible_thumbnail_url(None)

    def visible_thumbnail_url(self, user):
        """Return the cover thumbnail from the first media `user` can load.

        Restricted media appears in a signed-in viewer's list, but its
        thumbnail is served only with a per-media token, so it never supplies
        the cover. Items without a thumbnail yet (still encoding) are skipped.
        Returns None when no candidate remains.
        """
        pm = (
            self.visible_playlist_media(user)
            .filter(media__state__in=("public", "unlisted"))
            .exclude(
                Q(media__uploaded_thumbnail="") | Q(media__uploaded_thumbnail__isnull=True),
                Q(media__thumbnail="") | Q(media__thumbnail__isnull=True),
            )
            .select_related("media")
            .first()
        )
        if pm:
            return pm.media.thumbnail_url
        return None

    @cached_property
    def composite_thumbnail_url(self):
        """Return the best-available share image URL for this playlist.

        Prefers a real 1280x720 composite grid (when the playlist has >=4
        public videos), falling back to the first *public* media's thumbnail.
        This is the "best effort" property consumed by the frontend share
        modal and API serializers that just need *some* image to show.

        Callers that need to distinguish a real composite from a fallback
        (e.g., the playlist.html template, which only wants to emit
        og:image:width/height=1280/720 when the real composite is in use)
        should check `has_composite_thumbnail` first.

        The composite URL includes a ``?v=<mtime>`` cache-buster so that
        browsers and social media crawlers fetch the new version after a
        playlist membership change triggers regeneration. This mirrors the
        ``build_versioned_url()`` pattern used by ``Media.thumbnail_url``.

        Cached per-instance via @cached_property so that templates referencing
        this property multiple times (og:image, twitter:image) don't repeat
        the disk stat or regeneration work.
        """
        if self.has_composite_thumbnail:
            relative_path = f"composite_thumbnails/{self.friendly_token}.jpg"
            base_url = helpers.url_from_path(relative_path)
            full_path = os.path.join(settings.MEDIA_ROOT, relative_path)
            try:
                version = int(os.path.getmtime(full_path))
            except OSError:
                version = 0
            return helpers.build_versioned_url(base_url, version)
        return self.thumbnail_url

    @cached_property
    def has_composite_thumbnail(self):
        """Return True iff a real composite JPEG exists on disk for this
        playlist, triggering generation on first access.

        Separate from `composite_thumbnail_url` so the template can decide
        whether to emit og:image:width/height=1280/720 — those dimensions
        must only be declared when the actual 1280x720 composite is served,
        not when we've fallen back to a single media thumbnail which is
        much smaller.

        Cached per-instance so the disk stat + generation runs at most once
        per request, even though the template checks this property alongside
        composite_thumbnail_url.
        """
        if not self.friendly_token:
            return False
        relative_path = f"composite_thumbnails/{self.friendly_token}.jpg"
        full_path = os.path.join(settings.MEDIA_ROOT, relative_path)
        if os.path.exists(full_path):
            return True
        result = helpers.generate_composite_thumbnail(self)
        return result is not None

    class Meta:
        ordering = ["-add_date"]  # This will show newest playlists first


class PlaylistMedia(models.Model):
    media = models.ForeignKey(Media, on_delete=models.CASCADE)
    playlist = models.ForeignKey(Playlist, on_delete=models.CASCADE)
    ordering = models.IntegerField(default=1)
    action_date = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["ordering", "-action_date"]
        indexes = [
            # Optimize playlist media queries with ordering
            models.Index(fields=["playlist", "ordering"], name="idx_playlistmedia_pl_order"),
        ]

    def save(self, **kwargs):
        super().save(**kwargs)
        _invalidate_playlist_entry(self)


def delete_composite_thumbnail(friendly_token):
    """Delete cached composite thumbnail so it regenerates on next access."""
    path = os.path.join(settings.MEDIA_ROOT, "composite_thumbnails", f"{friendly_token}.jpg")
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _invalidate_saved_playlist(playlist):
    # The composite thumbnail is kept: a title or description edit does not
    # change the media it tiles, and regenerating it would slow the next page load.
    invalidate_playlist_cache(playlist.friendly_token)


# CASCADE from the owner removes playlists without Playlist.delete().
@receiver(pre_delete, sender=Playlist)
def playlist_pre_delete(sender, instance, **kwargs):
    """Invalidate playlist cache when playlist is deleted."""
    invalidate_playlist_cache(instance.friendly_token)
    delete_composite_thumbnail(instance.friendly_token)


# The owner profile fields PlaylistDetailSerializer embeds in cached payloads:
# description → user_bionote, name → user_display_name, logo →
# user_thumbnail_url, advancedUser → author_is_trusted, is_manager /
# is_superuser → author_is_manager.
CACHED_PLAYLIST_PROFILE_FIELDS = {
    "description",
    "name",
    "logo",
    "advancedUser",
    "is_manager",
    "is_superuser",
}


def invalidate_user_playlists_on_profile_change(user, update_fields):
    """Invalidate cached playlist details when the owner's profile changes. User.save() calls it.

    Cached PlaylistDetail payloads embed owner profile data (bionote, display
    name, thumbnail, role flags), so profile edits must bump those entries.
    Targeted saves that touch none of those fields (e.g. Django's login-time
    `update_fields=["last_login"]`) skip the invalidation; full saves
    (`update_fields=None`) can't be classified, so they always invalidate.
    """
    if update_fields is not None and not (set(update_fields) & CACHED_PLAYLIST_PROFILE_FIELDS):
        return
    friendly_tokens = Playlist.objects.filter(user=user).values_list("friendly_token", flat=True)
    for friendly_token in friendly_tokens:
        invalidate_playlist_cache(friendly_token)


# CASCADE from the playlist or the media, and QuerySet.delete(), remove rows
# without PlaylistMedia.delete().
@receiver(pre_delete, sender=PlaylistMedia)
def playlist_media_delete(sender, instance, **kwargs):
    _invalidate_playlist_entry(instance)


def _invalidate_playlist_entry(entry):
    """Invalidate what shows a playlist entry, after it is written or before it is deleted."""
    invalidate_playlist_cache(entry.playlist.friendly_token)
    invalidate_media_cache(entry.media.friendly_token)
    delete_composite_thumbnail(entry.playlist.friendly_token)


def _invalidate_playlists_after_media_write(instance, created, update_fields):
    """Invalidate cached playlists that contain this media when its
    visibility state or its owner changes.

    Playlist payloads (visible items, count, and cover) depend on every state,
    so any transition invalidates them. The composite holds Listed media only
    (see `generate_composite_thumbnail` in files/helpers.py), so it is deleted
    only when the media transitions into or out of the public state. A change
    to review or encoding moves Media in or out of the listings without a
    state change; `media_operations` invalidates those.
    """
    if created:
        return
    _invalidate_playlists_after_owner_change(instance, update_fields)
    # Same rule as the hooks in Media.save(): a scoped save that does not write
    # state leaves the stored state unchanged, whatever the instance holds (#841).
    if update_fields is not None and "state" not in update_fields:
        return
    original_state = instance._original("state")
    if original_state is None:
        return
    # Invalidate after commit so a concurrent read cannot re-cache the old
    # state. Capture the saved values now; the instance may change before then.
    original_states = {instance.pk: original_state}
    new_state = instance.state
    transaction.on_commit(
        lambda: invalidate_playlists_after_state_change(original_states, new_state),
        using=instance._state.db,
    )


def _invalidate_playlists_after_owner_change(instance, update_fields):
    """Invalidate cached playlists that contain this media when it gets another owner, who sees it there."""
    if update_fields is not None and not {"user", "user_id"} & set(update_fields):
        return
    original_owner = instance._original("user_id")
    if original_owner is None or original_owner == instance.user_id:
        return
    instance.mark_as_stored("user_id")
    media_ids = {instance.pk}
    transaction.on_commit(
        lambda: invalidate_playlists_containing(media_ids, composite_media_ids=set()),
        using=instance._state.db,
    )


def invalidate_playlists_after_state_change(original_states, new_state):
    """Invalidate cached playlists that contain media whose state changed.

    `original_states` maps a Media pk to its state before the change. See
    `_invalidate_playlists_after_media_write`.
    """
    changed = {pk for pk, state in original_states.items() if state != new_state}
    if not changed:
        return
    # The composite holds Listed media only, so it changes only when public is involved.
    composite_changed = {pk for pk in changed if "public" in (original_states[pk], new_state)}
    invalidate_playlists_containing(changed, composite_changed)


def invalidate_playlists_containing(media_ids, composite_media_ids):
    """Invalidate cached playlists that contain any of `media_ids`.

    A playlist that contains any of `composite_media_ids` also loses its composite.
    """
    tokens = {}
    for friendly_token, media_id in PlaylistMedia.objects.filter(media_id__in=media_ids).values_list(
        "playlist__friendly_token", "media_id"
    ):
        tokens[friendly_token] = tokens.get(friendly_token, False) or media_id in composite_media_ids
    for friendly_token, delete_composite in tokens.items():
        if delete_composite:
            delete_composite_thumbnail(friendly_token)
        invalidate_playlist_cache(friendly_token)
