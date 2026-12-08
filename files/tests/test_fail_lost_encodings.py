import json
import os
import tempfile
import uuid
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import call, patch
from urllib.parse import urlsplit, urlunsplit

from celery.app.task import Task
from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings
from kombu import Exchange, Queue
from redis import Redis

from cms import celery_app
from events.models import DomainEvent
from files import tasks
from files.models import EncodeProfile, Encoding, Media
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
        # Every key a test writes carries a prefix of its own, so the cleanup deletes no key that another
        # process wrote to the shared broker databases. It also makes every refusal test follow the prefix.
        self.key_prefix = f"test-fail-lost-{uuid.uuid4().hex}:"
        self._use_broker(read_url=_broker_url(READ_BROKER_DB))

    def _use_broker(self, read_url, write_url=None):
        """Point the Celery app at the given broker databases, and delete the keys this test wrote there."""
        self._override_celery_conf(
            broker_read_url=read_url,
            broker_write_url=write_url or read_url,
            broker_transport_options={**celery_app.conf.broker_transport_options, "global_keyprefix": self.key_prefix},
        )
        test_databases = {_broker_url(READ_BROKER_DB), _broker_url(WRITE_BROKER_DB)}
        for url in {read_url, write_url or read_url} & test_databases:
            client = Redis.from_url(url)
            self.addCleanup(client.close)

            def delete_this_tests_keys(client=client):
                keys = list(client.scan_iter(match=f"{self.key_prefix}*"))
                if keys:
                    client.delete(*keys)

            self.addCleanup(delete_this_tests_keys)

    def _leave_message(self, queue, priority=0):
        """Put one message in a queue through the effective write connection, without declaring the queue.

        A publish to the default exchange binds the queue to no exchange, so only its configured name finds it.
        """
        with celery_app.connection_for_write() as connection:
            connection.Producer().publish({"task": "left_behind"}, routing_key=queue, priority=priority)

    def _send_encode(self, queue_name, priority=0):
        """Send an encode task through the effective write connection, as another process does.

        The queue is the one Celery creates for a name missing from its settings. Passing the name itself would
        also add the queue to this process's own list, which the command reads.
        """
        with celery_app.connection_for_write() as connection:
            celery_app.send_task(
                "encode_media",
                args=[self.media.friendly_token, self.profile.id],
                queue=Queue(queue_name, Exchange(queue_name), routing_key=queue_name),
                producer=connection.Producer(),
                priority=priority,
                ignore_result=True,
            )

    def _lost_encoding(self, profile=None, media=None, **fields):
        """A row whose message the broker lost: pending and dispatched."""
        fields = {"profile": profile or self.profile, "status": "pending", "task_dispatched": True, **fields}
        return Encoding.objects.create(media=media or self.media, **fields)

    def _profile(self, resolution):
        return EncodeProfile.objects.create(
            name=f"h264-{resolution}", extension="mp4", codec="h264", resolution=resolution
        )

    def _media_root(self):
        """Point MEDIA_ROOT at an empty directory for this test."""
        media_root = tempfile.TemporaryDirectory()
        self.addCleanup(media_root.cleanup)
        media_root_setting = override_settings(MEDIA_ROOT=media_root.name)
        media_root_setting.enable()
        self.addCleanup(media_root_setting.disable)
        return Path(media_root.name)

    def _finished_rendition(self, profile, media_file):
        """A finished rendition, saved without the signals so that creating it merges and publishes nothing."""
        rendition = self._lost_encoding(profile=profile)
        Encoding.objects.filter(pk=rendition.pk).update(status="success", media_file=media_file)
        return rendition

    def _run(self, *args, publishers_confirmed_stopped=(PUBLISHERS_STOPPED,)):
        out = StringIO()
        call_command("fail_lost_encodings", *publishers_confirmed_stopped, *args, stdout=out)
        return out.getvalue()

    def _list_reencode(self):
        out = StringIO()
        call_command("fail_lost_encodings", "--list-reencode", stdout=out)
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
        self.assertIn("lost=1 failed=0 changed_since_read=0 failed_earlier=0 mode=dry_run", output)
        self.assertIn(f"media={self.media.friendly_token} encoding_profiles=[{self.profile.id}]", output)
        self.assertEqual(self._rows(), rows_before)

    def test_lists_for_re_encoding_only_the_profiles_that_have_no_playable_rendition(self, ping):
        root = self._media_root()
        (root / "encoded").mkdir()
        (root / "encoded/480.mp4").write_bytes(b"data")
        os.symlink("loop.mp4", root / "encoded/loop.mp4")
        plays, file_gone, unreadable = (self._profile(resolution) for resolution in (480, 360, 240))
        self._finished_rendition(plays, "encoded/480.mp4")
        self._finished_rendition(file_gone, "encoded/360.mp4")
        self._finished_rendition(unreadable, "encoded/loop.mp4")
        for profile in (self.profile, plays, file_gone, unreadable):
            self._lost_encoding(profile=profile)
        token = self.media.friendly_token

        output = self._run("--apply")

        self.assertIn("lost=4 failed=4", output)
        self.assertIn(f"media={token} encoding_profiles=[{self.profile.id}]", output)
        self.assertIn(f"media={token} encoding_profile={plays.id} rendition=plays", output)
        self.assertIn(f"media={token} encoding_profile={unreadable.id} rendition=unknown", output)
        # A file this host cannot find may live on storage that only the serving host mounts
        self.assertIn(
            f"media={token} encoding_profile={file_gone.id} rendition=unknown file=encoded/360.mp4 error=ENOENT",
            output,
        )
        self.assertIn("A re-encode can delete that rendition", output)

    def test_checks_the_broker_before_the_worker_ping_opens_a_consumer(self, ping):
        # Kombu restores expired unacked deliveries when a consumer starts, so the ping could move a held
        # delivery before the check sees it.
        self._lost_encoding()
        self._leave_message("short_tasks")

        with self.assertRaisesMessage(CommandError, "The broker still holds messages"):
            self._run("--apply")

        ping.assert_not_called()
        self.assertTrue(Encoding.objects.filter(status="pending").exists())

    def test_a_rerun_lists_the_media_that_an_earlier_run_failed(self, ping):
        self._lost_encoding()
        self._run("--apply")

        output = self._run()

        self.assertIn("lost=0 failed=0 changed_since_read=0 failed_earlier=1 mode=dry_run", output)
        self.assertIn(f"media={self.media.friendly_token} encoding_profiles=[{self.profile.id}]", output)

    def test_a_rerun_lists_a_failed_chunk_after_the_cleanup_replaced_its_group(self, ping):
        root = self._media_root()
        chunk_paths = [str(root / name) for name in ("01.mkv", "02.mkv")]
        chunks_info = json.dumps(dict.fromkeys(chunk_paths, {}))
        self._lost_encoding(chunk=True, chunk_file_path=chunk_paths[0], chunks_info=chunks_info, md5sum="01")
        deferred = self._lost_encoding(
            chunk=True, chunk_file_path=chunk_paths[1], chunks_info=chunks_info, md5sum="02", task_dispatched=False
        )
        self._run("--apply")

        deferred.status = "fail"
        deferred.save()
        self.assertFalse(Encoding.objects.filter(chunk=True).exists())

        output = self._run()

        self.assertIn(f"media={self.media.friendly_token} encoding_profiles=[{self.profile.id}]", output)

    def test_the_fresh_list_leaves_out_a_profile_that_plays_again_after_the_apply(self, ping):
        root = self._media_root()
        (root / "encoded").mkdir()
        self._lost_encoding()
        saved_list = self._run("--apply")
        self.assertIn(f"encoding_profiles=[{self.profile.id}]", saved_list)

        # After the restart a deferred encode of the profile finished and wrote a playable file
        (root / "encoded/720.mp4").write_bytes(b"data")
        self._finished_rendition(self.profile, "encoded/720.mp4")

        fresh_list = self._list_reencode()

        self.assertNotIn("encoding_profiles=", fresh_list)
        self.assertIn(f"encoding_profile={self.profile.id} rendition=plays", fresh_list)

    def test_the_fresh_list_leaves_out_a_profile_with_a_pending_or_running_encode(self, ping):
        deferred_profile, running_profile = self._profile(480), self._profile(360)
        for profile in (self.profile, deferred_profile, running_profile):
            self._lost_encoding(profile=profile)
        self._run("--apply")
        self._lost_encoding(profile=deferred_profile, task_dispatched=False)
        self._lost_encoding(profile=running_profile, status="running")

        fresh_list = self._list_reencode()

        token = self.media.friendly_token
        self.assertIn(f"media={token} encoding_profiles=[{self.profile.id}]", fresh_list)
        for profile in (deferred_profile, running_profile):
            self.assertIn(f"media={token} encoding_profile={profile.id} encode=pending_or_running", fresh_list)

    def test_listing_runs_beside_the_workers_without_the_broker_check_and_changes_nothing(self, ping):
        self._lost_encoding()
        self._run("--apply")
        ping.reset_mock()
        ping.return_value = [{"long@host": {"ok": "pong"}}]
        self._leave_message("long_tasks")
        rows_before = self._rows()

        with patch(f"{COMMAND_MODULE}._messages_at_the_broker") as broker_check:
            fresh_list = self._list_reencode()

        self.assertIn(f"encoding_profiles=[{self.profile.id}]", fresh_list)
        self.assertEqual(self._rows(), rows_before)
        ping.assert_not_called()
        broker_check.assert_not_called()
        with self.assertRaisesMessage(CommandError, "--list-reencode"):
            call_command("fail_lost_encodings", "--list-reencode", "--apply", stdout=StringIO())

    def test_a_run_stopped_after_a_row_update_leaves_each_media_as_it_was(self, ping):
        other_media = create_test_media(
            self.media.user, video_height=1080, media_file="original/other.mp4", encoding_status="pending"
        )
        for media in (self.media, other_media):
            self._lost_encoding(media=media)

        with (
            patch.object(Media, "post_encode_actions", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self._run("--apply")

        self.assertEqual(set(Encoding.objects.values_list("status", flat=True)), {"pending"})
        output = self._run("--apply")
        self.assertIn("lost=2 failed=2", output)
        for media in (self.media, other_media):
            media.refresh_from_db()
            self.assertEqual(media.encoding_status, "fail")
            self.assertIn(f"media={media.friendly_token} encoding_profiles=[{self.profile.id}]", output)

    def test_marks_each_lost_encode_failed_and_leaves_every_other_row_alone(self, ping):
        other_profiles = [self._profile(resolution) for resolution in (240, 360, 480)]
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
        self.assertIn("lost=1 failed=1 changed_since_read=0 failed_earlier=0 mode=apply", output)
        self.assertIn(f"media={self.media.friendly_token} encoding_profiles=[{self.profile.id}]", output)

    def test_the_media_of_a_failed_encode_shows_the_failure(self, ping):
        self._lost_encoding()

        self._run("--apply")

        self.media.refresh_from_db()
        self.assertEqual(self.media.encoding_status, "fail")

    def test_leaves_a_lost_row_that_changed_after_the_command_read_it(self, ping):
        started = self._lost_encoding()
        saved, returned_to_the_drain = (
            self._lost_encoding(profile=self._profile(resolution)) for resolution in (480, 360)
        )

        broker_checks = []

        def processes_change_each_condition_of_one_row_while_the_broker_is_read():
            # The first check runs before the command reads the rows; the change has to follow the read
            broker_checks.append(True)
            if len(broker_checks) == 1:
                return {}
            started.status = "running"
            started.save(update_fields=["status"])
            Encoding.objects.filter(pk=saved.pk).update(update_date=saved.update_date + timedelta(seconds=1))
            Encoding.objects.filter(pk=returned_to_the_drain.pk).update(task_dispatched=False)
            return {}

        with patch(
            f"{COMMAND_MODULE}._messages_at_the_broker",
            side_effect=processes_change_each_condition_of_one_row_while_the_broker_is_read,
        ):
            output = self._run("--apply")

        self.assertEqual(Encoding.objects.get(pk=started.pk).status, "running")
        self.assertEqual(Encoding.objects.get(pk=saved.pk).status, "pending")
        self.assertEqual(Encoding.objects.get(pk=returned_to_the_drain.pk).status, "pending")
        for encoding in (started, saved, returned_to_the_drain):
            self.assertIn(f"encoding={encoding.id} media={self.media.friendly_token}", output)
        self.assertEqual(output.count("result=changed_since_read"), 3)
        self.assertIn("lost=3 failed=0 changed_since_read=3 failed_earlier=0 mode=apply", output)

    @patch.object(Task, "apply_async")
    def test_deletes_no_row_chunk_or_file_and_sends_no_task(self, apply_async, ping):
        root = self._media_root()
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

        self.assertIn("lost=2 failed=2 changed_since_read=0 failed_earlier=0 mode=apply", output)
        self.assertEqual(set(Encoding.objects.filter(pk__in=rows).values_list("id", flat=True)), rows)
        self.assertEqual([name for name, path in files.items() if not path.exists()], [])
        # The finished rendition leaves the media playable, so it is Published. The only task queued is the
        # dispatch of that Domain event.
        (published,) = DomainEvent.objects.filter(type="media.published")
        self.assertEqual(apply_async.call_args_list, [call(args=[str(published.id)], queue="short_tasks")])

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

    def test_refuses_while_a_task_queue_holds_a_message(self, ping):
        self._leave_message("long_tasks")
        self._assert_refuses("long_tasks")

    def test_refuses_while_a_queue_missing_from_the_settings_holds_an_encode(self, ping):
        self._send_encode("extra_encodes")
        self._assert_refuses("extra_encodes")

    def test_refuses_while_a_queue_named_unacked_holds_an_encode(self, ping):
        self._send_encode("unacked", priority=3)
        self._assert_refuses("read queue unacked=1")

    def test_refuses_while_a_queue_whose_binding_was_evicted_holds_an_encode(self, ping):
        self._send_encode("evicted_binding", priority=3)
        broker = Redis.from_url(_broker_url(READ_BROKER_DB))
        self.addCleanup(broker.close)
        self.assertEqual(broker.delete(f"{self.key_prefix}_kombu.binding.evicted_binding"), 1)

        self._assert_refuses("evicted_binding")

    def test_refuses_while_a_routed_queue_holds_a_message(self, ping):
        self._route_tasks({"encode_media": {"queue": "routed_encodes"}})
        self._leave_message("routed_encodes", priority=3)
        self._assert_refuses("routed_encodes")

    def test_refuses_when_a_router_does_not_name_its_queues(self, ping):
        self._route_tasks([lambda name, args, kwargs, options, task=None, **kw: {"queue": "chosen_at_send"}])
        self._assert_refuses("cannot list")

    def _route_tasks(self, routes):
        self._override_celery_conf(task_routes=routes)

    def _override_celery_conf(self, **settings_for_this_test):
        # Patch the app's overrides: writing back a value read from conf would pin it, so a later test that
        # changes CELERY_BROKER_URL would still read this test's broker.
        patcher = patch.dict(celery_app.conf.changes, settings_for_this_test)
        patcher.start()
        self.addCleanup(patcher.stop)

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
