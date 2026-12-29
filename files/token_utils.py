"""
Token utilities for restricted media access.

Provides token lifecycle management, brute-force rate limiting,
and HLS manifest rewriting for password-restricted media.

All restricted-media Redis state goes through the application-owned Redis
adapter (cms.redis_telemetry), which records one bounded telemetry
observation per logical operation while keeping keys and values out of
metrics, logs, and spans.
"""

import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

from django.conf import settings
from redis.exceptions import RedisError

from cms.authentication_telemetry import AuthenticationDependencyUnavailable, record_authentication_failure
from cms.redis_telemetry import restricted_media_redis
from cms.request_utils import client_network

logger = logging.getLogger("files.security")

# Settings with defaults
TOKEN_KEY_PREFIX = getattr(settings, "MEDIA_TOKEN_KEY_PREFIX", "cinemata_media_token")


def _get_token_ttl():
    return getattr(settings, "RESTRICTED_MEDIA_TOKEN_TTL", 1800)


def _get_token_max_age():
    return getattr(settings, "RESTRICTED_MEDIA_TOKEN_MAX_AGE", 21600)


def _get_brute_force_max_attempts():
    return getattr(settings, "PASSWORD_BRUTE_FORCE_MAX_ATTEMPTS", 5)


def _get_brute_force_window():
    return getattr(settings, "PASSWORD_BRUTE_FORCE_WINDOW", 900)  # 15 minutes


def _get_media_max_attempts():
    return getattr(settings, "PASSWORD_BRUTE_FORCE_MEDIA_MAX_ATTEMPTS", 50)


def _get_media_window():
    return getattr(settings, "PASSWORD_BRUTE_FORCE_MEDIA_WINDOW", 3600)


# Redis key templates
ACCESS_KEY_TEMPLATE = f"{TOKEN_KEY_PREFIX}:access:{{token}}"
MEDIA_SET_KEY_TEMPLATE = f"{TOKEN_KEY_PREFIX}:media:{{media_id}}"
RATE_LIMIT_KEY_TEMPLATE = f"{TOKEN_KEY_PREFIX}:pw_attempts:{{ip}}:{{friendly_token}}"
MEDIA_RATE_LIMIT_KEY_TEMPLATE = f"{TOKEN_KEY_PREFIX}:pw_attempts_media:{{friendly_token}}"

SESSION_TOKEN_KEY_PREFIX = "media_token_"

# Regex for URI="..." attributes in M3U8 tags
_URI_ATTR_RE = re.compile(r'(URI=")([^"]+)(")')


# --- Token lifecycle ---


def session_token_key(media) -> str:
    """Name of the session entry that holds the media's access token."""
    return f"{SESSION_TOKEN_KEY_PREFIX}{media.friendly_token}"


def ensure_session_key(request) -> str:
    """Return the request's session key, creating the session if it has none yet.

    Raises AuthenticationDependencyUnavailable if Redis cannot store the session.
    """
    if not request.session.session_key:
        try:
            request.session.save()
        except RedisError as error:
            raise AuthenticationDependencyUnavailable() from error
    return request.session.session_key


def _digest(value: str) -> str:
    return hmac.new(settings.SECRET_KEY.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def _password_version(media) -> str:
    # The stored hash changes with every new password.
    return _digest(f"password:{media.password or ''}")[:32]


def _load_payload(data_raw):
    if data_raw is None:
        return None
    try:
        data = json.loads(data_raw)
    except json.JSONDecodeError, TypeError:
        return None
    return data if isinstance(data, dict) else None


def _matches_media(data: dict, media) -> bool:
    # The password and owner are compared too, so a token issued while either was changing does not survive it.
    return (
        hmac.compare_digest(str(data.get("media", "")), media.uid_hex)
        and hmac.compare_digest(str(data.get("password_version", "")), _password_version(media))
        and data.get("owner") == media.user_id
    )


PAGE_PURPOSE = "page"
EMBED_PURPOSE = "embed"


def generate_token(media, session_key: str) -> str:
    """Issue a token for one media item, bound to one browser session.

    The token is stored in Redis with a dual-key structure and returned.
    """
    if not session_key:
        raise ValueError("a restricted media token needs a session")
    return _store_token(media, {"purpose": PAGE_PURPOSE, "session": _digest(f"session:{session_key}")})


def generate_embed_token(media) -> str:
    """Issue a single-use token for an embed URL, to be exchanged by exchange_token."""
    return _store_token(media, {"purpose": EMBED_PURPOSE})


def _store_token(media, fields: dict) -> str:
    token = secrets.token_urlsafe(32)
    max_age = _get_token_max_age()
    data = json.dumps(
        {
            "media": media.uid_hex,
            "password_version": _password_version(media),
            "owner": media.user_id,
            "created_at": datetime.now(UTC).isoformat(),
            "expires_at": time.time() + max_age,
            **fields,
        }
    )

    access_key = ACCESS_KEY_TEMPLATE.format(token=token)
    media_set_key = MEDIA_SET_KEY_TEMPLATE.format(media_id=media.uid_hex)

    ttl = _get_token_ttl()
    if not restricted_media_redis.store_token(access_key, media_set_key, data, min(ttl, max_age), set_ttl=ttl):
        # Fail closed loudly: callers report a server error instead of issuing
        # a token that cannot validate later.
        raise ConnectionError("restricted media token storage is unavailable")

    return token


def _seconds_left(data: dict | None) -> float:
    """Time until a token's fixed end, which use never moves. Zero or less once it has ended."""
    expires_at = data.get("expires_at") if data else None
    return expires_at - time.time() if isinstance(expires_at, (int, float)) else 0


def validate_token(token: str | None, media, session_key: str | None) -> bool:
    """Check that a token unlocks this media for this browser session.

    A valid token's life is extended on use, up to its fixed end. Raises
    AuthenticationDependencyUnavailable if Redis is unavailable.
    """
    if not token:
        return False

    access_key = ACCESS_KEY_TEMPLATE.format(token=token)

    try:
        data = _load_payload(restricted_media_redis.get_token(access_key))
    except AuthenticationDependencyUnavailable:
        record_authentication_failure("restricted_media", "media_token", "dependency_unavailable")
        raise

    seconds_left = _seconds_left(data)
    valid = (
        data is not None
        and seconds_left > 0
        and bool(session_key)
        and data.get("purpose") == PAGE_PURPOSE
        and _matches_media(data, media)
        and hmac.compare_digest(str(data.get("session", "")), _digest(f"session:{session_key}"))
    )
    if not valid:
        record_authentication_failure("restricted_media", "media_token", "invalid_token")
        return False

    media_set_key = MEDIA_SET_KEY_TEMPLATE.format(media_id=media.uid_hex)
    # Best effort: the token is already valid, so a failed renewal does not refuse it.
    ttl = _get_token_ttl()
    restricted_media_redis.refresh_token(access_key, media_set_key, max(1, min(ttl, int(seconds_left))), set_ttl=ttl)
    return True


def is_embed_token(token: str, media) -> bool:
    """Whether a token is an unspent embed token for this media, without spending it."""
    if not token:
        return False
    try:
        data = _load_payload(restricted_media_redis.get_token(ACCESS_KEY_TEMPLATE.format(token=token)))
    except AuthenticationDependencyUnavailable:
        record_authentication_failure("restricted_media", "media_token", "dependency_unavailable")
        raise
    return data is not None and data.get("purpose") == EMBED_PURPOSE and _matches_media(data, media)


def exchange_token(token: str, media, session_key: str) -> str | None:
    """Spend an embed token once and issue a page token bound to this session."""
    if not token or not session_key:
        return None

    # Checked before spending, so a mismatch leaves the token usable.
    if not is_embed_token(token, media):
        record_authentication_failure("restricted_media", "media_token", "invalid_token")
        return None

    access_key = ACCESS_KEY_TEMPLATE.format(token=token)
    try:
        data = _load_payload(restricted_media_redis.take_token(access_key))
    except AuthenticationDependencyUnavailable:
        record_authentication_failure("restricted_media", "media_token", "dependency_unavailable")
        raise

    if data is None or data.get("purpose") != EMBED_PURPOSE or not _matches_media(data, media):
        # Another request spent it between the check and the take.
        record_authentication_failure("restricted_media", "media_token", "invalid_token")
        return None
    return generate_token(media, session_key)


def revoke_session_tokens(session) -> int:
    """Delete every restricted-media token held by a session. Returns the number deleted."""
    access_keys = [
        ACCESS_KEY_TEMPLATE.format(token=value)
        for key, value in session.items()
        if key.startswith(SESSION_TOKEN_KEY_PREFIX) and isinstance(value, str) and value
    ]
    if not access_keys:
        return 0
    return restricted_media_redis.delete_tokens(access_keys)


_INVALIDATE_LUA = """
local keys = redis.call('SMEMBERS', KEYS[1])
local count = 0
for _, key in ipairs(keys) do
    count = count + redis.call('DEL', key)
end
redis.call('DEL', KEYS[1])
return count
"""


def invalidate_media_tokens(media_id: str) -> int:
    """Invalidate all active tokens for a media item atomically via Lua script.

    Uses a Redis Lua script to ensure no race condition between reading the
    token set and deleting the keys — a concurrent generate_token() cannot
    slip a new key in between.

    Returns the number of tokens invalidated.
    """
    media_set_key = MEDIA_SET_KEY_TEMPLATE.format(media_id=media_id)

    count = restricted_media_redis.invalidate_tokens(media_set_key, _INVALIDATE_LUA)

    if count:
        logger.info("Invalidated %d token(s) for a media item", count)
    return count


# --- Rate limiting ---


def _rate_limit_key(ip: str, friendly_token: str) -> str:
    try:
        client = client_network(ip)
    except ValueError:
        # A trusted proxy may forward a non-IP value; keep limiting on it rather than failing the request.
        client = ip
    return RATE_LIMIT_KEY_TEMPLATE.format(ip=client, friendly_token=friendly_token)


def _media_rate_limit_key(friendly_token: str) -> str:
    return MEDIA_RATE_LIMIT_KEY_TEMPLATE.format(friendly_token=friendly_token)


def check_rate_limit(ip: str, friendly_token: str) -> bool:
    """Check if the client's network, or the media as a whole, is locked out.

    Returns True if the request is ALLOWED, False if BLOCKED.
    """
    return restricted_media_redis.check_rate_limit(
        _rate_limit_key(ip, friendly_token),
        _get_brute_force_max_attempts(),
        (_media_rate_limit_key(friendly_token), _get_media_max_attempts()),
    )


def _reserve_attempt(ip: str, friendly_token: str) -> int:
    """Count one attempt for the network and the media.

    Returns how many more fit under both limits: negative if this one is over a limit.
    """
    network_count, media_count = restricted_media_redis.reserve_attempt(
        [
            (_rate_limit_key(ip, friendly_token), _get_brute_force_window()),
            (_media_rate_limit_key(friendly_token), _get_media_window()),
        ]
    )
    return min(_get_brute_force_max_attempts() - network_count, _get_media_max_attempts() - media_count)


def _release_attempt(ip: str, friendly_token: str) -> None:
    restricted_media_redis.release_attempt([_rate_limit_key(ip, friendly_token), _media_rate_limit_key(friendly_token)])


def reset_rate_limit(ip: str, friendly_token: str) -> None:
    """Clear the failure counters for a client network and for the media item."""
    restricted_media_redis.reset_rate_limit(_rate_limit_key(ip, friendly_token), _media_rate_limit_key(friendly_token))


# --- Shared password authentication ---


def authenticate_restricted_media(media, password, ip, get_session_key):
    """Validate password for restricted media and issue a token bound to the session.

    get_session_key is called only once the password is accepted, so a refused
    attempt starts no session.

    Returns (token, None) on success, or (None, error_dict) on failure.
    error_dict has keys: detail, status_code.
    """
    # Rate limit runs before reading password — blocked users get 429 even with empty body
    try:
        allowed = check_rate_limit(ip, media.friendly_token)
    except AuthenticationDependencyUnavailable:
        record_authentication_failure("restricted_media", "media_password", "dependency_unavailable")
        return None, {
            "detail": "Authentication service is temporarily unavailable.",
            "status_code": 503,
        }
    if not allowed:
        record_authentication_failure("restricted_media", "media_password", "rate_limited")
        return None, {
            "detail": "Too many failed attempts. Please try again later.",
            "status_code": 429,
        }

    if not password:
        record_authentication_failure("restricted_media", "media_password", "missing_credentials")
        return None, {"detail": "Password is required.", "status_code": 400}

    try:
        remaining = _reserve_attempt(ip, media.friendly_token)
    except AuthenticationDependencyUnavailable:
        record_authentication_failure("restricted_media", "media_password", "dependency_unavailable")
        return None, {
            "detail": "Authentication service is temporarily unavailable.",
            "status_code": 503,
        }
    if remaining < 0:
        _release_attempt(ip, media.friendly_token)
        record_authentication_failure("restricted_media", "media_password", "rate_limited")
        return None, {
            "detail": "Too many failed attempts. Please try again later.",
            "status_code": 429,
        }

    from django.contrib.auth.hashers import check_password

    if check_password(password, media.password):
        _release_attempt(ip, media.friendly_token)
        try:
            token = generate_token(media, get_session_key())
        except AuthenticationDependencyUnavailable:
            record_authentication_failure("restricted_media", "media_password", "dependency_unavailable")
            return None, {
                "detail": "Authentication service is temporarily unavailable.",
                "status_code": 503,
            }
        # A success takes back only its own reservation: the counter is shared by a
        # whole network, so one client's success must not reset another's guesses.
        return token, None

    record_authentication_failure("restricted_media", "media_password", "invalid_credentials")
    if remaining == 0:
        logger.warning("Rate limit triggered for a restricted-media password attempt")
    return None, {"detail": "The password is incorrect.", "status_code": 403}


# --- HLS manifest rewriting ---


def _append_token_to_uri(uri: str, token: str) -> str:
    """Append ?token= (or &token=) to a URI.

    Skips absolute URIs (those with a scheme or netloc) to avoid leaking
    the bearer token to third-party hosts referenced in HLS manifests.
    """
    parts = urlsplit(uri)
    if parts.scheme or parts.netloc:
        return uri
    separator = "&" if "?" in uri else "?"
    return f"{uri}{separator}token={token}"


def rewrite_m3u8(content: str, token: str) -> str:
    """Rewrite an M3U8 manifest to inject token into all URIs.

    Handles:
    - Bare segment/playlist URIs (lines not starting with #)
    - URI="..." attributes in tags (#EXT-X-MAP, #EXT-X-KEY, #EXT-X-I-FRAME-STREAM-INF)
    """
    lines = content.split("\n")
    result = []

    for line in lines:
        stripped = line.strip()

        if not stripped or stripped.startswith("#"):
            # Rewrite URI="..." attributes in tags
            if 'URI="' in stripped:
                line = _URI_ATTR_RE.sub(
                    lambda m: m.group(1) + _append_token_to_uri(m.group(2), token) + m.group(3),
                    line,
                )
            result.append(line)
        else:
            # Bare URI line (segment or playlist reference)
            result.append(_append_token_to_uri(stripped, token))

    return "\n".join(result)


# --- Logout ---


def revoke_tokens_on_logout(sender, request=None, **kwargs):
    """Receiver for user_logged_out: a sign-out ends every pass the browser held."""
    if request is None or not hasattr(request, "session"):
        return
    try:
        revoke_session_tokens(request.session)
    except Exception:
        logger.warning("Failed to revoke restricted media tokens at logout", exc_info=True)
