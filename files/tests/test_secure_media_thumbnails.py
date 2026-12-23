"""
Tests for secure media thumbnail and preview GIF authorization.

These tests verify that thumbnails and preview GIFs for private/restricted
media are protected by the same authorization checks as video files.
"""

from django.test import SimpleTestCase, TestCase

from files.secure_media_views import (
    PUBLIC_MEDIA_PATHS,
    SecureMediaView,
)


class SecureMediaViewPathTests(SimpleTestCase):
    """Tests for path validation and classification in SecureMediaView."""

    def setUp(self):
        self.view = SecureMediaView()

    def test_public_media_paths_excludes_thumbnails(self):
        """Verify 'thumbnails/' is not in PUBLIC_MEDIA_PATHS."""
        self.assertNotIn("thumbnails/", PUBLIC_MEDIA_PATHS)

    def test_is_public_media_file_rejects_user_thumbnails(self):
        """Thumbnails in user directories should NOT be public."""
        paths = [
            "original/thumbnails/user/admin/test.jpg",
            "original/thumbnails/user/testuser/image_abc123.jpg",
        ]
        for path in paths:
            self.assertFalse(self.view._is_public_media_file(path), f"Path {path} should NOT be public")

    def test_is_public_media_file_allows_category_thumbnails(self):
        """Category thumbnails should be public."""
        paths = [
            "original/categories/abc123.jpg",
            "original/categories/category_thumb.png",
        ]
        for path in paths:
            self.assertTrue(self.view._is_public_media_file(path), f"Path {path} SHOULD be public")

    def test_is_public_media_file_allows_topic_thumbnails(self):
        """Topic thumbnails should be public."""
        paths = [
            "original/topics/abc123.jpg",
            "original/topics/topic_thumb.png",
        ]
        for path in paths:
            self.assertTrue(self.view._is_public_media_file(path), f"Path {path} SHOULD be public")

    def test_is_public_media_file_allows_user_logos(self):
        """User logos should be public."""
        paths = [
            "original/userlogos/admin/logo.jpg",
            "userlogos/logo.jpg",
        ]
        for path in paths:
            self.assertTrue(self.view._is_public_media_file(path), f"Path {path} SHOULD be public")

    def test_is_valid_file_path_allows_thumbnail_paths(self):
        """Thumbnail paths should be valid file paths."""
        paths = [
            "original/thumbnails/user/admin/test.jpg",
            "original/thumbnails/user/testuser/image.png",
        ]
        for path in paths:
            self.assertTrue(self.view._is_valid_file_path(path), f"Path {path} should be valid")

    def test_is_valid_file_path_allows_encoded_gif_paths(self):
        """Encoded GIF paths should be valid file paths."""
        paths = [
            "encoded/22/admin/preview.gif",
            "encoded/5/testuser/animated.gif",
        ]
        for path in paths:
            self.assertTrue(self.view._is_valid_file_path(path), f"Path {path} should be valid")


class SecureMediaViewGetMediaFromPathTests(TestCase):
    """Tests for _get_media_from_path with thumbnail paths.

    NOTE: These tests require database access. Run with:
        make docker-up  # Start PostgreSQL
        python manage.py test files.tests.test_secure_media_thumbnails.SecureMediaViewGetMediaFromPathTests
    """

    databases = ["default"]

    def setUp(self):
        self.view = SecureMediaView()

    def test_get_media_from_thumbnail_path_returns_none_when_no_media(self):
        """When no media matches the thumbnail path, return None."""
        media = self.view._get_media_from_path("original/thumbnails/user/testuser/nonexistent.jpg")
        self.assertIsNone(media)

    def test_get_media_from_encoded_gif_path_returns_none_when_no_encoding(self):
        """When no encoding matches the GIF path, return None."""
        media = self.view._get_media_from_path("encoded/22/testuser/nonexistent.gif")
        self.assertIsNone(media)
