import socket
from contextlib import contextmanager
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from cms.celery import app

BROKER = "redis://broker.example:6379/8"
HOST = socket.gethostname()
RUNNING_ENCODE = {"id": "encode-1", "name": "encode_media"}


class WorkersReplying:
    """The replies of the workers to `celery inspect`, by view and node."""

    def __init__(self, **replies_by_view):
        self.replies_by_view = replies_by_view
        self.requests = []

    def inspect(self, destination, timeout, connection):
        self.requests.append((sorted(destination), connection.as_uri(include_password=True)))
        # Celery returns None, not an empty dict, when no worker replies.
        return mock.Mock(
            **{f"{view}.return_value": self.replies_by_view.get(view) for view in ("active", "reserved", "scheduled")}
        )


@contextmanager
def workers(**replies_by_view):
    replying = WorkersReplying(**replies_by_view)
    with mock.patch.object(app.control, "inspect", replying.inspect):
        yield replying


def idle_replies(*names):
    return {view: {f"{name}@{HOST}": [] for name in names} for view in ("active", "reserved", "scheduled")}


def check_idle(*names):
    output = StringIO()
    call_command("celery_workers_idle", "--broker", BROKER, *names, stdout=output, stderr=output)
    return output.getvalue()


class CeleryWorkersIdleTests(SimpleTestCase):
    def test_workers_that_hold_no_task_are_idle(self):
        with workers(**idle_replies("long", "short")) as replying:
            output = check_idle("long", "short")

        self.assertIn("idle", output)
        self.assertEqual(replying.requests, [([f"long@{HOST}", f"short@{HOST}"], BROKER)])

    def test_a_worker_that_runs_an_acknowledged_task_is_busy(self):
        # A worker acknowledges a task when it starts it, so the broker holds no message for the running encode.
        replies = idle_replies("long", "short")
        replies["active"][f"long@{HOST}"] = [RUNNING_ENCODE]

        with workers(**replies), self.assertRaisesMessage(CommandError, "busy"):
            check_idle("long", "short")

    def test_a_worker_that_reserved_or_scheduled_a_task_is_busy(self):
        for view in ("reserved", "scheduled"):
            with self.subTest(view=view):
                replies = idle_replies("long")
                replies[view][f"long@{HOST}"] = [RUNNING_ENCODE]

                with workers(**replies), self.assertRaisesMessage(CommandError, "busy"):
                    check_idle("long")

    def test_a_worker_that_does_not_reply_is_not_idle(self):
        replies = idle_replies("long")

        with workers(**replies), self.assertRaisesMessage(CommandError, "busy"):
            check_idle("long", "short")

    def test_no_reply_at_all_is_not_idle(self):
        with workers(), self.assertRaisesMessage(CommandError, "busy"):
            check_idle("long")
