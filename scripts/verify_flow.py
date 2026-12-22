"""Drive the running site in a real browser and keep the proof.

Usage:
    uv run --extra e2e python scripts/verify_flow.py video-viewer
    uv run --extra e2e python scripts/verify_flow.py search
    uv run --extra e2e python scripts/verify_flow.py upload-and-play
    uv run --extra e2e python scripts/verify_flow.py all
    uv run --extra e2e python scripts/verify_flow.py search --inject console-error

Each flow boots Django on a free loopback port with cms.verify_flow_settings,
migrates and seeds its database with seed_dev_sandbox, and signs in as
sandbox_creator in Chromium. upload-and-play also runs one Celery worker on
short_tasks and long_tasks (never whisper_tasks), uploads the sandbox video
through the upload page, waits for the encode and probes its output.

A flow fails on any uncaught page error, console error, same-origin response
of 400 or more, request that leaves the loopback host, or failed check. It
writes trace.zip, desktop and mobile screenshots in light and dark, the server
and worker logs and summary.json (plus ffprobe.json for upload-and-play) to
artifacts/verify/<flow>/<timestamp>/, prints one JSON line, and exits 1 when a
flow fails or 2 when the environment is not ready.

Needs: a built frontend (pnpm --dir frontend run build), PostgreSQL and Redis
(DATABASE_HOST, DATABASE_PORT, DATABASE_USER, DATABASE_PASSWORD and
REDIS_LOCATION as for the site; the database is DATABASE_NAME, by default
cinemata_verify, created when missing), FFmpeg on PATH and Playwright's
Chromium (uv run --extra e2e playwright install chromium).
"""

import argparse
import contextlib
import dataclasses
import datetime
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

REPO = Path(__file__).resolve().parent.parent
MANIFEST = REPO / "frontend" / "build" / "production" / "static" / ".vite" / "manifest.json"
ARTIFACTS = REPO / "artifacts" / "verify"
SETTINGS_MODULE = "cms.verify_flow_settings"
DEFAULT_DATABASE = "cinemata_verify"
# A Redis database of its own, so a run never shares sessions or queued tasks with development.
DEFAULT_REDIS = "redis://127.0.0.1:6379/9"

VIEWPORTS = {"desktop": (1280, 800), "mobile": (390, 844)}
THEMES = ("light", "dark")
# ThemeStore keeps the mode in localStorage under MediaCMS[<site id>][theme][mode].
THEME_KEY = "MediaCMS[cinemata][theme][mode]"
SET_THEME_JS = (
    "(mode) => localStorage.setItem("
    + json.dumps(THEME_KEY)
    + ", JSON.stringify({value: mode, expire: Date.now() + 86400000}))"
)
# HAVE_CURRENT_DATA: the browser decoded the frame at the playback position.
VIDEO_READY_JS = """() => {
    const video = document.querySelector('video');
    if (!video) return false;
    if (video.readyState < 2) {
        video.muted = true;
        video.play().catch(() => {});
    }
    return video.readyState >= 2 ? video.readyState : false;
}"""

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
LOCAL_SCHEMES = {"data", "blob", "about"}
INJECTIONS = ("console-error", "http-500")
INJECTED_CONSOLE_ERROR = "verify_flow: injected console.error"

PAGE_TIMEOUT_MS = 30_000
SERVER_BOOT_SECONDS = 90
ENCODE_SECONDS = 600
UPLOAD_SECONDS = 120
STOP_SECONDS = 10
# A two-second fixture; encodes may round the length to the next frame or packet.
DURATION_TOLERANCE_SECONDS = 0.5


class SetupError(Exception):
    """The environment cannot run a flow: no frontend build, database, Redis or FFmpeg."""


class CheckFailed(Exception):
    """A flow check did not hold."""


# ── What a browser session observed ────────────────────────


@dataclasses.dataclass
class Monitor:
    """Collects every violation a page shows. Handlers only record, so a violation never interrupts a flow."""

    origin: str
    violations: list = dataclasses.field(default_factory=list)

    def add(self, kind, detail, url=""):
        self.violations.append({"kind": kind, "detail": detail, "url": url})

    def console(self, level, text, url=""):
        if level == "error":
            self.add("console-error", text, url)

    def page_error(self, message):
        self.add("pageerror", message)

    def response(self, url, status, method):
        if status >= 400 and same_origin(url, self.origin):
            self.add("http", f"{method} {status}", url)

    def allows_request(self, url):
        """Whether a request may leave the browser. Anything past the loopback host is refused and recorded."""
        if is_local(url):
            return True
        self.add("external-request", "blocked a request that leaves the loopback host", url)
        return False


def same_origin(url, origin):
    a, b = urlsplit(url), urlsplit(origin)
    return (a.scheme, a.netloc) == (b.scheme, b.netloc)


def is_local(url):
    parts = urlsplit(url)
    return parts.scheme in LOCAL_SCHEMES or parts.hostname in LOOPBACK_HOSTS


# ── ffprobe ────────────────────────────────────────────────


def probe(path):
    argv = ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]
    result = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=120)
    if result.returncode != 0:
        return {"error": result.stderr.strip() or f"ffprobe exited {result.returncode}"}
    try:
        return json.loads(result.stdout)
    except ValueError:
        return {"error": "ffprobe printed no JSON"}


def probe_problems(report, expected_seconds, playlist=False):
    """Return why an ffprobe report is not a playable H.264 rendition of the fixture; empty when it is."""
    if "error" in report:
        return [report["error"]]
    problems = []
    video = [s for s in report.get("streams", []) if s.get("codec_type") == "video"]
    if not video:
        problems.append("no video stream")
    for stream in video:
        if stream.get("codec_name") != "h264":
            problems.append(f"video codec is {stream.get('codec_name')}, expected h264")
        if not stream.get("width") or not stream.get("height"):
            problems.append("video stream has no dimensions")
    fmt = report.get("format", {})
    if playlist and "hls" not in str(fmt.get("format_name", "")):
        problems.append(f"format is {fmt.get('format_name')}, expected hls")
    try:
        duration = float(fmt["duration"])
    except KeyError, TypeError, ValueError:
        problems.append("no duration")
    else:
        if abs(duration - expected_seconds) > DURATION_TOLERANCE_SECONDS:
            problems.append(f"duration is {duration}s, expected {expected_seconds}s")
    return problems


# ── Child processes ────────────────────────────────────────


@contextlib.contextmanager
def child(argv, env, log_path):
    """Run a process in its own group and stop the whole group on exit, whatever happens."""
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(argv, cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            yield proc
        finally:
            stop_group(proc)


def stop_group(proc):
    """Stop every process in the group, also when its leader has already exited."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not signal_group(proc, sig):
            return
        deadline = time.monotonic() + STOP_SECONDS
        while time.monotonic() < deadline:
            if not signal_group(proc, 0):
                return
            time.sleep(0.05)


def signal_group(proc, sig):
    """Signal the group; return False when no process is left in it."""
    proc.poll()  # reaps the leader, which otherwise stays in the group as a zombie
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError, PermissionError:  # macOS answers EPERM for a group of zombies
        return False
    return True


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_http(url, proc, seconds=SERVER_BOOT_SECONDS):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SetupError(f"the server exited with {proc.returncode} before answering {url}")
        try:
            with urllib.request.urlopen(url, timeout=5):  # noqa: S310 - a loopback URL this script built
                return
        except urllib.error.HTTPError:
            return
        except OSError:
            time.sleep(0.5)
    raise SetupError(f"the server did not answer {url} within {seconds}s")


def manage(env, *args):
    result = subprocess.run(
        [sys.executable, "manage.py", *args], cwd=REPO, env=env, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise SetupError(f"manage.py {' '.join(args)} failed:\n{result.stderr.strip() or result.stdout.strip()}")


# ── Environment ────────────────────────────────────────────


def base_env():
    env = os.environ.copy()
    # cms.settings refuses to import without one; cms.test_settings then replaces it.
    env.setdefault("SECRET_KEY", "verify-flow-not-a-secret")
    # Django loads .env itself, but ensure_database connects before Django starts.
    dotenv = dotenv_values(REPO / ".env")
    for name in ("DATABASE_HOST", "DATABASE_PORT", "DATABASE_USER", "DATABASE_PASSWORD"):
        if (value := dotenv.get(name)) is not None:
            env.setdefault(name, value)
    env.setdefault("DATABASE_NAME", DEFAULT_DATABASE)
    env.setdefault("DATABASE_HOST", "127.0.0.1")
    env.setdefault("DATABASE_PORT", "5432")
    env.setdefault("DATABASE_USER", "mediacms")
    env.setdefault("DATABASE_PASSWORD", "mediacms")
    # cms.test_settings lets TEST_DATABASE_* win, and .env may point them at the
    # development database. Set here, they keep Django on the verifier's database.
    for key in ("NAME", "HOST", "PORT", "USER", "PASSWORD"):
        env[f"TEST_DATABASE_{key}"] = env[f"DATABASE_{key}"]
    env.setdefault("REDIS_LOCATION", DEFAULT_REDIS)
    env.setdefault("CELERY_BROKER_URL", env["REDIS_LOCATION"])
    env.setdefault("CELERY_RESULT_BACKEND", env["CELERY_BROKER_URL"])
    env.pop("DJANGO_ALLOW_ASYNC_UNSAFE", None)
    env["DJANGO_SETTINGS_MODULE"] = SETTINGS_MODULE
    env["PYTHONUNBUFFERED"] = "1"
    return env


def ensure_database(env):
    import psycopg2
    from psycopg2 import sql

    params = {
        "host": env["DATABASE_HOST"],
        "port": env["DATABASE_PORT"],
        "user": env["DATABASE_USER"],
        "password": env["DATABASE_PASSWORD"],
    }
    try:
        conn = psycopg2.connect(dbname="postgres", connect_timeout=5, **params)
    except psycopg2.OperationalError as error:
        raise SetupError(f"cannot reach PostgreSQL at {params['host']}:{params['port']}: {error}") from error
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", [env["DATABASE_NAME"]])
            if cur.fetchone() is None:
                cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(env["DATABASE_NAME"])))
    finally:
        conn.close()


def ensure_redis(url):
    import redis

    try:
        redis.Redis.from_url(url, socket_connect_timeout=5).ping()
    except redis.RedisError as error:
        raise SetupError(f"cannot reach Redis at {url}: {error}") from error


def prepare(env):
    """Bring the database to a seeded state. Safe to run again."""
    if not MANIFEST.exists():
        raise SetupError(f"no frontend build at {MANIFEST}. Run: pnpm --dir frontend run build")
    ensure_redis(env["REDIS_LOCATION"])
    ensure_database(env)
    manage(env, "migrate", "--noinput")
    manage(env, "seed_dev_sandbox")
    os.environ.update(env)
    # The ORM runs between Playwright calls, whose sync API keeps an event loop on this thread.
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    sys.path.insert(0, str(REPO))
    import django

    django.setup()
    ensure_default_images()


def ensure_default_images():
    """Write the default avatar and banner that install.sh downloads on a server, so pages showing them do not 404."""
    from django.conf import settings
    from PIL import Image

    from users.models import Channel, User

    for field, size in (
        (User._meta.get_field("logo"), (96, 96)),  # pyright: ignore[reportAttributeAccessIssue]
        (Channel._meta.get_field("banner_logo"), (900, 200)),  # pyright: ignore[reportAttributeAccessIssue]
    ):
        path = Path(settings.MEDIA_ROOT) / field.default
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", size, (200, 200, 200)).save(path, "JPEG")


# ── Flows ──────────────────────────────────────────────────


@dataclasses.dataclass
class Session:
    page: object
    out_dir: Path
    checks: dict = dataclasses.field(default_factory=dict)


def sandbox():
    from files.management.commands import seed_dev_sandbox

    return seed_dev_sandbox


def sign_in(session):
    creator = sandbox().CREATOR
    page = session.page
    page.goto("/accounts/login/")
    page.fill("input[name=login]", creator.username)
    page.fill("input[name=password]", creator.password)
    with page.expect_navigation():
        page.click("form[action$='/accounts/login/'] button[type=submit]")
    if "/accounts/login" in page.url:
        raise CheckFailed(f"sign-in as {creator.username} stayed on {page.url}")
    session.checks["signed_in_as"] = creator.username


def wait_for_video(page):
    handle = page.wait_for_function(VIDEO_READY_JS, polling=250)
    return handle.json_value()


def wait_for_search(page):
    # A result links to its media; the results heading only repeats the query.
    page.wait_for_selector(f"a[href*='m={sandbox().MEDIA[0].friendly_token}']")


def wait_for_viewer(page):
    # The seeded media have no encodings, so the page renders without a <video>; upload-and-play checks playback.
    page.wait_for_selector(f"h1:has-text({json.dumps(sandbox().MEDIA[0].title)})")


def video_viewer(session):
    media = sandbox().MEDIA[0]
    session.page.goto(f"/view?m={media.friendly_token}")
    wait_for_viewer(session.page)
    session.checks["media"] = media.friendly_token
    session.checks["title_rendered"] = media.title


def search(session):
    query = sandbox().MEDIA[0].title
    session.page.goto(f"/search?q={query.replace(' ', '+')}")
    wait_for_search(session.page)
    session.checks["query"] = query
    session.checks["found"] = sandbox().MEDIA[0].friendly_token


def poll(page, read, done, seconds, what):
    """Read until done. Waits through the page, because Playwright's sync API runs the route
    handlers that let each request through only while a Playwright call is in progress."""
    deadline = time.monotonic() + seconds
    value = read()
    while not done(value):
        if time.monotonic() > deadline:
            raise CheckFailed(f"{what} did not happen within {seconds}s (last state: {value})")
        page.wait_for_timeout(1000)
        value = read()
    return value


def upload_and_play(session):
    from django.conf import settings
    from django.contrib.auth import get_user_model

    from files.models import Media
    from uploader.models import UploadSession

    seed = sandbox()
    creator = get_user_model().objects.get(username=seed.CREATOR.username)
    fixture = Path(settings.MEDIA_ROOT) / seed.FIXTURE_NAME
    upload = session.out_dir / "verify-flow-upload.mp4"
    upload.write_bytes(fixture.read_bytes())
    since = datetime.datetime.now(datetime.UTC)
    # Uploads of earlier runs hold encode slots (MAX_USER_CONCURRENT_ENCODES), and an encode
    # over the limit waits for Celery beat, which this run does not start.
    seeded = [spec.friendly_token for spec in seed.MEDIA]
    for leftover in Media.objects.filter(user=creator).exclude(friendly_token__in=seeded):
        leftover.delete()
    earlier = set(Media.objects.filter(user=creator).values_list("pk", flat=True))

    page = session.page
    page.goto("/upload")
    # The single and bulk upload tabs each render a file input; the first is the single upload.
    page.locator("input[type=file]").first.set_input_files(str(upload))

    def latest_upload():
        row = UploadSession.objects.filter(user=creator, created_at__gte=since).order_by("-created_at").first()  # pyright: ignore[reportAttributeAccessIssue]
        return row and {"status": row.status, "result_url": row.result_url, "uuid": str(row.uuid)}

    upload_row = poll(
        page,
        latest_upload,
        lambda row: row and row["status"] in ("complete", "failed", "cancelled", "expired"),
        UPLOAD_SECONDS,
        "an upload session reaching a final status",
    )
    session.checks["upload_session"] = upload_row
    if upload_row["status"] != "complete":
        raise CheckFailed(f"UploadSession {upload_row['uuid']} ended {upload_row['status']}, expected complete")

    media = Media.objects.filter(user=creator).exclude(pk__in=earlier).first()
    if media is None:
        raise CheckFailed("the completed upload created no Media")
    status = poll(
        page,
        lambda: Media.objects.values_list("encoding_status", flat=True).get(pk=media.pk),
        lambda s: s in ("success", "fail"),
        ENCODE_SECONDS,
        f"the encode of {media.friendly_token} finishing",
    )
    session.checks["media"] = media.friendly_token
    session.checks["encoding_status"] = status
    if status != "success":
        raise CheckFailed(f"Media {media.friendly_token} encoding_status is {status}, expected success")

    if hls_expected(settings):
        poll(
            page,
            lambda: Media.objects.values_list("hls_file", flat=True).get(pk=media.pk),
            bool,
            ENCODE_SECONDS,
            f"HLS packaging of {media.friendly_token} finishing",
        )

    media.refresh_from_db()
    session.checks["ffprobe"] = probe_outputs(media, seed.FIXTURE_SECONDS, session.out_dir / "ffprobe.json")

    page.goto(f"/view?m={media.friendly_token}")
    session.checks["video_ready_state"] = wait_for_video(page)


def hls_expected(settings_obj):
    """True when Bento4 mp4hls is configured and present, matching files.tasks.create_hls."""
    mp4hls = getattr(settings_obj, "MP4HLS_COMMAND", "")
    return bool(mp4hls) and os.path.exists(mp4hls)


def probe_outputs(media, expected_seconds, report_path):
    """ffprobe each successful H.264 encode and the HLS playlist; write every report; fail on any problem."""
    encodings = media.encodings.filter(
        status="success", chunk=False, profile__extension="mp4", profile__codec="h264"
    ).select_related("profile")
    reports = {}
    for encoding in encodings:
        if encoding.media_file:
            reports[f"encoding:{encoding.profile.name}"] = (encoding.media_file.path, False)
    if media.hls_file:
        reports["hls"] = (media.hls_file_path, True)
    results = {}
    problems = []
    for name, (path, playlist) in reports.items():
        report = probe(path)
        found = probe_problems(report, expected_seconds, playlist=playlist)
        results[name] = {"path": str(path), "problems": found, "report": report}
        problems.extend(f"{name}: {p}" for p in found)
    report_path.write_text(json.dumps(results, indent=2) + "\n")
    summary = {"probed": sorted(results), "hls": "probed" if media.hls_file else "not configured (no mp4hls output)"}
    if not any(name.startswith("encoding:") for name in results):
        problems.append("no successful mp4 encoding to probe")
    if problems:
        raise CheckFailed("ffprobe: " + "; ".join(problems))
    return summary


@dataclasses.dataclass(frozen=True)
class Flow:
    name: str
    run: Callable
    ready: Callable
    needs_worker: bool = False


FLOWS = {
    flow.name: flow
    for flow in (
        Flow("video-viewer", video_viewer, wait_for_viewer),
        Flow("search", search, wait_for_search),
        Flow("upload-and-play", upload_and_play, wait_for_video, needs_worker=True),
    )
}


# ── Running a flow ─────────────────────────────────────────


def capture_screenshots(page, out_dir, ready):
    shots = []
    for theme in THEMES:
        page.evaluate(SET_THEME_JS, theme)
        for name, (width, height) in VIEWPORTS.items():
            page.set_viewport_size({"width": width, "height": height})
            page.reload(wait_until="load")
            ready(page)
            dark = page.evaluate("() => document.documentElement.classList.contains('dark')")
            if dark != (theme == "dark"):
                raise CheckFailed(f"{name} {theme}: the page rendered {'dark' if dark else 'light'}")
            path = out_dir / f"{name}-{theme}.png"
            page.screenshot(path=str(path))
            shots.append(path.name)
    return shots


def watch(context, page, monitor, inject):
    page.on("console", lambda msg: monitor.console(msg.type, msg.text, msg.location.get("url", "")))
    page.on("pageerror", lambda error: monitor.page_error(str(error)))
    context.on("response", lambda response: monitor.response(response.url, response.status, response.request.method))
    context.route(
        "**/*",
        lambda route: (
            route.continue_() if monitor.allows_request(route.request.url) else route.abort("blockedbyclient")
        ),
    )
    if inject == "console-error":
        context.add_init_script(f"console.error({json.dumps(INJECTED_CONSOLE_ERROR)})")
    elif inject == "http-500":
        context.route("**/api/v1/**", lambda route: route.fulfill(status=500, body="verify_flow: injected HTTP 500"))


def sync_playwright():
    from playwright.sync_api import sync_playwright as start  # pyright: ignore[reportMissingImports]

    return start()


def browse(flow, origin, out_dir, inject):
    monitor = Monitor(origin)
    session = None
    shots = []
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception as error:
            raise SetupError(
                f"cannot start Chromium. Run: uv run --extra e2e playwright install chromium\n{error}"
            ) from error
        try:
            width, height = VIEWPORTS["desktop"]
            context = browser.new_context(base_url=origin, viewport={"width": width, "height": height})
            context.set_default_timeout(PAGE_TIMEOUT_MS)
            context.tracing.start(screenshots=True, snapshots=True)
            try:
                page = context.new_page()
                watch(context, page, monitor, inject)
                session = Session(page, out_dir)
                sign_in(session)
                flow.run(session)
                shots = capture_screenshots(page, out_dir, flow.ready)
            except Exception as error:  # every failure is a finding; the trace below still gets written
                monitor.add("check" if isinstance(error, CheckFailed) else "error", str(error).strip())
            finally:
                context.tracing.stop(path=str(out_dir / "trace.zip"))
                context.close()
        finally:
            browser.close()
    return monitor.violations, shots, session.checks if session else {}


def run_flow(flow, env, inject=None):
    started = datetime.datetime.now(datetime.UTC)
    out_dir = ARTIFACTS / flow.name / started.strftime("%Y%m%dT%H%M%S%fZ")
    out_dir.mkdir(parents=True)
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    flow_env = {**env, "FRONTEND_HOST": origin, "VERIFY_FLOW_CELERY_EAGER": "0" if flow.needs_worker else "1"}
    clock = time.monotonic()
    with contextlib.ExitStack() as stack:
        server = stack.enter_context(
            child(
                [sys.executable, "manage.py", "runserver", "--noreload", f"127.0.0.1:{port}"],
                flow_env,
                out_dir / "server.log",
            )
        )
        if flow.needs_worker:
            stack.enter_context(child(worker_argv(port), flow_env, out_dir / "celery.log"))
        wait_for_http(f"{origin}/", server)
        violations, shots, checks = browse(flow, origin, out_dir, inject)
    summary = {
        "flow": flow.name,
        "ok": not violations,
        "started_at": started.isoformat(),
        "duration_seconds": round(time.monotonic() - clock, 1),
        "origin": origin,
        "injected": inject,
        "checks": checks,
        "violations": violations,
        "artifacts": artifact_names(out_dir),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    summary["artifacts"] = sorted([*summary["artifacts"], "summary.json"])
    return out_dir, summary


def worker_argv(port):
    return [
        sys.executable,
        "-m",
        "celery",
        "-A",
        "cms",
        "worker",
        "-Q",
        "short_tasks,long_tasks",
        "--concurrency",
        "2",
        "--loglevel",
        "INFO",
        "--hostname",
        f"verify_flow_{port}@%h",
        "--without-mingle",
        "--without-gossip",
    ]


def artifact_names(out_dir):
    return sorted(p.name for p in out_dir.iterdir() if p.is_file())


# ── Command line ───────────────────────────────────────────


def parse_args(argv):
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("flow", choices=[*FLOWS, "all"], help="the flow to run, or all of them")
    parser.add_argument(
        "--inject",
        choices=INJECTIONS,
        help="make the page log a console error or answer /api/v1/ with HTTP 500, to prove a failure is caught",
    )
    return parser.parse_args(argv)


def raise_on_signal(signum, _frame):
    raise KeyboardInterrupt(f"signal {signum}")


def main(argv=None, out=sys.stdout):
    args = parse_args(argv)
    signal.signal(signal.SIGTERM, raise_on_signal)
    flows = list(FLOWS.values()) if args.flow == "all" else [FLOWS[args.flow]]
    env = base_env()
    try:
        prepare(env)
    except SetupError as error:
        print(json.dumps({"ok": False, "error": str(error)}), file=out)
        return 2
    results = []
    for flow in flows:
        try:
            out_dir, summary = run_flow(flow, env, args.inject)
        except SetupError as error:
            print(json.dumps({"ok": False, "flow": flow.name, "error": str(error)}), file=out)
            return 2
        results.append(
            {
                "flow": flow.name,
                "ok": summary["ok"],
                "dir": str(out_dir.relative_to(REPO)),
                "violations": len(summary["violations"]),
                "artifacts": summary["artifacts"],
            }
        )
    ok = all(r["ok"] for r in results)
    print(json.dumps({"ok": ok, "flows": results}, separators=(",", ":")), file=out)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
