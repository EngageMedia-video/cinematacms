"""
Tests for restricted media views — password entry, token issuance,
rate limiting, embed auth, and manifest rewriting.
"""

import json
from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django_redis import get_redis_connection

from files.models import Comment, Media
from files.tests.helpers import create_test_media, create_test_user, issue_client_token, new_browser
from files.token_utils import (
    ACCESS_KEY_TEMPLATE,
    _get_brute_force_max_attempts,
    _reserve_attempt,
    reset_rate_limit,
    session_token_key,
)


class ViewMediaPasswordTest(TestCase):
    """Test the view_media password entry flow."""

    def setUp(self):
        self.client = Client()
        self.user = create_test_user()
        self.media = create_test_media(self.user, state="restricted")
        self.media.set_password("secretpass")
        self.media.save()
        self.url = f"/view?m={self.media.friendly_token}"

    def test_restricted_media_shows_locked_page(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "cms/media_revamp.html")
        self.assertContains(resp, "app-root")
        self.assertContains(resp, "media_restricted")
        self.assertNotContains(resp, "media-access-token")

    def test_correct_password_issues_token(self):
        resp = self.client.post(self.url, {"password": "secretpass"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "media-access-token")
        self.assertNotContains(resp, "media-password")

    def test_wrong_password_sets_context_flag(self):
        resp = self.client.post(self.url, {"password": "wrongpass"})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context.get("wrong_password_provided"))

    def test_session_token_grants_access_on_get(self):
        # First authenticate
        self.client.post(self.url, {"password": "secretpass"})
        # Then revisit via GET
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "media-access-token")

    def test_expired_session_token_shows_locked_page(self):
        # Set a fake stale session token
        session = self.client.session
        session[f"media_token_{self.media.friendly_token}"] = "expired-fake-token"
        session.save()

        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "media_restricted")

    def test_owner_bypasses_password(self):
        self.client.login(username=self.user.username, password="testpass1234567890")
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        # Owner can see media without password
        self.assertTrue(resp.context["can_see_restricted_media"])

    def test_referrer_policy_set_on_restricted_media(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp["Referrer-Policy"], "no-referrer")

    def test_referrer_policy_present_on_restricted_response(self):
        """Restricted media responses must have Referrer-Policy set."""
        resp = self.client.get(self.url)
        self.assertIn("Referrer-Policy", resp)


class ViewMediaRateLimitTest(TestCase):
    """Test brute-force rate limiting on password submission."""

    def setUp(self):
        self.client = Client()
        self.user = create_test_user()
        self.media = create_test_media(self.user, state="restricted")
        self.media.set_password("correct")
        self.media.save()
        self.url = f"/view?m={self.media.friendly_token}"
        self._reset_rate_limit_keys()

    def tearDown(self):
        self._reset_rate_limit_keys()
        super().tearDown()

    def _reset_rate_limit_keys(self):
        for ip in ("127.0.0.1", "198.51.100.20", "203.0.113.10"):
            reset_rate_limit(ip, self.media.friendly_token)

    def test_rate_limit_after_max_attempts(self):
        for _ in range(_get_brute_force_max_attempts()):
            self.client.post(self.url, {"password": "wrong"})

        resp = self.client.post(self.url, {"password": "wrong"})
        self.assertTrue(resp.context.get("rate_limited"))

    def test_correct_password_rejected_during_lockout(self):
        for _ in range(_get_brute_force_max_attempts()):
            self.client.post(self.url, {"password": "wrong"})

        resp = self.client.post(self.url, {"password": "correct"})
        # Rate limited — correct password doesn't get checked
        self.assertTrue(resp.context.get("rate_limited"))

    @override_settings(PASSWORD_BRUTE_FORCE_MAX_ATTEMPTS=2, TRUSTED_PROXIES=("127.0.0.1",))
    def test_rate_limit_uses_forwarded_for_from_trusted_proxy(self):
        for _ in range(2):
            self.client.post(
                self.url, {"password": "wrong"}, REMOTE_ADDR="127.0.0.1", headers={"x-forwarded-for": "203.0.113.10"}
            )

        resp = self.client.post(
            self.url, {"password": "correct"}, REMOTE_ADDR="127.0.0.1", headers={"x-forwarded-for": "203.0.113.11"}
        )

        self.assertFalse(resp.context.get("rate_limited"))
        self.assertTrue(resp.context["can_see_restricted_media"])

    @override_settings(PASSWORD_BRUTE_FORCE_MAX_ATTEMPTS=2, TRUSTED_PROXIES=("127.0.0.1",))
    def test_rate_limit_ignores_forwarded_for_from_untrusted_peer(self):
        for index in range(2):
            self.client.post(
                self.url,
                {"password": "wrong"},
                REMOTE_ADDR="198.51.100.20",
                headers={"x-forwarded-for": f"203.0.113.{index}"},
            )

        resp = self.client.post(
            self.url, {"password": "correct"}, REMOTE_ADDR="198.51.100.20", headers={"x-forwarded-for": "203.0.113.99"}
        )

        self.assertTrue(resp.context.get("rate_limited"))


class MediaDetailAPITest(TestCase):
    """Test the REST API token-based access."""

    def setUp(self):
        self.client = Client()
        self.user = create_test_user()
        self.media = create_test_media(self.user, state="restricted")
        self.media.set_password("apipass")
        self.media.save()
        self.media_uid = self.media.uid.hex

    def test_api_with_valid_token(self):
        token = issue_client_token(self.client, self.media)
        resp = self.client.get(f"/api/v1/media/{self.media.friendly_token}?token={token}")
        self.assertEqual(resp.status_code, 200)

    def test_api_without_token_returns_401(self):
        resp = self.client.get(f"/api/v1/media/{self.media.friendly_token}")
        self.assertEqual(resp.status_code, 401)

    def test_api_with_invalid_token_returns_401(self):
        resp = self.client.get(f"/api/v1/media/{self.media.friendly_token}?token=invalid")
        self.assertEqual(resp.status_code, 401)

    def test_api_password_param_no_longer_accepted(self):
        """?password= should not grant access anymore."""
        resp = self.client.get(f"/api/v1/media/{self.media.friendly_token}?password=apipass")
        self.assertEqual(resp.status_code, 401)

    def test_api_owner_bypasses_token(self):
        self.client.login(username=self.user.username, password="testpass1234567890")
        resp = self.client.get(f"/api/v1/media/{self.media.friendly_token}")
        self.assertEqual(resp.status_code, 200)

    def test_api_response_does_not_contain_password_field(self):
        token = issue_client_token(self.client, self.media)
        resp = self.client.get(f"/api/v1/media/{self.media.friendly_token}?token={token}")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("password", resp.json())


class EmbedMediaTest(TestCase):
    """Test embed view token validation."""

    def setUp(self):
        self.client = Client()
        self.user = create_test_user()
        self.media = create_test_media(self.user, state="restricted")
        self.media.set_password("embedpass")
        self.media.save()
        self.media_uid = self.media.uid.hex

    def test_embed_with_valid_token(self):
        token = issue_client_token(self.client, self.media)
        resp = self.client.get(f"/embed?m={self.media.friendly_token}&token={token}")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "media-access-token")

    def test_embed_without_token_returns_401(self):
        resp = self.client.get(f"/embed?m={self.media.friendly_token}")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp["Cache-Control"], "no-store")

    def test_embed_with_invalid_token_returns_401(self):
        resp = self.client.get(f"/embed?m={self.media.friendly_token}&token=invalid")
        self.assertEqual(resp.status_code, 401)

    def test_embed_public_media_no_token_needed(self):
        public_media = create_test_media(self.user, state="public")
        resp = self.client.get(f"/embed?m={public_media.friendly_token}")
        self.assertEqual(resp.status_code, 200)

    def test_embed_referrer_policy_on_restricted(self):
        token = issue_client_token(self.client, self.media)
        resp = self.client.get(f"/embed?m={self.media.friendly_token}&token={token}")
        self.assertEqual(resp["Referrer-Policy"], "no-referrer")


class PublicMediaRegressionTest(TestCase):
    """Verify public/unlisted media is not affected by token changes."""

    def setUp(self):
        self.client = Client()
        self.user = create_test_user()

    def test_public_media_accessible_without_token(self):
        media = create_test_media(self.user, state="public")
        resp = self.client.get(f"/view?m={media.friendly_token}")
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "cms/media_revamp.html")
        self.assertContains(resp, "app-root")

    def test_public_api_accessible_without_token(self):
        media = create_test_media(self.user, state="public")
        resp = self.client.get(f"/api/v1/media/{media.friendly_token}")
        self.assertEqual(resp.status_code, 200)


@override_settings(CAN_ADD_MEDIA="all")
class CommentAccessControlTest(TestCase):
    """The comment endpoint must gate on view access, not on state == private.

    Issue #907. CAN_ADD_MEDIA is pinned so IsAuthorizedToAdd cannot mask the
    access check under test.
    """

    def setUp(self):
        self.client = Client()
        self.owner = create_test_user()
        self.outsider = create_test_user()

    def _url(self, media):
        return f"/api/v1/media/{media.friendly_token}/comments"

    def _post(self, media, query=""):
        return self.client.post(
            f"{self._url(media)}{query}",
            data=json.dumps({"text": "a comment"}),
            content_type="application/json",
        )

    def _restricted(self):
        media = create_test_media(self.owner, state="restricted")
        media.set_password("secretpass")
        media.save()
        return media

    def test_restricted_rejects_a_comment_without_a_token(self):
        media = self._restricted()
        self.client.force_login(self.outsider)

        response = self._post(media)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Comment.objects.filter(media=media).count(), 0)

    def test_restricted_accepts_a_comment_with_a_valid_token(self):
        media = self._restricted()
        self.client.force_login(self.outsider)
        token = issue_client_token(self.client, media)

        response = self._post(media, query=f"?token={token}")

        self.assertEqual(response.status_code, 201)

    def test_restricted_accepts_a_comment_from_the_owner(self):
        media = self._restricted()
        self.client.force_login(self.owner)

        self.assertEqual(self._post(media).status_code, 201)

    def test_restricted_accepts_a_comment_from_an_editor(self):
        media = self._restricted()
        self.client.force_login(create_test_user(is_editor=True))

        self.assertEqual(self._post(media).status_code, 201)

    def test_restricted_accepts_a_comment_from_a_manager(self):
        media = self._restricted()
        self.client.force_login(create_test_user(is_manager=True))

        self.assertEqual(self._post(media).status_code, 201)

    def test_restricted_accepts_a_comment_from_a_curator(self):
        media = self._restricted()
        self.client.force_login(create_test_user(is_curator=True))

        self.assertEqual(self._post(media).status_code, 201)

    def test_private_rejects_a_non_owner_with_403_not_400(self):
        media = create_test_media(self.owner, state="private")
        self.client.force_login(self.outsider)

        response = self._post(media)

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Comment.objects.filter(media=media).count(), 0)

    def test_private_accepts_a_comment_from_the_owner(self):
        media = create_test_media(self.owner, state="private")
        self.client.force_login(self.owner)

        self.assertEqual(self._post(media).status_code, 201)

    def test_unlisted_accepts_a_comment_from_anyone_with_the_link(self):
        """Recorded decision for #907: the link is the only gate on unlisted media,
        so a viewer who can watch the film can also comment on it."""
        media = create_test_media(self.owner, state="unlisted")
        self.client.force_login(self.outsider)

        self.assertEqual(self._post(media).status_code, 201)

    def test_public_is_unaffected(self):
        media = create_test_media(self.owner, state="public")
        self.client.force_login(self.outsider)

        self.assertEqual(self._post(media).status_code, 201)

    def test_restricted_rejects_reading_the_thread_without_a_token(self):
        """The thread itself discloses who is watching a locked film."""
        media = self._restricted()
        self.client.force_login(self.outsider)

        self.assertEqual(self.client.get(self._url(media)).status_code, 403)

    def test_disabled_comments_still_reject(self):
        media = create_test_media(self.owner, state="public", enable_comments=False)
        self.client.force_login(self.outsider)

        self.assertEqual(self._post(media).status_code, 400)

    def test_anonymous_is_rejected(self):
        media = create_test_media(self.owner, state="public")

        self.assertEqual(self._post(media).status_code, 403)


class SessionBoundPassTest(TestCase):
    """A pass works only in the browser session that unlocked the media."""

    def setUp(self):
        self.owner = create_test_user()
        self.media = create_test_media(self.owner, state="restricted")
        self.media.set_password("bound-pass-42")
        self.media.save()
        self.client = new_browser()
        self.api_url = f"/api/v1/media/{self.media.friendly_token}"
        self.addCleanup(reset_rate_limit, "127.0.0.1", self.media.friendly_token)

    def _unlock(self, client, **extra):
        response = client.post(
            f"{self.api_url}/password",
            data=json.dumps({"password": "bound-pass-42", **extra}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def _embed_token(self):
        return self._unlock(new_browser(), embed=True)["embed_token"]

    def test_a_pass_works_in_the_browser_that_unlocked_it(self):
        token = self._unlock(self.client)["token"]

        self.assertEqual(self.client.get(f"{self.api_url}?token={token}").status_code, 200)

    def test_a_pass_belongs_to_one_session(self):
        token = issue_client_token(self.client, self.media)

        self.assertEqual(new_browser().get(f"{self.api_url}?token={token}").status_code, 401)

    def test_a_new_owner_ends_every_pass(self):
        token = self._unlock(self.client)["token"]
        new_owner = create_test_user()

        self.media.user = new_owner
        self.media.save()

        self.assertEqual(self.client.get(f"{self.api_url}?token={token}").status_code, 401)

    def test_a_new_owner_saved_on_its_own_ends_every_pass(self):
        for field in ("user", "user_id"):
            with self.subTest(field=field):
                token = self._unlock(self.client)["token"]
                media = Media.objects.get(pk=self.media.pk)

                media.user = create_test_user()
                media.save(update_fields=[field])

                self.assertEqual(self.client.get(f"{self.api_url}?token={token}").status_code, 401)

    def test_the_previous_owner_loses_the_pass_the_film_gave_them(self):
        self.client.force_login(self.owner)
        token = self._unlock(self.client)["token"]
        media = Media.objects.get(pk=self.media.pk)

        media.user = create_test_user()
        media.save()

        self.assertEqual(self.client.get(f"{self.api_url}?token={token}").status_code, 401)

    def test_a_pass_issued_from_a_row_read_before_the_owner_change_is_refused(self):
        stale = Media.objects.get(pk=self.media.pk)
        self.media.user = create_test_user()
        self.media.save()

        token = issue_client_token(self.client, stale)

        self.assertEqual(self.client.get(f"{self.api_url}?token={token}").status_code, 401)

    def test_an_edit_that_keeps_the_owner_keeps_the_pass(self):
        token = self._unlock(self.client)["token"]
        media = Media.objects.get(pk=self.media.pk)

        media.title = "A new title"
        media.save()

        self.assertEqual(self.client.get(f"{self.api_url}?token={token}").status_code, 200)

    def test_an_owner_change_that_is_not_saved_keeps_the_pass(self):
        token = self._unlock(self.client)["token"]
        media = Media.objects.get(pk=self.media.pk)

        media.user = create_test_user()
        media.title = "Only the title is saved"
        media.save(update_fields=["title"])

        self.assertEqual(self.client.get(f"{self.api_url}?token={token}").status_code, 200)

    def test_logout_ends_the_pass(self):
        self.client.force_login(create_test_user())
        token = issue_client_token(self.client, self.media)
        session = self.client.session
        session[session_token_key(self.media)] = token
        session.save()

        self.client.post("/accounts/logout/")

        self.assertIsNone(get_redis_connection("default").get(ACCESS_KEY_TEMPLATE.format(token=token)))

    def test_an_embed_in_another_browser_needs_an_embed_token(self):
        token = issue_client_token(self.client, self.media)

        self.assertEqual(new_browser().get(f"/embed?m={self.media.friendly_token}&token={token}").status_code, 401)
        self.assertEqual(self.client.get(f"{self.api_url}?token={token}").status_code, 200)

    def test_the_password_endpoint_issues_an_embed_token_only_on_request(self):
        self.assertNotIn("embed_token", self._unlock(new_browser()))
        self.assertIn("embed_token", self._unlock(new_browser(), embed=True))

    def test_an_embed_url_token_works_once(self):
        url_token = self._embed_token()
        embed_url = f"/embed?m={self.media.friendly_token}&token={url_token}"

        first = self.client.get(embed_url)
        second = new_browser().get(embed_url)

        self.assertEqual(first.status_code, 200)
        self.assertNotEqual(first.context["media_access_token"], url_token)
        self.assertEqual(second.status_code, 401)

    def test_only_an_iframe_load_uses_the_embed_token(self):
        url_token = self._embed_token()
        embed_url = f"/embed?m={self.media.friendly_token}&token={url_token}"

        self.assertEqual(new_browser().head(embed_url).status_code, 401)
        self.assertEqual(new_browser().get(embed_url, headers={"sec-fetch-dest": "document"}).status_code, 401)
        self.assertEqual(self.client.get(embed_url, headers={"sec-fetch-dest": "iframe"}).status_code, 200)

    def test_an_exchanged_embed_pass_stays_with_the_embedding_session(self):
        url_token = self._embed_token()
        embed_token = self.client.get(f"/embed?m={self.media.friendly_token}&token={url_token}").context[
            "media_access_token"
        ]

        self.assertEqual(self.client.get(f"/embed?m={self.media.friendly_token}").status_code, 200)
        self.assertEqual(self.client.get(f"{self.api_url}?token={embed_token}").status_code, 200)
        self.assertEqual(new_browser().get(f"{self.api_url}?token={embed_token}").status_code, 401)

    def test_a_password_change_clears_cached_access(self):
        with patch.object(Media, "_invalidate_permission_cache") as cleanup:
            with self.captureOnCommitCallbacks(execute=True):
                self.media.set_password("changed-pass-77")
                self.media.save(update_fields=["password"])

        self.assertEqual(cleanup.call_count, 2)


@override_settings(
    PASSWORD_BRUTE_FORCE_MEDIA_MAX_ATTEMPTS=2,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class MediaAttemptLimitTest(TestCase):
    """The attempt limit of one media item, through the password endpoint."""

    def setUp(self):
        self.media = create_test_media(create_test_user(), state="restricted")
        self.media.set_password("limit-pass-42")
        self.media.save()
        self.addCleanup(reset_rate_limit, "192.0.2.1", self.media.friendly_token)

    def _submit_correct_password(self):
        return new_browser().post(
            f"/api/v1/media/{self.media.friendly_token}/password",
            data=json.dumps({"password": "limit-pass-42"}),
            content_type="application/json",
            REMOTE_ADDR="192.0.2.2",
        )

    def test_the_form_asks_to_try_again_later_at_the_limit(self):
        for _ in range(2):
            _reserve_attempt("192.0.2.1", self.media.friendly_token)

        self.assertEqual(self._submit_correct_password().status_code, 429)

    def test_the_form_accepts_the_password_below_the_limit(self):
        _reserve_attempt("192.0.2.1", self.media.friendly_token)

        self.assertEqual(self._submit_correct_password().status_code, 200)
