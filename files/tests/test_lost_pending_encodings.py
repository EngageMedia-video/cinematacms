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
from django.db import DatabaseError, OperationalError, connection
from django.db.models.signals import pre_delete
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from redis.exceptions import ConnectionError as BrokerConnectionError

from cms import celery_app
from cms.redis_telemetry import observability_redis
from files import tasks
from files.management.commands.resend_lost_encodings import RECENT_DISPATCH_SECONDS
from files.models import ENCODE_PRIORITY_FIRST, ChunkMergeError, EncodeProfile, Encoding, Media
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

    def pipeline(self, transaction=True):
        if self.unreadable:
            raise BrokerConnectionError("broker unavailable")
        if not transaction:
            raise AssertionError("a delivery moves a message between the lists and the hash; read them in one MULTI")
        return _BrokerTransaction(self)


class _BrokerTransaction:
    def __init__(self, broker):
        self.broker = broker
        self.replies = []

    def lrange(self, name, start, end):
        messages = self.broker.lists.get(name, [])
        self.replies.append(messages[start:] if end == -1 else messages[start : end + 1])
        return self

    def hvals(self, name):
        self.replies.append(list(self.broker.unacked.values()) if name == "unacked" else [])
        return self

    def execute(self):
        return self.replies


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
        """A row as a dispatch before task ids were recorded left it: dispatched, with no task id."""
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

    def test_a_worker_holds_one_unacknowledged_encode_per_process_for_at_most_a_day(self):
        self.assertEqual(celery_app.conf.worker_prefetch_multiplier, 1)
        self.assertEqual(celery_app.conf.broker_transport_options["visibility_timeout"], 60 * 60 * 24)


@patch("files.tasks.kill_ffmpeg_process")
@patch("files.tasks.produce_ffmpeg_commands", return_value=[])
class EncodeDeliveryTests(EncodingRowsMixin, TestCase):
    """Only the message of a row's latest dispatch encodes the row, and only one copy of it at a time."""

    def _deliver(self, encoding_id, task_id, retries=0):
        return tasks.encode_media.apply(
            args=[self.media.friendly_token, self.profile.id, encoding_id, "url"], task_id=task_id, retries=retries
        ).result

    def _redeliver(self, encoding_id, task_id):
        """Run the task as a worker runs a message the broker restored after the worker holding it lost it."""
        tasks.encode_media.push_request(id=task_id, retries=0, delivery_info={"redelivered": True})
        try:
            return tasks.encode_media.run(self.media.friendly_token, self.profile.id, encoding_id, "url")
        finally:
            tasks.encode_media.pop_request()

    def _dispatch_from_the_drain(self):
        encoding = self._encoding(task_dispatched=False)
        tasks.dispatch_deferred_encodings()
        return encoding

    def _dispatch_from_an_upload(self):
        encoding = self._encoding(task_dispatched=False)
        self.media._dispatch_encoding(encoding, self.profile, force=True)
        return encoding

    def test_a_second_copy_of_a_message_does_nothing_while_the_first_copy_encodes(self, commands, kill_ffmpeg):
        encoding = self._encoding(task_dispatched=False)
        self.media._dispatch_encoding(encoding, self.profile, force=True)
        ((_, task_id),) = self._sent()
        second_copy_results = []
        commands.side_effect = lambda *args, **kwargs: second_copy_results.extend(
            [self._deliver(encoding.id, task_id), self._redeliver(encoding.id, task_id)]
        )

        self._deliver(encoding.id, task_id)

        self.assertEqual(second_copy_results, [False, False])
        commands.assert_called_once()

    def test_a_redelivered_message_leaves_a_running_row_to_the_dead_worker_check(self, commands, kill_ffmpeg):
        encoding = self._encoding(status="running", task_id="original", temp_file="/tmp/first-delivery.mp4")
        row_before = Encoding.objects.filter(pk=encoding.pk).values().get()

        with self.assertLogs("files.tasks", level="INFO") as logs:
            self.assertFalse(self._redeliver(encoding.id, "original"))

        self.assertEqual(Encoding.objects.filter(pk=encoding.pk).values().get(), row_before)
        commands.assert_not_called()
        kill_ffmpeg.assert_not_called()
        self.assertIn(f"encoding={encoding.id} task=original retries=0 redelivered=True", "\n".join(logs.output))

    def test_a_second_copy_of_a_retry_does_nothing_while_the_retry_encodes(self, commands, kill_ffmpeg):
        encoding = self._encoding(status="running", task_id="original", retries=1)

        self.assertFalse(self._deliver(encoding.id, "original", retries=1))

        commands.assert_not_called()

    def test_a_redelivery_of_a_message_its_retry_replaced_does_nothing(self, commands, kill_ffmpeg):
        encoding = self._encoding(status="running", task_id="original", retries=1)

        self.assertFalse(self._redeliver(encoding.id, "original"))

        commands.assert_not_called()

    def test_a_retry_of_the_task_that_started_the_row_continues(self, commands, kill_ffmpeg):
        encoding = self._encoding(status="running", task_id="original")

        self._deliver(encoding.id, "original", retries=1)

        commands.assert_called_once()
        self.assertEqual(Encoding.objects.get(pk=encoding.pk).status, "fail")

    def test_a_redelivery_of_a_finished_row_does_nothing(self, commands, kill_ffmpeg):
        for status in ("success", "fail"):
            with self.subTest(status=status):
                commands.reset_mock()
                encoding = self._encoding(status=status, task_id="original")

                self.assertFalse(self._redeliver(encoding.id, "original"))

                self.assertEqual(Encoding.objects.get(pk=encoding.pk).status, status)
                commands.assert_not_called()

    def test_a_delivery_with_another_task_id_does_nothing(self, commands, kill_ffmpeg):
        for status in ("pending", "running"):
            with self.subTest(status=status):
                commands.reset_mock()
                encoding = self._encoding(status=status, task_id="original")

                self.assertFalse(self._deliver(encoding.id, "superseded"))
                self.assertFalse(self._redeliver(encoding.id, "superseded"))

                encoding.refresh_from_db()
                self.assertEqual((encoding.status, encoding.task_id), (status, "original"))
                commands.assert_not_called()

    def test_a_message_whose_send_raised_does_not_start_the_deferred_row(self, commands, kill_ffmpeg):
        self.encode_queue.side_effect = BrokerConnectionError("broker unavailable")
        from_the_drain = self._dispatch_from_the_drain()
        from_an_upload = self._dispatch_from_an_upload()

        for encoding, (_, task_id) in zip((from_the_drain, from_an_upload), self._sent(), strict=True):
            self._deliver(encoding.id, task_id)

            commands.assert_not_called()
            encoding.refresh_from_db()
            self.assertEqual((encoding.status, encoding.task_dispatched), ("pending", False))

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

    def test_a_message_dispatched_before_task_ids_were_recorded_encodes_its_row(self, commands, kill_ffmpeg):
        encoding = self._encoding()

        self._deliver(encoding.id, "never-recorded")

        encoding.refresh_from_db()
        self.assertEqual((encoding.status, encoding.task_id), ("fail", "never-recorded"))

    def test_a_message_for_a_retired_encode_creates_nothing(self, commands, kill_ffmpeg):
        retired = self._encoding(task_id="original")
        retired_id = retired.id
        with patch("files.models._schedule_storage_usage_refresh_for_media"):
            retired.delete()
        replacement = self._encoding(task_id="replacement")

        self.assertFalse(self._deliver(retired_id, "original"))

        commands.assert_not_called()
        self.assertEqual(list(Encoding.objects.values_list("id", "status")), [(replacement.id, "pending")])

    def test_an_encode_that_waited_in_the_queue_is_not_taken_for_a_dead_worker_once_it_runs(
        self, commands, kill_ffmpeg
    ):
        encoding = self._encoding(task_id="original")
        Encoding.objects.filter(pk=encoding.pk).update(update_date=timezone.now() - timedelta(days=3))
        checked_while_running = []

        def run_the_dead_worker_check_while_the_row_runs(*args, **kwargs):
            status = Encoding.objects.get(pk=encoding.pk).status
            checked_while_running.append((status, tasks.check_running_states()["changed"]))
            return []

        commands.side_effect = run_the_dead_worker_check_while_the_row_runs

        self._deliver(encoding.id, "original")

        self.assertEqual(checked_while_running, [("running", 0)])

    def test_a_started_encode_counts_toward_the_rate_limits_even_if_its_row_was_marked_deferred(
        self, commands, kill_ffmpeg
    ):
        encoding = self._encoding(task_dispatched=False, task_id="original")
        counted_while_encoding = []
        commands.side_effect = lambda *args, **kwargs: counted_while_encoding.append(
            Encoding.objects.filter(pk=encoding.pk, status="running", task_dispatched=True).exists()
        )

        self._deliver(encoding.id, "original")

        self.assertEqual(counted_while_encoding, [True])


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


ONE_PIXEL_GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


@patch.object(celery_app.control, "ping", return_value=[])
@patch("files.tasks.create_hls.delay")
@patch("files.tasks.kill_ffmpeg_process")
class PlayableRenditionTests(EncodingRowsMixin, TestCase):
    """A resent or redelivered encode never removes a rendition that plays."""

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

    def test_a_redelivery_of_a_finished_encode_keeps_its_rendition_while_another_waits(self, kill_ffmpeg, hls, ping):
        finished = self._playable(task_id="original")
        waiting = self._encoding(task_id="later")

        for redelivered in (False, True):
            tasks.encode_media.push_request(id="original", retries=0, delivery_info={"redelivered": redelivered})
            try:
                result = tasks.encode_media.run(
                    self.media.friendly_token, self.profile.id, finished.id, "url", force=False
                )
            finally:
                tasks.encode_media.pop_request()
            self.assertFalse(result)

        self.assertEqual(Encoding.objects.get(pk=finished.pk).status, "success")
        self.assertEqual(Encoding.objects.get(pk=waiting.pk).status, "pending")

    def test_a_delivery_that_does_not_own_the_row_cannot_retire_it_as_a_duplicate(self, kill_ffmpeg, hls, ping):
        owned_by_a_resend = self._encoding(task_id="resent")
        self._playable()

        tasks.encode_media.apply(
            args=[self.media.friendly_token, self.profile.id, owned_by_a_resend.id, "url"],
            kwargs={"force": False},
            task_id="superseded",
        )

        self.assertEqual(Encoding.objects.get(pk=owned_by_a_resend.pk).task_id, "resent")


@patch("files.tasks.kill_ffmpeg_process")
@patch("files.tasks.produce_ffmpeg_commands", return_value=[])
class EncodeClaimFailureTests(EncodingRowsMixin, TestCase):
    """A failure around the claim neither loses a waiting encode nor touches another encode."""

    def test_an_encode_that_raises_before_it_starts_leaves_the_previous_encode_of_its_process_alone(
        self, commands, kill_ffmpeg
    ):
        with patch("files.tasks.create_hls.delay"):
            finished_earlier = self._encoding(status="success", task_id="earlier")
        tasks.encode_media.encoding = finished_earlier
        self.addCleanup(vars(tasks.encode_media).pop, "encoding", None)
        waiting = self._encoding(
            profile=EncodeProfile.objects.create(name="h264-480", extension="mp4", resolution=480), task_id="next"
        )
        commands.side_effect = RuntimeError("raised before this encode bound its own row")

        tasks.encode_media.apply(
            args=[self.media.friendly_token, waiting.profile_id, waiting.id, "url"], task_id="next"
        )

        self.assertEqual(Encoding.objects.get(pk=finished_earlier.pk).status, "success")


def write_the_preview(command):
    Path(command[-1]).write_bytes(ONE_PIXEL_GIF)
    return {"returncode": 0, "out": "", "error": ""}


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


class StoredPreviewMixin(EncodingRowsMixin):
    """Preview encodes whose output goes to a media root of their own."""

    def setUp(self):
        super().setUp()
        self.preview = EncodeProfile.objects.create(name="preview", extension="gif", codec="", resolution=480)
        media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_root)
        settings_override = override_settings(MEDIA_ROOT=media_root)
        settings_override.enable()
        self.addCleanup(settings_override.disable)

    def _deliver(self, encoding, redelivered=False):
        tasks.encode_media.push_request(id=encoding.task_id, retries=0, delivery_info={"redelivered": redelivered})
        try:
            return tasks.encode_media.run(self.media.friendly_token, encoding.profile_id, encoding.id, "url")
        finally:
            tasks.encode_media.pop_request()

    def _stored_files(self):
        return sorted(
            str(path.relative_to(settings.MEDIA_ROOT))
            for path in Path(settings.MEDIA_ROOT).rglob("*")
            if path.is_file()
        )


@patch("files.tasks.create_hls.delay")
class OwnedRowTests(StoredPreviewMixin, TestCase):
    """A delivery starts one FFmpeg for a row it claimed, and writes to that row only while it still owns it."""

    def setUp(self):
        super().setUp()
        FfmpegStandIn.started = []
        FfmpegStandIn.while_running = None

    def _row(self, encoding):
        return Encoding.objects.filter(pk=encoding.pk).values("status", "task_id", "retries", "media_file").first()

    def test_a_copy_delivered_before_the_first_ffmpeg_starts_runs_no_ffmpeg(self, hls):
        encoding = self._encoding(profile=self.preview, task_id="original")
        copies = []

        def the_broker_delivers_two_more_copies_before_ffmpeg_starts(command):
            if not copies:
                copies.append(None)
                row_before = Encoding.objects.filter(pk=encoding.pk).values().get()
                copies[:] = [self._deliver(encoding, redelivered=True), self._deliver(encoding)]
                self.assertEqual(Encoding.objects.filter(pk=encoding.pk).values().get(), row_before)
            return write_the_preview(command)

        with patch(
            "files.tasks.run_command", side_effect=the_broker_delivers_two_more_copies_before_ffmpeg_starts
        ) as ffmpeg:
            self.assertTrue(self._deliver(encoding))

        ffmpeg.assert_called_once()
        self.assertEqual(copies, [False, False])
        self.assertEqual(self._row(encoding)["status"], "success")

    def test_a_delivery_whose_row_was_replaced_while_it_encoded_does_not_bring_the_row_back(self, hls):
        encoding = self._encoding(profile=self.preview, task_id="original")
        replacements = []

        def the_dead_worker_check_replaces_the_row(command):
            Encoding.objects.filter(pk=encoding.pk).delete()
            replacements.append(self._encoding(profile=self.preview, status="success", media_file="encoded/plays"))
            return write_the_preview(command)

        with patch("files.tasks.run_command", side_effect=the_dead_worker_check_replaces_the_row):
            self.assertFalse(self._deliver(encoding))

        self.assertEqual(list(Encoding.objects.filter(profile=self.preview)), replacements)
        self.assertEqual(self._stored_files(), [])

    def test_a_delivery_whose_retry_took_the_row_does_not_write_to_it(self, hls):
        encoding = self._encoding(profile=self.preview, task_id="original")

        def the_retry_claims_the_row(command):
            Encoding.objects.filter(pk=encoding.pk).update(retries=1)
            return write_the_preview(command)

        with patch("files.tasks.run_command", side_effect=the_retry_claims_the_row):
            self.assertFalse(self._deliver(encoding))

        self.assertEqual(
            self._row(encoding), {"status": "running", "task_id": "original", "retries": 1, "media_file": ""}
        )
        self.assertEqual(self._stored_files(), [])

    def test_a_delivery_that_fails_after_another_took_the_row_does_not_fail_the_row(self, hls):
        encoding = self._encoding(profile=self.preview, task_id="original")

        def the_retry_claims_the_row(command):
            Encoding.objects.filter(pk=encoding.pk).update(retries=1)
            return {"returncode": 1, "error": "ffmpeg failed"}

        with patch("files.tasks.run_command", side_effect=the_retry_claims_the_row):
            self.assertFalse(self._deliver(encoding))

        self.assertEqual(self._row(encoding)["status"], "running")

    @patch("files.tasks.FFmpegBackend", FfmpegStandIn)
    @patch("files.tasks.produce_ffmpeg_commands", return_value=[["ffmpeg"]])
    def test_an_encode_stops_its_ffmpeg_once_another_delivery_owns_the_row(self, commands, hls):
        encoding = self._encoding(task_id="original")
        FfmpegStandIn.while_running = lambda: Encoding.objects.filter(pk=encoding.pk).update(task_id="resent")

        self.assertFalse(self._deliver(encoding))

        (ffmpeg,) = FfmpegStandIn.started
        self.assertTrue(ffmpeg.stopped)
        row = Encoding.objects.get(pk=encoding.pk)
        self.assertEqual((row.status, row.task_id, row.progress), ("running", "resent", 0))

    @patch("files.tasks.kill_ffmpeg_process")
    def test_a_task_failure_does_not_fail_a_row_another_delivery_owns(self, kill_ffmpeg, hls):
        encoding = self._encoding(status="running", task_id="original")
        Encoding.objects.filter(pk=encoding.pk).update(retries=1)
        tasks.encode_media.encoding = encoding
        self.addCleanup(vars(tasks.encode_media).pop, "encoding", None)

        tasks.encode_media.on_failure(RuntimeError("worker lost"), "original", [], {}, None)

        self.assertEqual(self._row(encoding)["status"], "running")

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


class StoredRenditionMixin(StoredPreviewMixin):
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

    def _encode(self, encoding, **kwargs):
        return tasks.encode_media.apply(
            args=[self.media.friendly_token, encoding.profile_id, encoding.id, "url"],
            kwargs=kwargs,
            task_id=encoding.task_id,
        )

    def _status(self, encoding):
        return Encoding.objects.get(pk=encoding.pk).status


class EncodeFailureHandlerTests(StoredRenditionMixin, TestCase):
    """A task that raises fails the row it claimed, unless the row already holds a published rendition."""

    def _storage_is_full(self):
        return patch.object(Encoding._meta.get_field("media_file").storage, "save", side_effect=OSError("disk full"))

    def test_an_encode_whose_output_cannot_be_stored_fails_its_row(self):
        encoding = self._encoding(task_id="original")

        with self._storage_is_full():
            self._encode(encoding)

        self.assertEqual(self._status(encoding), "fail")

    def test_a_preview_whose_output_cannot_be_stored_fails_its_row(self):
        encoding = self._encoding(profile=self.preview, task_id="original")

        with patch("files.tasks.run_command", side_effect=write_the_preview), self._storage_is_full():
            self._encode(encoding)

        self.assertEqual(self._status(encoding), "fail")

    def test_a_preview_that_raises_before_its_ffmpeg_starts_fails_its_row(self):
        encoding = self._encoding(profile=self.preview, task_id="original")

        with patch("files.tasks.create_temp_file", side_effect=OSError("no space left on device")):
            self._encode(encoding)

        self.assertEqual(self._status(encoding), "fail")

    def test_a_failure_after_the_rendition_is_published_keeps_it(self):
        encoding = self._encoding(task_id="original")

        with patch.object(Media, "post_encode_actions", side_effect=DatabaseError("connection lost")):
            self._encode(encoding)

        self.assertEqual(self._status(encoding), "success")

    def test_a_published_chunk_whose_merge_raises_fails(self):
        chunk = self._encoding(
            task_id="original", chunk=True, chunk_file_path="/chunks/part-0.mkv", chunks_info=CHUNKS_INFO
        )

        with (
            patch("files.models._encoded_chunks_when_complete", return_value=[chunk]),
            patch("files.models.finalize_chunk_group", side_effect=ChunkMergeError("concat failed")),
        ):
            self._encode(chunk, chunk=True, chunk_file_path=chunk.chunk_file_path)

        self.assertEqual(
            list(Encoding.objects.filter(profile=self.profile).values_list("chunk", "status")), [(False, "fail")]
        )


CHUNKS_INFO = json.dumps({"/chunks/part-0.mkv": {}})


def fail_publication(reached_the_database):
    """Fail the write that publishes a rendition, as a dropped connection does before or after the commit."""

    def wrapper(execute, sql, params, many, context):
        publishes = sql.startswith('UPDATE "files_encoding"') and "success" in (params or ())
        if not publishes:
            return execute(sql, params, many, context)
        if reached_the_database:
            execute(sql, params, many, context)
        raise OperationalError("server closed the connection unexpectedly")

    return wrapper


def fail_encoding_writes_after_publication(execute, sql, params, many, context):
    """Let the write that publishes a rendition through, then fail every later write of an encoding row."""
    if not sql.startswith('UPDATE "files_encoding"'):
        return execute(sql, params, many, context)
    if fail_encoding_writes_after_publication.published:
        raise OperationalError("server closed the connection unexpectedly")
    result = execute(sql, params, many, context)
    fail_encoding_writes_after_publication.published = "success" in (params or ())
    return result


class PublicationFaultTests(StoredRenditionMixin, TransactionTestCase):
    """A database fault around the publication leaves what main left: the stored file, its name and the follow-ups.

    A TransactionTestCase, because a worker writes in autocommit and a failed write inside a test transaction poisons it.
    """

    def setUp(self):
        super().setUp()
        fail_encoding_writes_after_publication.published = False

    def _encoded_files(self):
        return [name for name in self._stored_files() if name.startswith("encoded")]

    def test_a_lost_reply_to_the_committed_publication_keeps_the_rendition_file(self):
        encoding = self._encoding(task_id="original")

        with connection.execute_wrapper(fail_publication(reached_the_database=True)):
            self._encode(encoding)

        row = Encoding.objects.get(pk=encoding.pk)
        self.assertEqual(row.status, "success")
        self.assertTrue(Path(row.media_file.path).is_file())

    def test_a_publication_that_did_not_reach_the_database_keeps_the_rendition_file(self):
        encoding = self._encoding(task_id="original")

        with connection.execute_wrapper(fail_publication(reached_the_database=False)):
            self._encode(encoding)

        self.assertEqual(len(self._encoded_files()), 1)

    def test_a_failed_write_after_the_publication_keeps_the_file_name_and_sends_hls(self):
        encoding = self._encoding(task_id="original")

        with (
            patch("files.tasks.create_hls.delay") as hls,
            connection.execute_wrapper(fail_encoding_writes_after_publication),
        ):
            self._encode(encoding)

        row = Encoding.objects.get(pk=encoding.pk)
        self.assertEqual((row.status, row.filename), ("success", Path(row.media_file.name).name))
        self.assertNotEqual(row.size, "")
        hls.assert_called_once_with(self.media.friendly_token)

    def test_a_failed_write_after_the_preview_is_published_keeps_it_as_the_media_preview(self):
        encoding = self._encoding(profile=self.preview, task_id="original")

        with (
            patch("files.tasks.run_command", side_effect=write_the_preview),
            connection.execute_wrapper(fail_encoding_writes_after_publication),
        ):
            self._encode(encoding)

        row = Encoding.objects.get(pk=encoding.pk)
        self.assertEqual((row.status, row.filename), ("success", Path(row.media_file.name).name))
        self.media.refresh_from_db()
        self.assertEqual(self.media.preview_file_path, row.media_file.name)

    def test_a_failed_write_after_a_chunk_is_published_still_finalizes_its_group(self):
        chunk = self._encoding(
            task_id="original", chunk=True, chunk_file_path="/chunks/part-0.mkv", chunks_info=CHUNKS_INFO
        )

        with (
            patch("files.models._encoded_chunks_when_complete", return_value=[chunk]),
            patch("files.models.finalize_chunk_group") as finalize,
            connection.execute_wrapper(fail_encoding_writes_after_publication),
        ):
            self._encode(chunk, chunk=True, chunk_file_path=chunk.chunk_file_path)

        finalize.assert_called_once()
        self.assertEqual(finalize.call_args.args[0].pk, chunk.pk)


class ConcurrentForcedEncodeTests(StoredRenditionMixin, TestCase):
    """A forced encode that starts leaves alone a sibling another worker encodes, as main ends up doing."""

    def test_two_resent_encodes_of_one_profile_that_start_together_both_publish(self):
        first = self._encoding(task_id="resent-first")
        second = self._encoding(task_id="resent-second")
        Encoding.objects.filter(pk=second.pk).update(status="running", worker="localhost", update_date=timezone.now())
        results = []

        def the_second_worker_encodes_after_its_claim():
            FfmpegStandIn.while_running = None
            # The second worker claimed its row before the first one started, so its encode runs as its own retry
            results.append(
                tasks.encode_media.apply(
                    args=[self.media.friendly_token, self.profile.id, second.id, "url"],
                    task_id="resent-second",
                    retries=1,
                ).result
            )

        FfmpegStandIn.while_running = the_second_worker_encodes_after_its_claim
        results.insert(0, self._encode(first).result)

        self.assertEqual(results, [True, True])
        self.assertEqual(
            sorted(Encoding.objects.filter(profile=self.profile).values_list("id", "status")),
            [(first.id, "success"), (second.id, "success")],
        )

    def test_a_dead_workers_row_that_a_forced_encode_kept_is_retired_without_encoding_again(self):
        dead = self._encoding(status="running", task_id="dead")
        Encoding.objects.filter(pk=dead.pk).update(update_date=timezone.now() - timedelta(minutes=10))
        forced = self._encoding(task_id="forced")
        self.assertTrue(self._encode(forced).result)
        Encoding.objects.filter(pk=dead.pk).update(
            update_date=timezone.now() - timedelta(seconds=settings.RUNNING_STATE_STALE + 60)
        )

        with patch.object(Media, "encode") as encode_again:
            tasks.check_running_states()

        encode_again.assert_not_called()
        self.assertEqual(
            list(Encoding.objects.filter(profile=self.profile).values_list("id", "status")), [(forced.id, "success")]
        )

    def test_a_forced_encode_replaces_a_sibling_whose_worker_died(self):
        dead = self._encoding(status="running", task_id="dead")
        Encoding.objects.filter(pk=dead.pk).update(
            update_date=timezone.now() - timedelta(seconds=settings.RUNNING_STATE_STALE + 60)
        )
        forced = self._encoding(task_id="forced")

        self.assertTrue(self._encode(forced).result)

        self.assertEqual(list(Encoding.objects.filter(profile=self.profile).values_list("id", flat=True)), [forced.id])


class WorkerDied(BaseException):
    """Ends a delivery as a killed worker process does: no handler of the task runs."""


class DeletedRowTests(StoredRenditionMixin, TransactionTestCase):
    """An encode whose row a sibling or the dead-worker check deletes ends as it does on main.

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

        def the_dead_worker_check_replaces_the_row(output):
            self._age_past_the_dead_worker_threshold(encoding)
            self.assertEqual(tasks.check_running_states()["changed"], 1)
            return {"is_video": True}

        with patch("files.tasks.media_file_info", side_effect=the_dead_worker_check_replaces_the_row):
            self.assertTrue(self._encode(encoding).result)

        published = Encoding.objects.get(pk=encoding.pk)
        self.assertEqual(published.status, "success")
        self.assertTrue(Path(published.media_file.path).is_file())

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
