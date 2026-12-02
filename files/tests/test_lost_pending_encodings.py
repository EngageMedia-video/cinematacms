import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from redis.exceptions import ConnectionError as BrokerConnectionError

from cms import celery_app
from cms.redis_telemetry import observability_redis
from files import tasks
from files.management.commands.resend_lost_encodings import RECENT_DISPATCH_SECONDS
from files.models import ENCODE_PRIORITY_FIRST, EncodeProfile, Encoding
from files.tests.helpers import create_test_media, create_test_user

PRIORITY_STEPS = (9, 6, 3, 0)
PUBLISHERS_STOPPED = "--web-beat-and-workers-stopped"


class BrokerStub:
    """The broker's Redis: one list of task ids per queue and priority step, and the hash of unacked deliveries."""

    def __init__(self):
        self.lists = {}
        self.unacked = {}
        self.unreadable = False

    def publish(self, args=None, kwargs=None, task_id=None, priority=0, queue="long_tasks", **options):
        step = next(step for step in PRIORITY_STEPS if step <= priority)
        name = f"{queue}\x06\x16{step}" if step else queue
        self.lists.setdefault(name, []).insert(0, task_id)

    def llen(self, name):
        if self.unreadable:
            raise BrokerConnectionError("broker unavailable")
        return len(self.lists.get(name, []))

    def hlen(self, name):
        if self.unreadable:
            raise BrokerConnectionError("broker unavailable")
        return len(self.unacked) if name == "unacked" else 0

    def purge(self):
        self.lists.clear()

    def queued_task_ids(self):
        return [task_id for task_ids in self.lists.values() for task_id in task_ids]

    def deliver_every_message_to_a_worker(self):
        for name in list(self.lists):
            for task_id in self.lists.pop(name):
                self.unacked[task_id] = name


class EncodingRowsMixin:
    def setUp(self):
        self.media = create_test_media(create_test_user(), video_height=1080, media_file="original/source.mp4")
        self.profile = EncodeProfile.objects.create(name="h264-720", extension="mp4", codec="h264", resolution=720)
        self.broker = BrokerStub()
        patches = (
            patch.object(observability_redis, "broker", self.broker),
            patch.object(tasks.encode_media, "apply_async", side_effect=self.broker.publish),
        )
        for boundary in patches:
            self.addCleanup(boundary.stop)
        self.encode_queue = [boundary.start() for boundary in patches][-1]

    def _encoding(self, **fields):
        """A row whose message was sent."""
        fields = {"profile": self.profile, "status": "pending", "task_dispatched": True, **fields}
        return Encoding.objects.create(media=self.media, **fields)

    def _dispatched_encoding(self, profile=None, media=None):
        encoding = Encoding.objects.create(
            media=media or self.media, profile=profile or self.profile, task_dispatched=False
        )
        tasks.dispatch_deferred_encodings()
        encoding.refresh_from_db()
        return encoding

    def _sent(self):
        return [(call.kwargs["args"][2], call.kwargs["task_id"]) for call in self.encode_queue.call_args_list]

    def _resend_lost_encodings(self, *args, publishers_confirmed_stopped=(PUBLISHERS_STOPPED,)):
        """Run the command as an operator does, once the publishers stopped longer ago than a send can take."""
        stopped_at = timezone.now() - timedelta(seconds=RECENT_DISPATCH_SECONDS + 60)
        Encoding.objects.filter(update_date__gt=stopped_at).update(update_date=stopped_at)
        out = StringIO()
        call_command("resend_lost_encodings", *publishers_confirmed_stopped, *args, stdout=out)
        return out.getvalue()


class EncodeTaskDeliveryTests(SimpleTestCase):
    """The broker delivers encode_media as it does on main."""

    def test_encode_media_is_acknowledged_when_it_starts_and_no_worker_returns_it_to_the_queue(self):
        encode = tasks.encode_media

        self.assertIs(encode.acks_late, False)
        self.assertFalse(encode.reject_on_worker_lost)
        self.assertEqual(
            (encode.queue, encode.soft_time_limit, encode.time_limit),
            ("long_tasks", settings.CELERY_SOFT_TIME_LIMIT, None),
        )

    def test_a_worker_takes_one_encode_ahead_per_process_and_the_broker_returns_it_after_a_day(self):
        self.assertEqual(celery_app.conf.worker_prefetch_multiplier, 1)
        self.assertEqual(celery_app.conf.broker_transport_options, {"visibility_timeout": 24 * 60 * 60})


@patch("files.tasks.kill_ffmpeg_process")
@patch("files.tasks.produce_ffmpeg_commands", return_value=[])
class EncodeDispatchTests(EncodingRowsMixin, TestCase):
    """A dispatch records what it sent on the row, and takes the row back only when no worker started it."""

    def _deliver(self, encoding_id, task_id):
        return tasks.encode_media.apply(
            args=[self.media.friendly_token, self.profile.id, encoding_id, "url"], task_id=task_id
        ).result

    def _deferred_long_ago(self):
        encoding = self._encoding(task_dispatched=False)
        Encoding.objects.filter(pk=encoding.pk).update(update_date=timezone.now() - timedelta(days=3))
        return encoding

    def _dispatch_from_the_drain(self):
        encoding = self._deferred_long_ago()
        tasks.dispatch_deferred_encodings()
        return encoding

    def _dispatch_from_an_upload(self):
        encoding = self._deferred_long_ago()
        self.media._dispatch_encoding(encoding, self.profile, force=True)
        return encoding

    def _remove(self, encoding):
        with patch("files.models._schedule_storage_usage_refresh_for_media"):
            encoding.delete()

    def test_a_dispatch_records_the_task_it_sent_and_when_it_sent_it(self, commands, kill_ffmpeg):
        for dispatch in (self._dispatch_from_the_drain, self._dispatch_from_an_upload):
            with self.subTest(dispatch.__name__):
                self.encode_queue.reset_mock()

                encoding = dispatch()

                ((_, task_id),) = self._sent()
                encoding.refresh_from_db()
                self.assertEqual((encoding.task_dispatched, encoding.task_id), (True, task_id))
                self.assertLess(timezone.now() - encoding.update_date, timedelta(minutes=1))
                self._remove(encoding)

    def test_a_dispatch_whose_send_raised_leaves_its_row_deferred(self, commands, kill_ffmpeg):
        self.encode_queue.side_effect = BrokerConnectionError("broker unavailable")

        for dispatch in (self._dispatch_from_the_drain, self._dispatch_from_an_upload):
            with self.subTest(dispatch.__name__):
                encoding = dispatch()

                encoding.refresh_from_db()
                self.assertEqual((encoding.status, encoding.task_dispatched, encoding.task_id), ("pending", False, ""))
                self._remove(encoding)

    def test_a_send_that_raised_late_does_not_mark_a_started_row_deferred(self, commands, kill_ffmpeg):
        def a_worker_starts_the_row_before_the_send_raises(*args, **kwargs):
            self._deliver(kwargs["args"][2], kwargs["task_id"])
            raise BrokerConnectionError("publish timed out")

        for dispatch in (self._dispatch_from_the_drain, self._dispatch_from_an_upload):
            with self.subTest(dispatch.__name__):
                self.encode_queue.reset_mock()
                self.encode_queue.side_effect = a_worker_starts_the_row_before_the_send_raises

                encoding = dispatch()

                ((_, task_id),) = self._sent()
                encoding.refresh_from_db()
                self.assertEqual((encoding.status, encoding.task_dispatched, encoding.task_id), ("fail", True, task_id))

    @override_settings(MAX_USER_CONCURRENT_ENCODES=1)
    def test_a_drain_whose_send_raised_leaves_its_row_to_the_next_drain_after_another_drain_died_on_it(
        self, commands, kill_ffmpeg
    ):
        """An upload over the rate limit defers a row the stalled drain claimed, and a second drain dies sending it."""

        class DrainDied(BaseException):
            pass

        encoding = self._deferred_long_ago()

        def the_first_drain_stalls_until_a_second_drain_died_on_the_row(*args, **message):
            self.encode_queue.side_effect = DrainDied
            self.media._dispatch_encoding(Encoding.objects.get(pk=encoding.pk), self.profile, force=True)
            with self.assertRaises(DrainDied):
                tasks._dispatch_deferred_encodings_inner()
            raise BrokerConnectionError("publish timed out")

        self.encode_queue.side_effect = the_first_drain_stalls_until_a_second_drain_died_on_the_row
        tasks._dispatch_deferred_encodings_inner()
        self.encode_queue.side_effect = self.broker.publish
        tasks._dispatch_deferred_encodings_inner()

        (queued_task_id,) = self.broker.queued_task_ids()
        encoding.refresh_from_db()
        self.assertEqual((encoding.task_dispatched, encoding.task_id), (True, queued_task_id))


class PreviewPriorityTests(EncodingRowsMixin, TestCase):
    """The GIF preview goes out ahead of the video encodes whichever path sends it."""

    def setUp(self):
        super().setUp()
        self.preview = EncodeProfile.objects.create(name="preview", extension="gif", codec="", resolution=480)

    def _sent_priorities(self):
        return {call.kwargs["args"][1]: call.kwargs["priority"] for call in self.encode_queue.call_args_list}

    def test_an_upload_sends_the_preview_first(self):
        self.media.encode(profiles=[self.preview, self.profile])

        self.assertEqual(self._sent_priorities()[self.preview.id], ENCODE_PRIORITY_FIRST)

    def test_a_long_upload_sends_the_preview_first(self):
        self.media.duration = settings.CHUNKIZE_VIDEO_DURATION + 1
        with patch.object(tasks.chunkize_media, "delay"):
            self.media.encode(profiles=[self.preview, self.profile])

        self.assertEqual(self._sent_priorities()[self.preview.id], ENCODE_PRIORITY_FIRST)

    def test_the_drain_sends_a_deferred_preview_first(self):
        self._dispatched_encoding(profile=self.preview)

        self.assertEqual(self._sent_priorities()[self.preview.id], ENCODE_PRIORITY_FIRST)


@patch.object(celery_app.control, "ping", return_value=[])
class ResendLostEncodingsCommandTests(EncodingRowsMixin, TestCase):
    """After a purge with every worker stopped, the operator resends the dispatched encodes whose message is gone."""

    def _run(self, *args, publishers_confirmed_stopped=(PUBLISHERS_STOPPED,)):
        return self._resend_lost_encodings(*args, publishers_confirmed_stopped=publishers_confirmed_stopped)

    def _rows(self):
        return list(Encoding.objects.order_by("id").values_list("id", "status", "task_dispatched", "task_id"))

    def test_a_dry_run_lists_the_lost_encodes_and_changes_nothing(self, ping):
        lost = self._dispatched_encoding()
        self.broker.purge()
        self.encode_queue.reset_mock()
        rows_before = self._rows()

        output = self._run()

        self.assertIn(
            f"encoding={lost.id} media={self.media.friendly_token} action=would_resend result=dry_run", output
        )
        self.assertIn("lost=1 dropped=0 resent=0 deferred=0 skipped=0 mode=dry_run", output)
        self.assertEqual(self._rows(), rows_before)
        self.encode_queue.assert_not_called()

    def test_resends_the_dispatched_encodes_and_leaves_deferred_and_running_ones_alone(self, ping):
        other_profiles = [
            EncodeProfile.objects.create(
                name=f"h264-{resolution}", extension="mp4", codec="h264", resolution=resolution
            )
            for resolution in (240, 360)
        ]
        lost = self._dispatched_encoding()
        self.broker.purge()
        deferred = Encoding.objects.create(media=self.media, profile=other_profiles[0], task_dispatched=False)
        running = self._encoding(profile=other_profiles[1], status="running", task_id="running-task")
        untouched_before = [row for row in self._rows() if row[0] in {deferred.id, running.id}]
        self.encode_queue.reset_mock()

        output = self._run("--resend")

        ((resent_id, resent_task_id),) = self._sent()
        self.assertEqual(resent_id, lost.id)
        self.assertNotIn(resent_task_id, {lost.task_id, ""})
        self.assertEqual(Encoding.objects.get(pk=lost.pk).task_id, resent_task_id)
        self.assertEqual([row for row in self._rows() if row[0] != lost.id], untouched_before)
        self.assertIn("lost=1 dropped=0 resent=1 deferred=0 skipped=0 mode=resend", output)

    def test_a_resent_encode_keeps_the_priority_its_upload_sent_it_with(self, ping):
        preview = EncodeProfile.objects.create(name="preview", extension="gif", codec="", resolution=480)
        low = EncodeProfile.objects.create(name="h264-360", extension="mp4", codec="h264", resolution=360)
        self.media.encode(profiles=[preview, low, self.profile])
        uploaded_with = {call.kwargs["args"][1]: call.kwargs["priority"] for call in self.encode_queue.call_args_list}
        self.broker.purge()
        self.encode_queue.reset_mock()

        self._run("--resend")

        resent_with = {call.kwargs["args"][1]: call.kwargs["priority"] for call in self.encode_queue.call_args_list}
        self.assertEqual(resent_with, uploaded_with)
        self.assertEqual(resent_with[preview.id], ENCODE_PRIORITY_FIRST)

    def test_a_resent_chunk_is_sent_as_the_same_chunk(self, ping):
        chunk = self._dispatched_encoding()
        Encoding.objects.filter(pk=chunk.pk).update(chunk=True, chunk_file_path="/media/chunks/01_source.mkv")
        self.broker.purge()
        self.encode_queue.reset_mock()

        self._run("--resend")

        (call,) = self.encode_queue.call_args_list
        self.assertEqual(call.kwargs["args"][2], chunk.id)
        self.assertEqual(
            call.kwargs["kwargs"], {"force": True, "chunk": True, "chunk_file_path": "/media/chunks/01_source.mkv"}
        )

    @override_settings(MAX_USER_CONCURRENT_ENCODES=1)
    def test_a_lost_encode_over_the_rate_limit_is_left_for_the_drain(self, ping):
        first = self._dispatched_encoding()
        second = self._encoding(
            profile=EncodeProfile.objects.create(name="h264-480", extension="mp4", resolution=480), task_id="lost"
        )
        self.broker.purge()
        self.encode_queue.reset_mock()

        output = self._run("--resend")

        self.assertEqual([encoding_id for encoding_id, _ in self._sent()], [first.id])
        self.assertEqual(Encoding.objects.get(pk=second.pk).task_dispatched, False)
        self.assertIn("lost=2 dropped=0 resent=1 deferred=1 skipped=0 mode=resend", output)

    def test_resends_only_the_newest_lost_encode_of_a_profile(self, ping):
        older = self._encoding(task_id="lost-first")
        newer = self._encoding(task_id="lost-later")

        dry_run = self._run()
        output = self._run("--resend")

        self.assertIn(
            f"encoding={older.id} media={self.media.friendly_token} action=would_drop reason=newer_lost_encode "
            "result=dry_run",
            dry_run,
        )
        self.assertEqual([encoding_id for encoding_id, _ in self._sent()], [newer.id])
        self.assertFalse(Encoding.objects.filter(pk=older.pk).exists())
        self.assertIn(
            f"encoding={older.id} media={self.media.friendly_token} action=drop reason=newer_lost_encode "
            "result=dropped",
            output,
        )
        self.assertIn("lost=2 dropped=1 resent=1 deferred=0 skipped=0 mode=resend", output)

    def test_resends_every_lost_chunk_of_a_profile(self, ping):
        chunks = [
            self._encoding(task_id=f"lost-{part}", chunk=True, chunk_file_path=f"/media/chunks/0{part}_source.mkv")
            for part in (1, 2)
        ]

        output = self._run("--resend")

        self.assertEqual(sorted(encoding_id for encoding_id, _ in self._sent()), [chunk.id for chunk in chunks])
        self.assertIn("lost=2 dropped=0 resent=2 deferred=0 skipped=0 mode=resend", output)

    def test_a_lost_encode_is_left_alone_while_another_encode_of_its_profile_is_deferred_or_running(self, ping):
        """The other encode publishes the profile, and a resent one would publish a second rendition beside it."""
        low = EncodeProfile.objects.create(name="h264-360", extension="mp4", codec="h264", resolution=360)
        Encoding.objects.create(media=self.media, profile=low, task_dispatched=False)
        self._encoding(status="running", task_id="running-task")
        lost = [
            self._encoding(task_id="lost-older"),
            self._encoding(task_id="lost-newer"),
            self._encoding(profile=low, task_id="lost-beside-a-deferred-encode"),
        ]
        rows_before = self._rows()

        dry_run = self._run()
        output = self._run("--resend")

        self.encode_queue.assert_not_called()
        self.assertEqual(self._rows(), rows_before)
        for report, mode in ((dry_run, "dry_run"), (output, "resend")):
            for encoding in lost:
                self.assertIn(
                    f"encoding={encoding.id} media={self.media.friendly_token} action=skip "
                    "reason=another_encode_active result=skipped",
                    report,
                )
            self.assertIn(f"lost=3 dropped=0 resent=0 deferred=0 skipped=3 mode={mode}", report)

    def test_a_lost_chunk_is_left_alone_only_while_another_encode_of_the_same_chunk_runs(self, ping):
        lost_beside_a_running_copy, lost = (
            self._encoding(task_id=f"lost-{part}", chunk=True, chunk_file_path=f"/media/chunks/0{part}_source.mkv")
            for part in (1, 2)
        )
        self._encoding(status="running", task_id="running", chunk=True, chunk_file_path="/media/chunks/01_source.mkv")

        output = self._run("--resend")

        self.assertEqual([encoding_id for encoding_id, _ in self._sent()], [lost.id])
        self.assertEqual(Encoding.objects.get(pk=lost_beside_a_running_copy.pk).task_id, "lost-1")
        self.assertIn("lost=2 dropped=0 resent=1 deferred=0 skipped=1 mode=resend", output)

    def test_a_lost_encode_of_a_whole_file_is_left_alone_while_its_profile_has_chunks(self, ping):
        """A resent whole-file encode deletes every other row of its profile, the chunks a concatenation needs too."""
        profiles = {
            status: EncodeProfile.objects.create(
                name=f"h264-{resolution}", extension="mp4", codec="h264", resolution=resolution
            )
            for status, resolution in (("success", 240), ("running", 360), ("pending", 480))
        }
        for status, profile in profiles.items():
            if status != "pending":
                self._encoding(
                    profile=profile,
                    status=status,
                    task_id=f"{status}-chunk",
                    chunk=True,
                    chunk_file_path="/media/chunks/01_source.mkv",
                )
        lost_chunk = self._encoding(
            profile=profiles["pending"], task_id="lost-chunk", chunk=True, chunk_file_path="/media/chunks/01_source.mkv"
        )
        lost_whole_files = [
            self._encoding(profile=profile, task_id=f"lost-whole-file-{status}") for status, profile in profiles.items()
        ]
        rows_before = [row for row in self._rows() if row[0] != lost_chunk.id]

        dry_run = self._run()
        output = self._run("--resend")

        self.assertEqual([encoding_id for encoding_id, _ in self._sent()], [lost_chunk.id])
        self.assertEqual([row for row in self._rows() if row[0] != lost_chunk.id], rows_before)
        for report in (dry_run, output):
            for encoding in lost_whole_files:
                self.assertIn(
                    f"encoding={encoding.id} media={self.media.friendly_token} action=skip "
                    "reason=profile_has_chunks result=skipped",
                    report,
                )
        self.assertIn("lost=4 dropped=0 resent=1 deferred=0 skipped=3 mode=resend", output)

    def test_refuses_until_the_operator_confirms_that_every_publisher_and_worker_is_stopped(self, ping):
        self._dispatched_encoding()
        self.broker.purge()
        self.encode_queue.reset_mock()
        rows_before = self._rows()

        for args in ((), ("--resend",)):
            with self.subTest(args=args), self.assertRaisesMessage(CommandError, PUBLISHERS_STOPPED):
                self._run(*args, publishers_confirmed_stopped=())

        self.assertEqual(self._rows(), rows_before)
        self.encode_queue.assert_not_called()
        ping.assert_not_called()

    def test_refuses_until_the_workers_emptied_every_queue_and_acknowledged_every_delivery(self, ping):
        """A message left at the broker can still create rows a resent encode deletes, such as chunks."""
        self._encoding(task_id="lost")
        rows_before = self._rows()
        leftovers = {
            "short_tasks": lambda: self.broker.publish(
                [self.media.friendly_token, [self.profile.id]],
                task_id="chunkize",
                task="chunkize_media",
                queue="short_tasks",
            ),
            "whisper_tasks": lambda: self.broker.publish(["token"], task_id="w", priority=6, queue="whisper_tasks"),
            "unacked": lambda: (
                self.broker.publish(["token"], task_id="mail", task="send_email", queue="email_tasks"),
                self.broker.deliver_every_message_to_a_worker(),
            ),
        }

        for key, leave_a_message in leftovers.items():
            with self.subTest(key):
                self.broker.lists.clear()
                self.broker.unacked.clear()
                leave_a_message()

                with self.assertRaisesMessage(CommandError, key):
                    self._run("--resend")

        self.assertEqual(self._rows(), rows_before)
        self.encode_queue.assert_not_called()

    def test_refuses_while_a_worker_answers(self, ping):
        ping.return_value = [{"long@host": {"ok": "pong"}}]
        self._dispatched_encoding()
        self.broker.purge()
        self.encode_queue.reset_mock()
        rows_before = self._rows()

        for args in ((), ("--resend",)):
            with self.subTest(args=args), self.assertRaisesMessage(CommandError, "long@host"):
                self._run(*args)

        self.assertEqual(self._rows(), rows_before)
        self.encode_queue.assert_not_called()

    def test_refuses_when_the_workers_or_the_broker_cannot_be_read(self, ping):
        self._dispatched_encoding()
        self.broker.purge()
        self.encode_queue.reset_mock()
        rows_before = self._rows()

        def unreadable_broker():
            self.broker.unreadable = True

        def ping_fails():
            self.broker.unreadable = False
            ping.side_effect = BrokerConnectionError("broker unavailable")

        for make_unreadable in (unreadable_broker, ping_fails):
            with self.subTest(make_unreadable.__name__):
                make_unreadable()
                with self.assertRaises(BrokerConnectionError):
                    self._run("--resend")

        self.assertEqual(self._rows(), rows_before)
        self.encode_queue.assert_not_called()


@patch.object(celery_app.control, "ping", return_value=[])
@patch("files.tasks.create_hls.delay")
@patch("files.tasks.kill_ffmpeg_process")
class PlayableRenditionTests(EncodingRowsMixin, TestCase):
    """A resend never removes a rendition that plays."""

    def setUp(self):
        super().setUp()
        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        media_root_setting = override_settings(MEDIA_ROOT=media_root.name)
        media_root_setting.enable()
        self.addCleanup(media_root_setting.disable)
        self.media_root = Path(media_root.name)

    def _playable(self, profile=None, **fields):
        rendition = self.media_root / "encoded" / "plays"
        rendition.parent.mkdir(exist_ok=True)
        rendition.write_bytes(b"rendition")
        return self._encoding(profile=profile or self.profile, status="success", media_file="encoded/plays", **fields)

    def _deliver_sent(self, call):
        tasks.encode_media.push_request(id=call.kwargs["task_id"], retries=0)
        try:
            return tasks.encode_media.run(*call.kwargs["args"], **call.kwargs["kwargs"])
        finally:
            tasks.encode_media.pop_request()

    def test_a_lost_encode_of_a_profile_that_plays_is_dropped_and_the_rendition_kept(self, kill_ffmpeg, hls, ping):
        playable = self._playable()
        lost = self._dispatched_encoding()
        self.broker.purge()
        self.encode_queue.reset_mock()

        output = self._resend_lost_encodings("--resend")

        self.encode_queue.assert_not_called()
        self.assertFalse(Encoding.objects.filter(pk=lost.pk).exists())
        self.assertEqual(Encoding.objects.get(pk=playable.pk).status, "success")
        self.assertIn(f"encoding={lost.id} media={self.media.friendly_token} action=drop", output)
        self.assertIn("lost=1 dropped=1 resent=0 deferred=0 skipped=0 mode=resend", output)

    @patch("files.tasks.produce_ffmpeg_commands", return_value=[])
    def test_a_lost_encode_beside_a_finished_encode_whose_file_is_gone_is_resent(
        self, commands, kill_ffmpeg, hls, ping
    ):
        """A rolled-back media delete can unlink the file of a finished encode, and then nothing plays."""
        without_a_file = self._playable()
        (self.media_root / "encoded" / "plays").unlink()
        lost = self._dispatched_encoding()
        self.broker.purge()
        self.encode_queue.reset_mock()

        output = self._resend_lost_encodings("--resend")

        (resent,) = self.encode_queue.call_args_list
        self.assertEqual(resent.kwargs["args"][2], lost.id)
        self.assertIn("lost=1 dropped=0 resent=1 deferred=0 skipped=0 mode=resend", output)
        self._deliver_sent(resent)
        self.assertFalse(Encoding.objects.filter(pk=without_a_file.pk).exists())

    @override_settings(MAX_USER_CONCURRENT_ENCODES=1)
    @patch("files.tasks.produce_ffmpeg_commands", return_value=[])
    def test_a_resend_the_drain_sends_later_keeps_every_rendition_that_plays(self, commands, kill_ffmpeg, hls, ping):
        profiles = [
            EncodeProfile.objects.create(
                name=f"h264-{resolution}", extension="mp4", codec="h264", resolution=resolution
            )
            for resolution in (240, 480)
        ]
        playable = self._playable()
        resent_at_once = self._dispatched_encoding(profile=profiles[0])
        resent_by_the_drain = self._encoding(profile=profiles[1], task_id="lost")
        superseded = self._encoding(task_id="lost-too")
        self.broker.purge()
        self.encode_queue.reset_mock()

        self._resend_lost_encodings("--resend")
        sent = []
        while self.encode_queue.call_args_list:
            calls = self.encode_queue.call_args_list
            self.encode_queue.reset_mock()
            for call in calls:
                sent.append(call.kwargs["args"][2])
                self._deliver_sent(call)
            tasks.dispatch_deferred_encodings()

        self.assertEqual(sent, [resent_at_once.id, resent_by_the_drain.id])
        self.assertEqual(Encoding.objects.get(pk=playable.pk).status, "success")
        self.assertFalse(Encoding.objects.filter(pk=superseded.pk).exists())

    def test_an_encode_whose_publisher_is_still_sending_it_is_left_alone(self, kill_ffmpeg, hls, ping):
        self._playable()
        reencode = Encoding.objects.create(media=self.media, profile=self.profile, task_dispatched=False)
        Encoding.objects.filter(pk=reencode.pk).update(update_date=timezone.now() - timedelta(days=3))
        reports = []

        def the_operator_resends_while_the_message_is_on_its_way(*args, **message):
            out = StringIO()
            call_command("resend_lost_encodings", PUBLISHERS_STOPPED, "--resend", stdout=out)
            reports.append(out.getvalue())
            self.broker.publish(*args, **message)

        self.encode_queue.side_effect = the_operator_resends_while_the_message_is_on_its_way

        self.assertTrue(self.media._dispatch_encoding(reencode, self.profile, force=True))

        (report,) = reports
        self.assertIn(
            f"encoding={reencode.id} media={self.media.friendly_token} action=skip reason=dispatched_recently", report
        )
        self.assertIn("lost=1 dropped=0 resent=0 deferred=0 skipped=1 mode=resend", report)
        (sent,) = self.encode_queue.call_args_list
        self.assertEqual(Encoding.objects.get(pk=reencode.pk).task_id, sent.kwargs["task_id"])
