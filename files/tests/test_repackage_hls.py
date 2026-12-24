"""Tests for the command that repackages existing films as AES-128 HLS."""

import os
import subprocess
import tempfile
from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from files.models import EncodeProfile, Encoding, Media
from files.tests.helpers import create_test_media, create_test_user

KEY_TAG = "#EXT-X-KEY:METHOD=AES-128"


def fake_mp4hls(command, capture_output, timeout=None):
    """Stand in for mp4hls: a master playlist and one rendition, encrypted when the command asks for it."""
    options = dict(part.split("=", 1) for part in command if part.startswith("--"))
    rendition_dir = os.path.join(options["--output-dir"], "media-1")
    os.makedirs(rendition_dir)
    with open(os.path.join(options["--output-dir"], "master.m3u8"), "w", encoding="utf-8") as master:
        master.write("#EXTM3U\nmedia-1/stream.m3u8\n")
    with open(os.path.join(rendition_dir, "stream.m3u8"), "w", encoding="utf-8") as rendition:
        rendition.write("#EXTM3U\n")
        if "--encryption-key" in options:
            rendition.write(f'{KEY_TAG},URI="{options["--encryption-key-uri"]}"\n')
        rendition.write("segment-0.ts\n")
    return MagicMock(returncode=0)


class RepackageHlsCommandTests(TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        mp4hls_command = os.path.join(self.tmpdir.name, "mp4hls")
        with open(mp4hls_command, "w", encoding="utf-8") as command_file:
            command_file.write("#!/bin/sh\n")
        override = override_settings(
            MEDIA_ROOT=self.tmpdir.name,
            HLS_DIR=os.path.join(self.tmpdir.name, "hls"),
            MP4HLS_COMMAND=mp4hls_command,
            CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
        )
        override.enable()
        self.addCleanup(override.disable)
        cache.clear()

        self.user = create_test_user(username="repackage-owner")
        self.h264 = EncodeProfile.objects.create(name="repackage h264", extension="mp4", codec="h264", resolution=720)  # pyright: ignore[reportAttributeAccessIssue]

        runner = patch("files.tasks.hls.subprocess.run", side_effect=fake_mp4hls)
        self.mp4hls = runner.start()
        self.addCleanup(runner.stop)

    def make_film(self, **fields):
        """A film with one H.264 rendition and a clear stream on disk."""
        film = create_test_media(self.user, media_type="video", **fields)
        Encoding.objects.create(media=film, profile=self.h264, status="success", media_file="encoded/film.mp4")  # pyright: ignore[reportAttributeAccessIssue]
        stream = f"hls/{film.uid.hex}/old/master.m3u8"
        os.makedirs(os.path.dirname(os.path.join(self.tmpdir.name, stream)))
        with open(os.path.join(self.tmpdir.name, stream), "w", encoding="utf-8") as playlist:
            playlist.write("#EXTM3U\nsegment-0.ts\n")
        Media.objects.filter(pk=film.pk).update(hls_file=stream)
        film.refresh_from_db()
        self.mp4hls.reset_mock()  # storing a finished rendition packages the film once
        return film

    def run_command(self, *args):
        out = StringIO()
        call_command("repackage_hls", *args, stdout=out, stderr=out)
        return out.getvalue()

    def assert_encrypted(self, film):
        film = Media.objects.get(pk=film.pk)
        self.assertTrue(film.is_encrypted)
        with open(os.path.join(os.path.dirname(film.hls_file_path), "media-1", "stream.m3u8"), encoding="utf-8") as f:
            self.assertIn(KEY_TAG, f.read())
        key = self.client.get(reverse("api_get_media_key", kwargs={"friendly_token": film.friendly_token}))
        self.assertEqual(key.status_code, 200)  # pyright: ignore[reportAttributeAccessIssue]
        self.assertEqual(len(key.content), 16)  # pyright: ignore[reportAttributeAccessIssue]

    def test_apply_publishes_an_encrypted_stream_with_a_key_the_player_can_fetch(self):
        film = self.make_film()

        self.run_command("--apply")

        self.assert_encrypted(film)
        self.assertEqual(self.mp4hls.call_count, 1)

    def test_default_run_lists_films_and_changes_nothing(self):
        film = self.make_film()

        output = self.run_command()

        self.mp4hls.assert_not_called()
        self.assertIn(f"token={film.friendly_token} action=would_repackage", output)
        self.assertIn("films=1 repackaged=0 already_done=0 no_h264=0 failed=0 remaining=1 mode=dry_run", output)

    def test_second_run_skips_films_that_are_done(self):
        self.make_film()
        self.run_command("--apply")
        self.mp4hls.reset_mock()

        output = self.run_command("--apply")

        self.mp4hls.assert_not_called()
        self.assertIn("films=1 repackaged=0 already_done=1 no_h264=0 failed=0 remaining=0 mode=apply", output)

    def test_film_marked_encrypted_whose_stream_is_still_clear_is_repackaged(self):
        film = self.make_film()
        Media.objects.filter(pk=film.pk).update(is_encrypted=True, encryption_key="0123456789abcdef" * 2)

        self.run_command("--apply")

        self.assert_encrypted(film)
        self.assertEqual(self.mp4hls.call_count, 1)

    def test_film_with_an_encrypted_stream_but_the_setting_off_is_repackaged(self):
        film = self.make_film()
        self.run_command("--apply")
        Media.objects.filter(pk=film.pk).update(is_encrypted=False)

        self.run_command("--apply")

        self.assert_encrypted(film)

    def test_failed_film_keeps_its_stream_and_later_films_still_run(self):
        broken, healthy = self.make_film(), self.make_film()

        def fail_for_broken(command, **kwargs):
            if any(broken.uid.hex in part for part in command):
                return MagicMock(returncode=1, stderr=b"bad input")
            return fake_mp4hls(command, **kwargs)

        self.mp4hls.side_effect = fail_for_broken
        out = StringIO()

        with self.assertRaisesMessage(CommandError, "1 film was not repackaged"):  # pyright: ignore[reportOptionalContextManager]
            call_command("repackage_hls", "--apply", stdout=out, stderr=out)

        self.assert_encrypted(healthy)
        stored = Media.objects.get(pk=broken.pk)
        self.assertFalse(stored.is_encrypted)
        self.assertEqual(stored.encryption_key, "")
        self.assertEqual(stored.hls_file, broken.hls_file)
        self.assertTrue(os.path.exists(stored.hls_file_path))
        self.assertIn(f"[1/2] token={broken.friendly_token} action=repackage result=failed", out.getvalue())
        self.assertIn(f"[2/2] token={healthy.friendly_token} action=repackage result=succeeded", out.getvalue())
        self.assertIn("films=2 repackaged=1 already_done=0 no_h264=0 failed=1 remaining=0", out.getvalue())

    def test_film_without_an_h264_rendition_is_skipped(self):
        film = create_test_media(self.user, media_type="video")
        self.mp4hls.reset_mock()

        output = self.run_command("--apply")

        self.mp4hls.assert_not_called()
        self.assertFalse(Media.objects.get(pk=film.pk).is_encrypted)
        self.assertIn(f"token={film.friendly_token} action=skip reason=no_h264", output)
        self.assertIn("films=1 repackaged=0 already_done=0 no_h264=1 failed=0 remaining=0", output)

    def test_limit_stops_after_that_many_films_and_the_next_run_continues(self):
        first, second, third = self.make_film(), self.make_film(), self.make_film()

        output = self.run_command("--apply", "--limit", "2")

        self.assertIn("films=3 repackaged=2 already_done=0 no_h264=0 failed=0 remaining=1", output)
        self.assertFalse(Media.objects.get(pk=third.pk).is_encrypted)

        output = self.run_command("--apply", "--limit", "2")

        self.assertIn("films=3 repackaged=1 already_done=2 no_h264=0 failed=0 remaining=0", output)
        for film in (first, second, third):
            self.assert_encrypted(film)

    def test_token_selects_the_films_to_repackage(self):
        chosen, other = self.make_film(), self.make_film()

        output = self.run_command("--apply", "--token", chosen.friendly_token)

        self.assert_encrypted(chosen)
        self.assertFalse(Media.objects.get(pk=other.pk).is_encrypted)
        self.assertIn("films=1 repackaged=1", output)

    def test_unknown_token_is_refused_before_any_film_is_touched(self):
        film = self.make_film()

        with self.assertRaisesMessage(CommandError, "No film has the token nosuchfilm"):  # pyright: ignore[reportOptionalContextManager]
            self.run_command("--apply", "--token", film.friendly_token, "--token", "nosuchfilm")

        self.mp4hls.assert_not_called()

    def test_missing_mp4hls_stops_the_run_at_once(self):
        self.make_film()

        with (
            override_settings(MP4HLS_COMMAND="/nonexistent/mp4hls"),
            self.assertRaisesMessage(CommandError, "/nonexistent/mp4hls"),  # pyright: ignore[reportOptionalContextManager]
        ):
            self.run_command("--apply")

    def test_film_deleted_during_the_run_does_not_stop_it(self):
        first, deleted, last = self.make_film(), self.make_film(), self.make_film()

        def delete_second_film(command, **kwargs):
            Media.objects.filter(pk=deleted.pk).delete()
            return fake_mp4hls(command, **kwargs)

        self.mp4hls.side_effect = delete_second_film

        self.run_command("--apply")

        self.assert_encrypted(first)
        self.assert_encrypted(last)

    def test_interrupted_run_leaves_the_film_playable_and_the_next_run_finishes(self):
        done, interrupted = self.make_film(), self.make_film()
        self.mp4hls.side_effect = [KeyboardInterrupt]
        with self.assertRaises(KeyboardInterrupt):
            self.run_command("--apply", "--token", interrupted.friendly_token)

        stored = Media.objects.get(pk=interrupted.pk)
        self.assertFalse(stored.is_encrypted)
        self.assertEqual(stored.hls_file, interrupted.hls_file)
        self.assertTrue(os.path.exists(stored.hls_file_path))

        self.mp4hls.side_effect = fake_mp4hls
        self.run_command("--apply")

        self.assert_encrypted(done)
        self.assert_encrypted(interrupted)

    def test_retry_after_a_timeout_still_encrypts(self):
        film = self.make_film()
        self.mp4hls.side_effect = subprocess.TimeoutExpired("mp4hls", 600)

        with patch("files.tasks.hls.create_hls.apply_async") as retry, self.assertRaises(CommandError):  # pyright: ignore[reportOptionalContextManager]
            self.run_command("--apply")

        self.assertEqual(retry.call_args.kwargs["args"], [film.friendly_token])
        self.assertEqual(retry.call_args.kwargs["kwargs"], {"encrypt": True})

    def test_leftover_encrypted_output_does_not_hide_a_clear_published_stream(self):
        film = self.make_film()
        film_dir = os.path.join(self.tmpdir.name, "hls", film.uid.hex)
        with open(os.path.join(film_dir, "master.m3u8"), "w", encoding="utf-8") as playlist:
            playlist.write("#EXTM3U\nmedia-1/stream.m3u8\n")
        os.makedirs(os.path.join(film_dir, "media-1"))
        with open(os.path.join(film_dir, "media-1", "stream.m3u8"), "w", encoding="utf-8") as playlist:
            playlist.write("#EXTM3U\nsegment-0.ts\n")
        os.makedirs(os.path.join(film_dir, "interrupted", "media-1"))
        with open(os.path.join(film_dir, "interrupted", "media-1", "stream.m3u8"), "w", encoding="utf-8") as playlist:
            playlist.write(f'#EXTM3U\n{KEY_TAG},URI="/key"\nsegment-0.ts\n')
        Media.objects.filter(pk=film.pk).update(
            hls_file=f"hls/{film.uid.hex}/master.m3u8", is_encrypted=True, encryption_key="0123456789abcdef" * 2
        )

        self.run_command("--apply")

        self.assertEqual(self.mp4hls.call_count, 1)
        self.assert_encrypted(film)

    def test_invalid_sleep_is_refused_before_any_film_is_touched(self):
        self.make_film()

        for seconds in ("-1", "nan", "inf"):
            with (
                self.subTest(seconds=seconds),
                self.assertRaisesMessage(CommandError, "--sleep"),  # pyright: ignore[reportOptionalContextManager]
            ):
                self.run_command("--apply", f"--sleep={seconds}")

        self.mp4hls.assert_not_called()
