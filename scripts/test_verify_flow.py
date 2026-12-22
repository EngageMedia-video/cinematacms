import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from scripts import verify_flow

ORIGIN = "http://127.0.0.1:8123"


class FakeMessage:
    def __init__(self, level, text):
        self.type = level
        self.text = text
        self.location = {"url": f"{ORIGIN}/search"}


class FakeRequest:
    def __init__(self, method, url):
        self.method = method
        self.url = url


class FakeResponse:
    def __init__(self, url, status, method="GET"):
        self.url = url
        self.status = status
        self.request = FakeRequest(method, url)


class Emitter:
    def __init__(self):
        self.handlers = {}

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def emit(self, event, payload):
        for handler in self.handlers.get(event, []):
            handler(payload)


class FakePage(Emitter):
    """Renders the theme it was last given, unless told to ignore it."""

    def __init__(self, context, honours_theme=True):
        super().__init__()
        self.context = context
        self.honours_theme = honours_theme
        self.theme = "light"
        self.url = f"{ORIGIN}/"

    def evaluate(self, expression, arg=None):
        if arg in verify_flow.THEMES:
            self.theme = arg
            return None
        return self.honours_theme and self.theme == "dark"

    def set_viewport_size(self, size):
        pass

    def reload(self, **kwargs):
        pass

    def screenshot(self, path):
        Path(path).write_bytes(b"\x89PNG")


class FakeTracing:
    def __init__(self):
        self.running = False

    def start(self, **kwargs):
        self.running = True

    def stop(self, path):
        self.running = False
        Path(path).write_bytes(b"PK")


class FakeContext(Emitter):
    def __init__(self, honours_theme):
        super().__init__()
        self.tracing = FakeTracing()
        self.honours_theme = honours_theme

    def set_default_timeout(self, ms):
        pass

    def new_page(self):
        return FakePage(self, self.honours_theme)

    def route(self, pattern, handler):
        pass

    def add_init_script(self, script):
        pass

    def close(self):
        pass


class FakeBrowser:
    def __init__(self, honours_theme):
        self.honours_theme = honours_theme

    def new_context(self, **kwargs):
        return FakeContext(self.honours_theme)

    def close(self):
        pass


class FakePlaywright:
    def __init__(self, honours_theme=True):
        self.chromium = self
        self.honours_theme = honours_theme

    def launch(self):
        return FakeBrowser(self.honours_theme)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def flow(name, run):
    return verify_flow.Flow(name, run, ready=lambda page: None)


def clean(session):
    session.checks["found"] = "sbxPublic"


def logs_console_error(session):
    session.page.emit("console", FakeMessage("error", "TypeError: x is undefined"))


def answers_500(session):
    session.page.context.emit("response", FakeResponse(f"{ORIGIN}/api/v1/search?q=x", 500))


def fails_a_check(session):
    raise verify_flow.CheckFailed("Media abc encoding_status is fail, expected success")


class RunTests(unittest.TestCase):
    """main() with the server, database and browser replaced by fakes."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def run_main(self, run, honours_theme=True, prepare=None):
        flows = {"search": flow("search", run)}
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(verify_flow, "FLOWS", flows))
        stack.enter_context(mock.patch.object(verify_flow, "ARTIFACTS", self.tmp))
        stack.enter_context(mock.patch.object(verify_flow, "REPO", self.tmp))
        stack.enter_context(mock.patch.object(verify_flow, "prepare", prepare or (lambda env: None)))
        stack.enter_context(mock.patch.object(verify_flow, "child", lambda *a: contextlib.nullcontext()))
        stack.enter_context(mock.patch.object(verify_flow, "wait_for_http", lambda *a: None))
        stack.enter_context(mock.patch.object(verify_flow, "free_port", lambda: 8123))
        stack.enter_context(mock.patch.object(verify_flow, "sign_in", lambda session: None))
        stack.enter_context(
            mock.patch.object(verify_flow, "sync_playwright", lambda: FakePlaywright(honours_theme=honours_theme))
        )
        out = io.StringIO()
        code = verify_flow.main(["search"], out=out)
        printed = json.loads(out.getvalue())
        runs = sorted(self.tmp.glob("search/*"))
        return code, printed, runs[0] if runs else None

    def summary(self, run_dir):
        return json.loads((run_dir / "summary.json").read_text())

    def test_a_clean_flow_exits_0_with_trace_four_screenshots_and_summary(self):
        code, printed, run_dir = self.run_main(clean)
        self.assertEqual(code, 0)
        self.assertEqual(printed["ok"], True)
        assert run_dir is not None
        self.assertEqual(
            sorted(p.name for p in run_dir.iterdir()),
            [
                "desktop-dark.png",
                "desktop-light.png",
                "mobile-dark.png",
                "mobile-light.png",
                "summary.json",
                "trace.zip",
            ],
        )
        summary = self.summary(run_dir)
        self.assertEqual(summary["flow"], "search")
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["violations"], [])
        self.assertEqual(summary["checks"], {"found": "sbxPublic"})
        self.assertEqual(printed["flows"][0]["dir"], str(run_dir.relative_to(self.tmp)))

    def test_a_console_error_exits_1_and_keeps_the_trace(self):
        code, printed, run_dir = self.run_main(logs_console_error)
        self.assertEqual(code, 1)
        self.assertFalse(printed["ok"])
        assert run_dir is not None
        self.assertTrue((run_dir / "trace.zip").exists())
        self.assertEqual(
            self.summary(run_dir)["violations"],
            [{"kind": "console-error", "detail": "TypeError: x is undefined", "url": f"{ORIGIN}/search"}],
        )

    def test_an_http_500_exits_1_and_keeps_the_trace(self):
        code, _, run_dir = self.run_main(answers_500)
        self.assertEqual(code, 1)
        assert run_dir is not None
        self.assertTrue((run_dir / "trace.zip").exists())
        self.assertEqual(
            self.summary(run_dir)["violations"],
            [{"kind": "http", "detail": "GET 500", "url": f"{ORIGIN}/api/v1/search?q=x"}],
        )

    def test_a_failed_check_exits_1_and_keeps_the_trace(self):
        code, _, run_dir = self.run_main(fails_a_check)
        self.assertEqual(code, 1)
        assert run_dir is not None
        self.assertTrue((run_dir / "trace.zip").exists())
        self.assertFalse(self.summary(run_dir)["ok"])
        self.assertEqual(self.summary(run_dir)["violations"][0]["kind"], "check")
        self.assertIn("expected success", self.summary(run_dir)["violations"][0]["detail"])

    def test_a_page_that_ignores_the_dark_theme_fails(self):
        code, _, run_dir = self.run_main(clean, honours_theme=False)
        self.assertEqual(code, 1)
        self.assertIn("rendered light", self.summary(run_dir)["violations"][0]["detail"])

    def test_a_browser_that_does_not_start_exits_2_with_the_install_command(self):
        with mock.patch.object(FakePlaywright, "launch", side_effect=RuntimeError("Executable doesn't exist")):
            code, printed, _ = self.run_main(clean)
        self.assertEqual(code, 2)
        self.assertFalse(printed["ok"])
        self.assertIn("playwright install chromium", printed["error"])
        self.assertIn("Executable doesn't exist", printed["error"])

    def test_an_unready_environment_exits_2_without_running_a_flow(self):
        def no_database(env):
            raise verify_flow.SetupError("cannot reach PostgreSQL at 127.0.0.1:5432")

        code, printed, run_dir = self.run_main(clean, prepare=no_database)
        self.assertEqual(code, 2)
        self.assertEqual(printed, {"ok": False, "error": "cannot reach PostgreSQL at 127.0.0.1:5432"})
        self.assertIsNone(run_dir)


class CommandLineTests(unittest.TestCase):
    def test_accepts_each_flow_and_all(self):
        for name in ("upload-and-play", "video-viewer", "search", "all"):
            self.assertEqual(verify_flow.parse_args([name]).flow, name)

    def test_rejects_an_unknown_flow_or_injection(self):
        for argv in (["checkout"], [], ["search", "--inject", "timeout"]):
            with self.assertRaises(SystemExit) as raised, contextlib.redirect_stderr(io.StringIO()):
                verify_flow.parse_args(argv)
            self.assertEqual(raised.exception.code, 2)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.monitor = verify_flow.Monitor(ORIGIN)

    def test_records_console_errors_and_page_errors_only(self):
        self.monitor.console("warning", "deprecated")
        self.monitor.console("log", "hello")
        self.monitor.console("error", "boom", f"{ORIGIN}/view")
        self.monitor.page_error("ReferenceError: y is not defined")
        self.assertEqual([v["kind"] for v in self.monitor.violations], ["console-error", "pageerror"])

    def test_records_same_origin_4xx_and_5xx(self):
        for status in (200, 204, 206, 302, 404, 403, 500):
            self.monitor.response(f"{ORIGIN}/api/v1/media", status, "GET")
        self.assertEqual([v["detail"] for v in self.monitor.violations], ["GET 404", "GET 403", "GET 500"])

    def test_blocks_and_records_requests_that_leave_the_loopback_host(self):
        self.assertTrue(self.monitor.allows_request(f"{ORIGIN}/static/app.js"))
        self.assertTrue(self.monitor.allows_request("data:image/png;base64,AAAA"))
        self.assertTrue(self.monitor.allows_request("blob:http://127.0.0.1:8123/1-2"))
        self.assertFalse(self.monitor.allows_request("https://cinemata.org/api/v1/media"))
        self.assertEqual(
            self.monitor.violations,
            [
                {
                    "kind": "external-request",
                    "detail": "blocked a request that leaves the loopback host",
                    "url": "https://cinemata.org/api/v1/media",
                }
            ],
        )


def ffprobe_report(codec="h264", duration: str | None = "2.005000", format_name="mov,mp4,m4a,3gp,3g2,mj2"):
    return {
        "streams": [
            {"codec_type": "video", "codec_name": codec, "width": 320, "height": 240},
            {"codec_type": "audio", "codec_name": "aac"},
        ],
        "format": {"format_name": format_name, "duration": duration},
    }


class FfprobeTests(unittest.TestCase):
    def test_accepts_a_two_second_h264_rendition(self):
        self.assertEqual(verify_flow.probe_problems(ffprobe_report(), 2), [])

    def test_accepts_an_hls_playlist(self):
        self.assertEqual(verify_flow.probe_problems(ffprobe_report(format_name="hls"), 2, playlist=True), [])

    def test_rejects_a_rendition_that_is_not_the_fixture(self):
        cases = {
            "video codec is vp9, expected h264": ffprobe_report(codec="vp9"),
            "duration is 9.0s, expected 2s": ffprobe_report(duration="9.0"),
            "no duration": ffprobe_report(duration=None),
        }
        for problem, report in cases.items():
            self.assertEqual(verify_flow.probe_problems(report, 2), [problem])

    def test_rejects_an_mp4_offered_as_a_playlist(self):
        self.assertEqual(
            verify_flow.probe_problems(ffprobe_report(), 2, playlist=True),
            ["format is mov,mp4,m4a,3gp,3g2,mj2, expected hls"],
        )

    def test_rejects_audio_only_output_and_probe_errors(self):
        audio_only = {"streams": [{"codec_type": "audio"}], "format": {"duration": "2.0"}}
        self.assertEqual(verify_flow.probe_problems(audio_only, 2), ["no video stream"])
        self.assertEqual(verify_flow.probe_problems({"error": "Invalid data"}, 2), ["Invalid data"])


class HlsExpectedTests(unittest.TestCase):
    def test_true_only_when_mp4hls_command_points_to_an_existing_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "mp4hls"
            binary.write_text("#!/bin/sh\n")
            self.assertTrue(verify_flow.hls_expected(types.SimpleNamespace(MP4HLS_COMMAND=str(binary))))
            self.assertFalse(verify_flow.hls_expected(types.SimpleNamespace(MP4HLS_COMMAND=str(Path(tmp) / "missing"))))
            self.assertFalse(verify_flow.hls_expected(types.SimpleNamespace(MP4HLS_COMMAND="")))
            self.assertFalse(verify_flow.hls_expected(types.SimpleNamespace()))


class VerifyFlowSettingsTests(unittest.TestCase):
    def test_django_setup_succeeds_when_env_sets_debug_true(self):
        env = os.environ.copy()
        env.update(
            {
                "DEBUG": "true",
                "SECRET_KEY": "verify-flow-test-key",
                "DJANGO_SETTINGS_MODULE": "cms.verify_flow_settings",
            }
        )
        script = (
            "import django, json; django.setup(); from django.conf import settings; "
            "print(json.dumps({"
            "'debug_toolbar_count': settings.INSTALLED_APPS.count('debug_toolbar'), "
            "'has_debug_toolbar_middleware': 'debug_toolbar.middleware.DebugToolbarMiddleware' in settings.MIDDLEWARE"
            "}))"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=verify_flow.REPO,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(payload, {"debug_toolbar_count": 1, "has_debug_toolbar_middleware": False})


class BaseEnvTests(unittest.TestCase):
    def test_database_connection_comes_from_dotenv_unless_the_shell_sets_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, ".env").write_text(
                "DATABASE_PORT=5433\nDATABASE_USER=from-dotenv\nDATABASE_NAME=mediacms\nREDIS_LOCATION=redis://dev/1\n"
            )
            with (
                mock.patch.object(verify_flow, "REPO", Path(tmp)),
                mock.patch.dict(os.environ, {"DATABASE_USER": "from-shell"}, clear=True),
            ):
                env = verify_flow.base_env()
        self.assertEqual(env["DATABASE_PORT"], "5433")
        self.assertEqual(env["DATABASE_USER"], "from-shell")
        # The verifier keeps its own database and Redis, away from the developer's data.
        self.assertEqual(env["DATABASE_NAME"], verify_flow.DEFAULT_DATABASE)
        self.assertEqual(env["REDIS_LOCATION"], verify_flow.DEFAULT_REDIS)

    def test_django_uses_the_verifiers_services_whatever_dotenv_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            dotenv = Path(tmp, ".env")
            dotenv.write_text(
                "DATABASE_NAME=mediacms\nDATABASE_PORT=5432\n"
                "TEST_DATABASE_NAME=mediacms\nTEST_DATABASE_PORT=5433\n"
                "REDIS_LOCATION=redis://dev/1\nCELERY_BROKER_URL=redis://dev/2\nCELERY_RESULT_BACKEND=redis://dev/2\n"
            )
            with (
                mock.patch.object(verify_flow, "REPO", Path(tmp)),
                mock.patch.dict(os.environ, {"PATH": os.environ["PATH"]}, clear=True),
            ):
                env = verify_flow.base_env()
            # The settings load .env from the checkout; read the one above instead.
            script = (
                "import dotenv, json; load = dotenv.load_dotenv; "
                f"dotenv.load_dotenv = lambda *args, **kwargs: load({str(dotenv)!r}, override=False); "
                "from django.conf import settings; default = settings.DATABASES['default']; "
                "print(json.dumps([default['NAME'], default['PORT'], settings.REDIS_LOCATION, "
                "settings.CELERY_BROKER_URL, settings.CELERY_RESULT_BACKEND]))"
            )
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=Path(verify_flow.__file__).parents[1],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        redis = "redis://127.0.0.1:6379/9"
        self.assertEqual(json.loads(result.stdout.splitlines()[-1]), ["cinemata_verify", "5432", redis, redis, redis])


class TeardownTests(unittest.TestCase):
    def test_a_process_that_ignores_sigterm_does_not_outlive_its_leader(self):
        for leader_ends in ("time.sleep(60)", "pass"):
            with self.subTest(leader_ends=leader_ends), tempfile.TemporaryDirectory() as tmp:
                pid_file = Path(tmp) / "grandchild.pid"
                stubborn = (
                    "import os, signal, time;"
                    "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
                    f"open({str(pid_file)!r}, 'w').write(str(os.getpid()));"
                    "time.sleep(60)"
                )
                spawner = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {stubborn!r}]); {leader_ends}"
                with (
                    mock.patch.object(verify_flow, "STOP_SECONDS", 1),
                    verify_flow.child([sys.executable, "-c", spawner], dict(os.environ), Path(tmp) / "log") as proc,
                ):
                    deadline = time.monotonic() + 10
                    while not pid_file.exists() or not pid_file.read_text():
                        self.assertLess(time.monotonic(), deadline, "the grandchild never started")
                        time.sleep(0.05)
                    grandchild = int(pid_file.read_text())
                    if leader_ends == "pass":
                        proc.wait(timeout=10)
                deadline = time.monotonic() + 5
                while alive(grandchild):
                    self.assertLess(time.monotonic(), deadline, "the grandchild outlived its process group")
                    time.sleep(0.05)

    def test_stopping_a_child_stops_the_processes_it_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "grandchild.pid"
            spawner = (
                "import subprocess, sys, time;"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
                f"open({str(pid_file)!r}, 'w').write(str(p.pid));"
                "time.sleep(60)"
            )
            with verify_flow.child([sys.executable, "-c", spawner], dict(os.environ), Path(tmp) / "log") as proc:
                deadline = time.monotonic() + 10
                while not pid_file.exists() or not pid_file.read_text():
                    self.assertLess(time.monotonic(), deadline, "the child never started its own process")
                    time.sleep(0.05)
                grandchild = int(pid_file.read_text())
            self.assertIsNotNone(proc.poll())
            deadline = time.monotonic() + 5
            while alive(grandchild):
                self.assertLess(time.monotonic(), deadline, "the grandchild outlived its process group")
                time.sleep(0.05)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed process stays a zombie until init reaps it; on Linux that counts as stopped.
    if not Path("/proc").is_dir():
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0] != "Z"
    except FileNotFoundError, ProcessLookupError:
        return False


if __name__ == "__main__":
    unittest.main()
