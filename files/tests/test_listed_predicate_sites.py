"""Public media that is not reviewed or not fully encoded stays out of visitor views (#1351).

A Media is Listed while it is public, reviewed and fully encoded (GLOSSARY.md).
Each case below is public, so a query that checked `state="public"` alone
would show it.
"""

import json
import os
import tempfile
from typing import Any
from unittest.mock import patch

from django.test import TestCase, override_settings
from PIL import Image

from files import helpers
from files.media_operations import review, set_encoding_status
from files.models import Comment, Media, Playlist, PlaylistMedia
from files.tests.helpers import create_test_media, create_test_user


def objects(model: Any) -> Any:
    """The model's default manager. Without django-stubs the type checker cannot see ``objects``."""
    return model.objects


NOT_LISTED = [
    ("not reviewed", {"is_reviewed": False}),
    ("encoding pending", {"encoding_status": "pending"}),
    ("encoding failed", {"encoding_status": "fail"}),
]


class ListedPlaylistTests(TestCase):
    def setUp(self):
        self.owner = create_test_user(username="lp_owner")
        self.playlist = objects(Playlist).create(title="Listed", user=self.owner)
        self.listed = create_test_media(self.owner, state="public")
        self.hidden = {label: create_test_media(self.owner, state="public", **fields) for label, fields in NOT_LISTED}
        for ordering, media in enumerate([self.listed, *self.hidden.values()], start=1):
            objects(PlaylistMedia).create(playlist=self.playlist, media=media, ordering=ordering)

    def _anonymous_detail(self):
        self.client.logout()
        response: Any = self.client.get(f"/api/v1/playlists/{self.playlist.friendly_token}")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_anonymous_playlist_shows_only_listed_media(self):
        detail = self._anonymous_detail()

        self.assertEqual([m["friendly_token"] for m in detail["playlist_media"]], [self.listed.friendly_token])
        self.assertEqual(detail["media_count"], 1)
        self.assertEqual(self.playlist.media_count, 1)

    def test_owner_still_sees_public_media_that_is_not_listed(self):
        # Signed-in viewers see every non-private item, as before; only the
        # anonymous listing applies the Listed rule.
        visible = self.playlist.visible_playlist_media(self.owner).values_list("media_id", flat=True)

        self.assertCountEqual(visible, [self.listed.pk, *(m.pk for m in self.hidden.values())])

    def test_leaving_the_listings_invalidates_the_cached_playlist(self):
        cases = [
            ("review withdrawn", lambda media: review(media, False, None)),
            ("re-encoding", lambda media: set_encoding_status(media, "pending")),
            ("encoding failed", lambda media: set_encoding_status(media, "fail")),
        ]
        for label, leave in cases:
            with self.subTest(label):
                media = create_test_media(self.owner, state="public")
                objects(PlaylistMedia).create(playlist=self.playlist, media=media, ordering=10)
                self.assertIn(
                    media.friendly_token, [m["friendly_token"] for m in self._anonymous_detail()["playlist_media"]]
                )

                with (
                    patch("files.models.playlist.delete_composite_thumbnail") as delete_composite,
                    self.captureOnCommitCallbacks(execute=True),
                ):
                    leave(Media.objects.get(pk=media.pk))

                self.assertNotIn(
                    media.friendly_token, [m["friendly_token"] for m in self._anonymous_detail()["playlist_media"]]
                )
                delete_composite.assert_called_with(self.playlist.friendly_token)

    def test_entering_the_listings_invalidates_the_cached_playlist(self):
        pending = self.hidden["encoding pending"]
        self.assertNotIn(
            pending.friendly_token, [m["friendly_token"] for m in self._anonymous_detail()["playlist_media"]]
        )

        with self.captureOnCommitCallbacks(execute=True):
            set_encoding_status(Media.objects.get(pk=pending.pk), "success")

        self.assertIn(pending.friendly_token, [m["friendly_token"] for m in self._anonymous_detail()["playlist_media"]])

    def test_a_change_that_keeps_media_unlisted_leaves_the_composite(self):
        failed = Media.objects.get(pk=self.hidden["encoding failed"].pk)

        with (
            patch("files.models.playlist.delete_composite_thumbnail") as delete_composite,
            self.captureOnCommitCallbacks(execute=True),
        ):
            set_encoding_status(failed, "pending")

        delete_composite.assert_not_called()


class ListedCompositeThumbnailTests(TestCase):
    def setUp(self):
        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media_root.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.media_root = media_root.name
        self.owner = create_test_user(username="lc_owner")
        self.playlist = objects(Playlist).create(title="Composite", user=self.owner)

    def _media_with_thumbnail(self, name, **fields):
        relative = f"original/thumbnails/user/{self.owner.username}/{name}.jpg"
        os.makedirs(os.path.dirname(os.path.join(self.media_root, relative)), exist_ok=True)
        Image.new("RGB", (64, 36), "navy").save(os.path.join(self.media_root, relative))
        media = create_test_media(self.owner, state="public", thumbnail=relative, **fields)
        objects(PlaylistMedia).create(playlist=self.playlist, media=media, ordering=Media.objects.count())
        return media

    def test_composite_counts_only_listed_media(self):
        # Three Listed tiles are below the four a grid needs. Counting the
        # public media that is not Listed would make five and build a composite.
        for index in range(3):
            self._media_with_thumbnail(f"listed-{index}")
        for label, fields in NOT_LISTED:
            self._media_with_thumbnail(label.replace(" ", "-"), **fields)

        self.assertIsNone(helpers.generate_composite_thumbnail(self.playlist))

    def test_composite_is_built_from_four_listed_media(self):
        for index in range(4):
            self._media_with_thumbnail(f"listed-{index}")

        self.assertIsNotNone(helpers.generate_composite_thumbnail(self.playlist))


class ListedCommentListTests(TestCase):
    def test_comment_list_skips_comments_on_media_that_is_not_listed(self):
        owner = create_test_user(username="lcm_owner")
        reader = create_test_user(username="lcm_reader")
        listed = Comment.objects.create(user=owner, media=create_test_media(owner, state="public"), text="listed")
        for label, fields in NOT_LISTED:
            Comment.objects.create(user=owner, media=create_test_media(owner, state="public", **fields), text=label)

        self.client.force_login(reader)
        response: Any = self.client.get("/api/v1/comments")

        self.assertEqual(response.status_code, 200)
        self.assertEqual([c["uid"] for c in response.json()["results"]], [str(listed.uid)])


class ListedPlaylistAddTests(TestCase):
    def setUp(self):
        self.owner = create_test_user(username="lpa_owner")
        self.playlist = objects(Playlist).create(title="Mine", user=self.owner)
        self.client.force_login(self.owner)

    def _put(self, action, media) -> Any:
        return self.client.put(
            f"/api/v1/playlists/{self.playlist.friendly_token}",
            data=json.dumps({"type": action, "media_friendly_token": media.friendly_token}),
            content_type="application/json",
        )

    def test_regular_user_adds_only_listed_videos(self):
        listed = create_test_media(self.owner, state="public")
        self.assertEqual(self._put("add", listed).status_code, 201)
        self.assertTrue(objects(PlaylistMedia).filter(playlist=self.playlist, media=listed).exists())

        for label, fields in NOT_LISTED:
            with self.subTest(label):
                media = create_test_media(self.owner, state="public", **fields)

                self.assertEqual(self._put("add", media).status_code, 400)
                self.assertFalse(objects(PlaylistMedia).filter(playlist=self.playlist, media=media).exists())

    def test_regular_user_removes_an_entry_that_left_the_listings(self):
        for label, fields in NOT_LISTED:
            with self.subTest(label):
                media = create_test_media(self.owner, state="public")
                objects(PlaylistMedia).create(playlist=self.playlist, media=media)
                Media.objects.filter(pk=media.pk).update(**fields)

                self.assertEqual(self._put("remove", media).status_code, 201)
                self.assertFalse(objects(PlaylistMedia).filter(playlist=self.playlist, media=media).exists())
