import json
import os
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings
from redis.exceptions import ConnectionError as BrokerConnectionError

from cms import celery_app
from cms.redis_telemetry import observability_redis
from files import tasks
from files.models import EncodeProfile, Encoding
from files.tests.helpers import create_test_media, create_test_user

PRIORITY_STEPS = (9, 6, 3, 0)
PUBLISHERS_STOPPED = "--web-beat-and-workers-stopped"


class BrokerStub:
    """The broker's Redis: one list of messages per queue and priority step, and the hash of unacked deliveries."""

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
        """The encoding id of each encode sent, in order."""
        return [call.kwargs["args"][2] for call in self.encode_queue.call_args_list]

    def _resend_lost_encodings(self, *args, publishers_confirmed_stopped=(PUBLISHERS_STOPPED,)):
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

        self.assertEqual(self._sent(), [lost.id])
        self.assertEqual(Encoding.objects.get(pk=lost.pk).task_dispatched, True)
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

        self.assertEqual(self._sent(), [first.id])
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
        self.assertEqual(self._sent(), [newer.id])
        self.assertFalse(Encoding.objects.filter(pk=older.pk).exists())
        self.assertIn(
            f"encoding={older.id} media={self.media.friendly_token} action=drop reason=newer_lost_encode "
            "result=dropped",
            output,
        )
        self.assertIn("lost=2 dropped=1 resent=1 deferred=0 skipped=0 mode=resend", output)

    def test_leaves_a_lost_row_that_a_process_saved_after_the_command_read_it(self, ping):
        older = self._encoding(task_id="lost-first")
        newer = self._encoding(task_id="lost-later")

        def a_process_saves_both_rows_while_the_broker_is_read():
            for encoding in Encoding.objects.filter(pk__in=[older.id, newer.id]):
                encoding.save(update_fields=["update_date"])
            return {}

        with patch(
            "files.management.commands.resend_lost_encodings._messages_at_the_broker",
            side_effect=a_process_saves_both_rows_while_the_broker_is_read,
        ):
            output = self._run("--resend")

        self.encode_queue.assert_not_called()
        self.assertEqual(Encoding.objects.filter(pk__in=[older.id, newer.id], task_dispatched=True).count(), 2)
        self.assertIn(
            f"encoding={older.id} media={self.media.friendly_token} action=drop reason=newer_lost_encode "
            "result=skipped",
            output,
        )
        self.assertIn(f"encoding={newer.id} media={self.media.friendly_token} action=resend result=skipped", output)
        self.assertIn("lost=2 dropped=0 resent=0 deferred=0 skipped=2 mode=resend", output)

    def test_resends_every_lost_chunk_of_a_profile(self, ping):
        chunks = [
            self._encoding(task_id=f"lost-{part}", chunk=True, chunk_file_path=f"/media/chunks/0{part}_source.mkv")
            for part in (1, 2)
        ]

        output = self._run("--resend")

        self.assertEqual(sorted(self._sent()), [chunk.id for chunk in chunks])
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

        self.assertEqual(self._sent(), [lost.id])
        self.assertEqual(Encoding.objects.get(pk=lost_beside_a_running_copy.pk).task_id, "lost-1")
        self.assertIn("lost=2 dropped=0 resent=1 deferred=0 skipped=1 mode=resend", output)

    def _chunk(self, version, part, profile=None, encoded=False):
        """A lost chunk of one chunkize run, or an encoded one. Each run has its own chunk files and chunks_info."""
        paths = [f"/media/chunks/{version}_0{number}_source.mkv" for number in (1, 2)]
        chunk = self._encoding(
            profile=profile or self.profile,
            chunk=True,
            chunk_file_path=paths[part - 1],
            chunks_info=json.dumps({path: f"{version}-md5-{number}" for number, path in enumerate(paths)}),
        )
        if encoded:
            # An update, so the save signal does not merge the group in the middle of the arrangement
            Encoding.objects.filter(pk=chunk.pk).update(
                status="success", task_id=f"{version}-{part}", media_file=f"encoded/{version}_0{part}.mp4"
            )
        return chunk

    @override_settings(MAX_USER_CONCURRENT_ENCODES=10)
    def test_leaves_a_profile_alone_while_it_has_more_than_one_unfinished_encode_group(self, ping):
        """A merge deletes every older row of its profile, so one resent group can delete another and its chunks."""
        profiles = [
            EncodeProfile.objects.create(
                name=f"h264-{resolution}", extension="mp4", codec="h264", resolution=resolution
            )
            for resolution in (240, 360, 480)
        ]
        two_lost_groups = [self._chunk(version, part) for version in ("old", "new") for part in (1, 2)]
        lost_beside_an_unmerged_group = self._chunk("new", 1, profile=profiles[0])
        self._chunk("old", 1, profile=profiles[0], encoded=True)
        self._chunk("old", 2, profile=profiles[0], encoded=True)
        lost_beside_a_deferred_whole_file = self._chunk("new", 1, profile=profiles[1])
        Encoding.objects.create(media=self.media, profile=profiles[1], task_dispatched=False)
        lost_beside_its_own_finished_chunk = self._chunk("new", 1, profile=profiles[2])
        self._chunk("new", 2, profile=profiles[2], encoded=True)
        skipped = [*two_lost_groups, lost_beside_an_unmerged_group, lost_beside_a_deferred_whole_file]
        rows_before = [row for row in self._rows() if row[0] != lost_beside_its_own_finished_chunk.id]

        dry_run = self._run()
        output = self._run("--resend")

        self.assertEqual(self._sent(), [lost_beside_its_own_finished_chunk.id])
        self.assertEqual([row for row in self._rows() if row[0] != lost_beside_its_own_finished_chunk.id], rows_before)
        for report in (dry_run, output):
            for encoding in skipped:
                self.assertIn(
                    f"encoding={encoding.id} media={self.media.friendly_token} action=skip "
                    "reason=several_unfinished_groups result=skipped",
                    report,
                )
        self.assertIn("lost=7 dropped=0 resent=1 deferred=0 skipped=6 mode=resend", output)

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
        rows_before = self._rows()

        dry_run = self._run()
        output = self._run("--resend")

        self.encode_queue.assert_not_called()
        self.assertEqual(self._rows(), rows_before)
        for report in (dry_run, output):
            for encoding in [*lost_whole_files, lost_chunk]:
                self.assertIn(
                    f"encoding={encoding.id} media={self.media.friendly_token} action=skip "
                    "reason=several_unfinished_groups result=skipped",
                    report,
                )
        self.assertIn("lost=4 dropped=0 resent=0 deferred=0 skipped=4 mode=resend", output)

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
        tasks.encode_media.push_request(id="resent-task", retries=0)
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

    def test_a_profile_whose_rendition_cannot_be_checked_is_left_alone(self, kill_ffmpeg, hls, ping):
        """A forced encode would delete a rendition that may play, so only a missing file counts as gone."""
        playable = self._playable()
        lost = [self._encoding(task_id="lost-older"), self._encoding(task_id="lost-newer")]
        rows_before = list(Encoding.objects.order_by("id").values_list("id", "status", "task_dispatched"))
        rendition_path = str(self.media_root / "encoded" / "plays")
        real_stat = os.stat

        def stat_denied_on_the_rendition(path, *args, **kwargs):
            if os.fspath(path) == rendition_path:
                raise PermissionError(13, "Permission denied", rendition_path)
            return real_stat(path, *args, **kwargs)

        with patch("os.stat", side_effect=stat_denied_on_the_rendition):
            dry_run = self._resend_lost_encodings()
            output = self._resend_lost_encodings("--resend")

        self.encode_queue.assert_not_called()
        self.assertEqual(
            list(Encoding.objects.order_by("id").values_list("id", "status", "task_dispatched")), rows_before
        )
        self.assertEqual(Encoding.objects.get(pk=playable.pk).status, "success")
        for report in (dry_run, output):
            for encoding in lost:
                self.assertIn(
                    f"encoding={encoding.id} media={self.media.friendly_token} action=skip "
                    "reason=rendition_unreadable result=skipped",
                    report,
                )
        self.assertIn("lost=2 dropped=0 resent=0 deferred=0 skipped=2 mode=resend", output)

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
