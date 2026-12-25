"""Tests for per-viewing session-bound viewing passes (API issuance and HLS enforcement)."""

import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django_redis import get_redis_connection

from cms.authentication_telemetry import AuthenticationDependencyUnavailable
from files import token_utils
from files.tests.helpers import create_test_media, create_test_user, issue_client_token, new_browser


class MediaViewingPassAPITest(TestCase):
    databases = ["default"]

    def setUp(self):
        cache.clear()
        self.owner = create_test_user(username="vp_owner")
        self.other_user = create_test_user(username="vp_other")
        self.editor = create_test_user(username="vp_editor", is_editor=True)
        self.public = create_test_media(self.owner, state="public")
        self.unlisted = create_test_media(self.owner, state="unlisted")
        self.private = create_test_media(self.owner, state="private")
        self.restricted = create_test_media(self.owner, state="restricted")
        self.restricted.set_password("StrongPass99!")
        self.restricted.save()

    def _url(self, media):
        return f"/api/v1/media/{media.friendly_token}/viewing-pass"

    def test_public_and_unlisted_issue_session_bound_pass_for_anonymous_viewer(self):
        for media in (self.public, self.unlisted):
            with self.subTest(state=media.state):
                browser = new_browser()
                resp = browser.post(self._url(media))

                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp["Cache-Control"], "private, no-store")
                body = resp.json()
                self.assertIn("pass", body)
                self.assertEqual(len(body["viewing_code"]), token_utils.VIEWING_CODE_LENGTH)
                self.assertGreater(body["expires_in"], 0)
                session_key = browser.session.session_key
                self.assertTrue(session_key)
                payload = token_utils.validate_viewing_pass(body["pass"], media, session_key)
                self.assertIsNotNone(payload)
                assert payload is not None
                self.assertEqual(payload["viewing_code"], body["viewing_code"])
                self.assertIsNone(token_utils.validate_viewing_pass(body["pass"], media, "different-session"))

    def test_private_media_refuses_outsiders_and_issues_for_owner_and_editor(self):
        anon = new_browser()
        self.assertEqual(anon.post(self._url(self.private)).status_code, 403)

        other = new_browser()
        other.force_login(self.other_user)
        resp = other.post(self._url(self.private))
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp["Cache-Control"], "private, no-store")

        for user in (self.owner, self.editor):
            with self.subTest(user=user.username):
                browser = new_browser()
                browser.force_login(user)
                resp = browser.post(self._url(self.private))
                self.assertEqual(resp.status_code, 200)
                self.assertIsNotNone(
                    token_utils.validate_viewing_pass(resp.json()["pass"], self.private, browser.session.session_key)
                )

    def test_restricted_media_requires_password_unlock_or_owner(self):
        anon = new_browser()
        self.assertEqual(anon.post(self._url(self.restricted)).status_code, 403)

        # Unlock via password API -> restricted token stored in session
        unlock = anon.post(
            f"/api/v1/media/{self.restricted.friendly_token}/password",
            {"password": "StrongPass99!"},
            content_type="application/json",
        )
        self.assertEqual(unlock.status_code, 200)

        resp = anon.post(self._url(self.restricted))
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(len(body["viewing_code"]), token_utils.VIEWING_CODE_LENGTH)
        self.assertIsNotNone(token_utils.validate_viewing_pass(body["pass"], self.restricted, anon.session.session_key))

        # Query-string restricted token for the same session also works and persists in the session
        browser_with_query = new_browser()
        restricted_token = issue_client_token(browser_with_query, self.restricted)
        query_resp = browser_with_query.post(f"{self._url(self.restricted)}?token={restricted_token}")
        self.assertEqual(query_resp.status_code, 200)
        self.assertEqual(
            browser_with_query.session.get(token_utils.session_token_key(self.restricted)),
            restricted_token,
        )

        # Owner bypasses password and does not persist an invalid query token
        owner_browser = new_browser()
        owner_browser.force_login(self.owner)
        self.assertEqual(owner_browser.post(f"{self._url(self.restricted)}?token=not-valid").status_code, 200)
        self.assertIsNone(owner_browser.session.get(token_utils.session_token_key(self.restricted)))

    def test_nonexistent_media_returns_404(self):
        resp = new_browser().post("/api/v1/media/doesnotexist/viewing-pass")
        self.assertEqual(resp.status_code, 404)

    def test_get_method_is_not_allowed(self):
        resp = new_browser().get(self._url(self.public))
        self.assertEqual(resp.status_code, 405)

    def test_cross_site_request_is_refused(self):
        for headers in ({"Referer": "https://other.example/page"}, {"Sec-Fetch-Site": "cross-site"}):
            with self.subTest(headers=headers):
                resp = new_browser().post(self._url(self.public), headers=headers)
                self.assertEqual(resp.status_code, 403)
                self.assertEqual(resp["Cache-Control"], "private, no-store")

    def test_redis_outage_returns_503(self):
        with patch.object(
            token_utils.restricted_media_redis, "store_viewing_pass", side_effect=AuthenticationDependencyUnavailable()
        ):
            resp = new_browser().post(self._url(self.public))
        self.assertEqual(resp.status_code, 503)

    def test_logout_revokes_issued_viewing_passes(self):
        browser = new_browser()
        browser.force_login(self.owner)
        resp = browser.post(self._url(self.private))
        self.assertEqual(resp.status_code, 200)
        pass_token = resp.json()["pass"]
        old_session = browser.session.session_key

        browser.logout()

        self.assertIsNone(token_utils.validate_viewing_pass(pass_token, self.private, old_session))


class SecureMediaViewingPassTests(TestCase):
    """HLS playlists and pieces require a valid session-bound viewing pass for every state."""

    databases = ["default"]

    def setUp(self):
        cache.clear()
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        self.root = Path(tmpdir.name)
        override = override_settings(
            MEDIA_ROOT=f"{tmpdir.name}/",
            HLS_DIR=str(self.root / "hls"),
            USE_X_ACCEL_REDIRECT=False,
        )
        override.enable()
        self.addCleanup(override.disable)

        self.owner = create_test_user(username="hls_vp_owner")
        self.public = create_test_media(self.owner, state="public")
        self.unlisted = create_test_media(self.owner, state="unlisted")
        self.private = create_test_media(self.owner, state="private")
        self.restricted = create_test_media(self.owner, state="restricted")
        self.restricted.set_password("StrongPass99!")
        self.restricted.save()

    def _write_hls_tree(self, media):
        base = f"hls/{media.uid.hex}/v1"
        master = (
            "#EXTM3U\n"
            "#EXT-X-VERSION:6\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\n"
            "media-1/stream.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n"
            "media-2/stream.m3u8\n"
            '#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=100000,URI="media-1/iframes.m3u8"\n'
        )
        variant = (
            "#EXTM3U\n"
            f'#EXT-X-KEY:METHOD=AES-128,URI="/api/v1/keys/{media.friendly_token}"\n'
            '#EXT-X-MAP:URI="init.mp4"\n'
            "#EXTINF:4.0,\n"
            "seg-0.ts\n"
            "#EXTINF:4.0,\n"
            "seg-1.ts\n"
            "#EXT-X-ENDLIST\n"
        )
        files = {
            f"{base}/master.m3u8": master.encode(),
            f"{base}/media-1/stream.m3u8": variant.encode(),
            f"{base}/media-2/stream.m3u8": variant.encode(),
            f"{base}/media-1/seg-0.ts": b"720-seg-0",
            f"{base}/media-1/seg-1.ts": b"720-seg-1",
            f"{base}/media-2/seg-0.ts": b"360-seg-0",
        }
        for rel, content in files.items():
            full = self.root / rel
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_bytes(content)
        return base

    def _authorized_browser(self, media):
        browser = new_browser()
        if media.state == "private":
            browser.force_login(self.owner)
        elif media.state == "restricted":
            unlock = browser.post(
                f"/api/v1/media/{media.friendly_token}/password",
                {"password": "StrongPass99!"},
                content_type="application/json",
            )
            self.assertEqual(unlock.status_code, 200)
        return browser

    def test_every_state_requires_viewing_pass_and_serves_rewritten_hls_flow(self):
        for media in (self.public, self.unlisted, self.private, self.restricted):
            with self.subTest(state=media.state):
                base = self._write_hls_tree(media)
                browser = self._authorized_browser(media)

                # Without a viewing pass, playlist and segments are refused even for authorized viewers
                no_pass_master = browser.get(f"/media/{base}/master.m3u8")
                self.assertEqual(no_pass_master.status_code, 403)
                self.assertEqual(no_pass_master["Cache-Control"], "private, no-store")
                self.assertEqual(browser.get(f"/media/{base}/media-1/seg-0.ts").status_code, 403)

                # Obtain a viewing pass
                pass_resp = browser.post(f"/api/v1/media/{media.friendly_token}/viewing-pass")
                self.assertEqual(pass_resp.status_code, 200)
                vp = pass_resp.json()["pass"]

                # Master playlist succeeds and rewrites sub-playlist + iframe URIs with ?pass=
                master_resp = browser.get(f"/media/{base}/master.m3u8?pass={vp}")
                self.assertEqual(master_resp.status_code, 200)
                self.assertEqual(master_resp["Cache-Control"], "private, no-store")
                self.assertEqual(master_resp["Referrer-Policy"], "same-origin")
                master_text = master_resp.content.decode()
                self.assertIn(f"media-1/stream.m3u8?pass={vp}", master_text)
                self.assertIn(f"media-2/stream.m3u8?pass={vp}", master_text)
                self.assertIn(f'URI="media-1/iframes.m3u8?pass={vp}"', master_text)

                # Variant playlist succeeds and rewrites segments, init map, and key URI with ?pass=
                variant_resp = browser.get(f"/media/{base}/media-1/stream.m3u8?pass={vp}")
                self.assertEqual(variant_resp.status_code, 200)
                self.assertEqual(variant_resp["Cache-Control"], "private, no-store")
                variant_text = variant_resp.content.decode()
                self.assertIn(f"seg-0.ts?pass={vp}", variant_text)
                self.assertIn(f"seg-1.ts?pass={vp}", variant_text)
                self.assertIn(f'URI="init.mp4?pass={vp}"', variant_text)
                self.assertIn(f'URI="/api/v1/keys/{media.friendly_token}?pass={vp}"', variant_text)

                # Seeking (later segment) and quality switching (media-2 variant + segment) work with the same pass
                seg1 = browser.get(f"/media/{base}/media-1/seg-1.ts?pass={vp}")
                self.assertEqual(seg1.status_code, 200)
                self.assertEqual(b"".join(seg1.streaming_content), b"720-seg-1")
                self.assertEqual(seg1["Cache-Control"], "private, no-store")
                self.assertEqual(seg1["Referrer-Policy"], "same-origin")

                switched_variant = browser.get(f"/media/{base}/media-2/stream.m3u8?pass={vp}")
                self.assertEqual(switched_variant.status_code, 200)
                switched_seg = browser.get(f"/media/{base}/media-2/seg-0.ts?pass={vp}")
                self.assertEqual(switched_seg.status_code, 200)
                self.assertEqual(b"".join(switched_seg.streaming_content), b"360-seg-0")

                # HEAD request works with pass and fails without
                head_ok = browser.head(f"/media/{base}/master.m3u8?pass={vp}")
                self.assertEqual(head_ok.status_code, 200)
                self.assertEqual(int(head_ok["Content-Length"]), len(master_resp.content))
                self.assertEqual(browser.head(f"/media/{base}/master.m3u8").status_code, 403)

    def test_copied_playlist_and_segment_links_fail_in_another_browser(self):
        base = self._write_hls_tree(self.public)
        viewer = new_browser()
        vp = viewer.post(f"/api/v1/media/{self.public.friendly_token}/viewing-pass").json()["pass"]

        playlist_url = f"/media/{base}/master.m3u8?pass={vp}"
        segment_url = f"/media/{base}/media-1/seg-0.ts?pass={vp}"

        # Original viewer succeeds
        self.assertEqual(viewer.get(playlist_url).status_code, 200)
        self.assertEqual(viewer.get(segment_url).status_code, 200)

        # Another browser with no cookies (like yt-dlp/ffmpeg) is refused
        downloader = new_browser()
        self.assertEqual(downloader.get(playlist_url).status_code, 403)
        self.assertEqual(downloader.get(segment_url).status_code, 403)

        # Another browser with its own active session is also refused
        other_browser = new_browser()
        other_browser.post(f"/api/v1/media/{self.public.friendly_token}/viewing-pass")
        self.assertEqual(other_browser.get(playlist_url).status_code, 403)
        self.assertEqual(other_browser.get(segment_url).status_code, 403)

    def test_copied_playlist_link_fails_after_pass_expires(self):
        base = self._write_hls_tree(self.public)
        viewer = new_browser()
        vp = viewer.post(f"/api/v1/media/{self.public.friendly_token}/viewing-pass").json()["pass"]
        playlist_url = f"/media/{base}/master.m3u8?pass={vp}"
        segment_url = f"/media/{base}/media-1/seg-0.ts?pass={vp}"

        self.assertEqual(viewer.get(playlist_url).status_code, 200)

        # Expire the pass in Redis
        get_redis_connection("default").delete(token_utils.VIEWING_PASS_KEY_TEMPLATE.format(token=vp))

        self.assertEqual(viewer.get(playlist_url).status_code, 403)
        self.assertEqual(viewer.get(segment_url).status_code, 403)

    def test_viewing_pass_is_scoped_to_one_film(self):
        base_a = self._write_hls_tree(self.public)
        base_b = self._write_hls_tree(self.unlisted)
        viewer = new_browser()
        vp_a = viewer.post(f"/api/v1/media/{self.public.friendly_token}/viewing-pass").json()["pass"]

        self.assertEqual(viewer.get(f"/media/{base_a}/master.m3u8?pass={vp_a}").status_code, 200)
        self.assertEqual(viewer.get(f"/media/{base_b}/master.m3u8?pass={vp_a}").status_code, 403)
        self.assertEqual(viewer.get(f"/media/{base_b}/media-1/seg-0.ts?pass={vp_a}").status_code, 403)

    def test_restricted_token_alone_does_not_serve_hls_without_viewing_pass(self):
        base = self._write_hls_tree(self.restricted)
        viewer = new_browser()
        restricted_token = issue_client_token(viewer, self.restricted)

        self.assertEqual(viewer.get(f"/media/{base}/master.m3u8?token={restricted_token}").status_code, 403)
        self.assertEqual(viewer.get(f"/media/{base}/master.m3u8?pass={restricted_token}").status_code, 403)

    def test_restricted_query_token_persists_in_session_for_child_hls_requests(self):
        base = self._write_hls_tree(self.restricted)
        viewer = new_browser()
        restricted_token = issue_client_token(viewer, self.restricted)
        self.assertNotIn(token_utils.session_token_key(self.restricted), viewer.session)

        pass_resp = viewer.post(f"/api/v1/media/{self.restricted.friendly_token}/viewing-pass?token={restricted_token}")
        self.assertEqual(pass_resp.status_code, 200)
        vp = pass_resp.json()["pass"]
        self.assertEqual(viewer.session.get(token_utils.session_token_key(self.restricted)), restricted_token)

        # Master, rewritten child variant playlist, and segments work with only ?pass=
        master_resp = viewer.get(f"/media/{base}/master.m3u8?pass={vp}")
        self.assertEqual(master_resp.status_code, 200)
        self.assertIn(f"media-1/stream.m3u8?pass={vp}", master_resp.content.decode())

        variant_resp = viewer.get(f"/media/{base}/media-1/stream.m3u8?pass={vp}")
        self.assertEqual(variant_resp.status_code, 200)
        self.assertIn(f"seg-0.ts?pass={vp}", variant_resp.content.decode())

        seg_resp = viewer.get(f"/media/{base}/media-1/seg-0.ts?pass={vp}")
        self.assertEqual(seg_resp.status_code, 200)
        self.assertEqual(b"".join(seg_resp.streaming_content), b"720-seg-0")

    def test_password_change_invalidates_active_viewing_pass(self):
        base = self._write_hls_tree(self.restricted)
        viewer = self._authorized_browser(self.restricted)
        vp = viewer.post(f"/api/v1/media/{self.restricted.friendly_token}/viewing-pass").json()["pass"]
        self.assertEqual(viewer.get(f"/media/{base}/master.m3u8?pass={vp}").status_code, 200)

        self.restricted.set_password("NewStrongPass99!")
        self.restricted.save()

        self.assertEqual(viewer.get(f"/media/{base}/master.m3u8?pass={vp}").status_code, 403)
        self.assertEqual(viewer.get(f"/media/{base}/media-1/seg-0.ts?pass={vp}").status_code, 403)

    def test_non_hls_files_still_work_without_viewing_pass(self):
        thumb_path = "original/thumbnails/user/hls_vp_owner/thumb.jpg"
        full = self.root / thumb_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(b"jpg-bytes")
        from files.models import Media

        Media.objects.filter(pk=self.public.pk).update(thumbnail=thumb_path)

        resp = new_browser().get(f"/media/{thumb_path}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Cache-Control"], "public, max-age=604800")
