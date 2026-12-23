"""
Custom middleware for CinemataCMS
"""

import contextlib
import json
import os
import time

from django.conf import settings
from django.utils.deprecation import MiddlewareMixin
from django.utils.http import http_date

from .cache_telemetry import owned_cache

maintenance_cache = owned_cache.bind("maintenance_timing")
session_cache = owned_cache.bind("session")


class MaintenanceTimingMiddleware(MiddlewareMixin):
    """
    Middleware to track when maintenance mode was activated
    and calculate remaining time.

    Uses Django's cache backend for atomic operations to prevent race conditions.
    Falls back to file storage if cache is unavailable.
    """

    CACHE_KEY = "maintenance_mode_start_time"
    CACHE_TIMEOUT = 86400  # 24 hours (longer than any reasonable maintenance)
    TIMING_FILE = os.path.join(settings.BASE_DIR, "cms", "maintenance_timing.json")

    def process_request(self, request):
        """Process the request to add maintenance timing info."""
        # Check if maintenance mode is enabled
        maintenance_mode = getattr(settings, "MAINTENANCE_MODE", False)

        if maintenance_mode:
            # Get the retry after duration in seconds
            retry_after = getattr(settings, "MAINTENANCE_MODE_RETRY_AFTER", 3600)

            # Get or set the start time atomically
            start_time = self._get_or_set_start_time()

            # Calculate elapsed and remaining time
            elapsed = time.time() - start_time
            remaining = max(0, retry_after - elapsed)

            # Check if maintenance has been extended beyond initial estimate
            is_extended = elapsed > retry_after

            # Calculate extension time if maintenance is extended
            extension_time = max(0, elapsed - retry_after) if is_extended else 0

            # Add to request for use in templates
            request.maintenance_remaining = int(remaining)
            request.maintenance_total_duration = retry_after
            request.maintenance_is_extended = is_extended
            request.maintenance_extension_time = int(extension_time)
            request.maintenance_elapsed_time = int(elapsed)
        else:
            # Not in maintenance mode, clean up
            self._clear_timing()
            request.maintenance_remaining = 0
            request.maintenance_total_duration = 0
            request.maintenance_is_extended = False
            request.maintenance_extension_time = 0
            request.maintenance_elapsed_time = 0

    def _get_or_set_start_time(self):
        """
        Get or atomically set the maintenance mode start time.
        Uses cache for atomic operations, falls back to file if needed.
        """
        # Try to get from cache first
        start_time = maintenance_cache.get(self.CACHE_KEY)

        if start_time is not None:
            return start_time

        # Not in cache, try to set it atomically
        current_time = time.time()

        # cache.add() is atomic - returns True only if key didn't exist
        if maintenance_cache.add(self.CACHE_KEY, current_time, self.CACHE_TIMEOUT):
            # We successfully set it, also save to file as backup
            self._save_to_file(current_time)
            return current_time

        # Another request beat us to it, get the value they set
        start_time = maintenance_cache.get(self.CACHE_KEY)
        if start_time is not None:
            return start_time

        # Cache might be unavailable, fall back to file
        return self._get_or_set_from_file()

    def _get_or_set_from_file(self):
        """
        Fallback method using file storage with basic locking.
        Uses a lock file to prevent concurrent writes.
        """
        lock_file = self.TIMING_FILE + ".lock"
        max_wait = 5  # Maximum seconds to wait for lock
        wait_interval = 0.01  # 10ms between checks

        start_wait = time.time()

        # Simple spin lock with timeout
        while os.path.exists(lock_file):
            if time.time() - start_wait > max_wait:
                # Lock held too long, break it
                with contextlib.suppress(OSError):
                    os.remove(lock_file)
                break
            time.sleep(wait_interval)

        try:
            # Create lock file
            with open(lock_file, "w") as f:
                f.write(str(os.getpid()))

            # Re-check if timing file exists now that we have the lock
            if os.path.exists(self.TIMING_FILE):
                try:
                    with open(self.TIMING_FILE) as f:
                        data = json.load(f)
                        start_time = data.get("start_time")
                        if start_time is not None:
                            # Also populate cache for next time
                            maintenance_cache.set(self.CACHE_KEY, start_time, self.CACHE_TIMEOUT)
                            return start_time
                except OSError, json.JSONDecodeError:
                    pass

            # Still no valid time, create it
            current_time = time.time()
            self._save_to_file(current_time)

            # Also try to populate cache
            maintenance_cache.set(self.CACHE_KEY, current_time, self.CACHE_TIMEOUT)

            return current_time

        finally:
            # Always clean up lock file
            with contextlib.suppress(OSError):
                os.remove(lock_file)

    def _save_to_file(self, start_time):
        """Save the start time to file as backup."""
        try:
            os.makedirs(os.path.dirname(self.TIMING_FILE), exist_ok=True)
            with open(self.TIMING_FILE, "w") as f:
                json.dump({"start_time": start_time}, f)
        except OSError:
            pass  # Fail silently if we can't write the file

    def _clear_timing(self):
        """Clear the timing data when maintenance mode is disabled."""
        # Clear from cache
        maintenance_cache.delete(self.CACHE_KEY)

        # Clear file
        if os.path.exists(self.TIMING_FILE):
            with contextlib.suppress(OSError):
                os.remove(self.TIMING_FILE)

        # Clean up any stale lock file
        lock_file = self.TIMING_FILE + ".lock"
        if os.path.exists(lock_file):
            with contextlib.suppress(OSError):
                os.remove(lock_file)


def for_shared_caches(response):
    return "public" in response.get("Cache-Control", "")


class SharedCacheCookieMiddleware:
    """Drop every cookie from a response that a shared cache may store, so no visitor gets another's cookie.

    It wraps the session and CSRF middleware, which set cookies after the view has answered.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if for_shared_caches(response):
            response.cookies.clear()
        return response


class SessionRefreshMiddleware:
    """Restart a signed-in session's age, so it ends that long after the user's last request, not after login.

    It renews the cache entry's expiry and the cookie but never saves the session, so it cannot overwrite
    what a concurrent request saved. It renews once an eighth of the age has passed since the last renewal.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        session = request.session
        if session.modified or not session.session_key or not request.user.is_authenticated:
            return response
        # The cookie would be dropped, so leave the renewal to the next request
        if for_shared_caches(response):
            return response
        age = settings.SESSION_COOKIE_AGE
        remaining = session_cache.ttl(session.cache_key)
        if remaining is None or remaining > age * 7 / 8 or not session_cache.expire(session.cache_key, age):
            return response
        if not session.get_expire_at_browser_close():
            response.set_cookie(
                settings.SESSION_COOKIE_NAME,
                session.session_key,
                max_age=age,
                expires=http_date(time.time() + age),
                domain=settings.SESSION_COOKIE_DOMAIN,
                path=settings.SESSION_COOKIE_PATH,
                secure=settings.SESSION_COOKIE_SECURE,
                httponly=settings.SESSION_COOKIE_HTTPONLY,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
        return response
