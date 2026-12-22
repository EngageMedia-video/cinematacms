"""seed_dev_sandbox seeds a development sandbox in one idempotent command (#1339)."""

import json
import shutil
import subprocess
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock, skipUnless

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.management import call_command, load_command_class
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from waffle.models import Switch

from files.models import (
    Category,
    EncodeProfile,
    Language,
    License,
    Media,
    MediaCountry,
    MediaLanguage,
    Playlist,
    PlaylistMedia,
    Topic,
)
from files.tests.helpers import create_test_media, create_test_user

User = get_user_model()

COMMAND_MODULE = "files.management.commands.seed_dev_sandbox"
ACCOUNTS = {
    "sandbox_creator": "sandbox-creator-pass",
    "sandbox_viewer": "sandbox-viewer-pass",
    "sandbox_staff": "sandbox-staff-pass",
}
FIXTURE = Path("sandbox", "synthetic-2s-320x240.mp4")
# (state, is_reviewed, encoding_status): public and Listed, unlisted, private, and public awaiting review.
EXPECTED_LISTING = [
    ("public", True, "success"),
    ("unlisted", True, "success"),
    ("private", True, "success"),
    ("public", False, "success"),
]
# What ffprobe printed for the generated video with FFmpeg 6.1.2.
VALID_PROBE = {
    "programs": [],
    "streams": [
        {"codec_name": "h264", "codec_type": "video", "width": 320, "height": 240},
        {"codec_name": "aac", "codec_type": "audio"},
    ],
    "format": {"duration": "2.000000"},
}


def row_counts():
    return {
        model.__name__: model.objects.count()  # pyright: ignore[reportAttributeAccessIssue]
        for model in (
            User,
            EmailAddress,
            Media,
            Playlist,
            PlaylistMedia,
            EncodeProfile,
            Category,
            Language,
            Topic,
            License,
            MediaCountry,
            MediaLanguage,
            Switch,
        )
    }


def sandbox_media():
    return Media.objects.filter(user__username="sandbox_creator")


class SandboxTestCase(TestCase):
    def setUp(self):
        media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_root, ignore_errors=True)
        self.media_root = Path(media_root)
        self.enterContext(override_settings(MEDIA_ROOT=media_root, HLS_DIR=str(self.media_root / "hls")))

    def seed(self, *args):
        out = StringIO()
        call_command("seed_dev_sandbox", *args, stdout=out)
        return out.getvalue()

    def assert_no_sandbox_rows(self):
        self.assertFalse(User.objects.filter(username__in=ACCOUNTS).exists())
        self.assertFalse(Media.objects.exists())


@override_settings(DEBUG=True)
class SeedTwiceTests(SandboxTestCase):
    def test_second_run_changes_no_row_counts(self):
        self.seed("--skip-fixture")
        first = row_counts()
        self.seed("--skip-fixture")

        self.assertEqual(row_counts(), first)

    def test_seeds_accounts_media_in_each_state_and_a_playlist(self):
        self.seed("--skip-fixture")
        self.seed("--skip-fixture")

        self.assertCountEqual(
            User.objects.filter(username__startswith="sandbox_").values_list("username", flat=True), ACCOUNTS
        )
        for username, password in ACCOUNTS.items():
            self.assertTrue(self.client.login(username=username, password=password), username)
            self.client.logout()
        staff = User.objects.get(username="sandbox_staff")
        self.assertTrue(staff.is_staff and staff.is_superuser)

        self.assertCountEqual(
            sandbox_media().values_list("state", "is_reviewed", "encoding_status"),
            EXPECTED_LISTING,
        )
        self.assertEqual(sandbox_media().listed().count(), 1)
        self.assertEqual(sandbox_media().filter(published_at__isnull=False).count(), 1)
        files = set(sandbox_media().values_list("media_file", flat=True))
        self.assertEqual(len(files), 4)
        self.assertNotIn(FIXTURE.as_posix(), files)
        self.assertFalse(sandbox_media().filter(metadata_saved_at__isnull=True).exists())

        playlist = Playlist.objects.get(user__username="sandbox_creator")  # pyright: ignore[reportAttributeAccessIssue]
        self.assertCountEqual(playlist.media.values_list("state", flat=True), ["public", "unlisted"])

    def test_seeded_film_and_playlist_can_be_browsed(self):
        self.seed("--skip-fixture")

        self.assertEqual(self.client.get("/api/v1/media/sbxPublic").status_code, 200)  # pyright: ignore[reportAttributeAccessIssue]
        self.assertEqual(self.client.get("/api/v1/playlists/sbxPlayls").status_code, 200)  # pyright: ignore[reportAttributeAccessIssue]

    def test_loads_the_base_data_a_fresh_database_needs(self):
        self.seed("--skip-fixture")

        self.assertTrue(EncodeProfile.objects.filter(name="h264-1080", active=True).exists())  # pyright: ignore[reportAttributeAccessIssue]
        self.assertTrue(Category.objects.filter(slug="documentary").exists())  # pyright: ignore[reportAttributeAccessIssue]
        self.assertTrue(Language.objects.filter(code="en").exists())  # pyright: ignore[reportAttributeAccessIssue]
        self.assertTrue(Topic.objects.exists())  # pyright: ignore[reportAttributeAccessIssue]
        self.assertTrue(License.objects.exists())  # pyright: ignore[reportAttributeAccessIssue]
        self.assertTrue(Switch.objects.filter(name="upload_media_allowed").exists())

    def test_keeps_edits_to_existing_base_data(self):
        EncodeProfile.objects.create(name="custom", extension="mp4", resolution=720, codec="h264", active=True)  # pyright: ignore[reportAttributeAccessIssue]

        self.seed("--skip-fixture")

        self.assertEqual(list(EncodeProfile.objects.values_list("name", flat=True)), ["custom"])  # pyright: ignore[reportAttributeAccessIssue]


class DebugGuardTests(SandboxTestCase):
    @override_settings(DEBUG=False)
    def test_refuses_to_run_without_debug(self):
        with self.assertRaisesMessage(CommandError, "DEBUG"):  # pyright: ignore[reportOptionalContextManager]
            self.seed("--skip-fixture")

        self.assert_no_sandbox_rows()

    @override_settings(DEBUG=False)
    def test_exits_non_zero_from_the_command_line_without_debug(self):
        # run_from_argv closes the database connections on its way out, which would end this test's transaction.
        with (
            mock.patch("django.core.management.base.connections.close_all"),
            mock.patch("sys.stderr", new_callable=StringIO) as stderr,
            self.assertRaises(SystemExit) as exit_,
        ):
            load_command_class("files", "seed_dev_sandbox").run_from_argv(
                ["manage.py", "seed_dev_sandbox", "--skip-fixture"]
            )

        self.assertNotEqual(exit_.exception.code, 0)
        self.assertIn("DEBUG", stderr.getvalue())
        self.assert_no_sandbox_rows()

    @override_settings(DEBUG=False)
    def test_force_non_debug_runs_anyway(self):
        self.seed("--skip-fixture", "--force-non-debug")

        self.assertEqual(User.objects.filter(username__in=ACCOUNTS).count(), 3)


@override_settings(DEBUG=True)
class ResetTests(SandboxTestCase):
    def test_reset_restores_the_sandbox_and_leaves_other_rows(self):
        bystander = create_test_media(create_test_user(username="bystander"))
        self.seed("--skip-fixture")
        seeded = row_counts()

        creator = User.objects.get(username="sandbox_creator")
        extra = create_test_media(creator)
        sandbox_media().filter(friendly_token="sbxPublic").update(title="Renamed")
        PlaylistMedia.objects.filter(playlist__user=creator).delete()  # pyright: ignore[reportAttributeAccessIssue]
        viewer = User.objects.get(username="sandbox_viewer")
        viewer.set_password("changed-password")
        viewer.save()

        self.seed("--reset", "--skip-fixture")

        self.assertEqual(row_counts(), seeded)
        self.assertFalse(Media.objects.filter(pk=extra.pk).exists())
        self.assertFalse(Media.objects.filter(title="Renamed").exists())
        self.assertCountEqual(sandbox_media().values_list("state", "is_reviewed", "encoding_status"), EXPECTED_LISTING)
        self.assertEqual(PlaylistMedia.objects.filter(playlist__user__username="sandbox_creator").count(), 2)  # pyright: ignore[reportAttributeAccessIssue]
        self.assertTrue(self.client.login(username="sandbox_viewer", password="sandbox-viewer-pass"))
        self.assertTrue(Media.objects.filter(pk=bystander.pk).exists())

    def test_reset_keeps_another_accounts_media_that_carries_a_sandbox_token(self):
        self.seed("--skip-fixture")
        bystander = create_test_media(create_test_user(username="bystander"))
        Media.objects.filter(friendly_token="sbxPublic").delete()
        Media.objects.filter(pk=bystander.pk).update(friendly_token="sbxPublic")

        load_command_class("files", "seed_dev_sandbox").reset()

        self.assertTrue(Media.objects.filter(pk=bystander.pk).exists())


@override_settings(DEBUG=True)
class SyntheticVideoTests(SandboxTestCase):
    def fake_ffmpeg(self, probe):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            if argv[0] == "ffmpeg":
                Path(argv[-1]).write_bytes(b"synthetic video")
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 0, json.dumps(probe), "")

        self.enterContext(mock.patch(f"{COMMAND_MODULE}.shutil.which", return_value="/usr/bin/tool"))
        self.enterContext(mock.patch(f"{COMMAND_MODULE}.subprocess.run", side_effect=run))
        return calls

    def test_generates_the_video_once_and_validates_it_with_ffprobe(self):
        calls = self.fake_ffmpeg(VALID_PROBE)

        self.seed()
        self.seed()

        encodes = [argv for argv in calls if argv[0] == "ffmpeg"]
        self.assertEqual(len(encodes), 1)
        command = " ".join(encodes[0])
        for expected in ("testsrc=duration=2:size=320x240", "sine=", "-c:v libx264", "-c:a aac", "-t 2"):
            self.assertIn(expected, command)
        fixture = self.media_root / FIXTURE
        self.assertTrue(fixture.is_file())
        self.assertEqual(list(fixture.parent.glob("*.partial.mp4")), [])
        probes = [argv for argv in calls if argv[0] == "ffprobe"]
        self.assertEqual(probes[-1][-1], str(fixture))

    def test_deleting_one_film_leaves_the_other_films_and_the_fixture(self):
        self.fake_ffmpeg(VALID_PROBE)
        self.seed()

        Media.objects.get(friendly_token="sbxPublic").delete()

        self.assertEqual(sandbox_media().count(), 3)
        for media in sandbox_media():
            self.assertEqual(Path(media.media_file.path).read_bytes(), b"synthetic video", media.friendly_token)
        self.assertTrue((self.media_root / FIXTURE).is_file())

    def test_reset_gives_every_film_its_file_again(self):
        self.fake_ffmpeg(VALID_PROBE)
        self.seed()

        self.seed("--reset")

        self.assertEqual([Path(media.media_file.path).is_file() for media in sandbox_media()], [True] * 4)

    def test_reset_keeps_the_sandbox_when_the_encode_times_out(self):
        self.seed("--skip-fixture")
        before = set(sandbox_media().values_list("pk", flat=True))
        self.enterContext(mock.patch(f"{COMMAND_MODULE}.shutil.which", return_value="/usr/bin/tool"))

        def run(argv, **kwargs):
            Path(argv[-1]).write_bytes(b"half a video")
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        with (
            mock.patch(f"{COMMAND_MODULE}.subprocess.run", side_effect=run),
            self.assertRaisesMessage(CommandError, "did not finish within"),  # pyright: ignore[reportOptionalContextManager]
        ):
            self.seed("--reset")

        self.assertEqual(set(sandbox_media().values_list("pk", flat=True)), before)
        self.assertEqual(list((self.media_root / "sandbox").iterdir()), [])

    def test_fails_and_keeps_no_file_when_ffprobe_finds_no_aac_audio(self):
        self.fake_ffmpeg({**VALID_PROBE, "streams": VALID_PROBE["streams"][:1]})

        with self.assertRaisesMessage(CommandError, "aac"):  # pyright: ignore[reportOptionalContextManager]
            self.seed()

        self.assertEqual(list((self.media_root / "sandbox").iterdir()), [])
        self.assert_no_sandbox_rows()

    def test_fails_loudly_when_ffmpeg_is_missing(self):
        with (
            mock.patch(f"{COMMAND_MODULE}.shutil.which", return_value=None),
            self.assertRaisesMessage(CommandError, "--skip-fixture"),  # pyright: ignore[reportOptionalContextManager]
        ):
            self.seed()

        self.assert_no_sandbox_rows()

    def test_reset_keeps_the_sandbox_when_ffmpeg_is_missing(self):
        self.seed("--skip-fixture")

        with (
            mock.patch(f"{COMMAND_MODULE}.shutil.which", return_value=None),
            self.assertRaisesMessage(CommandError, "--skip-fixture"),  # pyright: ignore[reportOptionalContextManager]
        ):
            self.seed("--reset")

        self.assertEqual(User.objects.filter(username__in=ACCOUNTS).count(), 3)
        self.assertEqual(sandbox_media().count(), 4)

    @skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is not installed")
    def test_real_ffmpeg_writes_h264_and_aac(self):
        self.seed()

        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(self.media_root / FIXTURE)],
            capture_output=True,
            text=True,
            check=True,
        )
        probe = json.loads(result.stdout)
        self.assertCountEqual([s["codec_name"] for s in probe["streams"]], ["h264", "aac"])
        video = next(s for s in probe["streams"] if s["codec_type"] == "video")
        self.assertEqual((video["width"], video["height"]), (320, 240))
        self.assertAlmostEqual(float(probe["format"]["duration"]), 2.0, delta=0.1)
