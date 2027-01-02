"""
Tests for files.token_utils — token lifecycle, rate limiting, and manifest rewriting.
"""

import json
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django_redis import get_redis_connection

from cms.authentication_telemetry import AuthenticationDependencyUnavailable
from files import token_utils


def _redis():
    return get_redis_connection("default")


class _Media:
    """The attributes token_utils reads from a Media."""

    def __init__(self, **fields):
        self.uid_hex = fields.get("uid_hex", "media-uid")
        self.password = fields.get("password", "pbkdf2_sha256$1$salt$hash")
        self.friendly_token = fields.get("friendly_token", "ft123")
        self.user_id = fields.get("user_id", 1)


SESSION = "session-key-a"
OTHER_SESSION = "session-key-b"


class TokenGenerationTest(TestCase):
    """Test token generation and Redis storage."""

    def test_generate_returns_url_safe_string(self):
        token = token_utils.generate_token(_Media(), SESSION)
        self.assertIsInstance(token, str)
        self.assertGreater(len(token), 20)
        # URL-safe characters only
        for ch in token:
            self.assertIn(ch, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=")

    def test_generate_returns_unique_tokens(self):
        tokens = {token_utils.generate_token(_Media(), SESSION) for _ in range(10)}
        self.assertEqual(len(tokens), 10)

    def test_generate_requires_a_session(self):
        with self.assertRaises(ValueError):
            token_utils.generate_token(_Media(), "")

    def test_token_stored_in_redis_with_dual_key(self):
        media = _Media(uid_hex="test-media-uid")
        token = token_utils.generate_token(media, SESSION)

        redis = _redis()
        access_key = token_utils.ACCESS_KEY_TEMPLATE.format(token=token)
        media_set_key = token_utils.MEDIA_SET_KEY_TEMPLATE.format(media_id=media.uid_hex)

        # Access key exists with TTL
        self.assertIsNotNone(redis.get(access_key))
        ttl = redis.ttl(access_key)
        self.assertGreater(ttl, 0)
        self.assertLessEqual(ttl, 1800)

        # Media set contains the access key
        members = redis.smembers(media_set_key)
        self.assertIn(access_key.encode() if isinstance(access_key, str) else access_key, members)

    def test_stored_value_holds_no_raw_session_key(self):
        token = token_utils.generate_token(_Media(), SESSION)

        stored = str(_redis().get(token_utils.ACCESS_KEY_TEMPLATE.format(token=token)))

        self.assertIn('"media":', stored)
        self.assertNotIn(SESSION, stored)


class TokenValidationTest(TestCase):
    """Test token validation logic."""

    def test_valid_token_returns_true(self):
        media = _Media(uid_hex="media-abc")
        token = token_utils.generate_token(media, SESSION)
        self.assertTrue(token_utils.validate_token(token, media, SESSION))

    def test_wrong_media_returns_false(self):
        token = token_utils.generate_token(_Media(uid_hex="media-abc"), SESSION)
        self.assertFalse(token_utils.validate_token(token, _Media(uid_hex="media-xyz"), SESSION))

    def test_token_from_another_session_returns_false(self):
        media = _Media()
        token = token_utils.generate_token(media, SESSION)

        self.assertFalse(token_utils.validate_token(token, media, OTHER_SESSION))
        self.assertFalse(token_utils.validate_token(token, media, None))

    def test_token_follows_the_current_password(self):
        media = _Media(password="pbkdf2_sha256$1$salt$old")
        token = token_utils.generate_token(media, SESSION)

        media.password = "pbkdf2_sha256$1$salt$new"

        self.assertFalse(token_utils.validate_token(token, media, SESSION))

    def test_nonexistent_token_returns_false(self):
        self.assertFalse(token_utils.validate_token("bogus-token", _Media(), SESSION))

    def test_empty_token_returns_false(self):
        self.assertFalse(token_utils.validate_token("", _Media(), SESSION))
        self.assertFalse(token_utils.validate_token(None, _Media(), SESSION))

    def test_expired_token_returns_false(self):
        media = _Media(uid_hex="media-expire")
        token = token_utils.generate_token(media, SESSION)

        # Manually expire the key
        redis = _redis()
        access_key = token_utils.ACCESS_KEY_TEMPLATE.format(token=token)
        redis.delete(access_key)

        self.assertFalse(token_utils.validate_token(token, media, SESSION))

    @override_settings(RESTRICTED_MEDIA_TOKEN_TTL=600)
    def test_use_extends_the_token_life(self):
        media = _Media()
        token = token_utils.generate_token(media, SESSION)
        access_key = token_utils.ACCESS_KEY_TEMPLATE.format(token=token)
        _redis().expire(access_key, 5)

        self.assertTrue(token_utils.validate_token(token, media, SESSION))

        self.assertGreater(_redis().ttl(access_key), 5)

    def test_a_pass_lapses_after_thirty_minutes_idle(self):
        token = token_utils.generate_token(_Media(), SESSION)

        ttl = _redis().ttl(token_utils.ACCESS_KEY_TEMPLATE.format(token=token))

        self.assertGreater(ttl, 29 * 60)
        self.assertLessEqual(ttl, 30 * 60)

    def test_a_pass_in_constant_use_ends_after_six_hours(self):
        media = _Media()
        start = 1_800_000_000
        with patch("files.token_utils.time.time", return_value=start):
            token = token_utils.generate_token(media, SESSION)

        for minutes in range(20, 6 * 60, 20):
            with patch("files.token_utils.time.time", return_value=start + minutes * 60):
                self.assertTrue(token_utils.validate_token(token, media, SESSION), f"refused after {minutes} minutes")

        with patch("files.token_utils.time.time", return_value=start + 6 * 3600):
            self.assertFalse(token_utils.validate_token(token, media, SESSION))

    def test_use_near_the_end_does_not_extend_past_six_hours(self):
        media = _Media()
        start = 1_800_000_000
        with patch("files.token_utils.time.time", return_value=start):
            token = token_utils.generate_token(media, SESSION)

        with patch("files.token_utils.time.time", return_value=start + 6 * 3600 - 300):
            self.assertTrue(token_utils.validate_token(token, media, SESSION))

        self.assertLessEqual(_redis().ttl(token_utils.ACCESS_KEY_TEMPLATE.format(token=token)), 300)

    def test_a_pass_near_its_end_does_not_hide_newer_passes_from_revocation(self):
        media = _Media(uid_hex="media-near-end")
        start = 1_800_000_000
        with patch("files.token_utils.time.time", return_value=start):
            old_token = token_utils.generate_token(media, SESSION)
        token_utils.generate_token(media, OTHER_SESSION)

        with patch("files.token_utils.time.time", return_value=start + 6 * 3600 - 5):
            self.assertTrue(token_utils.validate_token(old_token, media, SESSION))

        # Revocation finds passes through this set, so it must outlive the newer pass.
        set_ttl = _redis().ttl(token_utils.MEDIA_SET_KEY_TEMPLATE.format(media_id=media.uid_hex))
        self.assertGreater(set_ttl, 29 * 60)

    def test_a_stored_pass_without_an_end_time_is_refused(self):
        media = _Media()
        token = token_utils.generate_token(media, SESSION)
        access_key = token_utils.ACCESS_KEY_TEMPLATE.format(token=token)
        payload = json.loads(_redis().get(access_key) or "{}")
        del payload["expires_at"]
        _redis().setex(access_key, 600, json.dumps(payload))

        self.assertFalse(token_utils.validate_token(token, media, SESSION))

    def test_redis_unavailable_fails_closed(self):
        media = _Media(uid_hex="media-closed")
        token = token_utils.generate_token(media, SESSION)

        with patch.object(token_utils.restricted_media_redis, "_connection", side_effect=Exception("Redis down")):
            with self.assertRaises(AuthenticationDependencyUnavailable):
                token_utils.validate_token(token, media, SESSION)

    def test_restricted_password_dependency_outage_returns_503(self):
        media = _Media(friendly_token="media", uid_hex="uid", password="hash")

        with (
            patch.object(token_utils, "check_rate_limit", side_effect=AuthenticationDependencyUnavailable()),
            patch.object(token_utils, "record_authentication_failure") as record,
        ):
            token, error = token_utils.authenticate_restricted_media(media, "password", "192.0.2.1", lambda: SESSION)

        self.assertIsNone(token)
        self.assertEqual(error["status_code"], 503)
        record.assert_called_once_with("restricted_media", "media_password", "dependency_unavailable")

    def test_token_write_dependency_outage_returns_503(self):
        media = _Media(friendly_token="media", uid_hex="uid", password="hash")

        with (
            patch.object(token_utils, "check_rate_limit", return_value=True),
            patch("django.contrib.auth.hashers.check_password", return_value=True),
            patch.object(token_utils, "generate_token", side_effect=AuthenticationDependencyUnavailable()),
        ):
            token, error = token_utils.authenticate_restricted_media(media, "password", "192.0.2.1", lambda: SESSION)

        self.assertIsNone(token)
        self.assertEqual(error["status_code"], 503)

    def test_attempt_count_dependency_outage_returns_503(self):
        media = _Media(friendly_token="media", uid_hex="uid", password="hash")

        with (
            patch.object(token_utils, "check_rate_limit", return_value=True),
            patch.object(
                token_utils.restricted_media_redis, "reserve_attempt", side_effect=AuthenticationDependencyUnavailable()
            ),
            patch("django.contrib.auth.hashers.check_password", return_value=False) as check,
        ):
            token, error = token_utils.authenticate_restricted_media(media, "wrong", "192.0.2.1", lambda: SESSION)

        self.assertIsNone(token)
        self.assertEqual(error["status_code"], 503)
        check.assert_not_called()


class TokenExchangeTest(TestCase):
    """An embed token carried in a URL is spent once for a page token bound to the embedding session."""

    def test_exchange_issues_a_token_for_the_new_session(self):
        media = _Media()
        url_token = token_utils.generate_embed_token(media)

        new_token = token_utils.exchange_token(url_token, media, OTHER_SESSION)

        self.assertTrue(token_utils.validate_token(new_token, media, OTHER_SESSION))
        self.assertFalse(token_utils.validate_token(new_token, media, SESSION))

    def test_an_embed_token_can_be_exchanged_only_once(self):
        media = _Media()
        url_token = token_utils.generate_embed_token(media)
        token_utils.exchange_token(url_token, media, OTHER_SESSION)

        self.assertIsNone(token_utils.exchange_token(url_token, media, "session-key-c"))

    def test_an_embed_token_does_not_unlock_pages_by_itself(self):
        media = _Media()
        url_token = token_utils.generate_embed_token(media)

        self.assertFalse(token_utils.validate_token(url_token, media, SESSION))

    def test_exchange_takes_only_embed_tokens(self):
        media = _Media()
        page_token = token_utils.generate_token(media, SESSION)

        self.assertIsNone(token_utils.exchange_token(page_token, media, OTHER_SESSION))
        self.assertTrue(token_utils.validate_token(page_token, media, SESSION))

    def test_a_token_sent_for_other_media_is_refused_and_kept(self):
        media_a = _Media(uid_hex="media-a")
        url_token = token_utils.generate_embed_token(media_a)

        self.assertIsNone(token_utils.exchange_token(url_token, _Media(uid_hex="media-b"), OTHER_SESSION))
        self.assertIsNotNone(token_utils.exchange_token(url_token, media_a, OTHER_SESSION))

    def test_exchange_follows_the_current_password(self):
        media = _Media(password="pbkdf2_sha256$1$salt$old")
        url_token = token_utils.generate_embed_token(media)
        media.password = "pbkdf2_sha256$1$salt$new"

        self.assertIsNone(token_utils.exchange_token(url_token, media, OTHER_SESSION))

    def test_exchange_follows_the_current_owner(self):
        media = _Media(user_id=1)
        url_token = token_utils.generate_embed_token(media)
        media.user_id = 2

        self.assertIsNone(token_utils.exchange_token(url_token, media, OTHER_SESSION))


class SessionRevocationTest(TestCase):
    def test_revoke_session_tokens_deletes_only_media_tokens(self):
        media = _Media()
        token = token_utils.generate_token(media, SESSION)
        session = {f"media_token_{media.friendly_token}": token, "other": "value"}

        self.assertEqual(token_utils.revoke_session_tokens(session), 1)

        self.assertFalse(token_utils.validate_token(token, media, SESSION))


class TokenInvalidationTest(TestCase):
    """Test per-media token invalidation."""

    def test_invalidate_removes_all_tokens_for_media(self):
        media = _Media(uid_hex="media-inval")
        t1 = token_utils.generate_token(media, SESSION)
        t2 = token_utils.generate_token(media, OTHER_SESSION)

        count = token_utils.invalidate_media_tokens(media.uid_hex)
        self.assertEqual(count, 2)

        self.assertFalse(token_utils.validate_token(t1, media, SESSION))
        self.assertFalse(token_utils.validate_token(t2, media, OTHER_SESSION))

    def test_invalidate_does_not_affect_other_media(self):
        keep = _Media(uid_hex="media-keep")
        t_keep = token_utils.generate_token(keep, SESSION)
        token_utils.generate_token(_Media(uid_hex="media-remove"), SESSION)

        token_utils.invalidate_media_tokens("media-remove")

        self.assertTrue(token_utils.validate_token(t_keep, keep, SESSION))

    def test_invalidate_empty_set_returns_zero(self):
        self.assertEqual(token_utils.invalidate_media_tokens("nonexistent-media"), 0)


class RateLimitTest(TestCase):
    """Test brute-force rate limiting."""

    def setUp(self):
        # Clean up any leftover keys
        try:
            redis = _redis()
            key = token_utils.RATE_LIMIT_KEY_TEMPLATE.format(ip="1.2.3.4", friendly_token="ft123")
            redis.delete(key)
            for friendly_token in ("ft123", "ft999"):
                redis.delete(token_utils.MEDIA_RATE_LIMIT_KEY_TEMPLATE.format(friendly_token=friendly_token))
            for network in ("2001:db8:1:2::/64", "2001:db8:1:3::/64"):
                redis.delete(token_utils.RATE_LIMIT_KEY_TEMPLATE.format(ip=network, friendly_token="ft123"))
        except Exception:
            pass

    def test_allowed_under_limit(self):
        self.assertTrue(token_utils.check_rate_limit("1.2.3.4", "ft123"))

    def test_blocked_at_max_attempts(self):
        for _ in range(token_utils._get_brute_force_max_attempts()):
            token_utils._reserve_attempt("1.2.3.4", "ft123")

        self.assertFalse(token_utils.check_rate_limit("1.2.3.4", "ft123"))

    def test_different_ip_not_affected(self):
        for _ in range(token_utils._get_brute_force_max_attempts()):
            token_utils._reserve_attempt("1.2.3.4", "ft123")

        self.assertTrue(token_utils.check_rate_limit("5.6.7.8", "ft123"))

    def test_different_media_not_affected(self):
        for _ in range(token_utils._get_brute_force_max_attempts()):
            token_utils._reserve_attempt("1.2.3.4", "ft123")

        self.assertTrue(token_utils.check_rate_limit("1.2.3.4", "ft999"))

    def test_reset_clears_counter(self):
        for _ in range(token_utils._get_brute_force_max_attempts()):
            token_utils._reserve_attempt("1.2.3.4", "ft123")

        token_utils.reset_rate_limit("1.2.3.4", "ft123")
        self.assertTrue(token_utils.check_rate_limit("1.2.3.4", "ft123"))

    @override_settings(PASSWORD_BRUTE_FORCE_MAX_ATTEMPTS=2)
    def test_respects_configurable_max_attempts(self):
        token_utils._reserve_attempt("1.2.3.4", "ft123")
        self.assertTrue(token_utils.check_rate_limit("1.2.3.4", "ft123"))
        token_utils._reserve_attempt("1.2.3.4", "ft123")
        self.assertFalse(token_utils.check_rate_limit("1.2.3.4", "ft123"))

    def test_rotating_addresses_within_an_ipv6_64_share_one_limit(self):
        for host in range(1, token_utils._get_brute_force_max_attempts() + 1):
            token_utils._reserve_attempt(f"2001:db8:1:2::{host:x}", "ft123")

        self.assertFalse(token_utils.check_rate_limit("2001:db8:1:2:ffff::1", "ft123"))
        self.assertTrue(token_utils.check_rate_limit("2001:db8:1:3::1", "ft123"))

    def test_a_success_does_not_clear_failures_shared_by_the_network(self):
        media = _Media(friendly_token="ft123", uid_hex="uid", password="hash")
        for _ in range(token_utils._get_brute_force_max_attempts() - 1):
            token_utils._reserve_attempt("2001:db8:1:2::1", "ft123")

        with (
            patch("django.contrib.auth.hashers.check_password", return_value=True),
            patch.object(token_utils, "generate_token", return_value="token"),
        ):
            token, _ = token_utils.authenticate_restricted_media(media, "correct", "2001:db8:1:2::2", lambda: SESSION)
        token_utils._reserve_attempt("2001:db8:1:2::1", "ft123")

        self.assertEqual(token, "token")
        self.assertFalse(token_utils.check_rate_limit("2001:db8:1:2::1", "ft123"))

    @override_settings(PASSWORD_BRUTE_FORCE_MEDIA_MAX_ATTEMPTS=2)
    def test_the_media_limit_is_shared_by_all_clients(self):
        self.assertGreaterEqual(token_utils._reserve_attempt("192.0.2.1", "ft123"), 0)
        self.assertGreaterEqual(token_utils._reserve_attempt("192.0.2.2", "ft123"), 0)

        self.assertLess(token_utils._reserve_attempt("192.0.2.3", "ft123"), 0)
        self.assertGreaterEqual(token_utils._reserve_attempt("192.0.2.3", "ft999"), 0)

    def test_later_attempts_do_not_extend_the_window(self):
        token_utils._reserve_attempt("1.2.3.4", "ft123")
        keys = [token_utils._rate_limit_key("1.2.3.4", "ft123"), token_utils._media_rate_limit_key("ft123")]
        for key in keys:
            self.assertGreater(_redis().ttl(key), 60)
            _redis().expire(key, 60)

        token_utils._reserve_attempt("1.2.3.4", "ft123")

        for key in keys:
            self.assertLessEqual(_redis().ttl(key), 60)

    def test_a_correct_password_takes_back_only_its_own_attempt(self):
        keys = [token_utils._rate_limit_key("1.2.3.4", "ft123"), token_utils._media_rate_limit_key("ft123")]
        token_utils._reserve_attempt("1.2.3.4", "ft123")

        with patch("django.contrib.auth.hashers.check_password", return_value=True):
            token_utils.authenticate_restricted_media(
                _Media(friendly_token="ft123"), "right", "1.2.3.4", lambda: SESSION
            )

        self.assertEqual([int(_redis().get(key) or 0) for key in keys], [1, 1])
        for key in keys:
            self.assertGreater(_redis().ttl(key), 0)

    def test_an_attempt_refused_at_the_limit_is_not_counted(self):
        keys = [token_utils._rate_limit_key("1.2.3.4", "ft123"), token_utils._media_rate_limit_key("ft123")]
        for _ in range(5):
            token_utils._reserve_attempt("1.2.3.4", "ft123")

        with (
            patch.object(token_utils, "check_rate_limit", return_value=True),
            patch("django.contrib.auth.hashers.check_password") as check_password,
        ):
            _, error = token_utils.authenticate_restricted_media(
                _Media(friendly_token="ft123"), "right", "1.2.3.4", lambda: SESSION
            )

        self.assertEqual((error or {}).get("status_code"), 429)
        check_password.assert_not_called()
        self.assertEqual([int(_redis().get(key) or 0) for key in keys], [5, 5])

    def test_a_window_that_ends_during_the_check_leaves_no_counter(self):
        keys = [token_utils._rate_limit_key("1.2.3.4", "ft123"), token_utils._media_rate_limit_key("ft123")]

        def end_the_window(*args):
            _redis().delete(*keys)
            return True

        with patch("django.contrib.auth.hashers.check_password", side_effect=end_the_window):
            token_utils.authenticate_restricted_media(
                _Media(friendly_token="ft123"), "right", "1.2.3.4", lambda: SESSION
            )

        self.assertEqual(_redis().exists(*keys), 0)

    def test_the_wrong_password_that_reaches_a_limit_is_logged(self):
        message = "Rate limit triggered for a restricted-media password attempt"
        media = _Media(friendly_token="ft123")
        limits = ({"PASSWORD_BRUTE_FORCE_MAX_ATTEMPTS": 2}, {"PASSWORD_BRUTE_FORCE_MEDIA_MAX_ATTEMPTS": 2})

        for limit in limits:
            token_utils.reset_rate_limit("1.2.3.4", "ft123")
            with (
                self.subTest(limit=limit),
                override_settings(**limit),
                patch("django.contrib.auth.hashers.check_password", return_value=False),
            ):
                with self.assertNoLogs("files.security", level="WARNING"):
                    token_utils.authenticate_restricted_media(media, "wrong", "1.2.3.4", lambda: SESSION)
                with self.assertLogs("files.security", level="WARNING") as logs:
                    token_utils.authenticate_restricted_media(media, "wrong", "1.2.3.4", lambda: SESSION)

                self.assertEqual([record.getMessage() for record in logs.records], [message])

    def test_default_media_limit_is_fifty_an_hour(self):
        self.assertEqual(token_utils._get_media_max_attempts(), 50)
        self.assertEqual(token_utils._get_media_window(), 3600)

    def test_a_wrong_password_counts_for_the_network_and_the_media(self):
        media = _Media(friendly_token="ft123")

        with patch("django.contrib.auth.hashers.check_password", return_value=False):
            token_utils.authenticate_restricted_media(media, "wrong-password", "1.2.3.4", lambda: SESSION)

        keys = [token_utils._rate_limit_key("1.2.3.4", "ft123"), token_utils._media_rate_limit_key("ft123")]
        self.assertEqual([int(_redis().get(key) or 0) for key in keys], [1, 1])

    def test_non_ip_client_value_is_still_limited(self):
        for _ in range(token_utils._get_brute_force_max_attempts()):
            token_utils._reserve_attempt("proxy-supplied-value", "ft123")

        self.assertFalse(token_utils.check_rate_limit("proxy-supplied-value", "ft123"))
        token_utils.reset_rate_limit("proxy-supplied-value", "ft123")


class ManifestRewriteTest(SimpleTestCase):
    """Test M3U8 manifest rewriting — pure string logic, no DB/Redis needed."""

    def test_bare_segment_uris(self):
        content = "#EXTM3U\n#EXTINF:4.0,\nsegment-0.m4s\n#EXTINF:4.0,\nsegment-1.m4s\n#EXT-X-ENDLIST"
        result = token_utils.rewrite_m3u8(content, "abc123")
        self.assertIn("segment-0.m4s?token=abc123", result)
        self.assertIn("segment-1.m4s?token=abc123", result)

    def test_variant_playlist_uris(self):
        content = (
            "#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\n"
            "media-1/stream.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=640x360\n"
            "media-2/stream.m3u8"
        )
        result = token_utils.rewrite_m3u8(content, "tok")
        self.assertIn("media-1/stream.m3u8?token=tok", result)
        self.assertIn("media-2/stream.m3u8?token=tok", result)

    def test_ext_x_map_uri(self):
        content = '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:4.0,\nseg.m4s'
        result = token_utils.rewrite_m3u8(content, "t1")
        self.assertIn('URI="init.mp4?token=t1"', result)

    def test_ext_x_key_uri_absolute_not_rewritten(self):
        """Absolute URIs must NOT be rewritten to avoid leaking tokens to third-party hosts."""
        content = '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="https://example.com/key"\n#EXTINF:4.0,\nseg.ts'
        result = token_utils.rewrite_m3u8(content, "t2")
        # Absolute URI must remain unchanged — no token appended
        self.assertIn('URI="https://example.com/key"', result)
        self.assertNotIn("token=t2", result.split("\n")[1])

    def test_ext_x_key_uri_relative(self):
        """Relative key URIs should still get the token."""
        content = '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="keys/segment.key"\n#EXTINF:4.0,\nseg.ts'
        result = token_utils.rewrite_m3u8(content, "t2")
        self.assertIn('URI="keys/segment.key?token=t2"', result)

    def test_iframe_stream_uri(self):
        content = '#EXTM3U\n#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=100000,URI="media-1/iframes.m3u8"'
        result = token_utils.rewrite_m3u8(content, "t3")
        self.assertIn('URI="media-1/iframes.m3u8?token=t3"', result)

    def test_uri_with_existing_query_params(self):
        content = "#EXTM3U\n#EXTINF:4.0,\nsegment.m4s?v=3"
        result = token_utils.rewrite_m3u8(content, "t4")
        self.assertIn("segment.m4s?v=3&token=t4", result)

    def test_preserves_comments_and_tags(self):
        content = "#EXTM3U\n#EXT-X-VERSION:6\n#EXT-X-TARGETDURATION:4\n#EXT-X-ENDLIST"
        result = token_utils.rewrite_m3u8(content, "t5")
        self.assertEqual(content, result)  # No URIs to rewrite, should be unchanged

    def test_empty_content(self):
        self.assertEqual(token_utils.rewrite_m3u8("", "t"), "")

    def test_full_master_playlist(self):
        content = (
            "#EXTM3U\n"
            "#EXT-X-VERSION:6\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=3984854,RESOLUTION=1280x720\n"
            "media-1/stream.m3u8\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1917097,RESOLUTION=640x360\n"
            "media-2/stream.m3u8\n"
            '#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=291488,URI="media-1/iframes.m3u8"\n'
            '#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=171488,URI="media-2/iframes.m3u8"'
        )
        result = token_utils.rewrite_m3u8(content, "master_tok")

        self.assertIn("media-1/stream.m3u8?token=master_tok", result)
        self.assertIn("media-2/stream.m3u8?token=master_tok", result)
        self.assertIn('URI="media-1/iframes.m3u8?token=master_tok"', result)
        self.assertIn('URI="media-2/iframes.m3u8?token=master_tok"', result)
        # Tags preserved
        self.assertIn("#EXT-X-VERSION:6", result)
        self.assertIn("BANDWIDTH=3984854", result)
