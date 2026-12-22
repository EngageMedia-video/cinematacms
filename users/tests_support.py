"""Shared setup for the users test modules."""

import tempfile
from pathlib import Path
from typing import Any

from django.test import TestCase, override_settings

PASSWORD = "a-long-enough-password-1"


class UsersTestCase(TestCase):
    # Without Django type stubs, the checker reads the test client's responses as requests.
    client: Any


class ProfileMediaRootTestCase(UsersTestCase):
    """UserForm.clean_logo reads the default logo, which a deployment ships, so each test gets one."""

    def setUp(self):
        super().setUp()
        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        settings_override = override_settings(MEDIA_ROOT=media_root.name)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.media_root = Path(media_root.name)
        default_logo = self.media_root / "userlogos/user.jpg"
        default_logo.parent.mkdir(parents=True)
        default_logo.write_bytes(b"logo")
