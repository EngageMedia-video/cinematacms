"""Mechanical checks for the analytics and observability contracts."""

import ast
import json
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from files.tests.test_django_practices import called_name, python_modules

# Modules that own an OpenTelemetry or Prometheus integration. Other code records
# through these, so span names, attributes and metric labels stay in one place.
TELEMETRY_OWNERS = {
    "cms/celery.py",
    "cms/db_backend/telemetry.py",
    "cms/observability.py",
    "cms/observability_middleware.py",
    "cms/scheduled_jobs.py",
    "cms/urls.py",
    "deploy/gunicorn.conf.py",
    "email_delivery/telemetry.py",
    "events/telemetry.py",
    "files/metrics.py",
}
TELEMETRY_PACKAGES = ("opentelemetry", "prometheus_client")

# Event names built from a list of literals on the lines above the call.
SPREAD_EVENT_NAMES = {("files/views.py", "action_events")}
EVENT_HELPERS = {"action_events", "queue_action"}
WORKFLOW_HELPER = "allow_workflow_analytics"


def literal_values(node):
    """Return the strings a name argument can take, or None when it is built at run time."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        body, orelse = literal_values(node.body), literal_values(node.orelse)
        if body is not None and orelse is not None:
            return body + orelse
    return None


class TelemetryBoundaryTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        base = Path(settings.BASE_DIR).resolve()
        cls.modules = list(python_modules(base))
        catalogue = json.loads((base / "docs/technical/analytics-coverage.json").read_text(encoding="utf-8"))
        cls.registered_events = {event for feature in catalogue["features"] for event in feature["events"]}

    def test_only_owner_modules_import_telemetry_sdks(self):
        importers = set()
        for path, tree in self.modules:
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    modules = [node.module or ""]
                else:
                    continue
                if any(module.split(".")[0] in TELEMETRY_PACKAGES for module in modules):
                    self.assertIn(path, TELEMETRY_OWNERS, f"{path}:{node.lineno}: record through cms/observability.py")
                    importers.add(path)
        self.assertEqual(TELEMETRY_OWNERS - importers, set(), "remove modules that no longer import a telemetry SDK")

    def test_analytics_names_are_registered_literals(self):
        """The coverage contract reads names from the source, so a computed name escapes it."""
        spreads = set()
        for path, tree in self.modules:
            if path == "cms/analytics.py":
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                helper = called_name(node).split(".")[-1]
                if helper not in EVENT_HELPERS | {WORKFLOW_HELPER}:
                    continue
                for argument in node.args[1:]:
                    if isinstance(argument, ast.Starred):
                        self.assertIn((path, helper), SPREAD_EVENT_NAMES, f"{path}:{node.lineno}: list each event name")
                        spreads.add((path, helper))
                        continue
                    names = literal_values(argument)
                    self.assertIsNotNone(names, f"{path}:{node.lineno}: pass the name as a literal")
                    if helper in EVENT_HELPERS:
                        unregistered = set(names) - self.registered_events
                        self.assertEqual(
                            unregistered, set(), f"{path}:{node.lineno}: register in analytics-coverage.json"
                        )
        self.assertEqual(SPREAD_EVENT_NAMES - spreads, set(), "remove fixed entries from SPREAD_EVENT_NAMES")
