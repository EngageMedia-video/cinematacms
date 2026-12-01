import os
import runpy
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cms.runtime_config import (
    env_bool,
    env_csv,
    env_float,
    env_int,
    env_optional_bool,
    env_optional_csv,
    env_optional_str,
)

ROOT = Path(__file__).resolve().parents[1]


class RuntimeConfigTests(unittest.TestCase):
    def test_cookie_security_settings_are_runtime_configurable(self):
        migrate = runpy.run_path(ROOT / "deploy/render-app-env.py")["migrate_local_settings"]
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "local_settings.py"
            legacy.write_text(
                "CSRF_COOKIE_DOMAIN = None\n"
                "CSRF_COOKIE_SAMESITE = None\n"
                "CSRF_COOKIE_SECURE = None\n"
                "CSRF_TRUSTED_ORIGINS = None\n"
                "SESSION_COOKIE_DOMAIN = '.example.org'\n"
                "SESSION_COOKIE_SAMESITE = 'Strict'\n"
                "SESSION_COOKIE_SECURE = True\n"
            )

            migrated = migrate(legacy)

        self.assertEqual(migrated["CSRF_COOKIE_DOMAIN"], "__none__")
        self.assertEqual(migrated["CSRF_COOKIE_SAMESITE"], "__none__")
        self.assertEqual(migrated["CSRF_COOKIE_SECURE"], "__none__")
        self.assertEqual(migrated["CSRF_TRUSTED_ORIGINS"], "__none__")
        self.assertEqual(migrated["SESSION_COOKIE_DOMAIN"], ".example.org")
        self.assertEqual(migrated["SESSION_COOKIE_SAMESITE"], "Strict")
        self.assertEqual(migrated["SESSION_COOKIE_SECURE"], "true")

        with patch.dict(
            os.environ,
            {
                "CSRF_COOKIE_DOMAIN": migrated["CSRF_COOKIE_DOMAIN"],
                "CSRF_COOKIE_SAMESITE": migrated["CSRF_COOKIE_SAMESITE"],
                "CSRF_COOKIE_SECURE": migrated["CSRF_COOKIE_SECURE"],
                "CSRF_TRUSTED_ORIGINS": migrated["CSRF_TRUSTED_ORIGINS"],
            },
            clear=False,
        ):
            self.assertIsNone(env_optional_str("CSRF_COOKIE_DOMAIN"))
            self.assertIsNone(env_optional_str("CSRF_COOKIE_SAMESITE", "Lax"))
            self.assertIsNone(env_optional_bool("CSRF_COOKIE_SECURE", False))
            self.assertIsNone(env_optional_csv("CSRF_TRUSTED_ORIGINS", []))

    def test_legacy_cookie_name_and_exempt_paths_carry_over(self):
        migrate = runpy.run_path(ROOT / "deploy/render-app-env.py")["migrate_local_settings"]
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "local_settings.py"
            legacy.write_text(
                "SESSION_COOKIE_NAME = 'stage_sessionid'\n"
                "SECURE_REDIRECT_EXEMPT = [r'^metrics$', r'^internal/observability/references$']\n"
                "MAINTENANCE_MODE_IGNORE_URLS = ('^/static/.*$', '^/metrics$')\n"
            )
            migrated = migrate(legacy)

        self.assertEqual(migrated["SESSION_COOKIE_NAME"], "stage_sessionid")
        with patch.dict(
            os.environ,
            {
                "SECURE_REDIRECT_EXEMPT": shlex.split(migrated["SECURE_REDIRECT_EXEMPT"])[0],
                "MAINTENANCE_MODE_IGNORE_URLS": shlex.split(migrated["MAINTENANCE_MODE_IGNORE_URLS"])[0],
            },
            clear=False,
        ):
            self.assertEqual(
                env_csv("SECURE_REDIRECT_EXEMPT", []), ["^metrics$", "^internal/observability/references$"]
            )
            self.assertEqual(env_csv("MAINTENANCE_MODE_IGNORE_URLS", []), ["^/static/.*$", "^/metrics$"])

    def test_legacy_list_item_with_a_comma_stops_the_render(self):
        migrate = runpy.run_path(ROOT / "deploy/render-app-env.py")["migrate_local_settings"]
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "local_settings.py"
            legacy.write_text("MAINTENANCE_MODE_IGNORE_URLS = ('^/static/.*$', '^/a{1,3}$')\n")

            with self.assertRaisesRegex(RuntimeError, r"\^/a\{1,3\}\$"):
                migrate(legacy)

    def test_actor_observability_runs_after_authentication(self):
        settings = (ROOT / "cms/settings.py").read_text()
        self.assertLess(
            settings.index("django.contrib.auth.middleware.AuthenticationMiddleware"),
            settings.index("cms.observability_middleware.ObservabilityActorMiddleware"),
        )
        self.assertLess(
            settings.index("cms.observability_middleware.ObservabilityActorMiddleware"),
            settings.index("cms.observability_middleware.ObservabilityMetricsMiddleware"),
        )

    def test_environment_values_use_one_typed_parser(self):
        with patch.dict(
            os.environ,
            {"BOOL_VALUE": "yes", "CSV_VALUE": "alpha, beta", "FLOAT_VALUE": "0.25"},
            clear=False,
        ):
            self.assertTrue(env_bool("BOOL_VALUE", False))
            self.assertEqual(env_csv("CSV_VALUE", []), ["alpha", "beta"])
            self.assertEqual(env_float("FLOAT_VALUE", 1.0), 0.25)
            self.assertEqual(env_int("INT_VALUE", 3), 3)

    def test_invalid_float_uses_the_declared_default(self):
        with patch.dict(os.environ, {"FLOAT_VALUE": "0,25"}, clear=False):
            self.assertEqual(env_float("FLOAT_VALUE", 1.0), 1.0)

    def test_invalid_boolean_uses_the_declared_default(self):
        with patch.dict(os.environ, {"EMAIL_USE_TLS": "tru"}, clear=False):
            self.assertTrue(env_bool("EMAIL_USE_TLS", True))
            self.assertFalse(env_bool("EMAIL_USE_TLS", False))

    def test_the_renderer_reads_a_checkout_env_setting_as_the_application_does_or_refuses_it(self):
        from dotenv import dotenv_values

        read_setting = runpy.run_path(ROOT / "deploy/render-app-env.py")["checkout_env_setting"]
        lines = [
            "CELERY_BROKER_URL=redis://127.0.0.1:6379/4",
            "CELERY_BROKER_URL = redis://127.0.0.1:6379/4",
            "export CELERY_BROKER_URL=redis://127.0.0.1:6379/4",
            "CELERY_BROKER_URL='redis://127.0.0.1:6379/4'",
            'CELERY_BROKER_URL="redis://127.0.0.1:6379/4"',
            'CELERY_BROKER_URL="rediss://:p@ss@cache.example:6380/4?timeout=5"',
            "CELERY_BROKER_URL=redis://127.0.0.1:6379/4 # queues",
            "CELERY_BROKER_URL=${REDIS_HOST}/4",
            "CELERY_BROKER_URL=$REDIS_HOST/4",
            'CELERY_BROKER_URL="redis://127.0.0.1:6379/\\4"',
            'CELERY_BROKER_URL="redis://127.0.0.1:6379/4',
            "CELERY_BROKER_URL=",
            "CELERY_BROKER_URL",
            "CELERY_BROKER_URL=redis://127.0.0.1:6379/4\nCELERY_BROKER_URL=redis://127.0.0.1:6379/5",
            "# CELERY_BROKER_URL=redis://127.0.0.1:6379/4",
            "OTHER=redis://127.0.0.1:6379/4",
        ]
        with tempfile.TemporaryDirectory() as directory:
            checkout_env = Path(directory) / ".env"
            for text in lines:
                with self.subTest(text=text):
                    checkout_env.write_text(f"{text}\n")
                    try:
                        value = read_setting(checkout_env, "CELERY_BROKER_URL")
                    except RuntimeError as error:
                        self.assertIn("CELERY_BROKER_URL", str(error))
                        continue

                    self.assertEqual(value, dotenv_values(checkout_env).get("CELERY_BROKER_URL"))

            checkout_env.write_text("CELERY_BROKER_URL=redis://127.0.0.1:6379/4\n")
            self.assertEqual(read_setting(checkout_env, "CELERY_BROKER_URL"), "redis://127.0.0.1:6379/4")
            self.assertIsNone(read_setting(Path(directory) / "missing.env", "CELERY_BROKER_URL"))

    def test_optional_boolean_distinguishes_unset_from_false(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(env_optional_bool("OPTIONAL_VALUE"))
        with patch.dict(os.environ, {"OPTIONAL_VALUE": "false"}, clear=True):
            self.assertFalse(env_optional_bool("OPTIONAL_VALUE"))
