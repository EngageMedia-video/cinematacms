import runpy
import shlex
import tempfile
import unittest
from pathlib import Path

from cms.env_schema import load_env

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

        env = load_env({key: shlex.split(value)[0] for key, value in migrated.items()})
        for name in ("CSRF_COOKIE_DOMAIN", "CSRF_COOKIE_SAMESITE", "CSRF_COOKIE_SECURE", "CSRF_TRUSTED_ORIGINS"):
            self.assertIsNone(env[name], name)
        self.assertEqual(env["SESSION_COOKIE_SAMESITE"], "Strict")
        self.assertIs(env["SESSION_COOKIE_SECURE"], True)

    def test_a_legacy_session_age_carries_over(self):
        migrate = runpy.run_path(ROOT / "deploy/render-app-env.py")["migrate_local_settings"]
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "local_settings.py"
            legacy.write_text("SESSION_COOKIE_AGE = 3600\n")

            migrated = migrate(legacy)

        self.assertEqual(migrated["SESSION_COOKIE_AGE"], "3600")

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
        env = load_env({key: shlex.split(value)[0] for key, value in migrated.items()})
        self.assertEqual(env["SECURE_REDIRECT_EXEMPT"], ["^metrics$", "^internal/observability/references$"])
        self.assertEqual(env["MAINTENANCE_MODE_IGNORE_URLS"], ["^/static/.*$", "^/metrics$"])

    def test_a_legacy_maintenance_mode_of_none_leaves_the_state_file_in_charge(self):
        migrate = runpy.run_path(ROOT / "deploy/render-app-env.py")["migrate_local_settings"]
        with tempfile.TemporaryDirectory() as directory:
            legacy = Path(directory) / "local_settings.py"
            legacy.write_text("MAINTENANCE_MODE = None\n")
            migrated = migrate(legacy)

        self.assertEqual(migrated["MAINTENANCE_MODE"], "__none__")
        self.assertIsNone(load_env(migrated)["MAINTENANCE_MODE"])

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
