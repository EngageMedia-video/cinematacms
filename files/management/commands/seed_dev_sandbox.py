"""Seed a local development sandbox in one command.

Usage:
    uv run python manage.py seed_dev_sandbox
    uv run python manage.py seed_dev_sandbox --reset
    uv run python manage.py seed_dev_sandbox --skip-fixture

It loads the base data a fresh database needs, creates three sandbox accounts,
seeds sample media in each listing state with a playlist, and generates a
synthetic two-second video with FFmpeg. Running it again converges to the same
rows. It refuses to run unless DEBUG is on, because the accounts have fixed
passwords (listed in the command help).
"""

import dataclasses
import io
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models.signals import post_save
from django.utils import timezone

from files.media_operations import change_listing
from files.models import Category, EncodeProfile, License, Media, Playlist, PlaylistMedia, Topic, media_save

User = get_user_model()

FIXTURE_NAME = "sandbox/synthetic-2s-320x240.mp4"
FIXTURE_SECONDS = 2
FIXTURE_WIDTH = 320
FIXTURE_HEIGHT = 240
FFMPEG_TIMEOUT_SECONDS = 120


@dataclasses.dataclass(frozen=True)
class SandboxUser:
    username: str
    password: str
    name: str
    roles: dict


@dataclasses.dataclass(frozen=True)
class SandboxMedia:
    friendly_token: str
    title: str
    visibility: str
    approved: bool


CREATOR = SandboxUser("sandbox_creator", "sandbox-creator-pass", "Sandbox Creator", {"advancedUser": True})
VIEWER = SandboxUser("sandbox_viewer", "sandbox-viewer-pass", "Sandbox Viewer", {})
STAFF = SandboxUser(
    "sandbox_staff",
    "sandbox-staff-pass",
    "Sandbox Staff",
    {"is_staff": True, "is_superuser": True, "is_editor": True, "is_manager": True},
)
USERS = (CREATOR, VIEWER, STAFF)

# One Media per listing state. Listed needs public, reviewed and encoded.
MEDIA = (
    SandboxMedia("sbxPublic", "Sandbox public film", "public", True),
    SandboxMedia("sbxUnlist", "Sandbox unlisted film", "unlisted", True),
    SandboxMedia("sbxPrivat", "Sandbox private film", "private", True),
    SandboxMedia("sbxReview", "Sandbox film awaiting review", "public", False),
)
PLAYLIST_TOKEN = "sbxPlayls"
PLAYLIST_TITLE = "Sandbox playlist"
PLAYLIST_MEDIA = ("sbxPublic", "sbxUnlist")

LICENSE_TITLE = "Creative Commons Attribution 4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"

# Base fixtures loaded only into an empty table, so an existing database keeps its edits.
BASE_FIXTURES = ((EncodeProfile, "encoding_profiles.json"), (Category, "categories.json"))
# Management commands that create what is missing and leave the rest.
BASE_COMMANDS = ("seed_waffle_switches", "load_apac_languages", "populate_topics")
# Run after the media exist, since they count it.
COUNT_COMMANDS = ("populate_media_languages", "populate_media_countries")


def ffmpeg_argv(output):
    """Return the FFmpeg command that writes the synthetic H.264 and AAC video to ``output``."""
    return [
        settings.FFMPEG_COMMAND,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc=duration={FIXTURE_SECONDS}:size={FIXTURE_WIDTH}x{FIXTURE_HEIGHT}:rate=25",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={FIXTURE_SECONDS}:sample_rate=48000",
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-threads",
        "1",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
        "-t",
        str(FIXTURE_SECONDS),
        "-map_metadata",
        "-1",
        "-fflags",
        "+bitexact",
        "-flags:v",
        "+bitexact",
        "-flags:a",
        "+bitexact",
        "-movflags",
        "+faststart",
        "-f",
        "mp4",
        str(output),
    ]


def ffprobe_argv(path):
    return [
        settings.FFPROBE_COMMAND,
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height:format=duration",
        "-of",
        "json",
        str(path),
    ]


def fixture_problem(path):
    """Return why the video at ``path`` is not the synthetic fixture, or None when it is."""
    result = subprocess.run(
        ffprobe_argv(path), capture_output=True, text=True, check=False, timeout=FFMPEG_TIMEOUT_SECONDS
    )
    if result.returncode != 0:
        return f"ffprobe failed: {result.stderr.strip()}"
    try:
        probe = json.loads(result.stdout)
    except ValueError:
        return "ffprobe printed no JSON"
    streams = probe.get("streams", [])
    video = [s for s in streams if s.get("codec_type") == "video"]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    if [(s.get("codec_name"), s.get("width"), s.get("height")) for s in video] != [
        ("h264", FIXTURE_WIDTH, FIXTURE_HEIGHT)
    ]:
        return f"expected one h264 {FIXTURE_WIDTH}x{FIXTURE_HEIGHT} video stream, found {video}"
    if [s.get("codec_name") for s in audio] != ["aac"]:
        return f"expected one aac audio stream, found {audio}"
    try:
        duration = float(probe.get("format", {}).get("duration"))
    except TypeError, ValueError:
        return "ffprobe reported no duration"
    if abs(duration - FIXTURE_SECONDS) > 0.1:
        return f"expected {FIXTURE_SECONDS}s, found {duration}s"
    return None


@contextmanager
def media_init_skipped():
    """Insert Media without media_init.

    media_init probes the file, extracts thumbnails and queues encodes. On the
    shared sandbox video that means Celery work in development and, when
    ffprobe fails, deleting the file every seeded row points at.
    """
    post_save.disconnect(media_save, sender=Media)
    try:
        yield
    finally:
        post_save.connect(media_save, sender=Media)


def _accounts_help():
    rows = "; ".join(f"{user.username} / {user.password}" for user in USERS)
    return f"Local accounts (username / password): {rows}."


class Command(BaseCommand):
    help = (
        "Seed a local development sandbox: base data, sandbox accounts, media in each listing state, "
        "a playlist and a synthetic FFmpeg video under MEDIA_ROOT/sandbox/. Safe to run again. "
        "Refuses to run unless DEBUG is on. " + _accounts_help()
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Delete the sandbox accounts, their media and playlist, then seed them again",
        )
        parser.add_argument(
            "--skip-fixture",
            action="store_true",
            help="Do not generate the synthetic video, so FFmpeg is not needed. The media rows then point at no file",
        )
        parser.add_argument(
            "--force-non-debug",
            action="store_true",
            help="Run even when DEBUG is off. The sandbox accounts have fixed, published passwords",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG and not options["force_non_debug"]:
            raise CommandError(
                "seed_dev_sandbox creates accounts with fixed passwords and runs only with DEBUG on. "
                "Pass --force-non-debug to run it anyway."
            )
        self.quiet = {"stdout": io.StringIO()} if options["verbosity"] < 2 else {}
        if not options["skip_fixture"]:
            for command in (settings.FFMPEG_COMMAND, settings.FFPROBE_COMMAND):
                if shutil.which(command) is None:
                    raise CommandError(
                        f"{command} was not found. Install FFmpeg, or pass --skip-fixture to seed without the video."
                    )

        # The video comes first, so a failed encode leaves the sandbox as it was.
        self.has_fixture = not options["skip_fixture"]
        if self.has_fixture:
            self.ensure_fixture()
        else:
            self.stdout.write("Skipped the synthetic video (--skip-fixture)")
        if options["reset"]:
            self.reset()  # pyright: ignore[reportCallIssue]

        with transaction.atomic():  # pyright: ignore[reportGeneralTypeIssues]
            self.ensure_base_data()
            users = {spec.username: self.ensure_user(spec) for spec in USERS}
            license_ = License.objects.get_or_create(title=LICENSE_TITLE, defaults={"url": LICENSE_URL})[0]  # pyright: ignore[reportAttributeAccessIssue]
            media = {
                spec.friendly_token: self.ensure_media(spec, users[CREATOR.username], users[STAFF.username], license_)
                for spec in MEDIA
            }
            self.ensure_playlist(users[CREATOR.username], media)
            users[CREATOR.username].update_user_media()
            for command in COUNT_COMMANDS:
                call_command(command, **self.quiet)

        self.stdout.write(
            self.style.SUCCESS(  # pyright: ignore[reportAttributeAccessIssue]
                f"Sandbox ready: {len(USERS)} accounts, {len(MEDIA)} media, 1 playlist. {_accounts_help()}"
            )
        )

    @transaction.atomic
    def reset(self):
        # Deleting the accounts cascades to their media and playlist, and to the
        # copy of the synthetic video that each Media holds.
        # Another account's Media stays, whatever token it carries.
        Media.objects.filter(
            friendly_token__in=[spec.friendly_token for spec in MEDIA], user__username=CREATOR.username
        ).delete()
        deleted, _ = User.objects.filter(username__in=[spec.username for spec in USERS]).delete()
        self.stdout.write(f"Reset the sandbox ({deleted} rows deleted)")

    def ensure_fixture(self):
        path = Path(settings.MEDIA_ROOT) / FIXTURE_NAME
        if path.exists() and fixture_problem(path) is None:
            self.stdout.write(f"Kept the synthetic video at {path}")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f"{path.stem}.partial.mp4")
        try:
            result = subprocess.run(
                ffmpeg_argv(partial), capture_output=True, text=True, check=False, timeout=FFMPEG_TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired:
            problem = f"FFmpeg did not finish within {FFMPEG_TIMEOUT_SECONDS} seconds"
        else:
            problem = f"FFmpeg failed: {result.stderr.strip()}" if result.returncode != 0 else fixture_problem(partial)
        if problem is not None:
            partial.unlink(missing_ok=True)
            raise CommandError(f"Could not generate the synthetic video: {problem}")
        os.replace(partial, path)
        self.stdout.write(f"Generated the synthetic video at {path}")

    def ensure_base_data(self):
        fixtures = Path(settings.BASE_DIR) / "fixtures"
        for model, fixture in BASE_FIXTURES:
            if not model.objects.exists():  # pyright: ignore[reportAttributeAccessIssue]
                call_command("loaddata", str(fixtures / fixture), **self.quiet)
        for command in BASE_COMMANDS:
            call_command(command, **self.quiet)

    def ensure_user(self, spec):
        email = f"{spec.username}@example.com"
        user, _ = User.objects.update_or_create(
            username=spec.username, defaults={"email": email, "name": spec.name, **spec.roles}
        )
        # A new hash each run would change the row for nothing.
        if not user.check_password(spec.password):
            user.set_password(spec.password)
            user.save(update_fields=["password"])
        # Login requires a verified address when ACCOUNT_EMAIL_VERIFICATION is mandatory.
        EmailAddress.objects.update_or_create(user=user, email=email, defaults={"verified": True, "primary": True})
        return user

    def ensure_media(self, spec, creator, staff, license_):
        # Deleting a Media deletes its file, so each one gets its own copy of the video.
        media_file = f"sandbox/{spec.friendly_token}.mp4"
        path = Path(settings.MEDIA_ROOT) / media_file
        if self.has_fixture and not path.exists():
            shutil.copyfile(Path(settings.MEDIA_ROOT) / FIXTURE_NAME, path)
        media = Media.objects.filter(friendly_token=spec.friendly_token, user=creator).first()
        if media is None:
            media = Media(
                friendly_token=spec.friendly_token,
                title=spec.title,
                summary="A sample film seeded by seed_dev_sandbox.",
                user=creator,
                media_type="video",
                media_file=media_file,
                duration=FIXTURE_SECONDS,
                video_height=FIXTURE_HEIGHT,
                media_language="en",
                # The orphan reaper deletes Media that never had metadata saved.
                metadata_saved_at=timezone.now(),
            )
            with media_init_skipped():
                media.save(initial_state=spec.visibility)
        if media.license_id != license_.pk:  # pyright: ignore[reportAttributeAccessIssue]
            media.license = license_
            media.save(update_fields=["license"])
        change_listing(media, staff, visibility=spec.visibility, approved=spec.approved, encoding_status="success")
        category = Category.objects.filter(slug="documentary").first()  # pyright: ignore[reportAttributeAccessIssue]
        if category is not None:
            media.category.add(category)  # pyright: ignore[reportAttributeAccessIssue]
        topic = Topic.objects.order_by("title").first()  # pyright: ignore[reportAttributeAccessIssue]
        if topic is not None:
            media.topics.add(topic)  # pyright: ignore[reportAttributeAccessIssue]
        return media

    def ensure_playlist(self, creator, media):
        playlist, _ = Playlist.objects.get_or_create(  # pyright: ignore[reportAttributeAccessIssue]
            friendly_token=PLAYLIST_TOKEN, user=creator, defaults={"title": PLAYLIST_TITLE}
        )
        for ordering, token in enumerate(PLAYLIST_MEDIA, start=1):
            PlaylistMedia.objects.update_or_create(  # pyright: ignore[reportAttributeAccessIssue]
                playlist=playlist, media=media[token], defaults={"ordering": ordering}
            )
