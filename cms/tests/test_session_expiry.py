import time

from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import cache
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import include, path

SESSION_AGE = 8 * 60 * 60


def save_from_a_concurrent_request(request):
    """Load the session, then let another request save it before this one finishes, as an upload does."""
    assert request.user.is_authenticated
    concurrent = SessionStore(request.session.session_key)
    concurrent["pending_upload"] = "replacement.mp4"
    concurrent.save()
    return HttpResponse()


def answer_for_shared_caches(request):
    assert request.user.is_authenticated
    return HttpResponse(headers={"Cache-Control": "public, max-age=60"})


urlpatterns = [
    path("concurrent/", save_from_a_concurrent_request),
    path("shared/", answer_for_shared_caches),
    path("", include("cms.urls")),
]


@override_settings(SESSION_COOKIE_AGE=SESSION_AGE, ROOT_URLCONF=__name__)
class SessionExpiryTests(TestCase):
    """A signed-in request restarts the session age, so a session ends after a stretch without requests, not after login."""

    def setUp(self):
        get_user_model().objects.create_user(username="viewer", email="viewer@example.org", password="viewer-password")
        self.client.post("/accounts/login/", {"login": "viewer", "password": "viewer-password"})
        self.session_key = self.client.cookies["sessionid"].value
        self.assertTrue(self.client.get("/").wsgi_request.user.is_authenticated)

    def age_session_to(self, seconds_left):
        cache.expire(SessionStore(self.session_key).cache_key, seconds_left)

    def test_a_request_late_in_a_session_restarts_its_age(self):
        self.age_session_to(60)

        response = self.client.get("/")

        self.assertGreater(cache.ttl(SessionStore(self.session_key).cache_key), SESSION_AGE - 60)
        self.assertEqual(response.cookies["sessionid"]["max-age"], SESSION_AGE)
        self.assertEqual(response.cookies["sessionid"].value, self.session_key)

    def test_a_shorter_configured_age_applies_to_sessions_from_before_the_change(self):
        self.age_session_to(60)

        with override_settings(SESSION_COOKIE_AGE=3600):
            response = self.client.get("/")

        self.assertLessEqual(cache.ttl(SessionStore(self.session_key).cache_key), 3600)
        self.assertEqual(response.cookies["sessionid"]["max-age"], 3600)

    def test_restarting_the_age_keeps_what_a_concurrent_request_saved(self):
        self.age_session_to(60)

        self.client.get("/concurrent/")

        self.assertEqual(SessionStore(self.session_key).load().get("pending_upload"), "replacement.mp4")

    def test_a_response_for_shared_caches_carries_no_session_cookie(self):
        self.age_session_to(60)

        self.assertNotIn("sessionid", self.client.get("/shared/").cookies)  # pyright: ignore[reportAttributeAccessIssue]
        self.assertIn("sessionid", self.client.get("/").cookies)  # pyright: ignore[reportAttributeAccessIssue]

    def test_a_session_left_idle_for_its_age_ends(self):
        self.age_session_to(1)
        time.sleep(1.5)

        self.assertFalse(self.client.get("/").wsgi_request.user.is_authenticated)
