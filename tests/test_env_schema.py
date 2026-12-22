import importlib.util
import os
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
import traceback
import unittest
from pathlib import Path
from unittest import mock

from django.test import RequestFactory, SimpleTestCase, override_settings

from cms.context_processors import ui_settings
from cms.env_schema import (
    BOOL,
    DEPLOY,
    FLOAT,
    INT,
    POSITIVE_INT,
    SCHEMA,
    SETTINGS,
    VARS,
    EnvError,
    Kind,
    SameAs,
    Var,
    load_env,
)

ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "deploy" / "render-app-env.py"
SCHEMA_FILE = ROOT / "cms" / "env_schema.py"
# Settings read these two with os.getenv: the process's own settings module, and the MP4HLS default that
# tests/test_deploy_scripts.py compares with the installer.
RAW_SETTINGS_READS = {"DJANGO_SETTINGS_MODULE", "MP4HLS_COMMAND"}
# The renderer seeds these from --domain, so they differ from the application's defaults on purpose.
DOMAIN_DERIVED = {"FRONTEND_HOST", "ALLOWED_HOSTS"}


def render(output, domain="video.example.org", legacy_local_settings=None):
    environment = {name: value for name, value in os.environ.items() if name not in SCHEMA}
    legacy = ["--legacy-local-settings", str(legacy_local_settings)] if legacy_local_settings else []
    subprocess.run(
        [
            sys.executable,
            str(RENDERER),
            "--output",
            str(output),
            "--domain",
            domain,
            "--otel-enabled",
            "false",
            *legacy,
        ],
        env=environment,
        check=True,
        capture_output=True,
    )
    # systemd reads app.env with shell quoting.
    return {key: shlex.split(value)[0] if value else "" for key, value in parse_lines(output)}


def parse_lines(path):
    return [line.split("=", 1) for line in path.read_text().splitlines()]


def error_for(environ):
    try:
        load_env(environ)
    except EnvError as error:
        return str(error)
    raise AssertionError(f"{environ} was accepted")


def traceback_for(environ):
    """The whole traceback of the rejection, chained exceptions included, or "" when the value is accepted."""
    try:
        load_env(environ)
    except EnvError as error:
        return "".join(traceback.format_exception(error))
    return ""


# Each holds the word "hunter2", or a run of digits, that no error may repeat. urlsplit rejects the first two
# under NFKC normalisation with a message that quotes the whole network location.
HOSTILE_VALUES = (
    "redis://user:hunter2\uff1a@cache.example/1",
    "redis://user:hunter2\uff20cache.example/1",
    "http://[hunter2/v1/traces",
    "hunter2",
    "9" * 5000,
)


def render_over(output, earlier):
    """Render app.env over a file that an earlier renderer wrote, as a deploy does, and read it as systemd does."""
    output.write_text(earlier)
    return render(output)


class TypedParsingTests(unittest.TestCase):
    def test_unset_variables_take_their_declared_defaults(self):
        env = load_env({})

        self.assertIs(env["DEBUG"], False)
        self.assertEqual(env["EMAIL_PORT"], 587)
        self.assertEqual(env["SENTRY_SAMPLE_RATE"], 1.0)
        self.assertEqual(env["ALLOWED_HOSTS"], ["127.0.0.1", "localhost"])
        self.assertEqual(env["REDIS_LOCATION"], "redis://127.0.0.1:6379/1")
        self.assertEqual(env["SESSION_COOKIE_SAMESITE"], "Lax")
        self.assertIsNone(env["SESSION_COOKIE_DOMAIN"])
        self.assertIsNone(env["MAINTENANCE_MODE"])

    def test_values_are_read_as_their_declared_types(self):
        env = load_env(
            {
                "DEBUG": "yes",
                "EMAIL_USE_TLS": " Off ",
                "CORS_ALLOWED_ORIGINS": "https://a.example, https://b.example,,",
                "SENTRY_SAMPLE_RATE": "0.25",
                "EMAIL_PORT": " 2525 ",
                "SESSION_COOKIE_SAMESITE": "strict",
                "ACCOUNT_EMAIL_VERIFICATION": "Optional",
            }
        )

        self.assertIs(env["DEBUG"], True)
        self.assertIs(env["EMAIL_USE_TLS"], False)
        self.assertEqual(env["CORS_ALLOWED_ORIGINS"], ["https://a.example", "https://b.example"])
        self.assertEqual(env["SENTRY_SAMPLE_RATE"], 0.25)
        self.assertEqual(env["EMAIL_PORT"], 2525)
        self.assertEqual(env["SESSION_COOKIE_SAMESITE"], "Strict")
        self.assertEqual(env["ACCOUNT_EMAIL_VERIFICATION"], "optional")

    def test_an_empty_number_or_flag_takes_the_default(self):
        env = load_env({"EMAIL_PORT": "", "EMAIL_USE_TLS": " ", "SENTRY_SAMPLE_RATE": ""})

        self.assertEqual(env["EMAIL_PORT"], 587)
        self.assertIs(env["EMAIL_USE_TLS"], True)
        self.assertEqual(env["SENTRY_SAMPLE_RATE"], 1.0)

    def test_a_bare_frontend_host_means_https(self):
        env = load_env({"FRONTEND_HOST": "video.example.org"})

        self.assertEqual(env["FRONTEND_HOST"], "https://video.example.org")
        self.assertEqual(env["UPLOAD_HOST"], "https://video.example.org")

    def test_dependent_defaults_follow_the_variable_they_name(self):
        env = load_env(
            {
                "DEBUG": "true",
                "REDIS_LOCATION": "redis://cache.example:6379/4",
                "DEFAULT_FROM_EMAIL": "news@example.org",
                "OTEL_ENVIRONMENT": "staging",
            }
        )

        self.assertIs(env["CORS_ALLOW_ALL_ORIGINS"], True)
        self.assertEqual(env["CELERY_BROKER_URL"], "redis://cache.example:6379/4")
        self.assertEqual(env["CELERY_RESULT_BACKEND"], "redis://cache.example:6379/4")
        self.assertEqual(env["SERVER_EMAIL"], "news@example.org")
        self.assertEqual(env["SENTRY_ENVIRONMENT"], "staging")

    def test_none_marker_clears_a_nullable_setting(self):
        env = load_env({"CSRF_COOKIE_SECURE": "__none__", "CSRF_TRUSTED_ORIGINS": "__NONE__"})

        self.assertIsNone(env["CSRF_COOKIE_SECURE"])
        self.assertIsNone(env["CSRF_TRUSTED_ORIGINS"])

    def test_optional_boolean_distinguishes_unset_from_false(self):
        self.assertIsNone(load_env({})["MAINTENANCE_MODE"])
        self.assertIs(load_env({"MAINTENANCE_MODE": "false"})["MAINTENANCE_MODE"], False)

    def test_a_blank_optional_url_reads_as_unset(self):
        env = load_env({"SENTRY_DSN": "  ", "ANALYTICS_URL": "\t"})

        self.assertEqual(env["SENTRY_DSN"], "")
        self.assertEqual(env["ANALYTICS_URL"], "")

    def test_an_empty_trace_endpoint_takes_the_default(self):
        env = load_env({"OTEL_ENABLED": "false", "OTEL_EXPORTER_OTLP_ENDPOINT": ""})

        self.assertEqual(env["OTEL_EXPORTER_OTLP_ENDPOINT"], "http://127.0.0.1:4318/v1/traces")

    def test_a_broker_url_of_any_kombu_transport_passes(self):
        # Kombu fills in the host of each of these; cms/tests/test_broker_database.py reads them too.
        for url in ("memory://", "amqp://", "amqp://guest@localhost//", "sqs://key:secret@"):
            with self.subTest(url=url):
                self.assertEqual(load_env({"CELERY_BROKER_URL": url})["CELERY_BROKER_URL"], url)

    def test_get_falls_back_only_when_the_variable_is_unset(self):
        self.assertEqual(load_env({}).get("WHISPER_CPP_DIR", "/computed"), "/computed")
        self.assertEqual(
            load_env({"WHISPER_CPP_DIR": "/srv/whisper"}).get("WHISPER_CPP_DIR", "/computed"), "/srv/whisper"
        )

    def test_each_load_gives_its_own_lists(self):
        first = load_env({})["ALLOWED_HOSTS"]
        first.append("changed.example")

        self.assertEqual(load_env({})["ALLOWED_HOSTS"], ["127.0.0.1", "localhost"])


class MalformedValueTests(unittest.TestCase):
    def test_each_malformed_value_is_rejected_by_name(self):
        cases = {
            "EMAIL_PORT": "five-eight-seven",
            "SITE_ID": "1.5",
            "EMAIL_USE_TLS": "tru",
            "MAINTENANCE_MODE": "None",
            "SENTRY_SAMPLE_RATE": "0,25",
            "REDIS_LOCATION": "127.0.0.1:6379",
            "CELERY_BROKER_URL": "localhost",
            "OTEL_EXPORTER_OTLP_ENDPOINT": "ftp://collector.example/v1/traces",
            "SENTRY_DSN": "public@sentry.example/1",
            "FRONTEND_HOST": "",
            "ACCOUNT_EMAIL_VERIFICATION": "sometimes",
            "SESSION_COOKIE_SAMESITE": "Loose",
            "CINEMATA_WEB_WORKERS": "0",
        }
        for name, value in cases.items():
            with self.subTest(name=name, value=value):
                self.assertRegex(error_for({name: value}), rf"\b{name} must be ")

    def test_a_malformed_trace_sampling_ratio_reads_as_sample_everything(self):
        env = load_env({"OTEL_TRACES_SAMPLER_ARG": "0,25", "OTEL_PRIORITY_TRACES_SAMPLER_ARG": "half"})

        self.assertEqual(env["OTEL_TRACES_SAMPLER_ARG"], 1.0)
        self.assertEqual(env["OTEL_PRIORITY_TRACES_SAMPLER_ARG"], 1.0)

    def test_every_malformed_value_is_reported_at_once(self):
        message = error_for({"EMAIL_PORT": "x", "DEBUG": "maybe", "SENTRY_SAMPLE_RATE": "high"})

        for name in ("EMAIL_PORT", "DEBUG", "SENTRY_SAMPLE_RATE"):
            self.assertIn(name, message)

    def test_the_error_never_shows_the_rejected_value(self):
        message = error_for({"EMAIL_PORT": "hunter2-secret", "SENTRY_DSN": "token-abc123"})

        self.assertNotIn("hunter2-secret", message)
        self.assertNotIn("token-abc123", message)

    def test_no_variable_repeats_a_rejected_value_anywhere_in_its_traceback(self):
        for var in VARS:
            for value in HOSTILE_VALUES:
                with self.subTest(name=var.name, value=value[:40]):
                    text = traceback_for({var.name: value})
                    self.assertNotIn("hunter2", text)
                    self.assertNotIn("9" * 50, text)

    def test_a_parser_that_fails_unexpectedly_names_only_the_variable(self):
        def leaky_value_error(raw):
            raise ValueError(f"cannot read {raw}")

        def leaky_type_error(raw):
            raise TypeError(f"cannot read {raw}")

        for parse in (leaky_value_error, leaky_type_error):
            with self.subTest(parse=parse.__name__), mock.patch("cms.env_schema.VARS", (Var("LEAKY", Kind(parse)),)):
                text = traceback_for({"LEAKY": "hunter2"})

                self.assertIn("LEAKY must be", text)
                self.assertNotIn("hunter2", text)

    def test_settings_never_print_a_rejected_url(self):
        environment = {
            **os.environ,
            "SECRET_KEY": "test-key",
            "REDIS_LOCATION": "redis://user:hunter2\uff1a@cache.example/1",
        }
        environment.pop("DJANGO_SETTINGS_MODULE", None)

        result = subprocess.run(
            [sys.executable, "-c", "import cms.settings"], cwd=ROOT, env=environment, capture_output=True, text=True
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("REDIS_LOCATION must be", result.stderr)
        self.assertNotIn("hunter2", result.stderr)

    def test_settings_stop_the_application_from_starting_on_a_malformed_value(self):
        environment = {**os.environ, "SECRET_KEY": "test-key", "EMAIL_PORT": "not-a-port", "DEBUG": "perhaps"}
        environment.pop("DJANGO_SETTINGS_MODULE", None)

        result = subprocess.run(
            [sys.executable, "-c", "import cms.settings"], cwd=ROOT, env=environment, capture_output=True, text=True
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)
        self.assertIn("EMAIL_PORT must be an integer", result.stderr)
        self.assertIn("DEBUG must be a boolean", result.stderr)


class SchemaShapeTests(unittest.TestCase):
    def test_names_are_unique(self):
        self.assertEqual(len(SCHEMA), len(VARS))

    def test_a_dependent_default_names_a_variable_declared_before_it(self):
        seen = set()
        for var in VARS:
            if isinstance(var.default, SameAs):
                self.assertIn(var.default.name, seen, var.name)
            seen.add(var.name)

    def test_the_schema_loads_with_the_standard_library_alone(self):
        # -S leaves site-packages off the path, as on a host whose python3 has no Django.
        probe = (
            "import importlib.util, sys\n"
            f"spec = importlib.util.spec_from_file_location('env_schema', {str(SCHEMA_FILE)!r})\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "sys.modules['env_schema'] = module\n"
            "spec.loader.exec_module(module)\n"
            "print(module.load_env({})['DATABASE_NAME'])\n"
        )

        result = subprocess.run([sys.executable, "-I", "-S", "-c", probe], capture_output=True, text=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "mediacms")


class RendererDriftTests(unittest.TestCase):
    """deploy/render-app-env.py keeps its own lists, because it runs alone. These tests hold them to the schema."""

    @classmethod
    def setUpClass(cls):
        cls.renderer = runpy.run_path(str(RENDERER))

    def test_the_renderer_copies_exactly_the_variables_the_schema_marks_rendered(self):
        self.assertEqual(set(self.renderer["DIRECT_SETTINGS"]), {var.name for var in VARS if var.rendered})

    def test_the_renderer_writes_none_for_exactly_the_nullable_variables(self):
        self.assertEqual(
            self.renderer["NULLABLE_SETTINGS"], {var.name for var in VARS if var.rendered and var.nullable}
        )

    def test_the_renderer_checks_exactly_the_process_counts_of_the_schema(self):
        self.assertEqual(
            set(self.renderer["PROCESS_COUNT_SETTINGS"]),
            {var.name for var in VARS if var.reader == DEPLOY and var.kind is POSITIVE_INT},
        )

    def test_the_renderer_drops_none_for_exactly_the_typed_variables(self):
        # The earlier parsers read a None they could not parse as the variable's default.
        self.assertEqual(
            set(self.renderer["NONE_READS_AS_DEFAULT"]),
            {var.name for var in VARS if var.rendered and not var.nullable and var.kind in (BOOL, INT, FLOAT)},
        )

    def test_every_variable_the_renderer_writes_is_declared(self):
        with tempfile.TemporaryDirectory() as directory:
            written = render(Path(directory) / "app.env")

        self.assertEqual(sorted(set(written) - set(SCHEMA)), [])

    def test_a_fresh_app_env_seeds_the_defaults_the_application_uses(self):
        with tempfile.TemporaryDirectory() as directory:
            first = render(Path(directory) / "first.env")
            second = render(Path(directory) / "second.env")
        # Secrets and the worker id are generated, so they differ between two renders.
        seeded = {key: value for key, value in first.items() if second.get(key) == value and key not in DOMAIN_DERIVED}
        env = load_env(seeded)
        defaults = load_env({})

        self.assertGreater(len(seeded), 10)
        for key in seeded:
            with self.subTest(key=key):
                self.assertEqual(env[key], defaults[key])

    def test_a_fresh_app_env_passes_the_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            written = render(Path(directory) / "app.env")

        env = load_env(written)

        self.assertEqual(env["FRONTEND_HOST"], "https://video.example.org")
        self.assertEqual(env["ALLOWED_HOSTS"], ["127.0.0.1", "localhost", "video.example.org"])


class UpgradeFromAnEarlierRendererTests(unittest.TestCase):
    """A host keeps the app.env that the renderer before cms/env_schema.py wrote. Its next deploy must still boot."""

    def test_an_app_env_with_none_values_boots_after_the_next_render(self):
        # The earlier renderer wrote None for a legacy local_settings.py value of None, MAINTENANCE_MODE included,
        # and the earlier parsers read MAINTENANCE_MODE=None as off and the others as their defaults.
        earlier = (
            "DEBUG=None\n"
            "EMAIL_PORT=None\n"
            "MAINTENANCE_MODE=None\n"
            "SECRET_KEY=kept-secret\n"
            "SECURE_HSTS_SECONDS=None\n"
            "SENTRY_SAMPLE_RATE=None\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            written = render_over(Path(directory) / "app.env", earlier)

        env = load_env(written)

        self.assertEqual(written["MAINTENANCE_MODE"], "__none__")
        self.assertIsNone(env["MAINTENANCE_MODE"])
        self.assertIs(env["DEBUG"], False)
        self.assertEqual(env["EMAIL_PORT"], 587)
        self.assertEqual(env["SECURE_HSTS_SECONDS"], 0)
        self.assertEqual(env["SENTRY_SAMPLE_RATE"], 1.0)
        self.assertEqual(env["SECRET_KEY"], "kept-secret")

    def test_a_legacy_setting_of_none_renders_a_value_the_schema_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "local_settings.py"
            legacy.write_text("DEBUG = None\nEMAIL_PORT = None\nMAINTENANCE_MODE = None\nPORTAL_NAME = 'Kept'\n")
            written = render(Path(directory) / "app.env", legacy_local_settings=legacy)

        env = load_env(written)

        self.assertIs(env["DEBUG"], False)
        self.assertEqual(env["EMAIL_PORT"], 587)
        self.assertIsNone(env["MAINTENANCE_MODE"])
        self.assertEqual(env["PORTAL_NAME"], "Kept")


class TemplateViteModeTests(SimpleTestCase):
    def test_templates_see_the_dev_mode_that_settings_hold(self):
        request = RequestFactory().get("/")
        for raw, dev_mode in (("on", True), ("yes", False)):
            with (
                self.subTest(raw=raw),
                mock.patch.dict(os.environ, {"VITE_DEV_MODE": raw}),
                override_settings(DJANGO_VITE={"default": {"dev_mode": dev_mode}}),
            ):
                self.assertIs(ui_settings(request)["VITE_DEV_MODE"], dev_mode)


class SettingsConsumptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (ROOT / "cms" / "settings.py").read_text()
        # A second copy of cms/settings.py, so its ENV records each name it reads from the start.
        spec = importlib.util.spec_from_file_location("cms._settings_under_test", ROOT / "cms" / "settings.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.read = module.ENV.read

    def test_settings_read_every_variable_the_schema_gives_them(self):
        expected = {var.name for var in VARS if var.reader == SETTINGS}

        self.assertEqual(sorted(expected - self.read - RAW_SETTINGS_READS), [])
        self.assertEqual(sorted(self.read - expected), [])

    def test_settings_read_the_environment_through_the_schema(self):
        raw_reads = set(re.findall(r'os\.(?:getenv\(|environ(?:\.get\()?\[?)\s*"([A-Z0-9_]+)"', self.source))

        self.assertEqual(raw_reads, RAW_SETTINGS_READS)
        self.assertNotIn("os.environ", self.source)

    def test_the_mp4hls_default_in_settings_is_the_declared_one(self):
        default = re.search(r'os\.getenv\(\s*"MP4HLS_COMMAND",\s*"([^"]+)"', self.source)

        assert default is not None
        self.assertEqual(default.group(1), SCHEMA["MP4HLS_COMMAND"].default)
