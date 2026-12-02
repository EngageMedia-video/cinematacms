import errno
import shutil
import tempfile
import threading
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.db import DatabaseError, OperationalError, connection, connections, transaction
from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from files import helpers, tasks
from files.models import EncodeProfile, Encoding, Media
from files.tests.helpers import create_test_media, create_test_user

LINUX_FILE_NAME_MAX_BYTES = 255
STALE = timezone.timedelta(seconds=settings.RUNNING_STATE_STALE + 60)


class FfmpegStandIn:
    """Writes the output file named last on the command, and runs a hook while it 'encodes'."""

    while_encoding = None

    def encode(self, command):
        Path(command[-1]).write_bytes(b"encoded")
        if FfmpegStandIn.while_encoding:
            FfmpegStandIn.while_encoding()
        yield "done"

    def terminate_process(self):
        pass


def write_the_preview(command):
    Path(command[-1]).write_bytes(b"GIF89a")
    return {"returncode": 0, "out": "", "error": ""}


class RenditionMixin:
    """Encodes of one media whose files go to a media root of their own."""

    def setUp(self):
        super().setUp()
        media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_root, True)
        media_root_override = override_settings(MEDIA_ROOT=media_root)
        media_root_override.enable()
        self.addCleanup(media_root_override.disable)
        self.media = create_test_media(create_test_user(), video_height=1080)
        Media.objects.filter(pk=self.media.pk).update(media_file="original/user/test/source.mp4")
        self.media.refresh_from_db()
        self.profile = EncodeProfile.objects.create(name="h264-720", extension="mp4", codec="h264", resolution=720)
        self.preview = EncodeProfile.objects.create(name="preview", extension="gif", codec="", resolution=480)
        FfmpegStandIn.while_encoding = None
        self.addCleanup(setattr, FfmpegStandIn, "while_encoding", None)
        stand_ins = [
            patch("files.tasks.FFmpegBackend", FfmpegStandIn),
            patch(
                "files.tasks.produce_ffmpeg_commands",
                side_effect=lambda *args, output_filename, **kwargs: [["ffmpeg", output_filename]],
            ),
            patch("files.tasks.media_file_info", return_value={"is_video": True}),
            patch("files.tasks.run_command", side_effect=write_the_preview),
            patch("files.tasks.get_file_type", return_value="image"),
        ]
        for stand_in in stand_ins:
            stand_in.start()
            self.addCleanup(stand_in.stop)
        hls_patch = patch("files.tasks.create_hls.delay")
        self.hls = hls_patch.start()
        self.addCleanup(hls_patch.stop)

    def _encoding(self, profile=None, **fields):
        return Encoding.objects.create(media=self.media, profile=profile or self.profile, **fields)

    def _encode(self, encoding):
        return tasks.encode_media.run(self.media.friendly_token, encoding.profile_id, encoding.id, "url")

    def _published(self, profile=None):
        encoding = self._encoding(profile=profile)
        # Outside TestCase every commit is real and runs its callbacks
        committed = self.captureOnCommitCallbacks(execute=True) if isinstance(self, TestCase) else nullcontext()
        with committed:
            self.assertTrue(self._encode(encoding))
        return Encoding.objects.get(pk=encoding.pk)

    def _renditions(self, profile=None):
        return list(
            Encoding.objects.filter(profile=profile or self.profile, status="success", chunk=False)
            .order_by("pk")
            .values_list("pk", "media_file")
        )

    def _stored_files(self):
        encoded_dir = Path(settings.MEDIA_ROOT) / settings.MEDIA_ENCODING_DIR
        return sorted(str(path.relative_to(settings.MEDIA_ROOT)) for path in encoded_dir.rglob("*") if path.is_file())

    def assertEveryFileIsNamedAndEveryRenditionHasItsFile(self):
        named = sorted(Encoding.objects.exclude(media_file="").values_list("media_file", flat=True))
        self.assertEqual(self._stored_files(), named)
        for name in Encoding.objects.filter(status="success").values_list("media_file", flat=True):
            self.assertTrue((Path(settings.MEDIA_ROOT) / name).is_file(), name)


class ForcedReplacementTests(RenditionMixin, TestCase):
    """A forced re-encode publishes its rendition and retires the one it replaces together."""

    def setUp(self):
        super().setUp()
        self.replaced = self._published()
        self.replacement = self._encoding()

    def test_the_rendition_that_plays_stays_while_the_replacement_encodes(self):
        seen_while_encoding = []
        FfmpegStandIn.while_encoding = lambda: seen_while_encoding.append(self._renditions())

        with self.captureOnCommitCallbacks(execute=True):
            self._encode(self.replacement)

        self.assertEqual(seen_while_encoding, [[(self.replaced.pk, self.replaced.media_file.name)]])

    def test_the_published_replacement_is_the_only_rendition_and_the_replaced_file_goes(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(self._encode(self.replacement))

        published = Encoding.objects.get(pk=self.replacement.pk)
        self.assertEqual(self._renditions(), [(published.pk, published.media_file.name)])
        self.assertEqual(published.filename, Path(published.media_file.name).name)
        self.assertNotEqual(published.size, "")
        self.assertFalse(Encoding.objects.filter(pk=self.replaced.pk).exists())
        self.assertEveryFileIsNamedAndEveryRenditionHasItsFile()

    def test_a_disk_full_while_storing_keeps_the_rendition_that_plays_and_leaves_no_partial_file(self):
        def disk_fills_after_the_first_bytes(source, target, *args):
            target.write(b"partial")
            raise OSError(errno.ENOSPC, "No space left on device")

        with (
            patch("files.tasks.shutil.copyfileobj", side_effect=disk_fills_after_the_first_bytes),
            self.captureOnCommitCallbacks(execute=True),
            self.assertRaises(OSError),
        ):
            self._encode(self.replacement)

        self.assertEqual(self._renditions(), [(self.replaced.pk, self.replaced.media_file.name)])
        self.assertEveryFileIsNamedAndEveryRenditionHasItsFile()

    def test_a_database_error_while_publishing_keeps_the_rendition_that_plays_and_removes_the_output(self):
        with (
            patch.object(Media, "post_encode_actions", side_effect=DatabaseError("connection lost")),
            self.captureOnCommitCallbacks(execute=True),
            self.assertRaises(DatabaseError),
        ):
            self._encode(self.replacement)

        self.assertEqual(self._renditions(), [(self.replaced.pk, self.replaced.media_file.name)])
        self.assertEqual(Encoding.objects.get(pk=self.replacement.pk).media_file.name, "")
        self.assertEveryFileIsNamedAndEveryRenditionHasItsFile()

    def test_a_row_names_the_output_before_any_byte_of_it_is_stored(self):
        names_when_storing_starts = []
        copy_file = shutil.copyfileobj

        def store(source, target, *args):
            names_when_storing_starts.append(Encoding.objects.get(pk=self.replacement.pk).media_file.name)
            copy_file(source, target, *args)

        with patch("files.tasks.shutil.copyfileobj", side_effect=store), self.captureOnCommitCallbacks(execute=True):
            self._encode(self.replacement)

        published = Encoding.objects.get(pk=self.replacement.pk)
        self.assertEqual(names_when_storing_starts, [published.media_file.name])

    def test_hls_is_dispatched_only_after_the_publication_commits(self):
        self.hls.reset_mock()
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self._encode(self.replacement)

        self.hls.assert_not_called()
        for callback in callbacks:
            callback()
        self.hls.assert_called_once_with(self.media.friendly_token)

    def test_a_redelivered_task_of_a_published_rendition_runs_only_the_steps_after_publication(self):
        published = self._published()
        self.hls.reset_mock()
        stored = published.media_file.name

        with patch.object(FfmpegStandIn, "encode") as ffmpeg, self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(self._encode(published))

        ffmpeg.assert_not_called()
        self.assertEqual(self._renditions(), [(published.pk, stored)])
        self.hls.assert_called_once_with(self.media.friendly_token)

    def test_a_running_encode_that_is_storing_its_output_survives_another_encode_starting(self):
        storing = self._encoding(status="running", media_file="encoded/storing.mp4")

        with self.captureOnCommitCallbacks(execute=True):
            self._encode(self.replacement)

        self.assertTrue(Encoding.objects.filter(pk=storing.pk, media_file="encoded/storing.mp4").exists())


class OverlappingForcedEncodeTests(RenditionMixin, TestCase):
    """Two forced encodes of one profile leave the newer encode's rendition, whichever finishes first.

    The task that starts first deletes the other's pending row, so the other task encodes into a row
    it creates, with a higher id.
    """

    def setUp(self):
        super().setUp()
        self.replaced = self._published()
        self.older = self._encoding()
        self.newer = self._encoding()

    def assertOnlyTheNewerEncodePlays(self):
        ((rendition_id, _stored),) = self._renditions()
        self.assertGreater(rendition_id, self.newer.pk)
        self.assertEveryFileIsNamedAndEveryRenditionHasItsFile()

    def test_the_newer_finishing_first_stays_when_the_older_finishes(self):
        def the_newer_runs_to_the_end():
            FfmpegStandIn.while_encoding = None
            self.assertTrue(self._encode(self.newer))

        FfmpegStandIn.while_encoding = the_newer_runs_to_the_end
        with self.captureOnCommitCallbacks(execute=True):
            self.assertFalse(self._encode(self.older))

        self.assertOnlyTheNewerEncodePlays()

    def test_the_newer_finishing_last_replaces_the_older(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(self._encode(self.older))
            self.assertTrue(self._encode(self.newer))

        self.assertOnlyTheNewerEncodePlays()


class PreviewReplacementTests(RenditionMixin, TestCase):
    """The media's preview points at a GIF that exists, through a forced re-encode of the preview."""

    def setUp(self):
        super().setUp()
        self.replaced = self._published(profile=self.preview)
        self.replacement = self._encoding(profile=self.preview)

    def _preview_path(self):
        return Media.objects.get(pk=self.media.pk).preview_file_path

    def test_the_preview_moves_to_the_published_replacement(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(self._encode(self.replacement))

        self.assertEqual(self._preview_path(), Encoding.objects.get(pk=self.replacement.pk).media_file.name)
        self.assertEveryFileIsNamedAndEveryRenditionHasItsFile()

    def test_a_failed_save_of_the_replacement_keeps_the_preview_on_the_gif_that_exists(self):
        with (
            patch.object(Media, "set_encoding_status", side_effect=DatabaseError("connection lost")),
            self.captureOnCommitCallbacks(execute=True),
            self.assertRaises(DatabaseError),
        ):
            self._encode(self.replacement)

        self.assertEqual(self._preview_path(), self.replaced.media_file.name)
        self.assertTrue((Path(settings.MEDIA_ROOT) / self._preview_path()).is_file())
        self.assertEveryFileIsNamedAndEveryRenditionHasItsFile()

    def test_a_failed_replacement_keeps_the_preview(self):
        with (
            patch("files.tasks.run_command", return_value={"returncode": 1, "error": "ffmpeg failed"}),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertFalse(self._encode(self.replacement))

        self.assertEqual(self._preview_path(), self.replaced.media_file.name)


class StoredRenditionNameTests(RenditionMixin, TestCase):
    """Each stored rendition gets a path of its own, short enough for the file system to create."""

    def test_a_rendition_never_takes_the_path_a_row_still_names(self):
        first = self._published()
        (Path(settings.MEDIA_ROOT) / first.media_file.name).unlink()

        replacement = self._encoding()
        with self.captureOnCommitCallbacks(execute=True):
            self._encode(replacement)

        self.assertNotEqual(Encoding.objects.get(pk=replacement.pk).media_file.name, first.media_file.name)

    def test_the_name_of_a_long_non_ascii_upload_fits_the_file_system(self):
        Media.objects.filter(pk=self.media.pk).update(media_file="original/user/test/" + "é" * 120 + ".mp4")

        rendition = self._published()

        stored_name = Path(rendition.media_file.name).name
        self.assertLessEqual(len(stored_name.encode()), LINUX_FILE_NAME_MAX_BYTES)
        self.assertTrue(stored_name.startswith(f"{self.media.uid.hex}."))
        self.assertTrue(stored_name.endswith("é.mp4"))
        self.assertEqual(Path(rendition.media_file.path).read_bytes(), b"encoded")


class DeletedEncodingFileTests(RenditionMixin, TestCase):
    def test_a_file_another_row_names_stays_when_one_row_is_deleted(self):
        first = self._published()
        twin = self._encoding(status="fail", media_file=first.media_file.name)

        twin.delete()

        self.assertTrue(Path(first.media_file.path).is_file())


class DeadStoringEncodeTests(RenditionMixin, TestCase):
    def test_the_dead_encode_check_removes_the_output_of_an_encode_that_died_while_storing_it(self):
        dead = self._encoding(status="running", media_file="encoded/dead.mp4")
        Path(settings.MEDIA_ROOT, "encoded").mkdir()
        Path(settings.MEDIA_ROOT, "encoded/dead.mp4").write_bytes(b"partial")
        Encoding.objects.filter(pk=dead.pk).update(update_date=timezone.now() - STALE)

        with patch.object(tasks.encode_media, "apply_async"), self.captureOnCommitCallbacks(execute=True):
            tasks.check_running_states()

        self.assertFalse(Encoding.objects.filter(pk=dead.pk).exists())
        self.assertFalse(Path(settings.MEDIA_ROOT, "encoded/dead.mp4").exists())


class RemoveFileTests(SimpleTestCase):
    def test_a_file_that_cannot_be_removed_is_logged(self):
        with tempfile.NamedTemporaryFile() as stored:
            with (
                patch("files.helpers.os.remove", side_effect=PermissionError("read-only file system")),
                self.assertLogs("files.helpers", level="ERROR") as logs,
            ):
                self.assertFalse(helpers.rm_file(stored.name))

        self.assertIn("read-only file system", "\n".join(logs.output))

    def test_a_missing_file_is_not_an_error(self):
        with self.assertNoLogs("files.helpers", level="WARNING"):
            self.assertFalse(helpers.rm_file(str(Path(tempfile.gettempdir()) / "never-stored.mp4")))


class LostCommitReplyTests(RenditionMixin, TransactionTestCase):
    """The commit of a publication reaches the database, and its reply is lost."""

    def test_the_published_rendition_and_its_file_stay_and_the_steps_after_it_run(self):
        replaced = self._published()
        replacement = self._encoding()
        commit = connection.commit
        publication = {"saved": False, "done": False}

        def note_the_publication(sender, instance, **kwargs):
            if instance.pk == replacement.pk and instance.status == "success":
                publication["saved"] = True

        def commit_then_lose_the_reply():
            commit()
            if publication["saved"] and not publication["done"]:
                publication["done"] = True
                raise OperationalError("server closed the connection unexpectedly")

        post_save.connect(note_the_publication, sender=Encoding)
        self.addCleanup(post_save.disconnect, note_the_publication, sender=Encoding)
        with patch.object(connection, "commit", side_effect=commit_then_lose_the_reply):
            result = tasks.encode_media.apply(
                args=(self.media.friendly_token, self.profile.id, replacement.id, "url"), throw=False
            )

        self.assertTrue(publication["done"])
        self.assertIsInstance(result.result, OperationalError)
        published = Encoding.objects.get(pk=replacement.pk)
        self.assertEqual(published.status, "success")
        self.assertTrue(Path(published.media_file.path).is_file())
        self.assertNotIn((replaced.pk, replaced.media_file.name), self._renditions())
        self.hls.assert_called_with(self.media.friendly_token)


class ConcurrentDeleteTests(RenditionMixin, TransactionTestCase):
    """A row that another connection publishes while a delete waits for it is not deleted."""

    def _published_by_another_connection_while(self, encoding, delete):
        locked = threading.Event()
        delete_waited_for_the_publication = []

        def publish():
            try:
                with transaction.atomic():
                    Encoding.objects.filter(pk=encoding.pk).update(status="success", media_file="encoded/new.mp4")
                    locked.set()
                    delete_waited_for_the_publication.append(self._another_connection_waits_for_a_lock())
            finally:
                connections.close_all()

        publisher = threading.Thread(target=publish)
        publisher.start()
        self.assertTrue(locked.wait(5))
        delete()
        publisher.join()
        self.assertEqual(delete_waited_for_the_publication, [True])

    @staticmethod
    def _another_connection_waits_for_a_lock(timeout_seconds=5):
        deadline = timezone.now() + timezone.timedelta(seconds=timeout_seconds)
        with connection.cursor() as cursor:
            while timezone.now() < deadline:
                cursor.execute(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE wait_event_type = 'Lock' AND datname = current_database() AND pid <> pg_backend_pid()"
                )
                if cursor.fetchone()[0]:
                    return True
                threading.Event().wait(0.02)
        return False

    def test_the_dead_encode_check_keeps_a_rendition_published_while_it_deletes(self):
        slow = self._encoding(status="running")
        Encoding.objects.filter(pk=slow.pk).update(update_date=timezone.now() - STALE)

        with patch.object(tasks.encode_media, "apply_async"):
            self._published_by_another_connection_while(slow, tasks.check_running_states)

        self.assertTrue(Encoding.objects.filter(pk=slow.pk, status="success").exists())

    def test_a_starting_encode_keeps_a_sibling_published_while_it_deletes(self):
        sibling = self._encoding(status="running")
        starting = self._encoding()
        sibling_while_starting_encodes = []
        FfmpegStandIn.while_encoding = lambda: sibling_while_starting_encodes.append(
            Encoding.objects.filter(pk=sibling.pk).values_list("status", flat=True).first()
        )

        self._published_by_another_connection_while(sibling, lambda: self._encode(starting))

        self.assertEqual(sibling_while_starting_encodes, ["success"])
