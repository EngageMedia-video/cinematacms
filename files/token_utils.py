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
from dataclasses import dataclass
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
    return getattr(settings, "RESTRICTED_MEDIA_TOKEN_TTL", 3600)


def _get_viewing_pass_ttl():
    return getattr(settings, "VIEWING_PASS_TTL", 900)


def _get_viewing_pass_max_age():
    return getattr(settings, "VIEWING_PASS_MAX_AGE", 14400)


def _get_viewing_pass_max_per_session():
    return max(1, int(getattr(settings, "VIEWING_PASS_MAX_PER_SESSION", 32)))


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
VIEWING_PASS_KEY_TEMPLATE = f"{TOKEN_KEY_PREFIX}:viewing:{{token}}"
VIEWING_PASS_MEDIA_SET_KEY_TEMPLATE = f"{TOKEN_KEY_PREFIX}:viewing_media:{{media_id}}"
VIEWING_PASS_SESSION_SET_KEY_TEMPLATE = f"{TOKEN_KEY_PREFIX}:viewing_session:{{session_digest}}"
RATE_LIMIT_KEY_TEMPLATE = f"{TOKEN_KEY_PREFIX}:pw_attempts:{{ip}}:{{friendly_token}}"
MEDIA_RATE_LIMIT_KEY_TEMPLATE = f"{TOKEN_KEY_PREFIX}:pw_attempts_media:{{friendly_token}}"

SESSION_TOKEN_KEY_PREFIX = "media_token_"
VIEWING_PASS_QUERY_PARAM = "pass"
VIEWING_CODE_LENGTH = 8
# Excludes 0/O and 1/I/L so viewing codes stay legible in watermarks.
_VIEWING_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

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
    return hmac.compare_digest(str(data.get("media", "")), media.uid_hex) and hmac.compare_digest(
        str(data.get("password_version", "")), _password_version(media)
    )


PAGE_PURPOSE = "page"
EMBED_PURPOSE = "embed"
VIEWING_PURPOSE = "viewing"


@dataclass(frozen=True)
class ViewingPass:
    """Short-lived per-viewing HLS pass tied to one browser session."""

    token: str
    viewing_code: str
    expires_in: int


def generate_viewing_code() -> str:
    """Generate a short human-readable code that identifies one viewing."""
    return "".join(secrets.choice(_VIEWING_CODE_ALPHABET) for _ in range(VIEWING_CODE_LENGTH))


def generate_viewing_pass(media, session_key: str) -> ViewingPass:
    """Issue a short-lived viewing pass for one media item, bound to one browser session."""
    if not session_key:
        raise ValueError("a viewing pass needs a session")

    token = secrets.token_urlsafe(32)
    viewing_code = generate_viewing_code()
    session_digest = _digest(f"session:{session_key}")
    idle_ttl = max(1, int(_get_viewing_pass_ttl()))
    max_age = max(1, int(_get_viewing_pass_max_age()))
    effective_ttl = min(idle_ttl, max_age)

    now = time.time()
    expires_at = now + max_age
    payload = json.dumps(
        {
            "media": media.uid_hex,
            "state": str(getattr(media, "state", "")),
            "password_version": _password_version(media),
            "purpose": VIEWING_PURPOSE,
            "session": session_digest,
            "viewing_code": viewing_code,
            "created_at": datetime.now(UTC).isoformat(),
            "expires_at": expires_at,
        }
    )

    pass_key = VIEWING_PASS_KEY_TEMPLATE.format(token=token)
    media_set_key = VIEWING_PASS_MEDIA_SET_KEY_TEMPLATE.format(media_id=media.uid_hex)
    session_set_key = VIEWING_PASS_SESSION_SET_KEY_TEMPLATE.format(session_digest=session_digest)

    if not restricted_media_redis.store_viewing_pass(
        pass_key,
        media_set_key,
        session_set_key,
        payload,
        effective_ttl,
        max_age,
        now=now,
        expires_at=expires_at,
        max_per_session=_get_viewing_pass_max_per_session(),
    ):
        raise ConnectionError("viewing pass storage is unavailable")

    return ViewingPass(token=token, viewing_code=viewing_code, expires_in=effective_ttl)


def validate_viewing_pass(token: str | None, media, session_key: str | None) -> dict | None:
    """Validate a viewing pass for this media and session, returning its payload or None.

    A valid pass extends its idle TTL up to its maximum lifetime. Raises
    AuthenticationDependencyUnavailable if Redis is unavailable.
    """
    if not token:
        return None

    pass_key = VIEWING_PASS_KEY_TEMPLATE.format(token=token)

    try:
        data = _load_payload(restricted_media_redis.get_token(pass_key))
    except AuthenticationDependencyUnavailable:
        record_authentication_failure("restricted_media", "media_token", "dependency_unavailable")
        raise

    now = time.time()
    expires_at = data.get("expires_at") if data is not None else None
    remaining_max = (expires_at - now) if isinstance(expires_at, (int, float)) else 0.0
    session_digest = _digest(f"session:{session_key}") if session_key else ""

    valid = (
        data is not None
        and bool(session_key)
        and data.get("purpose") == VIEWING_PURPOSE
        and _matches_media(data, media)
        and hmac.compare_digest(str(data.get("state", "")), str(getattr(media, "state", "")))
        and hmac.compare_digest(str(data.get("session", "")), session_digest)
        and remaining_max > 0
    )
    if not valid:
        record_authentication_failure("restricted_media", "media_token", "invalid_token")
        return None

    refresh_ttl = min(max(1, int(_get_viewing_pass_ttl())), max(1, int(remaining_max)))
    # Best effort: the pass is already valid, so a failed renewal does not refuse it.
    restricted_media_redis.refresh_viewing_pass(pass_key, refresh_ttl)
    return data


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
    data = json.dumps(
        {
            "media": media.uid_hex,
            "password_version": _password_version(media),
            "created_at": datetime.now(UTC).isoformat(),
            **fields,
        }
    )

    access_key = ACCESS_KEY_TEMPLATE.format(token=token)
    media_set_key = MEDIA_SET_KEY_TEMPLATE.format(media_id=media.uid_hex)

    ttl = _get_token_ttl()
    if not restricted_media_redis.store_token(access_key, media_set_key, data, ttl):
        # Fail closed loudly: callers report a server error instead of issuing
        # a token that cannot validate later.
        raise ConnectionError("restricted media token storage is unavailable")

    return token


def validate_token(token: str | None, media, session_key: str | None) -> bool:
    """Check that a token unlocks this media for this browser session.

    A valid token's life is extended on use. Raises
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

    valid = (
        data is not None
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
    restricted_media_redis.refresh_token(access_key, media_set_key, _get_token_ttl())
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
    """Delete every restricted-media token and viewing pass held by a session."""
    access_keys = [
        ACCESS_KEY_TEMPLATE.format(token=value)
        for key, value in session.items()
        if key.startswith(SESSION_TOKEN_KEY_PREFIX) and isinstance(value, str) and value
    ]
    deleted = restricted_media_redis.delete_tokens(access_keys) if access_keys else 0
    session_key = getattr(session, "session_key", None)
    if session_key:
        session_set_key = VIEWING_PASS_SESSION_SET_KEY_TEMPLATE.format(session_digest=_digest(f"session:{session_key}"))
        deleted += restricted_media_redis.invalidate_tokens(session_set_key, _INVALIDATE_VIEWING_LUA)
    return deleted


_INVALIDATE_LUA = """
local keys = redis.call('SMEMBERS', KEYS[1])
local count = 0
for _, key in ipairs(keys) do
    count = count + redis.call('DEL', key)
end
redis.call('DEL', KEYS[1])
return count
"""

_INVALIDATE_VIEWING_LUA = """
local key_type = redis.call('TYPE', KEYS[1])['ok']
local keys = {}
if key_type == 'zset' then
    keys = redis.call('ZRANGE', KEYS[1], 0, -1)
elseif key_type == 'set' then
    keys = redis.call('SMEMBERS', KEYS[1])
end
local count = 0
for _, key in ipairs(keys) do
    count = count + redis.call('DEL', key)
end
redis.call('DEL', KEYS[1])
return count
"""


def invalidate_media_tokens(media_id: str) -> int:
    """Invalidate all active restricted tokens and viewing passes for a media item.

    Uses a Redis Lua script to ensure no race condition between reading the
    token set and deleting the keys — a concurrent generate_token() cannot
    slip a new key in between.

    Returns the number of tokens invalidated.
    """
    media_set_key = MEDIA_SET_KEY_TEMPLATE.format(media_id=media_id)
    viewing_set_key = VIEWING_PASS_MEDIA_SET_KEY_TEMPLATE.format(media_id=media_id)

    count = restricted_media_redis.invalidate_tokens(media_set_key, _INVALIDATE_LUA)
    count += restricted_media_redis.invalidate_tokens(viewing_set_key, _INVALIDATE_VIEWING_LUA)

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


def _append_token_to_uri(uri: str, token: str, param: str = "token") -> str:
    """Append ?<param>= (or &<param>=) to a URI.

    Skips absolute URIs (those with a scheme or netloc) to avoid leaking
    the token to third-party hosts referenced in HLS manifests.
    """
    parts = urlsplit(uri)
    if parts.scheme or parts.netloc:
        return uri
    separator = "&" if "?" in uri else "?"
    return f"{uri}{separator}{param}={token}"


def rewrite_m3u8(content: str, token: str, *, param: str = "token") -> str:
    """Rewrite an M3U8 manifest to inject a token query parameter into all URIs.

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
                    lambda m: m.group(1) + _append_token_to_uri(m.group(2), token, param) + m.group(3),
                    line,
                )
            result.append(line)
        else:
            # Bare URI line (segment or playlist reference)
            result.append(_append_token_to_uri(stripped, token, param))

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
