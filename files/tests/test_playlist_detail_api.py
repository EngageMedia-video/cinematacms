from urllib.parse import urlencode

from django.test import TestCase

from files.models import Playlist, PlaylistMedia
from files.tests.helpers import create_test_media, create_test_user


class PlaylistDetailBionoteTests(TestCase):
    def test_detail_exposes_creator_bionote(self):
        user = create_test_user(username="bionote_owner")
        user.description = "Community archivist.\n\nBased in Manila."
        user.save(update_fields=["description"])
        playlist = Playlist.objects.create(
            title="Bionote Shorts",
            description="A program note",
            user=user,
            friendly_token="plbio001",
        )

        response = self.client.get(f"/api/v1/playlists/{playlist.friendly_token}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user_bionote"], "Community archivist.\n\nBased in Manila.")

    def test_profile_bionote_update_invalidates_cached_detail(self):
        user = create_test_user(username="bionote_editor")
        user.description = "Original bionote"
        user.save(update_fields=["description"])
        playlist = Playlist.objects.create(
            title="Cache Shorts",
            user=user,
            friendly_token="plbio003",
        )

        first = self.client.get(f"/api/v1/playlists/{playlist.friendly_token}")
        self.assertEqual(first.json()["user_bionote"], "Original bionote")

        user.description = "Updated bionote"
        user.save(update_fields=["description"])

        second = self.client.get(f"/api/v1/playlists/{playlist.friendly_token}")
        self.assertEqual(second.json()["user_bionote"], "Updated bionote")

    def test_detail_bionote_empty_when_unset(self):
        user = create_test_user(username="bionote_less_owner")
        playlist = Playlist.objects.create(
            title="No Bionote Shorts",
            user=user,
            friendly_token="plbio002",
        )

        response = self.client.get(f"/api/v1/playlists/{playlist.friendly_token}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user_bionote"], "")


class PlaylistDetailDescriptionTests(TestCase):
    def setUp(self):
        self.user = create_test_user(username="playlist_owner")
        self.playlist = Playlist.objects.create(
            title="Curated Shorts",
            description="A program note",
            user=self.user,
            friendly_token="plnote01",
        )

    def test_detail_exposes_description(self):
        response = self.client.get(f"/api/v1/playlists/{self.playlist.friendly_token}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["description"], "A program note")
        self.assertEqual(response.json()["user_display_name"], self.user.name)
        self.assertFalse(response.json()["author_is_manager"])

    def test_owner_can_update_description(self):
        self.client.force_login(self.user)

        response = self.client.post(
            f"/api/v1/playlists/{self.playlist.friendly_token}",
            {
                "title": self.playlist.title,
                "description": "Updated editorial framing",
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.description, "Updated editorial framing")

    def test_partial_description_update_keeps_title(self):
        self.client.force_login(self.user)

        response = self.client.post(
            f"/api/v1/playlists/{self.playlist.friendly_token}",
            {"description": "Description-only update"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.description, "Description-only update")
        self.assertEqual(self.playlist.title, "Curated Shorts")

    def test_editor_update_does_not_transfer_ownership(self):
        editor = create_test_user(username="playlist_editor", is_editor=True)
        self.client.force_login(editor)

        response = self.client.post(
            f"/api/v1/playlists/{self.playlist.friendly_token}",
            {"description": "Editor description"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.description, "Editor description")
        self.assertEqual(self.playlist.user, self.user)

    def test_non_owner_cannot_update_description(self):
        other_user = create_test_user(username="playlist_visitor")
        self.client.force_login(other_user)

        response = self.client.post(
            f"/api/v1/playlists/{self.playlist.friendly_token}",
            {
                "title": self.playlist.title,
                "description": "Hijacked description",
            },
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.description, "A program note")

    def test_anonymous_cannot_update_description(self):
        response = self.client.post(
            f"/api/v1/playlists/{self.playlist.friendly_token}",
            {
                "title": self.playlist.title,
                "description": "Anonymous description",
            },
            content_type="application/json",
        )

        self.assertIn(response.status_code, (401, 403))
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.description, "A program note")


class PlaylistDetailTitleTests(TestCase):
    def setUp(self):
        self.user = create_test_user(username="title_owner")
        self.playlist = Playlist.objects.create(
            title="Curated Shorts",
            description="A program note",
            user=self.user,
            friendly_token="pltitle1",
        )
        self.url = f"/api/v1/playlists/{self.playlist.friendly_token}"

    def update_title(self, title):
        return self.client.post(self.url, {"title": title}, content_type="application/json")

    def test_owner_can_update_title_without_touching_description(self):
        self.client.force_login(self.user)

        response = self.update_title("Coastal Futures")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["title"], "Coastal Futures")
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.title, "Coastal Futures")
        self.assertEqual(self.playlist.description, "A program note")

    def test_title_is_trimmed(self):
        self.client.force_login(self.user)

        response = self.update_title("  Coastal Futures  ")

        self.assertEqual(response.status_code, 201)
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.title, "Coastal Futures")

    def test_title_of_90_characters_is_accepted(self):
        self.client.force_login(self.user)

        response = self.update_title("a" * 90)

        self.assertEqual(response.status_code, 201)

    def test_title_longer_than_90_characters_is_rejected(self):
        self.client.force_login(self.user)

        response = self.update_title("a" * 91)

        self.assertEqual(response.status_code, 400)
        self.assertIn("title", response.json())
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.title, "Curated Shorts")

    def test_whitespace_only_title_is_rejected(self):
        self.client.force_login(self.user)

        response = self.update_title("   ")

        self.assertEqual(response.status_code, 400)
        self.assertIn("title", response.json())
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.title, "Curated Shorts")

    def test_non_owner_cannot_update_title(self):
        self.client.force_login(create_test_user(username="title_visitor"))

        response = self.update_title("Hijacked")

        self.assertEqual(response.status_code, 400)
        self.playlist.refresh_from_db()
        self.assertEqual(self.playlist.title, "Curated Shorts")


class PlaylistDuplicateEntryTests(TestCase):
    """A film listed twice is removed or moved one copy at a time (#1300)."""

    def setUp(self):
        self.owner = create_test_user(username="dup_owner")
        self.playlist = Playlist.objects.create(title="Screening", user=self.owner)
        self.trailer = create_test_media(self.owner)
        self.film_a = create_test_media(self.owner)
        self.film_b = create_test_media(self.owner)
        self.names = {
            self.trailer.friendly_token: "Trailer",
            self.film_a.friendly_token: "Film A",
            self.film_b.friendly_token: "Film B",
        }
        self.first_trailer = PlaylistMedia.objects.create(playlist=self.playlist, media=self.trailer, ordering=1)
        self.film_a_entry = PlaylistMedia.objects.create(playlist=self.playlist, media=self.film_a, ordering=2)
        self.film_b_entry = PlaylistMedia.objects.create(playlist=self.playlist, media=self.film_b, ordering=3)
        # Adding a film no longer makes a second row, so make it the way older releases did.
        self.last_trailer = PlaylistMedia.objects.create(playlist=self.playlist, media=self.trailer, ordering=4)
        self.url = f"/api/v1/playlists/{self.playlist.friendly_token}"
        self.client.force_login(self.owner)

    def listed(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return [self.names[item["friendly_token"]] for item in response.json()["playlist_media"]]

    def put(self, **data):
        return self.client.put(self.url, data, content_type="application/json")

    def test_detail_gives_each_entry_its_own_id(self):
        response = self.client.get(self.url)

        entry_ids = [self.first_trailer.pk, self.film_a_entry.pk, self.film_b_entry.pk, self.last_trailer.pk]
        self.assertEqual([item["playlist_media_id"] for item in response.json()["playlist_media"]], entry_ids)
        self.assertEqual([item["playlist_media_id"] for item in response.json()["results"]], entry_ids)

    def test_removing_the_last_copy_keeps_the_first(self):
        self.assertEqual(self.listed(), ["Trailer", "Film A", "Film B", "Trailer"])

        response = self.put(
            type="remove", media_friendly_token=self.trailer.friendly_token, playlist_media_id=self.last_trailer.pk
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.listed(), ["Trailer", "Film A", "Film B"])

    def test_removing_the_first_copy_keeps_the_last(self):
        self.assertEqual(self.listed(), ["Trailer", "Film A", "Film B", "Trailer"])

        response = self.put(
            type="remove", media_friendly_token=self.trailer.friendly_token, playlist_media_id=self.first_trailer.pk
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.listed(), ["Film A", "Film B", "Trailer"])

    def test_moving_the_last_copy_up_one_spot_moves_only_that_copy(self):
        self.assertEqual(self.listed(), ["Trailer", "Film A", "Film B", "Trailer"])

        # The playlist page sends one ordering request per row whose position changed.
        moved = self.put(
            type="ordering",
            media_friendly_token=self.trailer.friendly_token,
            playlist_media_id=self.last_trailer.pk,
            ordering=3,
        )
        shifted = self.put(
            type="ordering",
            media_friendly_token=self.film_b.friendly_token,
            playlist_media_id=self.film_b_entry.pk,
            ordering=4,
        )

        self.assertEqual(moved.status_code, 201)
        self.assertEqual(shifted.status_code, 201)
        self.assertEqual(self.listed(), ["Trailer", "Film A", "Trailer", "Film B"])

    def test_removing_without_an_entry_id_removes_every_copy(self):
        response = self.put(type="remove", media_friendly_token=self.trailer.friendly_token)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.listed(), ["Film A", "Film B"])

    def test_reordering_without_an_entry_id_still_moves_a_single_film(self):
        response = self.put(type="ordering", media_friendly_token=self.film_a.friendly_token, ordering=5)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.listed(), ["Trailer", "Film B", "Trailer", "Film A"])

    def test_blank_entry_id_in_a_form_is_rejected(self):
        response = self.client.put(
            self.url,
            urlencode({"type": "remove", "media_friendly_token": self.trailer.friendly_token, "playlist_media_id": ""}),
            content_type="application/x-www-form-urlencoded",
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.listed(), ["Trailer", "Film A", "Film B", "Trailer"])

    def test_entry_id_that_does_not_name_a_copy_of_this_film_here_is_rejected(self):
        other_playlist = Playlist.objects.create(title="Other", user=self.owner)
        other_trailer = PlaylistMedia.objects.create(playlist=other_playlist, media=self.trailer, ordering=1)
        cases = {
            "another playlist's copy": other_trailer.pk,
            "another film's entry": self.film_a_entry.pk,
            "a missing entry": self.last_trailer.pk + 1000,
            "a word": "last",
            "a fraction": 1.5,
            "a boolean": True,
            "a list": [self.last_trailer.pk],
            "null": None,
            "blank": "",
        }
        for action, extra in (("remove", {}), ("ordering", {"ordering": 1})):
            for name, entry_id in cases.items():
                with self.subTest(action=action, entry_id=name):
                    response = self.put(
                        type=action,
                        media_friendly_token=self.trailer.friendly_token,
                        playlist_media_id=entry_id,
                        **extra,
                    )

                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(self.listed(), ["Trailer", "Film A", "Film B", "Trailer"])
                    self.assertEqual(
                        list(PlaylistMedia.objects.filter(playlist=other_playlist).values_list("pk", "ordering")),
                        [(other_trailer.pk, 1)],
                    )
