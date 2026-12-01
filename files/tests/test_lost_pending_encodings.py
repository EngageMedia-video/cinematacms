import base64
import json
import shutil
import tempfile
import uuid
from datetime import timedelta
from io import StringIO
from pathlib import Path
from threading import Event, Thread, get_ident
from unittest.mock import patch

from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection
from django.db.models.signals import pre_delete
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from redis.exceptions import ConnectionError as BrokerConnectionError

from cms import celery_app
from cms.redis_telemetry import observability_redis
from files import tasks
from files.management.commands.resend_lost_encodings import RECENT_DISPATCH_SECONDS
from files.models import ENCODE_PRIORITY_FIRST, EncodeProfile, Encoding, Media
from files.tests.helpers import create_test_media, create_test_user

PRIORITY_STEPS = (9, 6, 3, 0)
PUBLISHERS_STOPPED = "--web-beat-and-workers-stopped"


def encode_message(task_id, args, kwargs=None, priority=0, task="encode_media"):
    """Build a task message as kombu's Redis transport stores it (kombu 5.6, task protocol 2)."""
    body = json.dumps([args, kwargs or {"force": True}, {"callbacks": None, "errbacks": None}])
    return {
        "body": base64.b64encode(body.encode()).decode(),
        "content-encoding": "utf-8",
        "content-type": "application/json",
        "headers": {"lang": "py", "task": task, "id": task_id, "retries": 0, "root_id": task_id},
        "properties": {
            "correlation_id": task_id,
            "delivery_info": {"exchange": "", "routing_key": "long_tasks"},
            "priority": priority,
            "body_encoding": "base64",
            "delivery_tag": uuid.uuid4().hex,
        },
    }


class BrokerStub:
    """The broker's Redis: one list per priority step of long_tasks, and the hash of delivered, unacked messages."""

    def __init__(self):
        self.lists = {}
        self.unacked = {}
        self.unreadable = False
        self.transferred_deliveries = 0

    def publish(self, args, kwargs=None, task_id=None, priority=0, task="encode_media", **options):
        step = next(step for step in PRIORITY_STEPS if step <= priority)
        name = f"long_tasks\x06\x16{step}" if step else "long_tasks"
        self.lists.setdefault(name, []).insert(0, json.dumps(encode_message(task_id, args, kwargs, priority, task)))

    def purge(self):
        self.lists.clear()

    def deliver_every_message_to_a_worker(self):
        for name in list(self.lists):
            for message in self.lists.pop(name):
                self.unacked[uuid.uuid4().hex] = json.dumps([json.loads(message), "", "long_tasks"])

    def transaction(self, read, *watched):
        """Run read as redis-py does: commands before multi() answer at once, those after it in one MULTI."""
        if self.unreadable:
            raise BrokerConnectionError("broker unavailable")
        if "unacked" not in watched:
            raise AssertionError("a delivery changes the hash between its count and its read; WATCH it")
        transaction = _BrokerTransaction(self)
        read(transaction)
        return transaction.replies


class _BrokerTransaction:
    def __init__(self, broker):
        self.broker = broker
        self.replies = None

    def hlen(self, name):
        return len(self.broker.unacked) if name == "unacked" else 0

    def multi(self):
        self.replies = []

    def lrange(self, name, start, end):
        messages = self.broker.lists.get(name, [])
        self._queue(messages[start:] if end == -1 else messages[start : end + 1])

    def hvals(self, name):
        delivered = list(self.broker.unacked.values()) if name == "unacked" else []
        self.broker.transferred_deliveries += len(delivered)
        self._queue(delivered)

    def _queue(self, reply):
        if self.replies is None:
            raise AssertionError("a delivery moves a message between the lists and the hash; read them in one MULTI")
        self.replies.append(reply)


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


class EncodeTaskAcknowledgementTests(SimpleTestCase):
    """A worker that dies mid-encode leaves the encode's message at the broker instead of losing it."""

    def test_encode_media_is_acknowledged_only_after_it_returns(self):
        self.assertTrue(tasks.encode_media.acks_late)

    def test_encode_media_goes_back_to_the_queue_when_its_worker_process_dies(self):
        self.assertTrue(tasks.encode_media.reject_on_worker_lost)

    def test_a_worker_holds_one_unacknowledged_encode_per_process(self):
        self.assertEqual(celery_app.conf.worker_prefetch_multiplier, 1)

    def test_the_broker_redelivers_no_late_acknowledged_task_while_its_first_delivery_can_still_run(self):
        """A late-acknowledged task waits in its worker behind one task at most, then runs for its own limit."""
        visibility_timeout = celery_app.conf.broker_transport_options["visibility_timeout"]
        celery_app.loader.import_default_modules()
        late_acknowledged = {name: task for name, task in celery_app.tasks.items() if task.acks_late}

        self.assertLessEqual({"encode_media", "deliver_email"}, set(late_acknowledged))
        for name, task in late_acknowledged.items():
            with self.subTest(task=name):
                time_limit = task.time_limit or task.soft_time_limit
                self.assertIsNotNone(time_limit)
                self.assertGreaterEqual(visibility_timeout, 2 * time_limit)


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
    def test_a_rate_limited_dispatch_leaves_a_row_the_drain_already_sent_dispatched(self, commands, kill_ffmpeg):
        sent_by_the_drain = self._dispatched_encoding()

        self.assertFalse(self.media._dispatch_encoding(sent_by_the_drain, self.profile, force=True))

        self.assertTrue(Encoding.objects.get(pk=sent_by_the_drain.pk).task_dispatched)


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

    def test_resends_only_the_encodes_with_no_message_at_the_broker(self, ping):
        other_profiles = [
            EncodeProfile.objects.create(
                name=f"h264-{resolution}", extension="mp4", codec="h264", resolution=resolution
            )
            for resolution in (240, 360, 480)
        ]
        delivered_to_a_stopped_worker = self._dispatched_encoding()
        self.broker.deliver_every_message_to_a_worker()
        still_queued = self._dispatched_encoding(profile=other_profiles[0])
        lost = self._dispatched_encoding(profile=other_profiles[1])
        self.broker.lists = {
            name: [message for message in messages if lost.task_id not in message]
            for name, messages in self.broker.lists.items()
        }
        deferred = Encoding.objects.create(media=self.media, profile=other_profiles[2], task_dispatched=False)
        running = self._encoding(status="running", task_id="running-task")
        untouched = [delivered_to_a_stopped_worker, still_queued, deferred, running]
        untouched_before = [row for row in self._rows() if row[0] in {encoding.id for encoding in untouched}]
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

    def test_an_encode_dispatched_before_task_ids_were_recorded_is_matched_by_its_encoding_id(self, ping):
        queued = self._encoding()
        self.broker.publish([self.media.friendly_token, self.profile.id, queued.id, "url"], task_id="never-recorded")
        lost = self._encoding(profile=EncodeProfile.objects.create(name="h264-480", extension="mp4", resolution=480))

        self._run("--resend")

        self.assertEqual([encoding_id for encoding_id, _ in self._sent()], [lost.id])
        self.assertEqual(Encoding.objects.get(pk=queued.pk).task_id, "")

    def test_messages_of_other_long_tasks_do_not_count_as_an_encode(self, ping):
        lost = self._dispatched_encoding()
        self.broker.purge()
        self.broker.publish([self.media.friendly_token], task_id=lost.task_id, task="create_hls")
        self.encode_queue.reset_mock()

        self._run("--resend")

        self.assertEqual([encoding_id for encoding_id, _ in self._sent()], [lost.id])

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

        def oversized_snapshot():
            self.broker.unreadable = False
            self.broker.lists = {"long_tasks": [json.dumps(encode_message("other", ["token", 1, 1, "url"]))] * 3}

        def ping_fails():
            ping.side_effect = BrokerConnectionError("broker unavailable")

        for make_unreadable in (unreadable_broker, oversized_snapshot, ping_fails):
            with (
                self.subTest(make_unreadable.__name__),
                patch("files.management.commands.resend_lost_encodings.BROKER_MESSAGES_READ", 2),
            ):
                make_unreadable()
                with self.assertRaises((CommandError, BrokerConnectionError)):
                    self._run("--resend")

        self.assertEqual(self._rows(), rows_before)
        self.encode_queue.assert_not_called()

    def test_refuses_without_reading_a_backlog_of_unacknowledged_deliveries(self, ping):
        self._dispatched_encoding()
        self.broker.deliver_every_message_to_a_worker()
        for _ in range(2):
            self.broker.publish(["token", 1, 1, "url"], task_id="other", task="create_hls")
        self.broker.deliver_every_message_to_a_worker()
        self.encode_queue.reset_mock()

        with (
            patch("files.management.commands.resend_lost_encodings.BROKER_MESSAGES_READ", 2),
            self.assertRaisesMessage(CommandError, "unacked hash holds more than 2 messages"),
        ):
            self._run("--resend")

        self.assertEqual(self.broker.transferred_deliveries, 0)
        self.encode_queue.assert_not_called()


@patch.object(celery_app.control, "ping", return_value=[])
@patch("files.tasks.create_hls.delay")
@patch("files.tasks.kill_ffmpeg_process")
class PlayableRenditionTests(EncodingRowsMixin, TestCase):
    """A resend never removes a rendition that plays."""

    def _playable(self, profile=None, **fields):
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


@patch("files.tasks.kill_ffmpeg_process")
@patch("files.tasks.produce_ffmpeg_commands", return_value=[])
class EarlyEncodeFailureTests(EncodingRowsMixin, TestCase):
    """An encode that fails before it reads its row does not touch another encode."""

    def test_an_encode_that_raises_before_it_reads_its_row_leaves_the_previous_encode_of_its_process_alone(
        self, commands, kill_ffmpeg
    ):
        with patch("files.tasks.create_hls.delay"):
            finished_earlier = self._encoding(status="success", task_id="earlier")
        tasks.encode_media.encoding = finished_earlier
        self.addCleanup(vars(tasks.encode_media).pop, "encoding", None)
        waiting = self._encoding(
            profile=EncodeProfile.objects.create(name="h264-480", extension="mp4", resolution=480), task_id="next"
        )

        with patch.object(Media.objects, "get", side_effect=OperationalError("the database went away")):
            failed = tasks.encode_media.apply(
                args=[self.media.friendly_token, waiting.profile_id, waiting.id, "url"], task_id="next"
            )

        self.assertIsInstance(failed.result, OperationalError)
        self.assertEqual(Encoding.objects.get(pk=finished_earlier.pk).status, "success")


class FfmpegStandIn:
    """An FFmpeg that reports progress until it ends or is stopped."""

    started = []
    while_running = None

    def __init__(self):
        self.stopped = False
        self.started.append(self)

    def encode(self, command):
        for second in range(60):
            if self.stopped:
                return
            if second == 5 and FfmpegStandIn.while_running:
                FfmpegStandIn.while_running()
            yield f"frame={second} time=00:00:{second:02d}.00 bitrate=1"
        yield "encoded"

    def terminate_process(self):
        self.stopped = True


class StoredOutputMixin(EncodingRowsMixin):
    """Encodes whose output goes to a media root of their own."""

    def setUp(self):
        super().setUp()
        media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_root)
        settings_override = override_settings(MEDIA_ROOT=media_root)
        settings_override.enable()
        self.addCleanup(settings_override.disable)

    def _deliver(self, encoding):
        tasks.encode_media.push_request(id=encoding.task_id, retries=0)
        try:
            return tasks.encode_media.run(self.media.friendly_token, encoding.profile_id, encoding.id, "url")
        finally:
            tasks.encode_media.pop_request()


@patch("files.tasks.create_hls.delay")
class RetryTests(StoredOutputMixin, TestCase):
    """The retry of an encode never runs beside the FFmpeg of the attempt before it."""

    def setUp(self):
        super().setUp()
        FfmpegStandIn.started = []
        FfmpegStandIn.while_running = None

    @patch("files.tasks.FFmpegBackend", FfmpegStandIn)
    @patch("files.tasks.produce_ffmpeg_commands", return_value=[["ffmpeg"]])
    def test_a_retry_is_sent_only_after_the_ffmpeg_of_its_attempt_stopped(self, commands, hls):
        encoding = self._encoding(task_id="original")

        def the_encode_raises_while_ffmpeg_runs():
            raise RuntimeError("the database went away")

        FfmpegStandIn.while_running = the_encode_raises_while_ffmpeg_runs
        stopped_when_the_retry_was_sent = []

        def retry_sent(*args, **kwargs):
            stopped_when_the_retry_was_sent.append([ffmpeg.stopped for ffmpeg in FfmpegStandIn.started])
            return RuntimeError("retry sent")

        with patch.object(tasks.encode_media, "retry", side_effect=retry_sent), self.assertRaises(RuntimeError):
            self._deliver(encoding)

        self.assertEqual(stopped_when_the_retry_was_sent, [[True]])


def write_the_rendition(*args, output_filename, **kwargs):
    Path(output_filename).write_bytes(b"encoded")
    return [["ffmpeg"]]


class StoredRenditionMixin(StoredOutputMixin):
    """Encodes that run as a worker runs them, failure handler included, with an FFmpeg that writes its output."""

    def setUp(self):
        super().setUp()
        FfmpegStandIn.started = []
        FfmpegStandIn.while_running = None
        for boundary in (
            patch("files.tasks.kill_ffmpeg_process"),
            patch("files.tasks.create_hls.delay"),
            patch("files.tasks.media_file_info", return_value={"is_video": True}),
            patch("files.tasks.FFmpegBackend", FfmpegStandIn),
            patch("files.tasks.produce_ffmpeg_commands", side_effect=write_the_rendition),
        ):
            boundary.start()
            self.addCleanup(boundary.stop)

    def _encode(self, encoding):
        return tasks.encode_media.apply(
            args=[self.media.friendly_token, encoding.profile_id, encoding.id, "url"], task_id=encoding.task_id
        )


class WorkerDied(BaseException):
    """Ends a delivery as a killed worker process does: no handler of the task runs."""


class InterruptedEncodeTests(StoredRenditionMixin, TransactionTestCase):
    """An encode ends as it does on main when its row is deleted, its worker stops, or its message arrives again.

    A TransactionTestCase, because the workers of these tests commit each write as real workers do.
    """

    def _rows(self):
        return sorted(Encoding.objects.filter(profile=self.profile).values_list("id", "status"))

    def _age_past_the_dead_worker_threshold(self, encoding):
        Encoding.objects.filter(pk=encoding.pk).update(
            update_date=timezone.now() - timedelta(seconds=settings.RUNNING_STATE_STALE + 60)
        )

    def _on_delete_of(self, encoding, react):
        def receiver(sender, instance, **kwargs):
            if instance.pk == encoding.pk:
                react()

        pre_delete.connect(receiver, sender=Encoding)
        self.addCleanup(pre_delete.disconnect, receiver, sender=Encoding)

    def _published(self):
        (published,) = Encoding.objects.filter(profile=self.profile, status="success")
        self.assertTrue(Path(published.media_file.path).is_file())
        return published

    def _encode_without_a_playable_output(self, encoding):
        with patch("files.tasks.media_file_info", return_value={}):
            return self._encode(encoding).result

    def test_a_queued_encode_whose_row_a_failed_sibling_deleted_still_publishes(self):
        queued = self._encoding(task_id="queued")
        sibling = self._encoding(task_id="sibling")
        self.assertFalse(self._encode_without_a_playable_output(sibling))
        self.assertEqual(self._rows(), [(sibling.id, "fail")])

        self.assertTrue(self._encode(queued).result)

        self.assertEqual(self._rows(), [(sibling.id, "fail"), (self._published().id, "success")])

    def test_a_queued_encode_whose_row_a_stopped_sibling_deleted_still_publishes(self):
        queued = self._encoding(task_id="queued")
        sibling = self._encoding(task_id="sibling")
        with (
            patch("files.tasks.produce_ffmpeg_commands", side_effect=WorkerDied),
            self.assertRaises(WorkerDied),
        ):
            self._encode(sibling)
        self.assertEqual(self._rows(), [(sibling.id, "running")])

        self.assertTrue(self._encode(queued).result)

        self.assertEqual(self._rows(), [(sibling.id, "running"), (self._published().id, "success")])

    def test_a_second_copy_of_a_message_whose_first_copy_failed_encodes_the_row(self):
        encoding = self._encoding(task_id="original")
        self.assertFalse(self._encode_without_a_playable_output(encoding))
        self.assertEqual(self._rows(), [(encoding.id, "fail")])

        self.assertTrue(self._encode(encoding).result)

        self.assertEqual(self._published().id, encoding.id)

    def test_a_redelivered_message_encodes_the_running_row_of_its_dead_worker(self):
        left_by_a_dead_worker = self._encoding(status="running", task_id="original")

        self.assertTrue(self._encode(left_by_a_dead_worker).result)

        self.assertEqual(self._published().id, left_by_a_dead_worker.id)

    def test_a_message_returned_after_its_encode_published_encodes_the_published_row_again(self):
        encoding = self._encoding(task_id="original")
        self.assertTrue(self._encode(encoding).result)
        status_while_ffmpeg_runs = []
        FfmpegStandIn.while_running = lambda: status_while_ffmpeg_runs.append(
            Encoding.objects.get(pk=encoding.pk).status
        )

        self.assertTrue(self._encode(encoding).result)

        self.assertEqual(status_while_ffmpeg_runs, ["running"])
        self.assertEqual(self._published().id, encoding.id)

    def test_a_message_returned_after_its_encode_published_fails_the_published_row_when_it_fails(self):
        encoding = self._encoding(task_id="original")
        self.assertTrue(self._encode(encoding).result)

        self.assertFalse(self._encode_without_a_playable_output(encoding))

        self.assertEqual(self._rows(), [(encoding.id, "fail")])

    def test_a_message_returned_after_the_dead_worker_check_replaced_its_row_leaves_the_profile_playing(self):
        left_by_a_killed_worker = self._encoding(status="running", task_id="original")
        self._age_past_the_dead_worker_threshold(left_by_a_killed_worker)
        self.assertEqual(tasks.check_running_states()["changed"], 1)
        (replacement,) = Encoding.objects.filter(profile=self.profile)
        self.assertTrue(self._encode(replacement).result)
        self.assertEqual(self._published().id, replacement.id)

        self.assertTrue(self._encode(left_by_a_killed_worker).result)

        renditions = Encoding.objects.filter(profile=self.profile).order_by("id")
        self.assertEqual([rendition.status for rendition in renditions], ["success", "success"])
        self.assertEqual(renditions[0].id, replacement.id)
        rendition_files = {Path(rendition.media_file.path) for rendition in renditions}
        self.assertEqual(len(rendition_files), 2)
        for rendition_file in rendition_files:
            self.assertTrue(rendition_file.is_file())

    def test_a_worker_that_stops_before_it_deletes_its_siblings_leaves_the_rendition_playing(self):
        playing = self._encoding(task_id="earlier")
        self.assertTrue(self._encode(playing).result)
        reencode = self._encoding(task_id="reencode")
        worker_stops = [True]

        def the_worker_stops_once():
            if worker_stops.pop():
                raise WorkerDied

        self._on_delete_of(playing, the_worker_stops_once)
        with self.assertRaises(WorkerDied):
            self._encode(reencode)
        self._age_past_the_dead_worker_threshold(reencode)

        self.assertEqual(tasks.check_running_states()["changed"], 0)
        self.assertEqual(self._rows(), [(playing.id, "success"), (reencode.id, "pending")])
        self.assertEqual(self._published().id, playing.id)

        worker_stops.append(False)
        self.assertTrue(self._encode(reencode).result)

        self.assertEqual(self._rows(), [(reencode.id, "success")])
        self.assertEqual(self._published().id, reencode.id)

    def test_a_worker_that_dies_before_it_deletes_its_siblings_leaves_the_older_encode_its_rendition(self):
        older = self._encoding(task_id="older")
        newer = self._encoding(task_id="newer")

        def the_worker_dies():
            raise WorkerDied

        self._on_delete_of(older, the_worker_dies)
        with self.assertRaises(WorkerDied):
            self._encode(newer)

        self.assertTrue(self._encode(older).result)
        self._age_past_the_dead_worker_threshold(newer)
        tasks.check_running_states()

        self.assertEqual(self._rows(), [(older.id, "success")])
        self.assertTrue(Path(Encoding.objects.get(pk=older.pk).media_file.path).is_file())

    def test_an_encode_the_dead_worker_check_replaced_right_before_it_published_still_publishes(self):
        encoding = self._encoding(task_id="original")

        replacements = []

        def the_dead_worker_check_replaces_the_row(output):
            self._age_past_the_dead_worker_threshold(encoding)
            self.assertEqual(tasks.check_running_states()["changed"], 1)
            ((replacement_id, status),) = self._rows()
            self.assertEqual(status, "pending")
            replacements.append(replacement_id)
            return {"is_video": True}

        with patch("files.tasks.media_file_info", side_effect=the_dead_worker_check_replaces_the_row):
            self.assertTrue(self._encode(encoding).result)

        (replacement_id,) = replacements
        self.assertNotEqual(replacement_id, encoding.id)
        self.assertEqual(self._rows(), [(encoding.id, "success"), (replacement_id, "pending")])
        self.assertEqual(self._published().id, encoding.id)

    def test_an_encode_that_starts_while_a_sibling_deletes_its_row_still_publishes(self):
        first = self._encoding(task_id="first")
        second = self._encoding(task_id="second")
        first_worker = get_ident()
        second_reached_ffmpeg = Event()
        first_deleted_the_second_row = Event()
        results = {}

        def run_the_second_worker():
            try:
                results["second"] = self._encode(second).result
            finally:
                connection.close()

        second_worker = Thread(target=run_the_second_worker)

        def the_second_worker_starts_after_the_first_collected_its_row():
            if get_ident() == first_worker:
                second_worker.start()
                self.assertTrue(second_reached_ffmpeg.wait(10), "the second worker never reached FFmpeg")

        class FfmpegOfTwoWorkers(FfmpegStandIn):
            def encode(self, command):
                if get_ident() == first_worker:
                    first_deleted_the_second_row.set()
                else:
                    second_reached_ffmpeg.set()
                    assert first_deleted_the_second_row.wait(10), "the first worker never deleted the second row"
                yield "encoded"

        self._on_delete_of(second, the_second_worker_starts_after_the_first_collected_its_row)
        with patch("files.tasks.FFmpegBackend", FfmpegOfTwoWorkers):
            results["first"] = self._encode(first).result
            second_worker.join(10)

        self.assertFalse(second_worker.is_alive())
        self.assertEqual(results, {"first": True, "second": True})
        self.assertEqual(self._rows(), [(first.id, "success"), (second.id, "success")])
