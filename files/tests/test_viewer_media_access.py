"""Pages and lists apply the film's own access rule to each viewer."""

from typing import Any

from django.core.files.base import ContentFile
from django.test import TestCase

from actions.models import MediaAction
from files.models import Language, Subtitle
from files.tests.helpers import create_test_media, create_test_user, issue_client_token
from files.token_utils import session_token_key

CAPTIONS = "WEBVTT\n\n00:00.000 --> 00:01.000\nA line of dialogue\n"


def objects(model: Any) -> Any:
    """The model's default manager. Without django-stubs the type checker cannot see ``objects``."""
    return model.objects


def unlock(client, media):
    """Give the client the pass that the password form stores in its session."""
    token = issue_client_token(client, media)
    session = client.session
    session[session_token_key(media)] = token
    session.save()


class SubtitleFollowsFilmAccessTests(TestCase):
    """The account that added a subtitle needs access to its film to open it."""

    def setUp(self):
        self.owner = create_test_user()
        self.translator = create_test_user()

    def _subtitle(self, state) -> Any:
        media = create_test_media(self.owner, state=state)
        language, _ = objects(Language).get_or_create(code="en", defaults={"title": "English"})
        subtitle: Any = Subtitle(media=media, language=language, user=self.translator)
        subtitle.subtitle_file.save("captions.vtt", ContentFile(CAPTIONS.encode()), save=True)
        self.addCleanup(subtitle.subtitle_file.delete, save=False)
        return subtitle

    def _download(self, subtitle) -> Any:
        return self.client.get(f"/edit_subtitle?id={subtitle.id}&action=download")

    def test_translator_without_access_to_the_film_cannot_download(self):
        self.client.force_login(self.translator)
        for state in ("private", "restricted"):
            with self.subTest(state=state):
                response = self._download(self._subtitle(state))

                self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_translator_without_access_to_the_film_cannot_open_the_edit_form(self):
        self.client.force_login(self.translator)

        response = self.client.get(f"/edit_subtitle?id={self._subtitle('private').id}")

        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_translator_with_access_to_the_film_can_download(self):
        self.client.force_login(self.translator)
        public = self._subtitle("public")
        unlisted = self._subtitle("unlisted")
        unlocked = self._subtitle("restricted")
        unlock(self.client, unlocked.media)

        for subtitle in (public, unlisted, unlocked):
            with self.subTest(state=subtitle.media.state):
                response = self._download(subtitle)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content.decode(), CAPTIONS)

    def test_editor_can_download_from_a_private_film(self):
        self.client.force_login(create_test_user(is_editor=True))

        self.assertEqual(self._download(self._subtitle("private")).status_code, 200)


class LockedFilmPageTests(TestCase):
    """A restricted film's page carries its artwork only once the password passed."""

    POSTER_NAME = "lockedfilmposter.jpg"

    def setUp(self):
        self.owner = create_test_user()
        self.media = create_test_media(
            self.owner, state="restricted", poster=f"original/thumbnails/user/{self.owner.username}/{self.POSTER_NAME}"
        )
        self.media.set_password("secretpass")
        self.media.save()
        self.url = f"/view?m={self.media.friendly_token}"

    def test_page_leaves_the_poster_out_until_the_password_passes(self):
        locked = self.client.get(self.url)
        refused = self.client.post(self.url, {"password": "wrongpass"})

        for label, response in (("no password", locked), ("wrong password", refused)):
            with self.subTest(label):
                self.assertContains(response, "media_restricted")
                self.assertNotContains(response, self.POSTER_NAME)

    def test_page_shows_the_poster_once_the_password_passes(self):
        unlocked = self.client.post(self.url, {"password": "secretpass"})
        revisited = self.client.get(self.url)

        for label, response in (("password", unlocked), ("next visit", revisited)):
            with self.subTest(label):
                self.assertContains(response, self.POSTER_NAME)

    def _watches(self):
        self.media.refresh_from_db()
        return objects(MediaAction).filter(media=self.media, action="watch").count(), self.media.views

    def test_watch_is_recorded_only_once_the_password_passes(self):
        for label, viewer in (("anonymous", None), ("signed in", create_test_user())):
            with self.subTest(label):
                self.client.logout()
                if viewer:
                    self.client.force_login(viewer)
                recorded, views = self._watches()

                self.client.get(self.url)
                self.client.post(self.url, {"password": "wrongpass"})
                self.assertEqual(self._watches(), (recorded, views))

                self.client.post(self.url, {"password": "secretpass"})
                self.assertEqual(self._watches(), (recorded + 1, views + 1))

    def test_public_film_page_keeps_its_poster(self):
        media = create_test_media(self.owner, poster=f"original/thumbnails/user/x/{self.POSTER_NAME}")

        self.assertContains(self.client.get(f"/view?m={media.friendly_token}"), self.POSTER_NAME)


class ViewerActivityListTests(TestCase):
    """History and likes list the films the viewer may open now."""

    def setUp(self):
        self.owner = create_test_user()
        self.viewer = create_test_user()
        self.films = {state: create_test_media(self.owner, state=state) for state in ("public", "unlisted")}
        self.films |= {state: create_test_media(self.owner, state=state) for state in ("restricted", "private")}

    def _record(self, **actor):
        for media in self.films.values():
            for action in ("watch", "like"):
                objects(MediaAction).create(media=media, action=action, **actor)

    def _assert_lists(self, *states):
        for action in ("watch", "like"):
            with self.subTest(action=action):
                response: Any = self.client.get(f"/api/v1/user/action/{action}")

                self.assertEqual(response.status_code, 200)
                listed = [item["friendly_token"] for item in response.json()["results"]]
                self.assertCountEqual(listed, [self.films[state].friendly_token for state in states])
                self.assertEqual(response.json()["count"], len(states))

    def test_signed_in_viewer_no_longer_sees_films_closed_to_them(self):
        self._record(user=self.viewer)
        self.client.force_login(self.viewer)

        self._assert_lists("public", "unlisted")

    def test_anonymous_viewer_no_longer_sees_films_closed_to_them(self):
        session = self.client.session
        session["visited"] = True
        session.save()
        self._record(session_key=session.session_key)

        self._assert_lists("public", "unlisted")

    def test_viewer_keeps_a_restricted_film_while_their_pass_is_valid(self):
        self._record(user=self.viewer)
        self.client.force_login(self.viewer)
        unlock(self.client, self.films["restricted"])

        self._assert_lists("public", "unlisted", "restricted")

    def test_film_owner_and_editor_keep_every_film(self):
        for user in (self.owner, create_test_user(is_editor=True)):
            with self.subTest(user=user.username):
                self._record(user=user)
                self.client.force_login(user)

                self._assert_lists("public", "unlisted", "restricted", "private")
