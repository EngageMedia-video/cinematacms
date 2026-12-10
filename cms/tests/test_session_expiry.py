import time

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

SESSION_AGE = 2


@override_settings(SESSION_COOKIE_AGE=SESSION_AGE)
class SessionExpiryTests(TestCase):
    """A session ends after SESSION_COOKIE_AGE seconds without a request, not that long after login."""

    def setUp(self):
        get_user_model().objects.create_user(username="viewer", email="viewer@example.org", password="viewer-password")
        self.client.post("/accounts/login/", {"login": "viewer", "password": "viewer-password"})
        self.assertTrue(self.is_signed_in())

    def is_signed_in(self):
        return self.client.get("/").wsgi_request.user.is_authenticated

    def test_a_session_in_use_outlives_its_age_counted_from_login(self):
        time.sleep(SESSION_AGE * 0.75)
        self.assertTrue(self.is_signed_in())
        time.sleep(SESSION_AGE * 0.75)

        self.assertTrue(self.is_signed_in())

    def test_a_session_left_idle_for_its_age_ends(self):
        time.sleep(SESSION_AGE * 1.25)

        self.assertFalse(self.is_signed_in())
