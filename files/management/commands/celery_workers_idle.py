"""Report whether every named Celery worker of this host replies and holds no task.

A worker acknowledges a task when it starts it, so the broker keeps no message for a running encode. Only the worker
reports that it runs one.
"""

import socket

from django.core.management.base import BaseCommand, CommandError

from cms.celery import app

VIEWS = ("active", "reserved", "scheduled")
REPLY_TIMEOUT_SECONDS = 5


class Command(BaseCommand):
    help = "Exit 0 only when every named worker of this host replies with no active, reserved, or scheduled task"

    def add_arguments(self, parser):
        parser.add_argument("--broker", required=True, help="the broker URL that the workers read")
        parser.add_argument("workers", nargs="+", help="worker names without the host, such as long or drain")

    def handle(self, *args, **options):
        # The units name each worker <name>@%H, where systemd puts the host name that gethostname() returns.
        host = socket.gethostname()
        expected = sorted(f"{worker}@{host}" for worker in options["workers"])
        problems = []
        with app.connection(options["broker"]) as connection:
            inspector = app.control.inspect(destination=expected, timeout=REPLY_TIMEOUT_SECONDS, connection=connection)
            for view in VIEWS:
                replies = getattr(inspector, view)() or {}
                for node in expected:
                    if node not in replies:
                        problems.append(f"{node} did not reply to {view}")
                    elif replies[node]:
                        problems.append(f"{node} holds {len(replies[node])} {view} task(s)")
        if problems:
            raise CommandError("busy: " + "; ".join(problems))
        self.stdout.write("idle")
