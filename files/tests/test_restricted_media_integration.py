"""
Integration tests for the full restricted media flow.
Tests span multiple units: token issuance → API → file serving → invalidation.
"""

from importlib import import_module

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase

from files.secure_media_views import check_media_access_permission
from files.tests.helpers import create_test_media, create_test_user, new_browser
from files.token_utils import generate_embed_token, generate_token, validate_token

SESSION = "integration-session"


def _saved_session():
    session = import_module(settings.SESSION_ENGINE).SessionStore()
    session.save()
    return session


class FullPasswordToTokenFlowTest(TestCase):
    """Test the complete flow: password entry → token → API access."""

    def setUp(self):
        self.client = Client()
        self.user = create_test_user()
        self.media = create_test_media(self.user, state="restricted")
        self.media.set_password("integrationpass")
        self.media.save()
        self.media_uid = self.media.uid.hex

    def test_full_flow_password_to_api(self):
        """Submit password → get token → use token for API call."""
        url = f"/view?m={self.media.friendly_token}"

        # Step 1: Submit correct password
        resp = self.client.post(url, {"password": "integrationpass"})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["can_see_restricted_media"])
        token = resp.context["media_access_token"]
        self.assertIsNotNone(token)

        # Step 2: Use token for API call
        api_resp = self.client.get(f"/api/v1/media/{self.media.friendly_token}?token={token}")
        self.assertEqual(api_resp.status_code, 200)
        self.assertNotIn("password", api_resp.json())

    def test_session_token_reuse(self):
        """Authenticate → navigate away → return → session token grants access."""
        url = f"/view?m={self.media.friendly_token}"

        # Authenticate
        self.client.post(url, {"password": "integrationpass"})

        # Return via GET — should use session token
        resp = self.client.get(url)
        self.assertTrue(resp.context["can_see_restricted_media"])
        self.assertIsNotNone(resp.context["media_access_token"])


class TokenScopingTest(TestCase):
    """Test that tokens are scoped to specific media."""

    def setUp(self):
        self.user = create_test_user()
        self.media_a = create_test_media(self.user, state="restricted")
        self.media_a.set_password("pass_a")
        self.media_a.save()
        self.media_b = create_test_media(self.user, state="restricted")
        self.media_b.set_password("pass_b")
        self.media_b.save()

    def test_token_for_media_a_cannot_access_media_b(self):
        client = Client()
        session = client.session
        session.save()
        token_a = generate_token(self.media_a, session.session_key)
        self.assertTrue(validate_token(token_a, self.media_a, session.session_key))
        self.assertFalse(validate_token(token_a, self.media_b, session.session_key))

        resp = client.get(f"/api/v1/media/{self.media_b.friendly_token}?token={token_a}")
        self.assertEqual(resp.status_code, 401)


class PasswordChangeInvalidationTest(TestCase):
    """Test that changing a password invalidates all tokens."""

    def setUp(self):
        self.user = create_test_user()
        self.media = create_test_media(self.user, state="restricted")
        self.media.set_password("original")
        self.media.save()
        self.media_uid = self.media.uid.hex

    def test_password_change_invalidates_tokens(self):
        token = generate_token(self.media, SESSION)
        self.assertTrue(validate_token(token, self.media, SESSION))

        # Change password
        self.media.set_password("changed")
        self.media.save()

        # Old token should be invalid
        self.assertFalse(validate_token(token, self.media, SESSION))

    def test_new_token_works_after_password_change(self):
        old_token = generate_token(self.media, SESSION)

        self.media.set_password("newpass")
        self.media.save()

        # Old token invalid
        self.assertFalse(validate_token(old_token, self.media, SESSION))

        # New token works
        new_token = generate_token(self.media, SESSION)
        self.assertTrue(validate_token(new_token, self.media, SESSION))

    def _viewer_request(self, token, session):
        request = RequestFactory().get(f"/media?token={token}")
        request.user = AnonymousUser()
        request.session = session
        return request

    def test_password_change_clears_cached_token_permission(self):
        if not hasattr(cache, "delete_pattern"):
            self.skipTest("Cache backend does not support pattern deletion")

        session = _saved_session()
        token = generate_token(self.media, session.session_key)
        request = self._viewer_request(token, session)

        self.assertTrue(check_media_access_permission(request, self.media))

        self.media.set_password("changed")
        self.media.save()

        self.assertFalse(validate_token(token, self.media, session.session_key))
        self.assertFalse(check_media_access_permission(request, self.media))

    def test_owner_change_clears_cached_token_permission(self):
        if not hasattr(cache, "delete_pattern"):
            self.skipTest("Cache backend does not support pattern deletion")

        session = _saved_session()
        request = self._viewer_request(generate_token(self.media, session.session_key), session)

        self.assertTrue(check_media_access_permission(request, self.media))

        self.media.user = create_test_user()
        self.media.save()

        self.assertFalse(check_media_access_permission(request, self.media))


class ConcurrentAccessTest(TestCase):
    """Test multiple users with different tokens for same media."""

    def setUp(self):
        self.user = create_test_user()
        self.media = create_test_media(self.user, state="restricted")
        self.media.set_password("shared")
        self.media.save()
        self.media_uid = self.media.uid.hex

    def test_multiple_tokens_for_same_media(self):
        token1 = generate_token(self.media, "viewer-one")
        token2 = generate_token(self.media, "viewer-two")

        self.assertNotEqual(token1, token2)
        self.assertTrue(validate_token(token1, self.media, "viewer-one"))
        self.assertTrue(validate_token(token2, self.media, "viewer-two"))


class EmbedFlowTest(TestCase):
    """Test the embed authentication flow."""

    def setUp(self):
        self.client = new_browser()
        self.user = create_test_user()
        self.media = create_test_media(self.user, state="restricted")
        self.media.set_password("embedpass")
        self.media.save()
        self.media_uid = self.media.uid.hex

    def test_embed_with_token_then_api(self):
        """Embed URL with an embed token → embed renders → API succeeds with the embed's own token."""
        url_token = generate_embed_token(self.media)

        # Embed page renders with a token of its own
        resp = self.client.get(f"/embed?m={self.media.friendly_token}&token={url_token}")
        self.assertEqual(resp.status_code, 200)
        embed_token = resp.context["media_access_token"]
        self.assertNotEqual(embed_token, url_token)

        api_resp = self.client.get(f"/api/v1/media/{self.media.friendly_token}?token={embed_token}")
        self.assertEqual(api_resp.status_code, 200)
