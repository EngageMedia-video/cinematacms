"""Playlist covers and counts follow the media each viewer can see (#876)."""

import json
from typing import Any
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase

from files.models import Media, Playlist, PlaylistMedia
from files.tests.helpers import create_test_media, create_test_user, make_vite_loader_mock


class PlaylistViewerVisibilityTests(TestCase):
    def setUp(self):
        self.owner = create_test_user(username="pl_vis_owner")
        self.viewer = create_test_user(username="pl_vis_viewer")
        self.playlist = Playlist.objects.create(title="Visibility", user=self.owner)

    def _media(self, name, state, with_thumbnail=True):
        thumbnail = f"original/thumbnails/user/{self.owner.username}/{name}.jpg" if with_thumbnail else ""
        return create_test_media(self.owner, state=state, thumbnail=thumbnail)

    def _add(self, *media):
        for ordering, item in enumerate(media, start=1):
            PlaylistMedia.objects.create(playlist=self.playlist, media=item, ordering=ordering)

    def _set_state(self, media, state):
        fresh = Media.objects.get(pk=media.pk)
        fresh.state = state
        with self.captureOnCommitCallbacks(execute=True):
            fresh.save(update_fields=["state"])
        return fresh

    def _detail(self):
        response = self.client.get(f"/api/v1/playlists/{self.playlist.friendly_token}")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _listing(self):
        response = self.client.get(f"/api/v1/playlists?author={self.owner.username}")
        self.assertEqual(response.status_code, 200)
        [row] = response.json()["results"]
        return row

    def _assert_cover(self, payload, media):
        if media is None:
            self.assertIsNone(payload["thumbnail_url"])
        else:
            self.assertTrue(payload["thumbnail_url"].endswith(media.thumbnail_url), payload["thumbnail_url"])

    def _assert_viewer_sees(self, viewer, cover, tokens):
        if viewer is None:
            self.client.logout()
        else:
            self.client.force_login(viewer)

        detail = self._detail()
        self.assertEqual([m["friendly_token"] for m in detail["playlist_media"]], tokens)
        self.assertEqual(detail["media_count"], len(tokens))
        self._assert_cover(detail, cover)

        row = self._listing()
        self.assertEqual(row["media_count"], len(tokens))
        self._assert_cover(row, cover)

    def test_cover_and_count_use_only_media_the_viewer_can_see(self):
        unlisted = self._media("unlisted", "unlisted")
        restricted = self._media("restricted", "restricted")
        private = self._media("private", "private")
        public = self._media("public", "public")
        self._add(restricted, unlisted, private, public)

        # Restricted thumbnails need a per-media token, so they never supply
        # a cover even though the owner sees the item in the list.
        everything_open = [restricted.friendly_token, unlisted.friendly_token, public.friendly_token]
        cases = [
            ("anonymous", None, public, [public.friendly_token]),
            ("signed in", self.viewer, public, [public.friendly_token]),
            ("playlist owner", self.owner, unlisted, everything_open),
            ("editor", create_test_user(username="pl_vis_editor", is_editor=True), unlisted, everything_open),
        ]
        for label, viewer, cover, tokens in cases:
            with self.subTest(viewer=label):
                self._assert_viewer_sees(viewer, cover, tokens)

    def test_film_owner_sees_their_own_films_on_another_users_playlist(self):
        film_owner = create_test_user(username="pl_vis_film_owner")
        thumbnail = f"original/thumbnails/user/{film_owner.username}/own.jpg"
        own_unlisted = create_test_media(film_owner, state="unlisted", thumbnail=thumbnail)
        own_restricted = create_test_media(film_owner, state="restricted", thumbnail=thumbnail)
        other_unlisted = self._media("other-unlisted", "unlisted")
        self._add(own_unlisted, own_restricted, other_unlisted)

        self._assert_viewer_sees(film_owner, own_unlisted, [own_unlisted.friendly_token, own_restricted.friendly_token])
        self._assert_viewer_sees(self.viewer, None, [])

    def test_a_role_change_applies_to_the_next_visit(self):
        unlisted = self._media("role", "unlisted")
        self._add(unlisted)
        editor = create_test_user(username="pl_vis_role", is_editor=True)
        self._assert_viewer_sees(editor, unlisted, [unlisted.friendly_token])

        editor.is_editor = False
        editor.save()
        self._assert_viewer_sees(editor, None, [])

        editor.is_editor = True
        editor.save()
        self._assert_viewer_sees(editor, unlisted, [unlisted.friendly_token])

    def test_a_change_of_film_owner_applies_to_the_next_visit(self):
        previous, new = create_test_user(username="pl_vis_prev"), create_test_user(username="pl_vis_new")
        entries: Any = PlaylistMedia
        for update_fields in (None, ["user"], ["user_id"]):
            with self.subTest(update_fields=update_fields):
                entries.objects.filter(playlist=self.playlist).delete()
                film = create_test_media(previous, state="unlisted", thumbnail="original/thumbnails/user/p/f.jpg")
                self._add(film)
                self._assert_viewer_sees(previous, film, [film.friendly_token])
                self._assert_viewer_sees(new, None, [])

                film = Media.objects.get(pk=film.pk)
                film.user = new
                with self.captureOnCommitCallbacks(execute=True):
                    film.save(update_fields=update_fields)

                self._assert_viewer_sees(previous, None, [])
                self._assert_viewer_sees(new, film, [film.friendly_token])

    def test_restricted_only_playlist_has_no_cover_for_its_owner(self):
        restricted = self._media("only-restricted", "restricted")
        self._add(restricted)

        self._assert_viewer_sees(self.owner, None, [restricted.friendly_token])

    def test_cover_skips_items_without_a_thumbnail(self):
        pending = self._media("pending", "public", with_thumbnail=False)
        ready = self._media("ready", "public")
        self._add(pending, ready)

        for viewer in (None, self.viewer):
            with self.subTest(viewer=viewer):
                self._assert_viewer_sees(viewer, ready, [pending.friendly_token, ready.friendly_token])

    def test_cover_and_count_follow_visibility_changes(self):
        cases = [
            ("only video turns private", False),
            ("another public video remains", True),
        ]
        for label, has_other in cases:
            with self.subTest(case=label):
                PlaylistMedia.objects.filter(playlist=self.playlist).delete()
                first = self._media(f"first-{has_other}", "public")
                other = self._media(f"other-{has_other}", "public")
                self._add(*([first, other] if has_other else [first]))
                remaining = [other.friendly_token] if has_other else []

                for viewer in (None, self.viewer):
                    self._assert_viewer_sees(viewer, first, [first.friendly_token, *remaining])

                first = self._set_state(first, "private")
                for viewer in (None, self.viewer):
                    self._assert_viewer_sees(viewer, other if has_other else None, remaining)

                # Membership and ordering survive, so publishing again restores the cover.
                first = self._set_state(first, "public")
                for viewer in (None, self.viewer):
                    self._assert_viewer_sees(viewer, first, [first.friendly_token, *remaining])

    def test_model_defaults_are_safe_for_anonymous_viewers(self):
        unlisted = self._media("m-unlisted", "unlisted")
        public = self._media("m-public", "public")
        self._add(unlisted, public)

        self.assertEqual(self.playlist.thumbnail_url, public.thumbnail_url)
        self.assertEqual(self.playlist.media_count, 1)
        self.assertEqual(self.playlist.composite_thumbnail_url, public.thumbnail_url)

    @patch(
        "django_vite.core.asset_loader.DjangoViteAssetLoader.instance",
        return_value=make_vite_loader_mock(),
    )
    def test_share_image_skips_non_public_media(self, _mock_vite):
        unlisted = self._media("og-unlisted", "unlisted")
        public = self._media("og-public", "public")
        self._add(unlisted, public)

        response = self.client.get(self.playlist.get_absolute_url())

        content = response.content.decode()
        image = f"{settings.FRONTEND_HOST}{public.thumbnail_url}"
        self.assertIn(f'<meta property="og:image" content="{image}">', content)
        self.assertIn(f'<meta name="twitter:image" content="{image}">', content)
        self.assertNotIn(unlisted.thumbnail_url, content)

    def test_any_state_change_invalidates_cached_playlists(self):
        cases = [
            ("unlisted", "private", False),
            ("restricted", "unlisted", False),
            ("public", "private", True),
            ("private", "public", True),
        ]
        for before, after, composite_changes in cases:
            with self.subTest(transition=f"{before} -> {after}"):
                media = self._media(f"sig-{before}-{after}", before)
                self._add(media)
                media = Media.objects.get(pk=media.pk)
                media.state = after

                with (
                    patch("files.models.playlist.delete_composite_thumbnail") as delete_composite,
                    patch("files.models.playlist.invalidate_playlist_cache") as invalidate_playlist,
                ):
                    with self.captureOnCommitCallbacks(execute=True):
                        media.save(update_fields=["state"])
                        # Nothing is invalidated until the new state is committed.
                        invalidate_playlist.assert_not_called()
                        delete_composite.assert_not_called()

                invalidate_playlist.assert_called_with(self.playlist.friendly_token)
                self.assertEqual(delete_composite.called, composite_changes)

    def test_bulk_state_change_invalidates_cached_playlists(self):
        self.owner.advancedUser = True
        self.owner.save(update_fields=["advancedUser"])
        only = self._media("bulk-only", "public")
        self._add(only)
        self._assert_viewer_sees(None, only, [only.friendly_token])

        self.client.force_login(self.owner)
        with (
            patch("files.models.playlist.delete_composite_thumbnail") as delete_composite,
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.client.post(
                "/api/v1/my_uploads/bulk_state",
                data=json.dumps({"tokens": [only.friendly_token], "state": "private"}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)

        delete_composite.assert_called_once_with(self.playlist.friendly_token)
        self._assert_viewer_sees(None, None, [])
