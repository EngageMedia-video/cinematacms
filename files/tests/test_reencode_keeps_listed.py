"""Re-encoding a Listed film keeps it Listed while the new encode runs (#1146)."""

import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import DatabaseError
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

    def _reencode_with_failing_final_save(self, before_error):
        """Run the new encode with a final save that calls before_error(save) and then raises."""
        save = Encoding.save

        def failing_save(encoding, **kwargs):
            if "media_file" not in (kwargs.get("update_fields") or ()):
                return save(encoding, **kwargs)
            before_error(lambda: save(encoding, **kwargs))
            raise DatabaseError("connection lost")

        with (
            patch.object(Encoding, "save", autospec=True, side_effect=failing_save),
            patch("files.tasks.encoding.observe_media_pipeline") as observe,
        ):
            try:
                result = self._reencode({"is_video": True})[0]
            except DatabaseError as error:
                result = error
        return result, [call.args[2] for call in observe.call_args_list]

    def _stored_files(self):
        root = Path(settings.MEDIA_ROOT)
        return {path.read_bytes() for path in root.rglob("*") if path.is_file()}

    def test_an_encode_whose_final_save_fails_is_reported_as_failed(self):
        self._arrange("failed_save_owner")

        result, outcomes = self._reencode_with_failing_final_save(lambda save: None)

        self.assertIsInstance(result, DatabaseError)
        self.assertEqual(outcomes, ["fail"])
        self.assertEqual(self._stored_files(), {b"original", b"previous rendition"})
        self.assertTrue(self.media.encodings.filter(pk=self.previous.pk).exists())

    def test_an_encode_deleted_before_its_final_save_leaves_no_file(self):
        self._arrange("deleted_row_owner")

        result, outcomes = self._reencode_with_failing_final_save(
            lambda save: self.media.encodings.filter(pk=self.new.pk).delete()
        )

        self.assertIs(result, False)
        self.assertEqual(outcomes, ["fail"])
        self.assertEqual(self._stored_files(), {b"original", b"previous rendition"})

    def test_an_error_after_the_final_save_keeps_the_new_rendition(self):
        self._arrange("late_error_owner")

        result, outcomes = self._reencode_with_failing_final_save(lambda save: save())

        self.assertIs(result, True)
        self.assertEqual(outcomes, ["success"])
        self.assertEqual(
            [(encoding.pk, encoding.status) for encoding in self.media.encodings.filter(profile=self.profile)],
            [(self.new.pk, "success")],
        )
        self.assertIn(b"new rendition", self._stored_files())

    def test_an_error_after_the_final_save_keeps_the_file_of_a_replacement_row(self):
        self._arrange("replacement_row_owner")
        self.media.encodings.filter(pk=self.new.pk).delete()  # encode_media then creates a row with a new id

        result, outcomes = self._reencode_with_failing_final_save(lambda save: save())

        self.assertIs(result, True)
        self.assertEqual(outcomes, ["success"])
        stored = self.media.encodings.get(profile=self.profile)
        self.assertNotEqual(stored.pk, self.new.pk)
        self.assertEqual(Path(stored.media_file.path).read_bytes(), b"new rendition")

    def test_a_replacement_row_whose_final_save_fails_is_reported_as_failed(self):
        self._arrange("replacement_failed_owner")
        self.media.encodings.filter(pk=self.new.pk).delete()

        result, outcomes = self._reencode_with_failing_final_save(lambda save: None)

        self.assertIsInstance(result, DatabaseError)
        self.assertEqual(outcomes, ["fail"])

    def test_a_save_accepts_an_iterator_of_field_names(self):
        self._arrange("iterator_owner")
        self.previous.progress = 40  # pyright: ignore[reportAttributeAccessIssue]
        self.previous.logs = "stored"  # pyright: ignore[reportAttributeAccessIssue]

        self.previous.save(update_fields=iter(["progress", "media_file", "logs"]))

        self.previous.refresh_from_db()
        self.assertEqual((self.previous.progress, self.previous.logs), (40, "stored"))
