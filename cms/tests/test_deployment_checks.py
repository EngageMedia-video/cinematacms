import os
import subprocess
import sys
from io import StringIO

from django.conf import settings
from django.core.checks import Tags, run_checks
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.test import SimpleTestCase, override_settings

PRINT_CORS_ALLOW_ALL = "from cms import settings as loaded; print(loaded.CORS_ORIGIN_ALLOW_ALL)"
CHECK_IDS = {"cinemata.E001", "cinemata.W001"}


def cors_allow_all_of_settings_loaded_with(**environment):
    """Load the production settings in a fresh interpreter with these DEBUG and CORS settings and no other."""
    inherited = {name: value for name, value in os.environ.items() if name not in {"DEBUG", "CORS_ALLOW_ALL_ORIGINS"}}
    loaded = subprocess.run(
        [sys.executable, "-c", PRINT_CORS_ALLOW_ALL],
        env={
            **inherited,
            "DJANGO_SETTINGS_MODULE": "cms.settings",
            "SECRET_KEY": "test",
            # A developer's .env file must not set DEBUG for this test.
            "PYTHON_DOTENV_DISABLED": "1",
            **environment,
        },
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if loaded.returncode != 0:
        raise AssertionError(loaded.stderr)
    return loaded.stdout.strip()


class CorsDefaultTests(SimpleTestCase):
    def test_a_server_that_names_no_cors_setting_allows_no_origin_by_default(self):
        for environment in ({}, {"DEBUG": "false"}):
            with self.subTest(environment=environment):
                self.assertEqual(cors_allow_all_of_settings_loaded_with(**environment), "False")

    def test_development_allows_every_origin_by_default(self):
        self.assertEqual(cors_allow_all_of_settings_loaded_with(DEBUG="true"), "True")

    def test_an_explicit_setting_wins_over_the_default(self):
        self.assertEqual(cors_allow_all_of_settings_loaded_with(DEBUG="false", CORS_ALLOW_ALL_ORIGINS="true"), "True")
        self.assertEqual(cors_allow_all_of_settings_loaded_with(DEBUG="true", CORS_ALLOW_ALL_ORIGINS="false"), "False")


def deployment_check_ids(include_deployment_checks=True):
    messages = run_checks(tags=[Tags.security], include_deployment_checks=include_deployment_checks)
    return {message.id for message in messages} & CHECK_IDS


class DeploymentCheckTests(SimpleTestCase):
    @override_settings(DEBUG=False, CORS_ORIGIN_ALLOW_ALL=True, CSP_REPORT_ONLY=True)
    def test_a_server_that_allows_every_origin_and_only_reports_csp_fails_both_checks(self):
        self.assertEqual(deployment_check_ids(), {"cinemata.E001", "cinemata.W001"})

    @override_settings(DEBUG=False, CORS_ORIGIN_ALLOW_ALL=False, CSP_REPORT_ONLY=False)
    def test_a_server_with_listed_origins_and_a_blocking_csp_passes(self):
        self.assertEqual(deployment_check_ids(), set())

    @override_settings(DEBUG=True, CORS_ORIGIN_ALLOW_ALL=True, CSP_REPORT_ONLY=True)
    def test_development_passes(self):
        self.assertEqual(deployment_check_ids(), set())

    @override_settings(DEBUG=False, CORS_ORIGIN_ALLOW_ALL=True, CSP_REPORT_ONLY=True)
    def test_the_checks_run_only_for_a_deployment_check(self):
        self.assertEqual(deployment_check_ids(include_deployment_checks=False), set())

    @override_settings(DEBUG=False, CORS_ORIGIN_ALLOW_ALL=True, CSP_REPORT_ONLY=False)
    def test_check_deploy_fails_for_a_server_that_allows_every_origin(self):
        with self.assertRaisesRegex(SystemCheckError, "cinemata.E001"):
            call_command("check", "--deploy", "--tag", Tags.security, stdout=StringIO(), stderr=StringIO())

    @override_settings(DEBUG=False, CORS_ORIGIN_ALLOW_ALL=False, CSP_REPORT_ONLY=True)
    def test_check_deploy_only_warns_for_a_report_only_csp(self):
        output = StringIO()
        call_command("check", "--deploy", "--tag", Tags.security, stdout=output, stderr=output)
        self.assertIn("cinemata.W001", output.getvalue())
