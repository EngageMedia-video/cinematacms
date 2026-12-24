import hashlib
import logging
import mimetypes
import os
import re
from urllib.parse import quote, urlsplit

from csp.constants import NONE
from csp.decorators import csp_replace
from django.conf import settings
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden
from django.views import View
from django.views.decorators.http import require_http_methods

from cms.cache_telemetry import owned_cache

from .cache_utils import (
    PERMISSION_CACHE_TIMEOUT,
    RESTRICTED_MEDIA_CACHE_TIMEOUT,
    get_cached_permission,
    get_elevated_access_cache_key,
    get_permission_cache_key,
    set_cached_permission,
)
from .methods import (
    is_curator,
    is_mediacms_editor,
    is_mediacms_manager,
    user_can_get_copies,
    user_can_get_upload,
)
from .models import Encoding, Media, Subtitle

media_path_cache = owned_cache.bind("media_path")

logger = logging.getLogger(__name__)


# --- Standalone permission functions (used by SecureMediaView and MediaKeyView) ---


# The film itself: its stream, its other sizes and the upload. Images in these directories do not count.
FILM_PATHS = ("hls/", "encoded/", "original/user/")
IMAGE_EXTENSIONS = (".gif", ".jpg", ".jpeg", ".png", ".webp")


def has_download_setting(media: Media, file_path: str) -> bool:
    """Tell whether the download setting covers this file: a film's upload or one of its encoded copies."""
    if file_path.startswith("encoded/"):
        return not file_path.lower().endswith(IMAGE_EXTENSIONS)
    return file_path.startswith("original/user/") and media.media_type == "video"


def user_can_get_file(user, media: Media, file_path: str) -> bool:
    """Apply the download setting to a file of a media item that the user may already see."""
    if not has_download_setting(media, file_path):
        return True
    if file_path.startswith("encoded/"):
        return user_can_get_copies(user, media)
    return user_can_get_upload(user, media)


def comes_from_another_site(request) -> bool:
    """Tell whether the browser names a page of another site as the source of this request.

    The embed page runs on our own site, so what it loads passes. A request that names no
    source passes too, because apps and some players send none.
    """
    referrer = request.headers.get("Referer")
    if not referrer:
        return request.headers.get("Sec-Fetch-Site") == "cross-site"
    try:
        host = urlsplit(referrer).netloc.lower()
    except ValueError:
        return True
    own_origins = (settings.FRONTEND_HOST, *settings.CORS_ALLOWED_ORIGINS)
    return host != request.get_host().lower() and host not in {urlsplit(origin).netloc for origin in own_origins}


def user_has_elevated_access(user, media: Media) -> bool:
    """Check if the user's role opens every media item, with caching."""
    if not user.is_authenticated:
        return False

    cache_key = get_elevated_access_cache_key(user, media.uid)

    cached_result = get_cached_permission(cache_key)
    if cached_result is not None:
        return cached_result

    result = is_mediacms_editor(user) or is_mediacms_manager(user) or is_curator(user)

    set_cached_permission(cache_key, result)
    return result


def _restricted_token_candidates(request, media: Media) -> list[str]:
    from files.token_utils import session_token_key

    candidates = [request.GET.get("token"), request.session.get(session_token_key(media))]
    return [token for token in candidates if isinstance(token, str) and token]


def get_valid_restricted_token(request, media: Media) -> str | None:
    """Return the first token in the query string or session that unlocks the media for this session."""
    from files.token_utils import validate_token

    session_key = request.session.session_key
    for token in _restricted_token_candidates(request, media):
        if validate_token(token, media, session_key):
            return token
    return None


def _calculate_access_permission(request, media: Media) -> bool:
    """Calculate access permission -- token-based for restricted media."""
    user = request.user

    # Elevated users bypass further checks (editor/manager/curator)
    if user.is_authenticated and user_has_elevated_access(user, media):
        return True

    if media.state == "restricted":
        return get_valid_restricted_token(request, media) is not None

    return False


def check_media_access_permission(request, media: Media) -> bool:
    """Check if the user has permission to access the media, with caching."""
    if media.state in ("public", "unlisted"):
        return True

    # Never cached, so a change of owner applies to the next request
    if request.user == media.user:
        return True

    additional_data = None
    if media.state == "restricted":
        # Key: the session, the URL token and the session's stored token.
        from files.token_utils import session_token_key

        material = "\n".join(
            [
                request.session.session_key or "no_session",
                request.GET.get("token") or "",
                request.session.get(session_token_key(media)) or "",
            ]
        )
        token_hash = hashlib.blake2b(material.encode("utf-8"), digest_size=16).hexdigest()
        additional_data = f"restricted:{token_hash}"

    cache_key = get_permission_cache_key(request.user, media.uid, additional_data)

    cached_result = get_cached_permission(cache_key)
    if cached_result is not None:
        return cached_result

    result = _calculate_access_permission(request, media)

    cache_timeout = PERMISSION_CACHE_TIMEOUT
    if media.state == "restricted" and additional_data:
        cache_timeout = RESTRICTED_MEDIA_CACHE_TIMEOUT

    set_cached_permission(cache_key, result, cache_timeout)
    return result


# Configuration constants
# Shared caches such as Cloudflare store a file that anyone may open, for a week.
# No cache may keep a file that only some viewers may open.
OPEN_FILE_CACHE_CONTROL = "public, max-age=604800"
LIMITED_FILE_CACHE_CONTROL = "private, no-store"
MEDIA_PATH_CACHE_TIMEOUT = 300  # 5 minutes for file path → Media ID mapping
MEDIA_PATH_CACHE_PREFIX = "cinemata:media_path"
MEDIA_PATH_REVERSE_PREFIX = "cinemata:media_path:reverse"  # Reverse mapping: media_id → set of cache keys

# Paths that are always public (no authorization needed)
# Note: User-specific media thumbnails (original/thumbnails/user/) are NOT public
# and require authorization for private/restricted media
PUBLIC_MEDIA_PATHS = [
    "userlogos/",
    "original/userlogos/",
    "logos/",
    "favicons/",
    "social-media-icons/",
    "tinymce_media/",
    "homepage-popups/",
    # Category and topic thumbnails are truly public
    "original/categories/",
    "original/topics/",
    # Composite thumbnails for playlist social sharing
    "composite_thumbnails/",
    # Profile share cards; users.share_card draws them only from what a visitor can see
    "profile_cards/",
]

# Security headers for different content types
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-XSS-Protection": "1; mode=block",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}

VIDEO_SECURITY_HEADERS = {
    **SECURITY_HEADERS,
    "Content-Security-Policy": "default-src 'self'; media-src 'self'",
}

IMAGE_SECURITY_HEADERS = {
    **SECURITY_HEADERS,
    "Content-Security-Policy": "default-src 'self'; img-src 'self'",
}

"""
Permission Caching Strategy:

This module implements Redis caching for user permission checks to improve performance
when serving secure media files. The caching strategy includes:

1. Elevated Access Caching: Caches whether a user has editor/manager/curator permissions
   Cache key format: "elevated_access:{user_id}:{role_token}:{media_uid}"

2. Permission Result Caching: Caches the final permission decision
   Cache key format: "media_permission:{user_id}:{role_token}:{media_uid}[:{additional_data_hash}]"
   Anonymous users use "anonymous" in place of "{user_id}:{role_token}".
   The role token encodes is_superuser, is_manager, is_editor and is_curator, so a
   role change moves the user to new keys and no decision from the old role is reused.
   Ownership is compared on every request and is never cached.

3. Different cache timeouts:
   - Standard permissions: 5 minutes (300 seconds)
   - Password-protected restricted media: 1 minute (60 seconds)

4. Cache invalidation:
   - Specific user/media combinations can be cleared
   - Pattern-based clearing for all users (if django-redis is available)
   - Automatic invalidation when media permissions change (via files/models/media.py)

5. Graceful degradation:
   - If cache fails, permission checks continue without caching
   - Errors are logged but don't break functionality

6. API Integration:
   - Cache invalidation is automatic and transparent
   - No API changes required
   - Works with all existing endpoints

Access to Restricted Media:
   - The database stores a hash of the media password
   - A correct password gives the visitor an access token. This view accepts the token
     from the session or from ?token=, and never reads a password
   - Cache keys hold a hash of the session and both tokens, because either one can give access

Performance Benefits:
   - ~90% reduction in database queries for permission checks
   - Improved response times for secure media requests
   - Better scalability under high load

Security Considerations:
   - Cache keys include user and media identifiers to prevent unauthorized access
   - Access tokens are hashed before being used in cache keys
   - Shorter timeouts for password-protected content
   - Automatic invalidation on permission changes
"""


def get_media_path_cache_key(file_path: str) -> str:
    """
    Generate cache key for file path → Media ID mapping.
    Uses full SHA-256 hash for strong collision resistance.

    Cache key format: cinemata:media_path:{sha256_hexdigest}
    SHA-256 provides 256 bits of entropy (vs 64 bits from truncated MD5),
    making collisions astronomically unlikely even at massive scale.
    """
    path_hash = hashlib.sha256(file_path.encode("utf-8")).hexdigest()
    return f"{MEDIA_PATH_CACHE_PREFIX}:{path_hash}"


def get_reverse_mapping_key(media_id: int) -> str:
    """
    Generate reverse mapping key for Media ID → set of cache keys.
    Used for cache invalidation when media is deleted or permissions change.
    """
    return f"{MEDIA_PATH_REVERSE_PREFIX}:{media_id}"


def get_cached_media_id(file_path: str) -> int | None:
    """Get cached Media ID for a file path."""
    try:
        cache_key = get_media_path_cache_key(file_path)
        media_id = media_path_cache.get(cache_key)
        if media_id:
            logger.debug("Cache HIT for media path lookup")
            return media_id
        logger.debug("Cache MISS for media path lookup")
        return None
    except Exception as e:
        logger.warning(f"Failed to get cached media ID: {e}")
        return None


def set_cached_media_id(file_path: str, media_id: int) -> bool:
    """
    Cache Media ID for a file path and maintain reverse mapping for invalidation.

    This function:
    1. Caches the file_path → media_id mapping
    2. Adds the cache key to a reverse mapping set for the media_id

    The reverse mapping allows efficient invalidation of all cached paths
    when a media object is deleted or its permissions change.
    """
    try:
        cache_key = get_media_path_cache_key(file_path)
        reverse_key = get_reverse_mapping_key(media_id)

        # Store the forward mapping: file_path → media_id
        media_path_cache.set(cache_key, media_id, MEDIA_PATH_CACHE_TIMEOUT)

        # Add to reverse mapping set: media_id → {cache_key1, cache_key2, ...}
        # Use a Redis set to track all cache keys for this media
        if media_path_cache.supports("sadd") and media_path_cache.supports("expire"):
            media_path_cache.sadd(reverse_key, cache_key)
            media_path_cache.expire(reverse_key, MEDIA_PATH_CACHE_TIMEOUT)
        else:
            # Fallback: If sadd is not available, use a simple set in cache
            # This is less efficient but works with any cache backend
            existing_keys = media_path_cache.get(reverse_key, set())
            if not isinstance(existing_keys, set):
                existing_keys = set()
            existing_keys.add(cache_key)
            media_path_cache.set(reverse_key, existing_keys, MEDIA_PATH_CACHE_TIMEOUT)

        logger.debug(f"Cached media ID {media_id} for path lookup")
        return True
    except Exception:
        logger.warning("Failed to cache media ID for path lookup")
        return False


def invalidate_media_path_cache(media_id: int) -> int:
    """
    Invalidate all cached file paths for a media object.

    This function uses the reverse mapping to efficiently delete all cache entries
    associated with a specific media ID. This is critical for security and consistency:

    - When media permissions change, unauthorized users lose cached access
    - When media is deleted, stale cache entries are removed
    - When media file paths change, old paths are invalidated

    Returns the number of cache keys deleted.
    """
    try:
        reverse_key = get_reverse_mapping_key(media_id)

        # Get all cache keys for this media from the reverse mapping
        cache_keys = None
        if media_path_cache.supports("smembers"):
            # Prefer Redis SET operations (smembers)
            cache_keys = media_path_cache.smembers(reverse_key)
        else:
            # Fallback for non-Redis backends
            cache_keys = media_path_cache.get(reverse_key, set())
            if not isinstance(cache_keys, set):
                cache_keys = set()

        if cache_keys:
            # Delete all forward mapping cache keys
            deleted_count = 0
            for cache_key in cache_keys:
                media_path_cache.delete(cache_key)
                deleted_count += 1

            # Delete the reverse mapping itself
            media_path_cache.delete(reverse_key)

            logger.info(f"Invalidated {deleted_count} cache entries for media {media_id}")
            return deleted_count
        else:
            logger.debug(f"No cached paths found for media {media_id}")
            return 0

    except Exception as e:
        logger.error(f"Failed to invalidate media path cache for media {media_id}: {e}")
        return 0


class SecureMediaView(View):
    """
    Securely serves media files, handling authentication and authorization
    for different visibility levels (public, unlisted, restricted, private).

    It uses Nginx's X-Accel-Redirect for efficient file delivery in production.
    Implements Redis caching for user permission checks to improve performance.
    """

    # Path traversal protection. Stored names never hold a percent-encoded dot, slash or backslash.
    INVALID_PATH_PATTERNS = re.compile(r"\\|[\x00-\x1f\x7f]|%(?:2e|2f|5c)", re.IGNORECASE)

    CONTENT_TYPES = {
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".avi": "video/x-msvideo",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".gif": "image/gif",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".pdf": "application/pdf",
        ".vtt": "text/vtt",
        ".m3u8": "application/vnd.apple.mpegurl",
        ".ts": "video/mp2t",
    }

    def get(self, request, file_path: str):
        """Handle GET requests for secure media files."""
        return self._handle_request(request, file_path)

    def head(self, request, file_path: str):
        """Handle HEAD requests for secure media files."""
        return self._handle_request(request, file_path, head_request=True)

    def _handle_request(self, request, file_path: str, head_request: bool = False):
        """Handle both GET and HEAD requests for secure media files."""
        # Django has already decoded the path once
        logger.debug(f"Secure media request for: {file_path}")

        if not self._is_valid_file_path(file_path):
            logger.warning(f"Invalid file path detected: {file_path}")
            raise Http404("Invalid file path")

        # A profile card is served only while its member's account exists, so a card left behind is not.
        if file_path.startswith("profile_cards/"):
            from users.share_card import card_owner_exists

            if not card_owner_exists(file_path):
                raise Http404("Profile card not found")

        # Check if it's a public file that bypasses media permissions
        if self._is_public_media_file(file_path):
            logger.debug(f"Serving public media file: {file_path}")
            response = self._serve_file(file_path, head_request)
            response["Cache-Control"] = OPEN_FILE_CACHE_CONTROL
            return response

        is_film = file_path.startswith(FILM_PATHS) and not file_path.lower().endswith(IMAGE_EXTENSIONS)
        if is_film and comes_from_another_site(request):
            return HttpResponseForbidden(
                b"Films play only on this site and in its embeds", headers={"Cache-Control": LIMITED_FILE_CACHE_CONTROL}
            )

        # Every other file must belong to a media item that the viewer may see
        media = self._get_media_from_path_cached(file_path)
        if not media:
            logger.warning(f"Media not found for path: {file_path}")
            raise Http404("Media not found")

        logger.debug(f"Found media: {media.friendly_token} (state: {media.state})")

        if not self._check_access_permission(request, media) or not user_can_get_file(request.user, media, file_path):
            logger.warning(f"Access denied for media: {media.friendly_token} (user: {request.user})")
            resp = HttpResponseForbidden("Access denied")
            # Prevent browsers from caching a forbidden response
            resp["Cache-Control"] = LIMITED_FILE_CACHE_CONTROL
            return resp

        # Server-side manifest rewriting for restricted HLS content.
        # Use the validated token so that an invalid query-string token
        # can never be injected into rewritten manifest URIs.
        if media.state == "restricted" and file_path.endswith(".m3u8"):
            valid_token = get_valid_restricted_token(request, media)
            return self._serve_rewritten_manifest(request, file_path, token=valid_token, head_request=head_request)

        response = self._serve_file(file_path, head_request)
        # A file that the download setting may hold back from the next viewer is not open either
        is_open = media.state in ("public", "unlisted") and (
            media.allow_download or not has_download_setting(media, file_path)
        )
        response["Cache-Control"] = OPEN_FILE_CACHE_CONTROL if is_open else LIMITED_FILE_CACHE_CONTROL

        # Add Referrer-Policy for restricted media
        if media.state == "restricted":
            response["Referrer-Policy"] = "same-origin"

        return response

    def _is_valid_file_path(self, file_path: str) -> bool:
        """Accept only a canonical path under a directory that this view serves."""
        if self.INVALID_PATH_PATTERNS.search(file_path):
            return False

        # These segments give a second address to a file. Two dots inside a name are fine.
        if any(segment in ("", ".", "..") for segment in file_path.split("/")):
            return False

        return self._is_public_media_file(file_path) or file_path.startswith(("hls/", "encoded/", "original/"))

    def _get_media_from_path_cached(self, file_path: str) -> Media | None:
        """
        Get media from file path, trying the media item cached for that path first.

        The cache is only a hint. The cached item must still own the exact path, so a
        file that was removed or moved to another item follows the stored rows at once.
        """
        cached_media_id = get_cached_media_id(file_path)
        if cached_media_id:
            media = self._get_media_from_path(file_path, media_id=cached_media_id)
            if media:
                return media
            media_path_cache.delete(get_media_path_cache_key(file_path))

        media = self._get_media_from_path(file_path)
        if media:
            set_cached_media_id(file_path, media.id)

        return media

    def _get_media_from_path(self, file_path: str, media_id: int | None = None) -> Media | None:
        """
        Return the media item whose stored file is exactly this path, or None.

        Matching the whole path, not the filename, means that a request can only be
        authorized against the media item that owns the bytes it asks for.
        With media_id, only that item is considered, which keeps the lookup on an index.
        """
        media_items = Media.objects.select_related("user")
        subtitles = Subtitle.objects.select_related("media", "media__user")  # pyright: ignore[reportAttributeAccessIssue]
        encodings = Encoding.objects.select_related("media", "media__user")  # pyright: ignore[reportAttributeAccessIssue]
        if media_id is not None:
            media_items = media_items.filter(id=media_id)
            subtitles = subtitles.filter(media_id=media_id)
            encodings = encodings.filter(media_id=media_id)

        # Older rows store absolute paths
        stored_paths = [file_path, os.path.join(settings.MEDIA_ROOT, file_path)]

        if file_path.startswith("original/user/"):
            return media_items.filter(media_file__in=stored_paths).order_by("id").first()

        if file_path.startswith("original/thumbnails/user/"):
            image_fields = ("thumbnail", "poster", "uploaded_thumbnail", "uploaded_poster", "sprites")
            in_any_image_field = Q(*((f"{field}__in", stored_paths) for field in image_fields), _connector=Q.OR)
            return media_items.filter(in_any_image_field).order_by("id").first()

        if file_path.startswith("original/subtitles/user/"):
            subtitle = subtitles.filter(subtitle_file__in=stored_paths).order_by("id").first()
            return subtitle.media if subtitle else None

        if file_path.startswith("encoded/"):
            # filename is indexed and media_file is not. Rows not yet backfilled have an empty filename.
            by_filename = Q(filename=os.path.basename(file_path)) | Q(filename="")
            encoding = encodings.filter(by_filename, media_file__in=stored_paths).order_by("id").first()
            return encoding.media if encoding else None

        # HLS output has no row per file: everything under hls/{uid}/ belongs to that media item
        hls_file = re.fullmatch(r"hls/([0-9a-f]{32})/.+", file_path)
        if hls_file:
            return media_items.filter(uid=hls_file[1]).first()

        return None

    def _is_public_media_file(self, file_path: str) -> bool:
        """
        Check if a media file is considered public based on its path.
        Public files are those in specific allowed directories.

        Note: Media-associated files (thumbnails, preview GIFs) are NOT public
        and require authorization checks for private/restricted media.
        """
        return file_path.startswith(tuple(PUBLIC_MEDIA_PATHS))

    def _check_access_permission(self, request, media: Media) -> bool:
        """Delegate to module-level function."""
        return check_media_access_permission(request, media)

    def _serve_rewritten_manifest(
        self, request, file_path: str, *, token: str | None = None, head_request: bool = False
    ) -> HttpResponse:
        """Read an .m3u8 manifest, inject ?token= into all URIs, return directly.

        This replaces X-Accel-Redirect for restricted HLS manifests so that
        Safari/iOS native HLS, Chrome 141+, and future mobile apps all
        receive authenticated segment URLs in the manifest itself.
        """
        from files.token_utils import rewrite_m3u8

        if not token:
            logger.warning("_serve_rewritten_manifest called without a valid token; manifest will lack token injection")

        safe_path = os.path.normpath(os.path.join(settings.MEDIA_ROOT, file_path))
        media_root = os.path.normpath(settings.MEDIA_ROOT)
        if not media_root.endswith(os.sep):
            media_root = media_root + os.sep
        if not safe_path.startswith(media_root):
            raise Http404("Invalid file path")

        try:
            with open(safe_path, encoding="utf-8") as f:
                content = f.read()
        except FileNotFoundError:
            raise Http404("Manifest not found")

        if token:
            content = rewrite_m3u8(content, token)

        if head_request:
            response = HttpResponse(content_type="application/vnd.apple.mpegurl")
            response["Content-Length"] = len(content.encode("utf-8"))
        else:
            response = HttpResponse(content, content_type="application/vnd.apple.mpegurl")
        response["Cache-Control"] = LIMITED_FILE_CACHE_CONTROL
        response["Referrer-Policy"] = "same-origin"
        return response

    def _serve_file(self, file_path: str, head_request: bool = False) -> HttpResponse:
        """Serve file using X-Accel-Redirect (production) or Django (development)."""
        if getattr(settings, "USE_X_ACCEL_REDIRECT", True):
            return self._serve_file_via_xaccel(file_path, head_request)
        return self._serve_file_direct_django(file_path, head_request)

    def _get_content_type_and_headers(self, file_path: str) -> tuple:
        """Get content type and appropriate security headers for the file."""
        file_ext = os.path.splitext(file_path)[1].lower()
        content_type = self.CONTENT_TYPES.get(file_ext)
        is_video_like = (
            content_type and content_type.startswith("video/")
        ) or content_type == "application/vnd.apple.mpegurl"
        # Choose appropriate security headers based on content type
        if is_video_like:
            headers = VIDEO_SECURITY_HEADERS
        elif content_type and content_type.startswith("image/"):
            headers = IMAGE_SECURITY_HEADERS
        else:
            headers = SECURITY_HEADERS

        return content_type, headers

    def _serve_file_via_xaccel(self, file_path: str, head_request: bool = False) -> HttpResponse:
        """Serve file using Nginx's X-Accel-Redirect header."""
        if file_path.startswith("original/"):
            unencoded = f"/internal/media/original/{file_path[len('original/') :]}"
        else:
            unencoded = f"/internal/media/{file_path}"
        # Ensure header value is a valid URI (encode spaces/non-ASCII, keep slashes)
        internal_path = quote(unencoded, safe="/:")

        response = HttpResponse()

        # For HEAD requests, we still set the X-Accel-Redirect header
        # but Nginx will not include the body in the response
        response["X-Accel-Redirect"] = internal_path

        content_type, security_headers = self._get_content_type_and_headers(file_path)

        if content_type:
            response["Content-Type"] = content_type
        else:
            response["Content-Type"] = "application/octet-stream"

        if content_type and content_type.startswith("video/"):
            response["X-Accel-Buffering"] = "no"
        else:
            response["X-Accel-Buffering"] = "yes"

        # Add security headers
        for header, value in security_headers.items():
            response[header] = value

        response["Content-Disposition"] = "inline"

        return response

    def _serve_file_direct_django(self, file_path: str, head_request: bool = False) -> HttpResponse:
        """Serve file directly through Django (for development)."""
        # Normalize the path to resolve any '..' or '.' components (no filesystem access).
        # _is_valid_file_path already blocks '..' segments, but normpath provides defense-in-depth.
        safe_path = os.path.normpath(os.path.join(settings.MEDIA_ROOT, file_path))
        media_root = os.path.normpath(settings.MEDIA_ROOT)
        if not media_root.endswith(os.sep):
            media_root = media_root + os.sep

        # Verify the normalized path stays within MEDIA_ROOT
        if not safe_path.startswith(media_root):
            logger.warning(f"Path traversal attempt blocked: {file_path}")
            raise Http404("Invalid file path")

        logger.debug(f"Attempting to serve file directly: {safe_path}")

        if not os.path.isfile(safe_path):
            logger.warning(f"File not found at: {safe_path}")
            raise Http404("File not found")

        content_type, security_headers = self._get_content_type_and_headers(file_path)
        if not content_type:
            content_type, _ = mimetypes.guess_type(safe_path)
            content_type = content_type or "application/octet-stream"

        logger.debug(f"Serving file with content-type: {content_type}")

        try:
            if head_request:
                # For HEAD requests, return response with headers but no body
                response = HttpResponse(content_type=content_type)
                # Set Content-Length header for HEAD requests
                try:
                    file_size = os.path.getsize(safe_path)
                    response["Content-Length"] = str(file_size)
                except OSError:
                    # If we can't get file size, don't set Content-Length
                    pass
            else:
                # For GET requests, return the file content
                response = FileResponse(open(safe_path, "rb"), content_type=content_type)

            response["Content-Disposition"] = "inline"

            # Add security headers
            for header, value in security_headers.items():
                response[header] = value

            return response
        except OSError as e:
            logger.error(f"Error reading file {safe_path}: {e}")
            raise Http404("File could not be read") from e


# Browsers ignore X-Frame-Options: DENY once an enforced frame-ancestors is present.
@csp_replace({"frame-ancestors": [NONE]})
@require_http_methods(["GET", "HEAD"])
def secure_media_file(request, file_path: str) -> HttpResponse:
    """Function-based view wrapper for SecureMediaView."""
    return SecureMediaView.as_view()(request, file_path=file_path)
