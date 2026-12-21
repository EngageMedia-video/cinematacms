"""The checked-in OpenAPI schema is what the live DRF serializers and views generate."""

import difflib
import importlib
import inspect
from pathlib import Path

import yaml
from django.test import SimpleTestCase
from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.renderers import OpenApiYamlRenderer
from drf_spectacular.settings import spectacular_settings
from rest_framework.serializers import BaseSerializer

REPOSITORY = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPOSITORY / "config" / "contracts" / "openapi.yaml"
DIFF_LINES_SHOWN = 80

# Serializers no request or response body names, and why.
SERIALIZERS_OUTSIDE_THE_SCHEMA = {
    "HeroPlaybackSerializer": "MediaList and the home page attach it as hero_playback to the first featured row",
    "PlaylistEntrySerializer": "It checks playlist_media_id in the PlaylistDetail PUT body, which has no schema",
}


def project_serializers():
    for module_file in REPOSITORY.glob("*/serializers.py"):
        module = importlib.import_module(f"{module_file.parent.name}.serializers")
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if issubclass(cls, BaseSerializer) and cls.__module__ == module.__name__ and name.endswith("Serializer"):
                yield name


def live_schema_yaml():
    with GENERATOR_STATS.silence():
        schema = spectacular_settings.DEFAULT_GENERATOR_CLASS().get_schema(request=None, public=True)
    return OpenApiYamlRenderer().render(schema, renderer_context={}).decode()


class OpenApiSchemaContractTests(SimpleTestCase):
    def test_checked_in_schema_matches_the_live_api(self):
        checked_in = SCHEMA_PATH.read_text()
        live = live_schema_yaml()

        if yaml.safe_load(checked_in) != yaml.safe_load(live):
            diff = difflib.unified_diff(
                checked_in.splitlines(), live.splitlines(), "config/contracts/openapi.yaml", "live", lineterm=""
            )
            self.fail(
                "The API changed without config/contracts/openapi.yaml. Run `make openapi-schema` "
                "and review the schema diff with the change.\n" + "\n".join(list(diff)[:DIFF_LINES_SHOWN])
            )

    def test_schema_documents_the_serializers_the_frontend_reads(self):
        schema = yaml.safe_load(SCHEMA_PATH.read_text())

        # A sample of the response bodies frontend/src/features renders.
        for component, field in (
            ("Media", "friendly_token"),
            ("SingleMedia", "title"),
            ("Comment", "text"),
            ("PlaylistDetail", "media_count"),
            ("UserDetail", "username"),
            ("Notification", "notification_type"),
        ):
            with self.subTest(component=component):
                self.assertIn(field, schema["components"]["schemas"][component]["properties"])

    def test_every_serializer_is_in_the_schema(self):
        components = yaml.safe_load(SCHEMA_PATH.read_text())["components"]["schemas"]
        serializers = set(project_serializers())

        missing = {
            name
            for name in serializers - SERIALIZERS_OUTSIDE_THE_SCHEMA.keys()
            if not {name.removesuffix("Serializer"), "Patched" + name.removesuffix("Serializer")} & components.keys()
        }
        self.assertEqual(missing, set(), "Declare these with @extend_schema, or list them with a reason")
        self.assertLessEqual(SERIALIZERS_OUTSIDE_THE_SCHEMA.keys(), serializers)
