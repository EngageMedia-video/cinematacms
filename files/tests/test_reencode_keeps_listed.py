"""Re-encoding a Listed film keeps it Listed while the new encode runs (#1146)."""

import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.test import TestCase, override_settings

from files.models import EncodeProfile, Encoding, Media
from files.tasks import encode_media
from files.tests.helpers import create_test_media, create_test_user

REENCODE_CASES = [
    ("the new encode succeeds", {"is_video": True}, True),
    ("the new encode produces no video", {}, False),
]


def ffmpeg_commands(*args, output_filename, **kwargs):
    return [["ffmpeg", output_filename]]


class ReencodeKeepsListedTests(TestCase):
    def setUp(self):
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        override = override_settings(MEDIA_ROOT=tmpdir.name, TEMP_DIRECTORY=tmpdir.name)
        override.enable()
        self.addCleanup(override.disable)

    def _arrange(self, owner_name):
        """Store a Listed film with a playable rendition and queue a new encode of the same profile."""
        self.media = create_test_media(create_test_user(username=owner_name))
        stored_name = Media._meta.get_field("media_file").storage.save("original.mp4", ContentFile(b"original"))
        Media.objects.filter(pk=self.media.pk).update(media_file=stored_name)
        self.media.refresh_from_db()
        self.profile, _ = EncodeProfile.objects.get_or_create(
            name="720p", defaults={"extension": "mp4", "codec": "h264", "resolution": 720}
        )

        self.previous = Encoding(media=self.media, profile=self.profile, status="success", progress=100)
        self.previous.media_file.save("previous.mp4", ContentFile(b"previous rendition"), save=False)
        with (
            patch.object(Media, "post_encode_actions"),
            patch("files.models.encoding._schedule_storage_usage_refresh_for_media"),
        ):
            self.previous.save()
            self.new = Encoding.objects.create(media=self.media, profile=self.profile, status="pending")

    def _reencode(self, media_info):
        while_running = {}

        def encode(command):
            while_running["listed"] = Media.objects.listed().filter(pk=self.media.pk).exists()
            while_running["previous kept"] = Encoding.objects.filter(pk=self.previous.pk).exists()
            with open(command[-1], "wb") as output_file:
                output_file.write(b"new rendition")
            yield ""

        backend = SimpleNamespace(encode=encode, terminate_process=lambda: None)
        with (
            patch("files.tasks.encoding.produce_ffmpeg_commands", side_effect=ffmpeg_commands),
            patch("files.tasks.encoding.FFmpegBackend", return_value=backend),
            patch("files.tasks.encoding.media_file_info", return_value=media_info),
            patch("files.tasks.create_hls"),
            patch("files.models.encoding._schedule_storage_usage_refresh_for_media"),
        ):
            succeeded = encode_media.run(self.media.friendly_token, self.profile.id, self.new.id, "url")
        return succeeded, while_running

    def test_media_stays_listed_while_and_after_it_is_reencoded(self):
        for index, (label, media_info, expected_success) in enumerate(REENCODE_CASES):
            with self.subTest(label):
                self._arrange(f"reencode_owner_{index}")

                succeeded, while_running = self._reencode(media_info)

                self.assertIs(succeeded, expected_success)
                self.assertEqual(while_running, {"listed": True, "previous kept": True})
                self.assertTrue(Media.objects.listed().filter(pk=self.media.pk).exists())
                remaining = set(
                    Encoding.objects.filter(media=self.media, profile=self.profile).values_list("pk", "status")
                )
                if expected_success:
                    self.assertEqual(remaining, {(self.new.pk, "success")})
                else:
                    self.assertEqual(remaining, {(self.previous.pk, "success"), (self.new.pk, "fail")})
