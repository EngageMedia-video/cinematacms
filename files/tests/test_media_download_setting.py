"""The download setting of a film decides who is sent its upload and its MP4 copies."""

import tempfile
from importlib import import_module
from pathlib import Path
from typing import Any

from django.apps import apps
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings

from files.models import EncodeProfile, Encoding, Media
from files.serializers import HeroPlaybackSerializer
from files.tests.helpers import create_test_media, create_test_user, new_browser

UPLOAD = "original/user/alice/aa.film.mov"
COPY = "encoded/480/alice/aa.film.mp4"
PREVIEW = "encoded/gif/alice/aa.film.gif"
MANIFEST = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=854x480\nmedia-1/stream.m3u8\n"


class DownloadSettingTestCase(TestCase):
    def setUp(self):
        cache.clear()
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        settings_override = override_settings(MEDIA_ROOT=f"{tmpdir.name}/", USE_X_ACCEL_REDIRECT=False)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.owner = create_test_user(username="alice")

    def write(self, path, content="data"):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        return path

    def create_film(self, *, allow_download, stream=True, **fields):
        film = create_test_media(self.owner, allow_download=allow_download, **fields)
        Media.objects.filter(pk=film.pk).update(media_file=self.write(UPLOAD), filename=Path(UPLOAD).name)
        for path, extension, codec in ((COPY, "mp4", "h264"), (PREVIEW, "gif", "")):
            profile = EncodeProfile.objects.create(name=extension, extension=extension, resolution=480, codec=codec)  # pyright: ignore[reportAttributeAccessIssue]
            Encoding.objects.create(  # pyright: ignore[reportAttributeAccessIssue]
                media=film, profile=profile, media_file=self.write(path), status="success", progress=100
            )
        if stream:
            self.add_stream(film)
        film.refresh_from_db()
        return film

    def add_stream(self, film):
        folder = f"hls/{film.uid.hex}/v1"
        self.write(f"{folder}/media-1/stream.m3u8", "#EXTM3U\n")
        Media.objects.filter(pk=film.pk).update(hls_file=self.write(f"{folder}/master.m3u8", MANIFEST))

    def browser(self, user=None):
        client = new_browser()
        if user:
            client.force_login(user)
        return client


class MediaFileDownloadSettingTests(DownloadSettingTestCase):
    def status(self, path, user=None):
        return self.browser(user).get(f"/media/{path}").status_code

    def test_with_downloads_off_a_viewer_streams_the_film_only(self):
        film = self.create_film(allow_download=False)
        for user in (None, create_test_user(), create_test_user(is_curator=True)):
            with self.subTest(user=user):
                self.assertEqual(self.status(UPLOAD, user), 403)
                self.assertEqual(self.status(COPY, user), 403)
                self.assertEqual(self.status(film.hls_file, user), 200)
                self.assertEqual(self.status(PREVIEW, user), 200)

    def test_with_downloads_off_the_owner_and_staff_get_every_file(self):
        self.create_film(allow_download=False)
        for user in (
            self.owner,
            create_test_user(is_editor=True),
            create_test_user(is_manager=True),
            create_test_user(is_superuser=True),
        ):
            with self.subTest(user=user):
                self.assertEqual(self.status(UPLOAD, user), 200)
                self.assertEqual(self.status(COPY, user), 200)

    def test_with_downloads_on_a_viewer_gets_every_file(self):
        self.create_film(allow_download=True)
        self.assertEqual(self.status(UPLOAD), 200)
        self.assertEqual(self.status(COPY), 200)

    def test_a_film_without_a_stream_plays_from_its_copies(self):
        film = self.create_film(allow_download=False, stream=False)
        self.assertEqual(self.status(COPY), 200)
        self.assertEqual(self.status(UPLOAD), 403)
        # The row names a stream whose files are gone.
        Media.objects.filter(pk=film.pk).update(hls_file=f"hls/{film.uid.hex}/v1/master.m3u8")
        self.assertEqual(self.status(COPY), 200)

    def test_media_that_is_shown_from_its_upload_stays_available(self):
        for media_type in ("image", "pdf", "audio"):
            with self.subTest(media_type=media_type):
                path = self.write(f"original/user/alice/{media_type}.bin")
                media = create_test_media(self.owner, media_type=media_type, allow_download=False)
                Media.objects.filter(pk=media.pk).update(media_file=path)
                self.assertEqual(self.status(path), 200)

    def test_shared_caches_keep_no_file_that_the_setting_holds_back(self):
        film = self.create_film(allow_download=False)
        held, shared = "private, no-store", "public, max-age=604800"
        for path, label in ((UPLOAD, held), (COPY, held), (film.hls_file, shared), (PREVIEW, shared)):
            with self.subTest(path=path):
                self.assertEqual(self.browser(self.owner).get(f"/media/{path}")["Cache-Control"], label)
        self.assertEqual(self.browser().get(f"/media/{COPY}")["Cache-Control"], held)

    def test_shared_caches_do_not_keep_a_copy_that_a_stream_will_replace(self):
        self.create_film(allow_download=False, stream=False)
        self.assertEqual(self.browser().get(f"/media/{COPY}")["Cache-Control"], "private, no-store")


class MediaApiDownloadSettingTests(DownloadSettingTestCase):
    def detail(self, film, user=None):
        response = self.browser(user).get(f"/api/v1/media/{film.friendly_token}")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def copy_url(self, data):
        return data["encodings_info"]["480"]["h264"]["url"]

    def test_with_downloads_off_a_viewer_is_told_only_the_stream(self):
        film = self.create_film(allow_download=False)
        data = self.detail(film)
        self.assertIsNone(data["original_media_url"])
        self.assertIsNone(self.copy_url(data))
        self.assertEqual(data["encodings_info"]["480"]["h264"]["status"], "success")
        self.assertIn(f"/media/{film.hls_file}", data["hls_info"]["master_file"])
        for path in (UPLOAD, COPY):
            self.assertNotIn(path, str(data))

    def test_with_downloads_off_the_owner_and_staff_are_told_every_address(self):
        film = self.create_film(allow_download=False)
        # A viewer's answer comes first, so a shared cached answer would show.
        self.detail(film)
        for user in (self.owner, create_test_user(is_editor=True)):
            with self.subTest(user=user):
                data = self.detail(film, user)
                self.assertIn(f"/media/{UPLOAD}", data["original_media_url"])
                self.assertIn(f"/media/{COPY}", self.copy_url(data))

    def test_with_downloads_on_a_viewer_is_told_every_address(self):
        data = self.detail(self.create_film(allow_download=True))
        self.assertIn(f"/media/{UPLOAD}", data["original_media_url"])
        self.assertIn(f"/media/{COPY}", self.copy_url(data))

    def test_a_film_without_a_stream_keeps_the_address_of_its_copies(self):
        data = self.detail(self.create_film(allow_download=False, stream=False))
        self.assertIsNone(data["original_media_url"])
        self.assertIn(f"/media/{COPY}", self.copy_url(data))

    def test_turning_downloads_off_applies_to_the_next_answer(self):
        film = self.create_film(allow_download=True)
        self.assertIsNotNone(self.detail(film)["original_media_url"])
        film.allow_download = False
        with self.captureOnCommitCallbacks(execute=True):
            film.save()
        self.assertIsNone(self.detail(film)["original_media_url"])

    def test_the_homepage_film_follows_the_setting_for_everyone(self):
        film = self.create_film(allow_download=False)
        request: Any = RequestFactory().get("/")
        # The homepage answer is cached for all visitors, so the owner's visit must not add addresses.
        for user in (AnonymousUser(), self.owner):
            request.user = user
            data: Any = HeroPlaybackSerializer(film, context={"request": request}).data
            self.assertIsNone(data["encodings_info"][480]["h264"]["url"])
            self.assertIn(f"/media/{film.hls_file}", data["hls_info"]["master_file"])


class DownloadSettingDefaultTests(TestCase):
    def test_a_new_film_starts_with_downloads_off(self):
        self.assertFalse(create_test_media(create_test_user()).allow_download)

    def test_the_upgrade_turns_downloads_off_only_for_limited_films(self):
        owner = create_test_user()
        films = {
            state: create_test_media(owner, state=state, allow_download=True)
            for state in ("public", "unlisted", "restricted", "private")
        }
        migration = import_module("files.migrations.0046_media_downloads_off_by_default")
        migration.turn_downloads_off_for_limited_films(apps, None)
        for state, expected in (("public", True), ("unlisted", True), ("restricted", False), ("private", False)):
            with self.subTest(state=state):
                films[state].refresh_from_db()
                self.assertEqual(films[state].allow_download, expected)
