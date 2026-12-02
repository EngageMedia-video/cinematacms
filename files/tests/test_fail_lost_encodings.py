import json
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit, urlunsplit

from celery.app.task import Task
from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings
from redis import Redis

from cms import celery_app
from files import tasks
from files.models import EncodeProfile, Encoding
from files.tests.helpers import create_test_media, create_test_user

PUBLISHERS_STOPPED = "--web-beat-and-workers-stopped"
COMMAND_MODULE = "files.management.commands.fail_lost_encodings"
# Redis databases these tests use as the broker, apart from the cache's database
READ_BROKER_DB = 13
WRITE_BROKER_DB = 14


def _broker_url(db):
    return urlunsplit(urlsplit(settings.CELERY_BROKER_URL)._replace(path=f"/{db}"))


class UnacknowledgedDeliveryTests(SimpleTestCase):
    def test_the_broker_returns_an_unacknowledged_message_after_one_day(self):
        self.assertEqual(celery_app.conf.broker_transport_options, {"visibility_timeout": 24 * 60 * 60})


@patch.object(celery_app.control, "ping", return_value=[])
class FailLostEncodingsCommandTests(TestCase):
    """After the workers emptied the broker, the operator marks the dispatched encodes whose message is gone failed."""

    def setUp(self):
        self.media = create_test_media(
            create_test_user(), video_height=1080, media_file="original/source.mp4", encoding_status="pending"
        )
        self.profile = EncodeProfile.objects.create(name="h264-720", extension="mp4", codec="h264", resolution=720)
        self._use_broker(read_url=_broker_url(READ_BROKER_DB))

    def _use_broker(self, read_url, write_url=None, transport_options=None):
        """Point the Celery app at the given broker databases, and delete the keys a test leaves in them."""
        conf = celery_app.conf
        previous = (conf.broker_read_url, conf.broker_write_url, conf.broker_transport_options)

        def restore():
            conf.broker_read_url, conf.broker_write_url, conf.broker_transport_options = previous

        self.addCleanup(restore)
        conf.broker_read_url = read_url
        conf.broker_write_url = write_url or read_url
        conf.broker_transport_options = {**previous[2], **(transport_options or {})}
        test_databases = {_broker_url(READ_BROKER_DB), _broker_url(WRITE_BROKER_DB)}
        for url in {read_url, write_url or read_url} & test_databases:
            client = Redis.from_url(url)
            self.addCleanup(client.close)
            keys_before = set(client.keys())

            def delete_new_keys(client=client, keys_before=keys_before):
                new_keys = set(client.keys()) - keys_before
                if new_keys:
                    client.delete(*new_keys)

            self.addCleanup(delete_new_keys)

    def _leave_message(self, queue, priority=0):
        """Publish one message through the effective write connection, as a web process or worker does."""
        with celery_app.connection_for_write() as connection, connection.SimpleQueue(queue) as simple_queue:
            simple_queue.put({"task": "left_behind"}, priority=priority)

    def _lost_encoding(self, profile=None, **fields):
        """A row whose message the broker lost: pending and dispatched."""
        fields = {"profile": profile or self.profile, "status": "pending", "task_dispatched": True, **fields}
        return Encoding.objects.create(media=self.media, **fields)

    def _run(self, *args, publishers_confirmed_stopped=(PUBLISHERS_STOPPED,)):
        out = StringIO()
        call_command("fail_lost_encodings", *publishers_confirmed_stopped, *args, stdout=out)
        return out.getvalue()

    def _rows(self):
        return list(Encoding.objects.order_by("id").values_list("id", "status", "task_dispatched", "update_date"))

    def test_a_dry_run_lists_the_lost_encodes_and_their_media_and_changes_nothing(self, ping):
        lost = self._lost_encoding()
        rows_before = self._rows()

        output = self._run()

        self.assertIn(
            f"encoding={lost.id} media={self.media.friendly_token} profile=h264-720 result=would_fail", output
        )
        self.assertIn("lost=1 failed=0 changed_since_read=0 mode=dry_run", output)
        self.assertIn(f"media={self.media.friendly_token} encoding_profiles=[{self.profile.id}]", output)
        self.assertEqual(self._rows(), rows_before)

    def test_marks_each_lost_encode_failed_and_leaves_every_other_row_alone(self, ping):
        other_profiles = [
            EncodeProfile.objects.create(
                name=f"h264-{resolution}", extension="mp4", codec="h264", resolution=resolution
            )
            for resolution in (240, 360, 480)
        ]
        lost = self._lost_encoding()
        deferred = self._lost_encoding(profile=other_profiles[0], task_dispatched=False)
        running = self._lost_encoding(profile=other_profiles[1], status="running")
        finished = self._lost_encoding(profile=other_profiles[2], status="success")
        untouched_before = [row for row in self._rows() if row[0] != lost.id]

        output = self._run("--apply")

        self.assertEqual(Encoding.objects.get(pk=lost.pk).status, "fail")
        self.assertEqual([row for row in self._rows() if row[0] != lost.id], untouched_before)
        self.assertEqual(
            {row[0] for row in untouched_before} & {deferred.id, running.id, finished.id},
            {deferred.id, running.id, finished.id},
        )
        self.assertIn(f"encoding={lost.id} media={self.media.friendly_token} profile=h264-720 result=failed", output)
        self.assertIn("lost=1 failed=1 changed_since_read=0 mode=apply", output)
        self.assertIn(f"media={self.media.friendly_token} encoding_profiles=[{self.profile.id}]", output)

    def test_the_media_of_a_failed_encode_shows_the_failure(self, ping):
        self._lost_encoding()

        self._run("--apply")

        self.media.refresh_from_db()
        self.assertEqual(self.media.encoding_status, "fail")

    def test_leaves_a_lost_row_that_changed_after_the_command_read_it(self, ping):
        started = self._lost_encoding()
        saved = self._lost_encoding(
            profile=EncodeProfile.objects.create(name="h264-480", extension="mp4", codec="h264", resolution=480)
        )

        def processes_change_both_rows_while_the_broker_is_read():
            started.status = "running"
            started.save(update_fields=["status"])
            Encoding.objects.filter(pk=saved.pk).update(update_date=saved.update_date + timedelta(seconds=1))
            return {}

        with patch(
            f"{COMMAND_MODULE}._messages_at_the_broker", side_effect=processes_change_both_rows_while_the_broker_is_read
        ):
            output = self._run("--apply")

        self.assertEqual(Encoding.objects.get(pk=started.pk).status, "running")
        self.assertEqual(Encoding.objects.get(pk=saved.pk).status, "pending")
        for encoding in (started, saved):
            self.assertIn(f"encoding={encoding.id} media={self.media.friendly_token}", output)
        self.assertEqual(output.count("result=changed_since_read"), 2)
        self.assertIn("lost=2 failed=0 changed_since_read=2 mode=apply", output)

    @patch.object(Task, "apply_async")
    def test_deletes_no_row_chunk_or_file_and_sends_no_task(self, apply_async, ping):
        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        media_root_setting = override_settings(MEDIA_ROOT=media_root.name)
        media_root_setting.enable()
        self.addCleanup(media_root_setting.disable)
        root = Path(media_root.name)
        files = {name: root / name for name in ("chunks/01.mkv", "chunks/02.mkv", "encoded/02.mp4", "encoded/360.mp4")}
        for path in files.values():
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"data")
        chunks_info = json.dumps({str(files["chunks/01.mkv"]): {}, str(files["chunks/02.mkv"]): {}})
        rendition_profile = EncodeProfile.objects.create(name="h264-360", extension="mp4", codec="h264", resolution=360)
        whole_file_profile = EncodeProfile.objects.create(
            name="h264-480", extension="mp4", codec="h264", resolution=480
        )
        lost_chunk = self._lost_encoding(
            chunk=True, chunk_file_path=str(files["chunks/01.mkv"]), chunks_info=chunks_info, md5sum="01"
        )
        encoded_chunk = self._lost_encoding(
            chunk=True, chunk_file_path=str(files["chunks/02.mkv"]), chunks_info=chunks_info, md5sum="02"
        )
        rendition = self._lost_encoding(profile=rendition_profile)
        lost_whole_file = self._lost_encoding(profile=whole_file_profile)
        # Finished without the signals, so creating them merges and publishes nothing
        Encoding.objects.filter(pk=encoded_chunk.pk).update(status="success", media_file="encoded/02.mp4")
        Encoding.objects.filter(pk=rendition.pk).update(status="success", media_file="encoded/360.mp4")
        rows = {lost_chunk.id, encoded_chunk.id, rendition.id, lost_whole_file.id}

        with self.captureOnCommitCallbacks(execute=True):
            output = self._run("--apply")

        self.assertIn("lost=2 failed=2 changed_since_read=0 mode=apply", output)
        self.assertEqual(set(Encoding.objects.filter(pk__in=rows).values_list("id", flat=True)), rows)
        self.assertEqual([name for name, path in files.items() if not path.exists()], [])
        apply_async.assert_not_called()

    @override_settings(MAX_USER_CONCURRENT_ENCODES=1)
    def test_after_the_command_an_editors_re_encode_dispatches_where_it_stayed_deferred(self, ping):
        self._lost_encoding()
        self.client.force_login(create_test_user(is_editor=True))

        def re_encode():
            return self.client.post(
                f"/api/v1/media/{self.media.friendly_token}",
                {"type": "encode", "encoding_profiles": [self.profile.id]},
                content_type="application/json",
            )

        with patch.object(tasks.encode_media, "apply_async") as encode_queue:
            self.assertEqual(re_encode().status_code, 201)
            encode_queue.assert_not_called()

            self._run("--apply")
            self.assertEqual(re_encode().status_code, 201)

        (dispatch,) = encode_queue.call_args_list
        self.assertEqual(dispatch.kwargs["args"][:2], [self.media.friendly_token, self.profile.id])

    def test_refuses_until_the_operator_confirms_that_every_publisher_and_worker_is_stopped(self, ping):
        self._lost_encoding()
        rows_before = self._rows()

        for args in ((), ("--apply",)):
            with self.subTest(args=args), self.assertRaisesMessage(CommandError, PUBLISHERS_STOPPED):
                self._run(*args, publishers_confirmed_stopped=())

        self.assertEqual(self._rows(), rows_before)
        ping.assert_not_called()

    def test_refuses_while_a_worker_answers(self, ping):
        ping.return_value = [{"long@host": {"ok": "pong"}}]
        self._lost_encoding()
        rows_before = self._rows()

        with self.assertRaisesMessage(CommandError, "long@host"):
            self._run("--apply")

        self.assertEqual(self._rows(), rows_before)

    def test_refuses_while_the_write_broker_holds_a_message(self, ping):
        self._use_broker(read_url=_broker_url(READ_BROKER_DB), write_url=_broker_url(WRITE_BROKER_DB))
        self._leave_message("short_tasks")
        self._assert_refuses("short_tasks")

    def test_refuses_while_a_prefixed_queue_holds_a_message(self, ping):
        self._use_broker(read_url=_broker_url(READ_BROKER_DB), transport_options={"global_keyprefix": "cinemata:"})
        self._leave_message("long_tasks")
        self._assert_refuses("long_tasks")

    def test_refuses_while_a_lower_priority_list_holds_a_message(self, ping):
        self._leave_message("whisper_tasks", priority=6)
        self._assert_refuses("whisper_tasks")

    def test_refuses_while_a_worker_holds_an_unacknowledged_message(self, ping):
        connection = celery_app.connection_for_write()
        self.addCleanup(connection.release)
        simple_queue = connection.SimpleQueue("email_tasks")
        simple_queue.put({"task": "taken_by_a_worker"})
        simple_queue.get(timeout=2)

        self._assert_refuses("unacked")

    def test_refuses_a_broker_it_cannot_check(self, ping):
        unreachable = urlunsplit(urlsplit(settings.CELERY_BROKER_URL)._replace(netloc="127.0.0.1:1"))
        brokers = {
            "not_redis": "memory://",
            "failover": f"{_broker_url(READ_BROKER_DB)};{_broker_url(WRITE_BROKER_DB)}",
            "unreachable": unreachable,
        }
        for name, url in brokers.items():
            with self.subTest(name):
                self._use_broker(read_url=url, write_url=_broker_url(READ_BROKER_DB))
                self._assert_refuses("cannot check")

    def _assert_refuses(self, reason):
        self._lost_encoding()
        rows_before = self._rows()

        with self.assertRaisesMessage(CommandError, reason):
            self._run("--apply")

        self.assertEqual(self._rows(), rows_before)
