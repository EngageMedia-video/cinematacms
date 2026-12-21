"""The page editor's image upload is open only to people who can edit pages."""

import io
import shutil
import tempfile

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from files.models import TinyMCEMedia
from users.models import User

UPLOAD_URL = "/tinymce/upload/"


def png_file(name="photo.png"):
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


class TinyMCEUploadAccessTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media_root = tempfile.mkdtemp()
        cls.media_override = override_settings(MEDIA_ROOT=cls.media_root)
        cls.media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls.media_override.disable()
        shutil.rmtree(cls.media_root, ignore_errors=True)
        super().tearDownClass()

    def editor(self):
        user = User.objects.create_user(username="editor", email="editor@example.com", password="pw-editor-123")
        user.is_staff = True
        user.save()
        user.user_permissions.add(Permission.objects.get(codename="change_page", content_type__app_label="files"))
        self.client.force_login(user)
        return user

    def test_an_anonymous_visitor_cannot_upload(self):
        response = self.client.post(UPLOAD_URL, {"file": png_file()})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(TinyMCEMedia.objects.exists())

    def test_a_signed_in_member_without_page_access_cannot_upload(self):
        member = User.objects.create_user(username="member", email="member@example.com", password="pw-member-123")
        self.client.force_login(member)

        response = self.client.post(UPLOAD_URL, {"file": png_file()})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(TinyMCEMedia.objects.exists())

    def test_staff_without_the_page_permission_cannot_upload(self):
        staff = User.objects.create_user(username="staff", email="staff@example.com", password="pw-staff-123")
        staff.is_staff = True
        staff.save()
        self.client.force_login(staff)

        response = self.client.post(UPLOAD_URL, {"file": png_file()})

        self.assertEqual(response.status_code, 403)
        self.assertFalse(TinyMCEMedia.objects.exists())

    def test_a_page_editor_uploads_an_image(self):
        editor = self.editor()

        response = self.client.post(UPLOAD_URL, {"file": png_file()})

        self.assertEqual(response.status_code, 200)
        media = TinyMCEMedia.objects.get()
        self.assertEqual(media.user, editor)
        self.assertEqual(media.original_filename, "photo.png")
        self.assertEqual(response.json(), {"location": media.url})

    def test_a_file_that_is_not_an_image_is_rejected(self):
        self.editor()
        page = SimpleUploadedFile("photo.png", b"<script>alert(1)</script>", content_type="image/png")

        response = self.client.post(UPLOAD_URL, {"file": page})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(TinyMCEMedia.objects.exists())

    def test_an_svg_is_rejected(self):
        self.editor()
        svg = SimpleUploadedFile("logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')

        response = self.client.post(UPLOAD_URL, {"file": svg})

        self.assertEqual(response.status_code, 400)
        self.assertFalse(TinyMCEMedia.objects.exists())

    def test_get_is_not_allowed(self):
        self.editor()

        self.assertEqual(self.client.get(UPLOAD_URL).status_code, 405)

    def test_the_stored_name_takes_the_extension_of_the_image_format(self):
        self.editor()

        self.client.post(UPLOAD_URL, {"file": png_file("photo.html")})

        self.assertTrue(TinyMCEMedia.objects.get().file.name.endswith(".png"))
