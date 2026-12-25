"""Requests to /media/ are served only for the exact stored path of a file the viewer may see."""

import itertools
import tempfile
from pathlib import Path

from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from files.models import EncodeProfile, Encoding, Language, Media, Subtitle
from files.tests.helpers import create_test_media, create_test_user, issue_client_token, issue_client_viewing_pass


class SecureMediaPathTests(TestCase):
    databases = ["default"]

    def setUp(self):
        cache.clear()
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        settings_override = override_settings(MEDIA_ROOT=f"{tmpdir.name}/", USE_X_ACCEL_REDIRECT=False)
        settings_override.enable()
        self.addCleanup(settings_override.disable)

        self.owner = create_test_user(username="alice")
        self.private = create_test_media(self.owner, state="private")
        self.public = create_test_media(self.owner, state="public")

    def write(self, path):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(path.encode())
        return path

    def store(self, media, path, field="media_file", **fields):
        """Write a file and record it on the media item, as an upload would."""
        self.write(path)
        if field == "media_file":
            fields.setdefault("filename", Path(path).name)
        Media.objects.filter(pk=media.pk).update(**{field: path}, **fields)
        return path

    def encode(self, media):
        profile = EncodeProfile.objects.create(name="480", extension="mp4", resolution=480, codec="h264")  # pyright: ignore[reportAttributeAccessIssue]
        path = self.write(f"encoded/{profile.id}/alice/aa.film.mp4")
        Encoding.objects.create(media=media, profile=profile, media_file=path, status="success")  # pyright: ignore[reportAttributeAccessIssue]
        return path

    def subtitle(self, media):
        path = self.write("original/subtitles/user/alice/sub.vtt")
        language = Language.objects.create(code="xx", title="Test")  # pyright: ignore[reportAttributeAccessIssue]
        Subtitle.objects.create(media=media, language=language, user=self.owner, subtitle_file=path)  # pyright: ignore[reportAttributeAccessIssue]
        return path

    def _media_url(self, path, client=None, media=None):
        if path.startswith("hls/") and media is not None:
            vp = issue_client_viewing_pass(client or self.client, media)
            return f"/media/{path}?pass={vp}"
        return f"/media/{path}"

    def assertServed(self, path, media=None):
        response = self.client.get(self._media_url(path, media=media))
        self.assertEqual(response.status_code, 200, path)  # pyright: ignore[reportAttributeAccessIssue]
        self.assertEqual(b"".join(response.streaming_content), path.encode())  # pyright: ignore[reportAttributeAccessIssue]

    def assertStatus(self, path, status):
        response = self.client.get(f"/media/{path}")
        self.assertEqual(response.status_code, status, path)  # pyright: ignore[reportAttributeAccessIssue]

    def store_every_kind(self, media):
        return [
            self.store(media, "original/user/alice/aa.film.mp4"),
            self.store(media, "original/thumbnails/user/alice/aa.jpg", field="thumbnail"),
            self.subtitle(media),
            self.encode(media),
            self.write(f"hls/{media.uid.hex}/v1/seg0.ts"),
        ]

    def test_files_of_a_private_film_go_only_to_people_who_may_see_it(self):
        paths = self.store_every_kind(self.private)
        for path in paths:
            self.assertStatus(path, 403)
        self.client.force_login(self.owner)
        for path in paths:
            self.assertServed(path, media=self.private)

    def test_files_of_a_public_film_go_to_everyone(self):
        for path in self.store_every_kind(self.public):
            self.assertServed(path, media=self.public)

    def test_only_the_canonical_address_of_a_file_is_accepted(self):
        paths = self.store_every_kind(self.public)
        separators = ["/", "//", "/./", "/x/../", "/x/%2e%2e/", "/x/%2e./", "%2f", "%252f", "/%2e/", "/%252e/", "%255c"]
        endings = ["/", "/.", "//", "%2f", "/%2e", "%252f", ".jpg", "%00.jpg", "%3f.jpg", ";.jpg"]
        vp = issue_client_viewing_pass(self.client, self.public)
        for path in paths:
            head, name = path.rsplit("/", 1)
            top, rest = head.split("/", 1)
            variants = [(first, last, "") for first, last in itertools.product(separators, separators)]
            variants += [("/", "/", ending) for ending in endings]
            suffix = f"?pass={vp}" if path.startswith("hls/") else ""
            for first, last, ending in variants:
                # Django decodes %2f once before routing, so it is the same request as "/"
                if {first, last} <= {"/", "%2f"} and not ending:
                    continue
                self.assertStatus(f"{top}{first}{rest}{last}{name}{ending}{suffix}", 404)

    def test_an_original_is_protected_whatever_its_extension(self):
        for name in ("aa.film.mxf", "aafilm", "aa.film.pdf", "aa.film.mp3"):
            path = self.store(self.private, f"original/user/alice/{name}")
            self.assertStatus(path, 403)

    def test_a_path_without_a_media_item_is_not_found(self):
        for path in (
            "original/user/alice/unknown.pdf",
            "original/other/file.pdf",
            "original/profile_cards/1-0123456789abcdef.jpg",
            "original/logos/site.svg",
            "encoded/3/alice/unknown.txt",
            "hls/unknown/file.txt",
            "videos/media/film.pdf",
            "videos/encoded/film.pdf",
            "videos/subtitles/film.vtt",
            "other_media/film.bin",
        ):
            self.assertStatus(self.write(path), 404)

    def test_a_film_does_not_authorize_a_file_it_does_not_own(self):
        secret = self.store(self.private, "original/user/alice/aa.secret.mp4")
        # A public film with the same filename elsewhere, and one whose name ends the same way
        self.store(self.public, "original/user/bob/aa.secret.mp4")
        self.assertStatus(secret, 403)
        other = create_test_media(self.owner, state="public")
        self.store(other, "original/user/alice/bb.aa.secret.mp4")
        self.assertStatus(secret, 403)
        # A leftover file with no row must not borrow the public film's access
        self.assertStatus(self.write("original/user/carol/aa.secret.mp4"), 404)

    def test_an_encoding_does_not_authorize_a_file_it_does_not_own(self):
        path = self.encode(self.public)
        self.assertStatus(self.write(path.replace("alice", "bob")), 404)
        self.assertStatus(self.write("encoded/99999/alice/aa.film.mp4"), 404)

    def test_older_rows_still_resolve(self):
        path = "original/user/alice/aa.film.mp4"
        self.store(self.public, path)
        for stored, filename in ((f"{self.root}/{path}", "aa.film.mp4"), (path, ""), (path, "aa.renamed.mp4")):
            with self.subTest(stored=stored, filename=filename):
                cache.clear()
                Media.objects.filter(pk=self.public.pk).update(media_file=stored, filename=filename)
                self.assertServed(path)

    def test_older_encoding_rows_still_resolve(self):
        path = self.encode(self.public)
        for stored, filename in ((f"{self.root}/{path}", "aa.film.mp4"), (path, "")):
            with self.subTest(stored=stored, filename=filename):
                cache.clear()
                Encoding.objects.filter(media=self.public).update(media_file=stored, filename=filename)  # pyright: ignore[reportAttributeAccessIssue]
                self.assertServed(path)

    @override_settings(USE_X_ACCEL_REDIRECT=True)
    def test_nginx_is_sent_only_to_the_checked_file(self):
        for path in self.store_every_kind(self.private):
            response = self.client.get(f"/media/{path}")
            self.assertEqual(response.status_code, 403, path)  # pyright: ignore[reportAttributeAccessIssue]
            self.assertNotIn("X-Accel-Redirect", response)
        self.client.force_login(self.owner)
        self.store(self.private, "original/user/alice/aa.my film #1?.mp4")
        response = self.client.get("/media/original/user/alice/aa.my%20film%20%231%3F.mp4")
        redirect = response["X-Accel-Redirect"]  # pyright: ignore[reportIndexIssue]
        self.assertEqual(redirect, "/internal/media/original/user/alice/aa.my%20film%20%231%3F.mp4")

    def test_a_name_may_contain_consecutive_dots(self):
        names = ("aa.film..mp4", "aa.film...final.mp4", "..aa.film.mp4", "aa.film.mp4..")
        for name in names:
            with self.subTest(name=name):
                self.assertServed(self.store(self.public, f"original/user/alice/{name}"))
        self.assertStatus(self.store(self.private, "original/user/alice/bb.film..mp4"), 403)

    def test_a_file_keeps_working_after_its_owner_changes(self):
        path = self.store(self.public, "original/user/alice/aa.film.mp4")
        Media.objects.filter(pk=self.public.pk).update(user=create_test_user(username="bob"))
        self.assertServed(path)

    def test_a_new_owner_replaces_the_old_one_at_once(self):
        paths = self.store_every_kind(self.private)
        new_owner = create_test_user(username="bob")
        old_client, new_client = Client(), Client()
        old_client.force_login(self.owner)
        new_client.force_login(new_owner)

        def statuses(client):
            return {client.get(self._media_url(path, client=client, media=self.private)).status_code for path in paths}

        for state in ("private", "restricted"):
            with self.subTest(state=state):
                Media.objects.filter(pk=self.private.pk).update(state=state, user=self.owner)
                self.private.refresh_from_db()
                self.assertEqual((statuses(old_client), statuses(new_client)), ({200}, {403}))
                Media.objects.filter(pk=self.private.pk).update(user=new_owner)
                self.assertEqual((statuses(old_client), statuses(new_client)), ({403}, {200}))

    def test_a_file_given_to_another_film_follows_that_film_at_once(self):
        original = self.store(self.public, "original/user/alice/aa.film.mp4")
        poster = self.store(self.public, "original/thumbnails/user/alice/aa.jpg", field="poster")
        paths = [original, poster, self.subtitle(self.public), self.encode(self.public)]
        for path in paths:
            self.assertServed(path)

        Media.objects.filter(pk=self.public.pk).update(media_file="", filename="", poster="")
        self.store(self.private, original)
        self.store(self.private, poster, field="poster")
        Subtitle.objects.filter(media=self.public).update(media=self.private)  # pyright: ignore[reportAttributeAccessIssue]
        Encoding.objects.filter(media=self.public).update(media=self.private)  # pyright: ignore[reportAttributeAccessIssue]
        for path in paths:
            self.assertStatus(path, 403)

    def test_a_file_that_its_film_no_longer_uses_is_not_found(self):
        for model, path in ((Subtitle, self.subtitle(self.public)), (Encoding, self.encode(self.public))):
            with self.subTest(path=path):
                self.assertServed(path)
                model.objects.filter(media=self.public).delete()  # pyright: ignore[reportAttributeAccessIssue]
                self.assertStatus(self.write(path), 404)

    def test_a_wrong_token_never_opens_a_restricted_film(self):
        film = create_test_media(self.owner, state="restricted")
        path = self.store(film, "original/user/alice/aa.film.mp4")
        token = issue_client_token(self.client, film)
        session = self.client.session
        session[f"media_token_{film.friendly_token}"] = token
        session.save()
        self.assertStatus(f"{path}?token=wrong", 200)
        self.client = Client()
        self.assertStatus(f"{path}?token=wrong", 403)

    def test_every_image_of_a_film_follows_the_access_of_that_film(self):
        for field in ("thumbnail", "poster", "uploaded_thumbnail", "uploaded_poster", "sprites"):
            for prefix in ("", f"{self.root}/"):
                with self.subTest(field=field, prefix=prefix):
                    path = self.write(f"original/thumbnails/user/alice/{field}{len(prefix)}.jpg")
                    Media.objects.filter(pk=self.public.pk).update(**{field: prefix + path})
                    self.assertServed(path)
                    Media.objects.filter(pk=self.public.pk).update(**{field: ""})
                    Media.objects.filter(pk=self.private.pk).update(**{field: prefix + path})
                    self.assertStatus(path, 403)

    def test_shared_caches_store_only_files_that_anyone_may_open(self):
        open_label, limited_label = "public, max-age=604800", "private, no-store"
        for state, label in (
            ("public", open_label),
            ("unlisted", open_label),
            ("private", limited_label),
            ("restricted", limited_label),
        ):
            film = create_test_media(self.owner, state=state)
            path = self.store(film, f"original/user/alice/{state}.mp4")
            self.client.force_login(self.owner)
            for direct in (True, False):
                with self.subTest(state=state, direct=direct), override_settings(USE_X_ACCEL_REDIRECT=not direct):
                    for request in (self.client.get, self.client.head):
                        response = request(f"/media/{path}")
                        self.assertEqual(response.status_code, 200)  # pyright: ignore[reportAttributeAccessIssue]
                        self.assertEqual(response["Cache-Control"], label)  # pyright: ignore[reportIndexIssue]
            anonymous = Client().get(f"/media/{path}")
            expected = 200 if label == open_label else 403
            self.assertEqual(anonymous.status_code, expected)  # pyright: ignore[reportAttributeAccessIssue]
            self.assertEqual(anonymous["Cache-Control"], label)  # pyright: ignore[reportIndexIssue]
        logo = self.write("userlogos/2026/logo.jpg")
        self.assertEqual(Client().get(f"/media/{logo}")["Cache-Control"], open_label)  # pyright: ignore[reportIndexIssue]

    def test_a_file_for_shared_caches_carries_no_cookie(self):
        path = self.store(self.public, "original/user/alice/aa.film.mp4")
        for cookies in ({"sessionid": "expired"}, {"csrftoken": "bad"}):
            with self.subTest(cookies=cookies):
                client = Client()
                client.cookies.load(cookies)
                response = client.get(f"/media/{path}")
                self.assertEqual(response.status_code, 200)  # pyright: ignore[reportAttributeAccessIssue]
                self.assertFalse(response.cookies)  # pyright: ignore[reportAttributeAccessIssue]

    @override_settings(FRONTEND_HOST="https://films.example", CORS_ALLOWED_ORIGINS=["https://partner.example"])
    def test_only_our_own_pages_and_apps_load_the_film_itself(self):
        *films, segment = [path for path in self.store_every_kind(self.public) if "/thumbnails/" not in path]
        films = [path for path in films if "/subtitles/" not in path] + [segment]
        thumbnail = self.store(self.public, "original/thumbnails/user/alice/aa.jpg", field="thumbnail")
        self.assertEqual(len(films), 3)
        for headers, status in (
            ({}, 200),
            ({"Referer": "http://testserver/embed?m=1"}, 200),
            ({"Referer": "https://films.example/view?m=1", "Sec-Fetch-Site": "cross-site"}, 200),
            ({"Referer": "https://partner.example/"}, 200),
            ({"Sec-Fetch-Site": "same-origin"}, 200),
            ({"Sec-Fetch-Site": "none"}, 200),
            ({"Referer": "https://other.example/"}, 403),
            ({"Referer": "https://films.example.other.example/"}, 403),
            ({"Referer": "https://films.example@other.example/"}, 403),
            ({"Referer": "https://["}, 403),
            ({"Sec-Fetch-Site": "cross-site"}, 403),
        ):
            for path in films:
                with self.subTest(headers=headers, path=path):
                    response = self.client.get(self._media_url(path, media=self.public), headers=headers)
                    self.assertEqual(response.status_code, status)  # pyright: ignore[reportAttributeAccessIssue]
                    if status == 403:
                        self.assertEqual(response["Cache-Control"], "private, no-store")  # pyright: ignore[reportIndexIssue]
            image = self.client.get(f"/media/{thumbnail}", headers=headers)
            self.assertEqual(image.status_code, 200)  # pyright: ignore[reportAttributeAccessIssue]

    def test_images_beside_the_films_load_on_any_site(self):
        profile = EncodeProfile.objects.create(name="preview", extension="gif")  # pyright: ignore[reportAttributeAccessIssue]
        for media, status in ((self.public, 200), (self.private, 403)):
            photo = self.store(media, f"original/user/alice/{media.state}.photo.JPG")
            preview = self.write(f"encoded/{profile.id}/alice/{media.state}.film.gif")
            Encoding.objects.create(media=media, profile=profile, media_file=preview, status="success")  # pyright: ignore[reportAttributeAccessIssue]
            for path in (photo, preview):
                with self.subTest(path=path):
                    response = self.client.get(f"/media/{path}", headers={"Referer": "https://other.example/"})
                    self.assertEqual(response.status_code, status)  # pyright: ignore[reportAttributeAccessIssue]

    def test_a_path_is_decoded_once(self):
        path = self.store(self.public, "original/user/alice/aa.50%25 off.mp4")
        response = self.client.get("/media/original/user/alice/aa.50%2525%20off.mp4")
        self.assertEqual(response.status_code, 200, path)  # pyright: ignore[reportAttributeAccessIssue]
        self.store(self.public, "original/user/alice/aa.film.mp4")
        self.assertStatus("original/user/alice/aa.%2566ilm.mp4", 404)

    def test_site_images_go_to_everyone(self):
        for path in (
            "userlogos/2026/12/01/logo.jpg",
            "original/userlogos/alice/logo.jpg",
            "logos/site.svg",
            "favicons/favicon.ico",
            "social-media-icons/icon.svg",
            "tinymce_media/page.png",
            "homepage-popups/popup.jpg",
            "original/categories/category.jpg",
            "original/topics/topic.jpg",
            "composite_thumbnails/playlist.jpg",
        ):
            self.assertServed(self.write(path))
