import ast
import errno
import hashlib
import io
import json
import os
import re
import runpy
import shlex
import shutil
import signal
import socketserver
import stat
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import yaml
from kombu.transport.redis import PRIORITY_STEPS
from kombu.transport.redis import Channel as RedisChannel

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTALLER = PROJECT_ROOT / "install.sh"
UPDATER = PROJECT_ROOT / "deploy" / "apply-release-config.sh"
MIGRATOR = PROJECT_ROOT / "deploy" / "migrate-python-runtime.sh"
POSTGRESQL_UPGRADE_SCRIPT = PROJECT_ROOT / "deploy" / "upgrade-postgresql.sh"
PGDG_FINGERPRINT = "B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8"
LOCAL_OBSERVABILITY_INSTALLER = PROJECT_ROOT / "deploy" / "install-local-observability.sh"
LOCAL_GRAFANA_INSTALLER = PROJECT_ROOT / "deploy" / "install-local-grafana.sh"
RESTART_SCRIPT = PROJECT_ROOT / "restart_script.sh"
DEPLOY_README = PROJECT_ROOT / "deploy" / "README.md"
CI_WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "ci.yml"
APP_ENV_RENDERER = PROJECT_ROOT / "deploy" / "render-app-env.py"
FAKE_SYSTEMD_RUN = PROJECT_ROOT / "tests" / "fake_systemd_run.py"
NODE_INSTALLER = PROJECT_ROOT / "install-nodejs.sh"
FRONTEND_ARTIFACT_TOOL = PROJECT_ROOT / "deploy" / "frontend-artifact.py"
PATH_EXCHANGE_TOOL = PROJECT_ROOT / "deploy" / "exchange-paths.py"
STATIC_RELEASES = Path("static_releases")
COLLECTED_STATIC = Path("static_collected")
FRONTEND_BUILD = Path("frontend/build/production/static")
# A hook passes GIT_DIR and GIT_INDEX_FILE to its commands, which would point a test repository at this one.
GIT_ENVIRONMENT = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")} | {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "Deployer",
    "GIT_AUTHOR_EMAIL": "deployer@example.org",
    "GIT_COMMITTER_NAME": "Deployer",
    "GIT_COMMITTER_EMAIL": "deployer@example.org",
}
# The renderer takes each of these settings from its environment over the file, so the shell of a test run, such as
# the SECRET_KEY that CI exports, must not set them.
SETTINGS_THAT_THE_RENDERER_READS = {
    *runpy.run_path(str(APP_ENV_RENDERER))["DIRECT_SETTINGS"],
    "CINEMATACMS_APP_PORTAL_NAME",
    "CINEMATACMS_APP_FRONTEND_HOST",
}
ENVIRONMENT_WITHOUT_APPLICATION_SETTINGS = {
    name: value for name, value in os.environ.items() if name not in SETTINGS_THAT_THE_RENDERER_READS
}


def installer_steps():
    """Return the part of the installer that runs, after the functions that a test can source."""
    script = INSTALLER.read_text()
    return script[script.index('if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then') :]


class FakeRedisServer(socketserver.ThreadingTCPServer):
    """A Redis server on a free local port that holds keys of given sizes, and records each command that it gets.

    It answers the commands that redis-py and Kombu send to connect, PING as a health check, and DBSIZE, LLEN and HLEN.
    """

    daemon_threads = True

    def __init__(self, test, databases):
        self.databases = databases
        self.commands = []
        super().__init__(("127.0.0.1", 0), FakeRedisConnection)
        threading.Thread(target=self.serve_forever, daemon=True).start()
        test.addCleanup(self.server_close)
        test.addCleanup(self.shutdown)

    def url(self, database):
        return f"redis://127.0.0.1:{self.server_address[1]}/{database}"

    def printed_url(self, database):
        """Return the URL as Kombu prints it, which masks the password even when the URL has none."""
        return f"redis://:**@127.0.0.1:{self.server_address[1]}/{database}"

    def selected_databases(self):
        return {int(command[1]) for command in self.commands if command[0] == "SELECT"}


class FakeRedisConnection(socketserver.StreamRequestHandler):
    def handle(self):
        keys = self.server.databases.get(0)
        while header := self.rfile.readline():
            command = [self.read_bulk_string() for _ in range(int(header[1:]))]
            self.server.commands.append(command)
            name = command[0].upper()
            if name == "SELECT":
                keys = self.server.databases.get(int(command[1]))
                reply = b"+OK" if keys is not None else b"-ERR DB index is out of range"
            elif name == "HELLO":
                reply = b"%1\r\n$5\r\nproto\r\n:3"
            elif name == "PING":
                reply = b"+PONG"
            elif name == "DBSIZE":
                reply = b":%d" % len(keys)
            elif name in {"LLEN", "HLEN"}:
                reply = b":%d" % keys.get(command[1], 0)
            else:
                reply = b"+OK"
            self.wfile.write(reply + b"\r\n")

    def read_bulk_string(self):
        length = int(self.rfile.readline()[1:])
        return self.rfile.read(length + 2)[:-2].decode()


def write_frontend_build(root, script):
    files = {
        ".vite/manifest.json": json.dumps(
            {
                "src/entries/base.js": {
                    "file": "assets/base-1a2b.js",
                    "css": ["assets/base-3c4d.css"],
                    "imports": ["_vendor-5e6f.js"],
                    "dynamicImports": ["src/pages/player.js"],
                    "isEntry": True,
                },
                "_vendor-5e6f.js": {"file": "assets/vendor-5e6f.js"},
                "src/pages/player.js": {
                    "file": "assets/player-7a8b.js",
                    "imports": ["_vendor-5e6f.js"],
                    "isDynamicEntry": True,
                },
            }
        ),
        "assets/base-1a2b.js": script,
        "assets/base-3c4d.css": "body{}",
        "assets/vendor-5e6f.js": "export {}",
        "assets/player-7a8b.js": "export {}",
        "lib/Inter/inter.woff2": "font",
    }
    write_tree(root, files)
    return files


def write_tree(root, files):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


def read_tree(root):
    return {path.relative_to(root).as_posix(): path.read_text() for path in root.rglob("*") if path.is_file()}


def run_frontend_artifact_tool(*arguments):
    return subprocess.run(
        [sys.executable, str(FRONTEND_ARTIFACT_TOOL), *(str(argument) for argument in arguments)],
        capture_output=True,
        text=True,
        check=False,
    )


def pack_frontend_artifact(build, commit, artifact):
    result = run_frontend_artifact_tool("pack", "--build-dir", build, "--commit", commit, "--output-dir", artifact)
    if result.returncode != 0:
        raise AssertionError(result.stderr)


def gunicorn_settings(environment):
    """The settings gunicorn resolves from deploy/gunicorn.conf.py, as the text it prints for each."""
    result = subprocess.run(
        [
            str(Path(sys.executable).parent / "gunicorn"),
            "--config",
            str(PROJECT_ROOT / "deploy/gunicorn.conf.py"),
            "--print-config",
            "wsgiref.simple_server:demo_app",
        ],
        env={"PATH": os.environ["PATH"], **environment},
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return dict(re.findall(r"(?m)^(\w+) +=(?: (.*))?$", result.stdout))


APPLICATION_PASS = "proxy_pass http://cinematacms_app;"
WEBSOCKET_UNIT = PROJECT_ROOT / "deploy/cinematacms-ws.service"
# The systemctl calls with which restart_script.sh and rollback.sh restart the application.
APPLICATION_RESTART = [
    "systemctl restart mediacms",
    "systemctl reload-or-restart nginx",
    "systemctl restart celery_long celery_short celery_whisper celery_email celery_beat",
]


def application_locations(config):
    """Bodies of the locations that pass requests to the application server."""
    return [
        match.group("body")
        for match in re.finditer(r"location\s+[^{]+\{(?P<body>(?:[^{}]|\{[^{}]*\})*)\}", config)
        if APPLICATION_PASS in match.group("body")
    ]


def proxy_pass_targets(config):
    return re.findall(r"\bproxy_pass\s+http://([^;]+);", config)


def nginx_upstreams(directory):
    """The server of each single-server upstream that the .conf files of a directory define."""
    return {
        name: server
        for path in sorted(Path(directory).glob("*.conf"))
        for name, server in re.findall(r"upstream\s+(\w+)\s*\{\s*server\s+(\S+);\s*\}", path.read_text())
    }


def gunicorn_bind():
    (address,) = ast.literal_eval(gunicorn_settings({})["bind"])
    return address


def uwsgi_socket():
    """The address the uWSGI server of the last uWSGI release listens on."""
    return re.search(r"(?m)^socket = (\S+)$", (PROJECT_ROOT / "uwsgi.ini").read_text())[1]


class NginxConfigTests(unittest.TestCase):
    def test_user_facing_locations_define_upload_policy(self):
        location_bodies = application_locations((PROJECT_ROOT / "deploy/mediacms.io").read_text())

        self.assertEqual(len(location_bodies), 2)
        for body in location_bodies:
            with self.subTest(body=body):
                self.assertIn("proxy_read_timeout 900s;", body)
                self.assertIn("proxy_send_timeout 300s;", body)
                self.assertIn("proxy_request_buffering on;", body)

    def test_every_location_that_reaches_the_application_replaces_the_client_headers(self):
        for name, passes in (
            ("mediacms.io", 2),
            ("nginx/cinematacms-metrics.conf", 2),
            ("nginx/cinematacms-rate-limits.conf", 6),
        ):
            config = (PROJECT_ROOT / "deploy" / name).read_text()
            with self.subTest(name=name):
                self.assertNotIn("uwsgi", config)
                location_bodies = application_locations(config)
                self.assertEqual(len(location_bodies), passes)
                for body in location_bodies:
                    self.assertIn("include /etc/nginx/snippets/cinematacms-proxy.conf;", body)

    def test_every_pass_to_the_application_reaches_the_address_gunicorn_listens_on(self):
        upstreams = nginx_upstreams(PROJECT_ROOT / "deploy/nginx")
        configs = [
            PROJECT_ROOT / "deploy/mediacms.io",
            *sorted((PROJECT_ROOT / "deploy/nginx").glob("*.conf")),
            PROJECT_ROOT / "deploy/observability/templates/nginx-app-metrics.conf",
        ]

        targets = [
            target
            for config in configs
            for target in proxy_pass_targets(config.read_text())
            if target != "cinematacms_ws"
        ]

        self.assertEqual(len(targets), 12)
        self.assertEqual({upstreams[target] for target in targets}, {gunicorn_bind()})

    def test_the_application_reads_its_client_headers_from_nginx_variables(self):
        snippet = (PROJECT_ROOT / "deploy/nginx/cinematacms-proxy.conf").read_text()

        self.assertEqual(
            dict(re.findall(r"(?m)^proxy_set_header (\S+) (\S+);$", snippet)),
            {"Host": "$http_host", "X-Real-IP": "$remote_addr", "X-Forwarded-Proto": "$cinematacms_forwarded_proto"},
        )

    def test_client_body_timeout_allows_slow_upload_chunks(self):
        config = (PROJECT_ROOT / "deploy/nginx/cinematacms-http.conf").read_text()

        self.assertIn("client_body_timeout 300s;", config)

    def test_access_log_format_records_only_a_well_formed_upload_id(self):
        config = (PROJECT_ROOT / "deploy/nginx/cinematacms-http.conf").read_text()
        log_format = re.search(r"log_format\s+cinematacms\s+(.*?);", config, re.DOTALL).group(1)
        upload_id_map = re.search(r"map\s+\$http_x_upload_id\s+\$cinematacms_upload_id\s*\{(.*?)\}", config, re.DOTALL)

        self.assertIsNotNone(upload_id_map)
        self.assertRegex(upload_id_map.group(1), r'default\s+"-";')
        self.assertTrue(log_format.rstrip().endswith("uid=$cinematacms_upload_id'"), log_format)
        self.assertNotIn("$http_x_upload_id", log_format)

    def test_access_log_keeps_no_access_token(self):
        config = (PROJECT_ROOT / "deploy/nginx/cinematacms-http.conf").read_text()

        def logged(source, target, value):
            body = re.search(rf"map \${source} \${target} \{{\n(.*?)\n\}}", config, re.DOTALL)[1]
            for pattern, result in re.findall(r'^    "~(.+)" "?([^";]+)"?;$', body, re.MULTILINE):
                flags = re.IGNORECASE if pattern.startswith("*") else 0
                match = re.search(pattern.removeprefix("*").replace("(?<", "(?P<"), value, flags)
                if match:
                    return match.expand(re.sub(r"\$(\w+)", r"\\g<\1>", result))
            self.assertIn(f"    default ${source};", body)
            return value

        for request, expected in (
            ("GET /media/hls/a/b.ts?token=abc HTTP/1.1", "GET /media/hls/a/b.ts HTTP/1.1"),
            ("GET /media/hls/a/b.m3u8?v=1&%74oken=abc HTTP/2.0", "GET /media/hls/a/b.m3u8 HTTP/2.0"),
            ("GET /api/v1/media/film?token=abc&x=1 HTTP/1.1", "GET /api/v1/media/film HTTP/1.1"),
            ("GET /embed?m=film&token=abc HTTP/1.1", "GET /embed HTTP/1.1"),
            ("GET /embed?m=film&token=abc", "GET /embed"),
            ("GET /api/v1/keys/film/?%74oken=abc HTTP/1.1", "GET /api/v1/keys/film/ HTTP/1.1"),
            ("GET /api/v1/keys/film?pass=vp-secret HTTP/1.1", "GET /api/v1/keys/film HTTP/1.1"),
            ("GET /api/v1/keys/film/?v=1&pass=vp-secret HTTP/1.1", "GET /api/v1/keys/film/ HTTP/1.1"),
            ("GET /api/v1/keys/film?%70ass=vp-secret HTTP/1.1", "GET /api/v1/keys/film HTTP/1.1"),
            ("GET /embed?m=film&t%6Fken=abc HTTP/1.1", "GET /embed HTTP/1.1"),
            ("GET /%6dedia/hls/a/b.ts?%74oken=abc HTTP/1.1", "GET /%6dedia/hls/a/b.ts HTTP/1.1"),
            ("GET http://films.example/media/a?%74oken=abc HTTP/1.1", "GET http://films.example/media/a HTTP/1.1"),
            ("GET /search?q=caf%C3%A9&page=2 HTTP/1.1", "GET /search?q=caf%C3%A9&page=2 HTTP/1.1"),
            ("GET /view?m=film HTTP/1.1", "GET /view?m=film HTTP/1.1"),
            ("GET /api/v1/manage_media?tokens=a,b HTTP/1.1", "GET /api/v1/manage_media?tokens=a,b HTTP/1.1"),
            ("GET /search?passes=1 HTTP/1.1", "GET /search?passes=1 HTTP/1.1"),
        ):
            with self.subTest(request=request):
                self.assertEqual(logged("request", "cinematacms_logged_request", request), expected)
        for referrer, expected in (
            ("https://films.example/embed?m=film&token=abc", "https://films.example/embed"),
            ("https://films.example/embed?m=film&%74oken=abc", "https://films.example/embed"),
            ("https://films.example/view?m=film&pass=vp-secret", "https://films.example/view"),
            ("https://films.example/view?m=film, https://films.example/embed?token=abc", "https://films.example/view"),
            ("https://films.example/view?m=film", "https://films.example/view?m=film"),
        ):
            with self.subTest(referrer=referrer):
                self.assertEqual(logged("http_referer", "cinematacms_logged_referrer", referrer), expected)
        log_format = re.search(r"log_format\s+cinematacms\s+(.*?);", config, re.DOTALL)[1]
        for raw in ('"$request"', "$request_uri", "$http_referer", "$args"):
            self.assertNotIn(raw, log_format)
        self.assertIn("limit_req_log_level notice;", config)

        # nginx matches while it logs, so a slow match holds up every visitor.
        # A quadratic pattern needs many seconds for these, a linear one milliseconds.
        for filler in ("%", "?", "&", "%?", "%&", "a"):
            query = "/a?" + (filler * 32000)[:32000] + "&x=1"
            for source, target, value in (
                ("request", "cinematacms_logged_request", f"GET {query} HTTP/1.1"),
                ("http_referer", "cinematacms_logged_referrer", f"https://films.example{query}"),
            ):
                with self.subTest(source=source, filler=filler):
                    started = time.process_time()
                    logged(source, target, value)
                    self.assertLess(time.process_time() - started, 1)

    def test_main_config_has_no_proxy_only_timeouts(self):
        config = (PROJECT_ROOT / "deploy/nginx.conf").read_text()

        self.assertNotRegex(config, r"\bproxy_(?:connect|read)_timeout\b")

    def test_access_logs_use_request_timing_format(self):
        main_config = (PROJECT_ROOT / "deploy/nginx.conf").read_text()
        http_policy = (PROJECT_ROOT / "deploy/nginx/cinematacms-http.conf").read_text()
        site_config = (PROJECT_ROOT / "deploy/mediacms.io").read_text()
        access_logs = [
            line.strip()
            for config in (main_config, site_config)
            for line in config.splitlines()
            if line.strip().startswith("access_log ")
        ]

        self.assertEqual(len(access_logs), 3)
        formats = {
            match.group("name"): match.group("body")
            for match in re.finditer(
                r"log_format\s+(?P<name>\w+)\s+(?P<body>.*?);",
                "\n".join((main_config, http_policy)),
                re.DOTALL,
            )
        }
        for directive in access_logs:
            with self.subTest(directive=directive):
                match = re.match(r"^access_log\s+\S+\s+(?P<format>\w+);$", directive)
                self.assertIsNotNone(match)
                log_format = formats[match.group("format")]
                for variable in ("$request_time", "$upstream_response_time", "$request_length"):
                    self.assertIn(variable, log_format)

        self.assertLess(main_config.index("log_format compression"), main_config.index("access_log "))

    def test_site_logs_with_client_ips_rotate_out_after_14_days(self):
        site_config = (PROJECT_ROOT / "deploy/mediacms.io").read_text()
        logrotate = (PROJECT_ROOT / "deploy/logrotate-cinematacms-nginx").read_text()
        log_paths = re.findall(r"^\s*(?:access|error)_log\s+(\S+)", site_config, re.MULTILINE)

        self.assertEqual(len(log_paths), 4)
        for path in log_paths:
            with self.subTest(path=path):
                self.assertTrue(path.startswith("/var/log/cinematacms/nginx/"))
        self.assertIn("/var/log/cinematacms/nginx/*.log {", logrotate)
        self.assertRegex(logrotate, r"\n\s+daily\n")
        self.assertRegex(logrotate, r"\n\s+rotate 14\n")
        self.assertRegex(logrotate, r"\n\s+maxage 14\n")

    def test_rate_limited_locations_use_zones_keyed_by_client_network(self):
        http_policy = (PROJECT_ROOT / "deploy/nginx/cinematacms-http.conf").read_text()
        rate_limits = (PROJECT_ROOT / "deploy/nginx/cinematacms-rate-limits.conf").read_text()
        site_config = (PROJECT_ROOT / "deploy/mediacms.io").read_text()
        zones = set(re.findall(r"limit_req_zone\s+\$cinematacms_client_network\s+zone=(\w+):", http_policy))
        used_zones = re.findall(r"limit_req\s+zone=(\w+)", rate_limits)

        self.assertEqual(set(used_zones), zones)
        self.assertEqual(len(used_zones), 6)
        self.assertIn("limit_req_status 429;", http_policy)
        self.assertEqual(site_config.count("include /etc/nginx/snippets/cinematacms-rate-limits.conf;"), 2)
        for location in (
            "location = /view",
            "/actions$",
            "/password$",
            "/viewing-pass$",
            "^/media/(hls|encoded|original/user)/",
            "/keys/",
        ):
            self.assertIn(location, rate_limits)

    def test_film_limit_leaves_images_alone_and_keeps_the_proxy_timeouts(self):
        rate_limits = (PROJECT_ROOT / "deploy/nginx/cinematacms-rate-limits.conf").read_text()
        film = re.search(r"location ~ (\^/media/\S+) \{", rate_limits)[1]
        for path, limited in (
            ("/media/hls/a/v1/seg0.ts", True),
            ("/media/encoded/1/alice/film.mp4", True),
            ("/media/original/user/alice/film.mp4", True),
            ("/media/original/user/alice/film.gif.mp4", True),
            ("/media/original/user/alice/film.gif/x.mp4", True),
            ("/media/encoded/1/alice/preview.gif", False),
            ("/media/original/user/alice/photo.JPG", False),
            ("/media/original/thumbnails/user/alice/film.jpg", False),
        ):
            with self.subTest(path=path):
                self.assertEqual(bool(re.search(film, path)), limited)
        for zone in ("cinematacms_film", "cinematacms_key"):
            body = re.search(rf"\{{([^{{}}]*zone={zone} [^{{}}]*)\}}", rate_limits)[1]
            self.assertIn("proxy_read_timeout 900s;", body)
            self.assertIn("proxy_send_timeout 300s;", body)

    def test_client_body_size_remains_5800_megabytes(self):
        configs = [
            (PROJECT_ROOT / path).read_text()
            for path in (
                "deploy/nginx.conf",
                "deploy/nginx/cinematacms-http.conf",
                "deploy/mediacms.io",
                "deploy/nginx/cinematacms-metrics.conf",
            )
        ]
        directives = re.findall(r"\bclient_max_body_size\s+\S+;", "\n".join(configs))
        proxy = (PROJECT_ROOT / "deploy/nginx/cinematacms-proxy.conf").read_text()

        # The distribution's nginx.conf stays on a fresh server, so the limit
        # must live in a snippet every release installs.
        self.assertEqual(directives, [])
        self.assertEqual(re.findall(r"\bclient_max_body_size\s+\S+;", proxy), ["client_max_body_size 5800M;"])

    def test_websocket_location_passes_the_upgrade_to_the_address_uvicorn_listens_on(self):
        snippet = (PROJECT_ROOT / "deploy/nginx/cinematacms-websocket.conf").read_text()
        location = re.fullmatch(r"(?s).*location \^~ /ws/ \{(?P<body>[^{}]*)\}\s*", snippet)

        self.assertIsNotNone(location, snippet)
        body = location.group("body")
        self.assertIn("include /etc/nginx/snippets/cinematacms-proxy.conf;", body)
        self.assertIn("proxy_http_version 1.1;", body)
        self.assertIn("proxy_set_header Upgrade $http_upgrade;", body)
        self.assertIn('proxy_set_header Connection "upgrade";', body)
        self.assertIn("proxy_read_timeout 3600s;", body)
        self.assertIn("proxy_send_timeout 3600s;", body)
        # uvicorn trusts X-Forwarded-For from nginx for the client address.
        self.assertIn("proxy_set_header X-Forwarded-For $remote_addr;", body)
        (target,) = proxy_pass_targets(body)
        self.assertEqual(nginx_upstreams(PROJECT_ROOT / "deploy/nginx")[target], uvicorn_bind())

    def test_websocket_location_uses_no_variable_of_the_http_policy(self):
        # After a rollback the location stays in the site beside the cinematacms-http.conf
        # of a release without it, so a variable mapped there would fail nginx -t.
        snippet = (PROJECT_ROOT / "deploy/nginx/cinematacms-websocket.conf").read_text()

        self.assertEqual(re.findall(r"\$cinematacms_\w+", snippet), [])

    def test_every_server_with_a_root_location_includes_the_websocket_location(self):
        site_config = (PROJECT_ROOT / "deploy/mediacms.io").read_text()
        servers = re.split(r"(?m)^server \{", site_config)[1:]

        self.assertEqual(len(servers), 2)
        for server in servers:
            with self.subTest(server=server[:40]):
                self.assertIn("location / {", server)
                self.assertEqual(server.count("include /etc/nginx/snippets/cinematacms-websocket.conf;"), 1)


def uvicorn_bind():
    """The address in the start command of the WebSocket unit."""
    arguments = shlex.split(re.search(r"(?m)^ExecStart=(.*)$", WEBSOCKET_UNIT.read_text())[1])
    return f"{arguments[arguments.index('--host') + 1]}:{arguments[arguments.index('--port') + 1]}"


def unit_section(unit, name):
    """The lines of one [section] of a systemd unit file."""
    return re.search(rf"(?ms)^\[{name}\]\n(.*?)(?=^\[|\Z)", unit)[1].splitlines()


class WebsocketUnitTests(unittest.TestCase):
    def test_unit_runs_one_uvicorn_of_the_asgi_application_as_the_web_server_user(self):
        unit = WEBSOCKET_UNIT.read_text()
        web_unit = (PROJECT_ROOT / "deploy/mediacms.service").read_text()
        arguments = shlex.split(re.search(r"(?m)^ExecStart=(.*)$", unit)[1])

        self.assertEqual(arguments[:2], ["/home/cinemata/venv/bin/uvicorn", "cms.asgi:application"])
        self.assertEqual(uvicorn_bind(), "127.0.0.1:9002")
        self.assertNotIn("--workers", arguments)
        self.assertIn("--proxy-headers", arguments)
        self.assertEqual(arguments[arguments.index("--forwarded-allow-ips") + 1], "127.0.0.1")
        for directive in ("User=www-data", "Group=www-data", "EnvironmentFile=/etc/cinematacms/app.env"):
            with self.subTest(directive=directive):
                self.assertIn(f"\n{directive}\n", unit)
        self.assertEqual(
            re.search(r"(?m)^WorkingDirectory=.*$", unit)[0], re.search(r"(?m)^WorkingDirectory=.*$", web_unit)[0]
        )
        self.assertIn("\nRestart=always\n", unit)
        self.assertIn("\nWantedBy=multi-user.target\n", unit)

    def test_every_restart_of_the_web_unit_starts_or_restarts_the_websocket_unit(self):
        # An older restart_script.sh, or rollback.sh, restarts only mediacms. Wants= starts
        # an inactive WebSocket unit with it, and PartOf= restarts a running one.
        web_unit = unit_section((PROJECT_ROOT / "deploy/mediacms.service").read_text(), "Unit")
        websocket_unit = unit_section(WEBSOCKET_UNIT.read_text(), "Unit")

        self.assertIn("Wants=cinematacms-ws.service", web_unit)
        self.assertIn("PartOf=mediacms.service", websocket_unit)

    def test_websocket_unit_stays_inactive_in_a_checkout_without_the_asgi_application(self):
        # A rollback leaves the unit installed beside a release that has no cms/asgi.py.
        working_directory = re.search(r"(?m)^WorkingDirectory=(.*)$", WEBSOCKET_UNIT.read_text())[1]

        self.assertIn(
            f"ConditionPathExists={working_directory}/cms/asgi.py", unit_section(WEBSOCKET_UNIT.read_text(), "Unit")
        )


class ApplicationUnitTests(unittest.TestCase):
    def test_units_with_a_private_tmp_share_one_metrics_directory(self):
        names = ("mediacms", "celery_long", "celery_short", "celery_whisper", "celery_email")
        for name in names:
            service = unit_section((PROJECT_ROOT / f"deploy/{name}.service").read_text(), "Service")
            with self.subTest(unit=name):
                self.assertIn("PrivateTmp=true", service)
                self.assertIn("RuntimeDirectory=cinematacms-metrics", service)
                self.assertIn("RuntimeDirectoryPreserve=yes", service)
                self.assertIn('Environment=PROMETHEUS_MULTIPROC_DIR="/run/cinematacms-metrics"', service)
                self.assertNotIn("/tmp", "\n".join(line for line in service if not line.startswith("#")))


class GunicornConfigTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.metrics_directory = Path(directory.name)
        environment = mock.patch.dict(os.environ, {"PROMETHEUS_MULTIPROC_DIR": directory.name})
        environment.start()
        self.addCleanup(environment.stop)
        from prometheus_client import values

        self.addCleanup(setattr, values, "ValueClass", values.ValueClass)
        self.hooks = runpy.run_path(str(PROJECT_ROOT / "deploy/gunicorn.conf.py"))
        # The arbiter's table of live workers, keyed by pid.
        self.arbiter = types.SimpleNamespace(WORKERS={})
        self.pids = iter(range(1000, 2000))

    def test_bind_reads_the_one_upstream_server_past_comments_and_whitespace(self):
        config = "# server 127.0.0.1:9000;\nupstream   cinematacms_app\n{\n\tserver   127.0.0.1:9001 ;  # live\n}\n"

        self.assertEqual(self.hooks["application_server"](config), "127.0.0.1:9001")

    def test_bind_rejects_an_upstream_that_nginx_would_balance_across(self):
        for config in (
            "upstream cinematacms_app {\n    server 127.0.0.1:9001;\n    server 127.0.0.1:9002;\n}\n",
            "upstream cinematacms_app {server 127.0.0.1:9001;server 127.0.0.1:9002;}",
            'upstream cinematacms_app {server 127.0.0.1:9001;"server" 127.0.0.1:9002;}',
            "upstream cinematacms_app {server 127.0.0.1:9001; keepalive 8;}",
            # nginx accepts this file: the first match is a quoted map value,
            # and the real upstream has a quoted name and two servers.
            'map "" $unused {\n    default "upstream cinematacms_app {server 127.0.0.1:9001;}";\n}\n'
            'upstream "cinematacms_app" {\n    server 127.0.0.1:9001;\n    server 127.0.0.1:9002;\n}\n',
        ):
            with self.subTest(config=config), self.assertRaisesRegex(ValueError, "must contain only"):
                self.hooks["application_server"](config)

    def test_bind_rejects_a_server_with_parameters_or_another_host(self):
        for server in ("127.0.0.1:9001 weight=2", "0.0.0.0:9001", "unix:/run/app.sock"):
            with self.subTest(server=server), self.assertRaisesRegex(ValueError, "must contain only"):
                self.hooks["application_server"](f"upstream cinematacms_app {{ server {server}; }}")

    def test_bind_rejects_a_missing_upstream(self):
        for config in ("", "upstream other { server 127.0.0.1:9001; }"):
            with self.subTest(config=config), self.assertRaisesRegex(ValueError, "must contain only"):
                self.hooks["application_server"](config)

    def start_worker(self):
        """Fork a worker as the arbiter does, then count one request in it."""
        from prometheus_client import CollectorRegistry, Counter, Gauge

        worker = types.SimpleNamespace()
        self.hooks["pre_fork"](self.arbiter, worker)
        self.arbiter.WORKERS[next(self.pids)] = worker
        self.hooks["post_fork"](self.arbiter, worker)
        registry = CollectorRegistry()
        Counter("requests", "Requests.", registry=registry).inc()
        Gauge("configured", "Configured.", multiprocess_mode="livemin", registry=registry).set(1)
        return worker

    def reap(self, worker):
        pid = next(pid for pid, live in self.arbiter.WORKERS.items() if live is worker)
        del self.arbiter.WORKERS[pid]
        self.hooks["child_exit"](self.arbiter, worker)

    def requests_counted(self):
        from prometheus_client import CollectorRegistry, multiprocess

        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return registry.get_sample_value("requests_total")

    def metric_files(self, kind):
        return sorted(path.name for path in self.metrics_directory.glob(f"{kind}_*.db"))

    def test_only_the_scheme_header_that_nginx_overwrites_is_trusted_and_only_from_loopback(self):
        settings = gunicorn_settings({})

        self.assertEqual(settings["secure_scheme_headers"], "{'X-FORWARDED-PROTO': 'https'}")
        self.assertEqual(settings["forwarded_allow_ips"], "['127.0.0.1', '::1']")

    def test_gunicorn_never_listens_where_a_stale_uwsgi_pass_sends_requests(self):
        """nginx can still run a site that passes uwsgi requests to uWSGI's socket.

        Gunicorn waits for an HTTP request line that a uwsgi request never sends, so
        on that address the request would hang until nginx's 900 s read timeout.
        Where nothing listens, nginx answers 502 at once.
        """
        self.assertNotEqual(gunicorn_bind(), uwsgi_socket())

    def test_the_master_opens_no_control_socket(self):
        settings = gunicorn_settings({})

        self.assertEqual(settings["control_socket_disable"], "True")

    def test_a_replacement_worker_continues_the_files_of_the_one_it_replaces(self):
        first = self.start_worker()
        self.start_worker()

        self.reap(first)
        replacement = self.start_worker()

        self.assertEqual(replacement.metrics_slot, first.metrics_slot)
        self.assertEqual(self.requests_counted(), 3)
        self.assertEqual(self.metric_files("counter"), ["counter_1.db", "counter_2.db"])

    def test_reloads_keep_the_files_within_twice_the_worker_count(self):
        workers = [self.start_worker(), self.start_worker()]
        for _reload in range(3):
            replacements = [self.start_worker(), self.start_worker()]
            for worker in workers:
                self.reap(worker)
            workers = replacements

        self.assertEqual(self.requests_counted(), 8)
        self.assertEqual(len(self.metric_files("counter")), 4)
        # Only live workers hold a live gauge, so a reaped worker's value no longer counts.
        self.assertEqual(
            self.metric_files("gauge_livemin"),
            sorted(f"gauge_livemin_{worker.metrics_slot}.db" for worker in workers),
        )


class InstallScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.test_root = Path(self.temp_dir.name)

    def run_installer(self, *args, input_text="", env=None):
        return subprocess.run(
            ["bash", str(INSTALLER), *args],
            cwd=PROJECT_ROOT,
            env=env,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
        )

    def platform_env(self, version="24.04", architecture="amd64"):
        os_release = self.test_root / "os-release"
        os_release.write_text(f'ID=ubuntu\nVERSION_ID="{version}"\n')
        fake_bin = self.test_root / "bin"
        fake_bin.mkdir(exist_ok=True)
        dpkg = fake_bin / "dpkg"
        dpkg.write_text(f"#!/bin/sh\nprintf '%s\\n' '{architecture}'\n")
        dpkg.chmod(dpkg.stat().st_mode | stat.S_IXUSR)
        env = os.environ.copy()
        env.update(
            {
                "CINEMATA_OS_RELEASE_FILE": str(os_release),
                "PATH": f"{fake_bin}:{env['PATH']}",
            }
        )
        return env

    def run_installer_function(self, function_call, env=None):
        return subprocess.run(
            [
                "bash",
                "-c",
                'source "$1"; eval "$2"',
                "installer-test",
                str(INSTALLER),
                function_call,
            ],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def service_env(self, postgres_exit="0", redis_exit="0"):
        fake_bin = self.test_root / "service-bin"
        fake_bin.mkdir(exist_ok=True)
        command_log = self.test_root / "service-commands.log"
        commands = {
            "systemctl": "exit 0",
            "pg_isready": f'exit "{postgres_exit}"',
            "redis-cli": f'exit "{redis_exit}"',
        }
        for name, result in commands.items():
            command = fake_bin / name
            command.write_text(f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >> "$FAKE_COMMAND_LOG"\n{result}\n')
            command.chmod(command.stat().st_mode | stat.S_IXUSR)
        env = os.environ.copy()
        env.update(
            {
                "CINEMATA_SERVICE_WAIT_ATTEMPTS": "1",
                "CINEMATA_SERVICE_WAIT_DELAY": "0",
                "FAKE_COMMAND_LOG": str(command_log),
                "PATH": f"{fake_bin}:{env['PATH']}",
            }
        )
        return env, command_log

    def bento4_env(self, git_clone_exit="0", mp4hls_exit="0"):
        fake_bin = self.test_root / "bento4-bin"
        fake_bin.mkdir(exist_ok=True)
        command_log = self.test_root / "bento4-commands.log"
        install_dir = self.test_root / "opt" / "bento4"
        git = fake_bin / "git"
        git.write_text(
            textwrap.dedent(
                f"""\
                #!/bin/sh
                printf '%s\\n' "git $*" >> "$FAKE_COMMAND_LOG"
                if [ "$1" = "clone" ]; then
                    [ "{git_clone_exit}" = "0" ] || exit "{git_clone_exit}"
                    for argument in "$@"; do destination="$argument"; done
                    mkdir -p "$destination/Scripts"
                    exit 0
                fi
                if [ "$1" = "-C" ]; then
                    printf '%s\\n' dc264854d1f76c370b65b18d9f303a95f7f21ab1
                    exit 0
                fi
                exit 1
                """
            )
        )
        cmake = fake_bin / "cmake"
        cmake.write_text('#!/bin/sh\nprintf \'%s\\n\' "cmake $*" >> "$FAKE_COMMAND_LOG"\nexit 0\n')
        python = fake_bin / "python3"
        python.write_text(
            textwrap.dedent(
                f"""\
                #!/bin/sh
                printf '%s\\n' "python3 $*" >> "$FAKE_COMMAND_LOG"
                target="$2"
                sdk="SDK/Bento4-SDK-1-6-0-641.$target"
                mkdir -p "$sdk/bin"
                printf '#!/bin/sh\\nexit {mp4hls_exit}\\n' > "$sdk/bin/mp4hls"
                chmod +x "$sdk/bin/mp4hls"
                """
            )
        )
        nproc = fake_bin / "nproc"
        nproc.write_text("#!/bin/sh\nprintf '2\\n'\n")
        for command in (git, cmake, python, nproc):
            command.chmod(command.stat().st_mode | stat.S_IXUSR)
        env = os.environ.copy()
        env.update(
            {
                "CINEMATA_BENTO4_INSTALL_DIR": str(install_dir),
                "FAKE_COMMAND_LOG": str(command_log),
                "PATH": f"{fake_bin}:{env['PATH']}",
            }
        )
        return env, command_log, install_dir

    def test_service_readiness_starts_and_checks_postgres_and_redis(self):
        env, command_log = self.service_env()

        result = self.run_installer_function("ensure_services_ready", env=env)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            command_log.read_text().splitlines(),
            [
                "systemctl enable --now postgresql redis-server",
                "pg_isready -q",
                "redis-cli ping",
            ],
        )

    def test_service_readiness_fails_when_postgres_does_not_start(self):
        env, _ = self.service_env(postgres_exit="1")

        result = self.run_installer_function("ensure_services_ready", env=env)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PostgreSQL did not become ready", result.stderr)

    def postgres_env(self, key_fingerprints=(PGDG_FINGERPRINT,)):
        fake_bin = self.test_root / "postgres-bin"
        fake_bin.mkdir(exist_ok=True)
        command_log = self.test_root / "postgres-commands.log"
        os_release = self.test_root / "os-release"
        os_release.write_text('ID=ubuntu\nVERSION_ID="22.04"\nVERSION_CODENAME=jammy\n')
        commands = {
            "apt-get": "exit 0",
            "su": "exit 0",
            "curl": 'while [ "$#" -gt 0 ]; do [ "$1" = "-o" ] && printf key > "$2"; shift; done',
            "gpg": "".join(
                f'printf "pub:-:4096:1:0:0:::-:::scSC::::::23::0:\\nfpr:::::::::{fingerprint}:\\n"; '
                for fingerprint in key_fingerprints
            ),
        }
        for name, result in commands.items():
            command = fake_bin / name
            command.write_text(f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >> "$FAKE_COMMAND_LOG"\n{result}\n')
            command.chmod(command.stat().st_mode | stat.S_IXUSR)
        keyring = self.test_root / "pgdg" / "apt.postgresql.org.asc"
        sources_list = self.test_root / "pgdg.list"
        env = os.environ.copy()
        env.update(
            {
                "CINEMATA_OS_RELEASE_FILE": str(os_release),
                "CINEMATA_PGDG_KEYRING": str(keyring),
                "CINEMATA_PGDG_SOURCES_LIST": str(sources_list),
                "FAKE_COMMAND_LOG": str(command_log),
                "PATH": f"{fake_bin}:{env['PATH']}",
            }
        )
        return env, command_log, keyring, sources_list

    def test_postgresql_18_installs_from_a_repository_trusted_only_by_its_own_key(self):
        env, command_log, keyring, sources_list = self.postgres_env()

        result = self.run_installer_function("install_postgresql", env=env)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            sources_list.read_text(),
            f"deb [signed-by={keyring}] https://apt.postgresql.org/pub/repos/apt jammy-pgdg main\n",
        )
        self.assertEqual(
            command_log.read_text().splitlines(),
            [
                f"curl -fsSL -o {keyring} https://www.postgresql.org/media/keys/ACCC4CF8.asc",
                f"gpg --show-keys --with-colons {keyring}",
                "apt-get update",
                "apt-get install -y postgresql-18",
            ],
        )

    def test_postgresql_install_rejects_a_signing_key_with_another_fingerprint(self):
        env, command_log, _, sources_list = self.postgres_env(key_fingerprints=("0" * 40,))

        result = self.run_installer_function("install_postgresql", env=env)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not only the PGDG signing key", result.stderr)
        self.assertFalse(sources_list.exists())
        self.assertNotIn("apt-get", command_log.read_text())

    def test_postgresql_install_rejects_a_keyring_with_an_extra_key(self):
        env, command_log, _, sources_list = self.postgres_env(key_fingerprints=(PGDG_FINGERPRINT, "0" * 40))

        result = self.run_installer_function("install_postgresql", env=env)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is not only the PGDG signing key", result.stderr)
        self.assertFalse(sources_list.exists())
        self.assertNotIn("apt-get", command_log.read_text())

    def test_bento4_build_target_matches_supported_architecture(self):
        expected_targets = {
            "amd64": "x86_64-unknown-linux",
            "arm64": "arm64-unknown-linux",
        }

        for architecture, expected_target in expected_targets.items():
            with self.subTest(architecture=architecture):
                result = self.run_installer_function(f"bento4_target_for_arch {architecture}")

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected_target)

    def test_bento4_install_builds_arm64_and_smoke_tests_mp4hls(self):
        env, command_log, install_dir = self.bento4_env()

        result = self.run_installer_function("install_bento4 arm64", env=env)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((install_dir / "bin" / "mp4hls").is_file())
        commands = command_log.read_text()
        self.assertIn("arm64-unknown-linux", commands)
        self.assertIn("checkout --quiet -b cinematacms-build", commands)
        self.assertIn("Bento4 installed", result.stdout)

    def test_default_mp4hls_command_is_the_one_the_installer_installs(self):
        install_dir = re.search(r"CINEMATA_BENTO4_INSTALL_DIR:-([^}]+)}", INSTALLER.read_text()).group(1)
        settings = (PROJECT_ROOT / "cms" / "settings.py").read_text()
        default_command = re.search(r'os\.getenv\(\s*"MP4HLS_COMMAND",\s*"([^"]+)"', settings).group(1)

        self.assertEqual(default_command, f"{install_dir}/bin/mp4hls")

    def test_bento4_download_failure_stops_installation(self):
        env, _, install_dir = self.bento4_env(git_clone_exit="23")

        result = self.run_installer_function("install_bento4 amd64", env=env)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not download Bento4", result.stderr)
        self.assertNotIn("Bento4 installed", result.stdout)
        self.assertFalse(install_dir.exists())

    def test_bento4_smoke_test_failure_leaves_no_partial_install(self):
        env, _, install_dir = self.bento4_env(mp4hls_exit="7")

        result = self.run_installer_function("install_bento4 arm64", env=env)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("failed its smoke test", result.stderr)
        self.assertFalse(install_dir.exists())

    def test_non_interactive_install_disables_package_prompts(self):
        result = self.run_installer_function(
            "NON_INTERACTIVE=true; configure_package_manager; printf '%s' \"$DEBIAN_FRONTEND\""
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "noninteractive")

    def test_platform_check_accepts_ubuntu_24_arm64(self):
        result = self.run_installer(
            "--check-platform",
            env=self.platform_env(architecture="arm64"),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Supported platform: Ubuntu 24.04 (arm64)", result.stdout)

    def test_platform_check_accepts_ubuntu_26_amd64(self):
        result = self.run_installer(
            "--check-platform",
            env=self.platform_env(version="26.04"),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Supported platform: Ubuntu 26.04 (amd64)", result.stdout)

    def test_platform_check_rejects_other_ubuntu_release(self):
        result = self.run_installer(
            "--check-platform",
            env=self.platform_env(version="22.04"),
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Ubuntu 24.04 or 26.04 is required", result.stderr)

    def test_platform_check_rejects_unsupported_architecture(self):
        result = self.run_installer(
            "--check-platform",
            env=self.platform_env(architecture="ppc64el"),
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("amd64 and arm64", result.stderr)

    def test_full_install_rejects_non_root_with_failure_status(self):
        fake_bin = self.test_root / "non-root-bin"
        fake_bin.mkdir()
        fake_id = fake_bin / "id"
        fake_id.write_text("#!/bin/sh\nprintf '1000\\n'\n")
        fake_id.chmod(fake_id.stat().st_mode | stat.S_IXUSR)
        env = os.environ.copy()
        env["PATH"] = f"{fake_bin}:{env['PATH']}"

        result = self.run_installer(
            "--non-interactive",
            "--domain",
            "localhost",
            "--proxy",
            "none",
            "--observability",
            "none",
            env=env,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must run as root", result.stderr)

    def test_non_interactive_dry_run_resolves_all_options(self):
        result = self.run_installer(
            "--non-interactive",
            "--domain",
            "video.example.org",
            "--portal-name",
            "Example Video",
            "--proxy",
            "cloudflare",
            "--observability",
            "local",
            "--dry-run",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("domain=video.example.org", result.stdout)
        self.assertIn("portal_name=Example Video", result.stdout)
        self.assertIn("proxy=cloudflare", result.stdout)
        self.assertIn("observability=local", result.stdout)
        self.assertIn("No changes were made.", result.stdout)

    def test_non_interactive_dry_run_accepts_managed_observability(self):
        result = self.run_installer(
            "--non-interactive",
            "--domain",
            "video.example.org",
            "--portal-name",
            "Example Video",
            "--proxy",
            "cloudflare",
            "--observability",
            "managed",
            "--dry-run",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("observability=managed", result.stdout)

    def test_system_packages_use_ubuntu_24_04_names(self):
        script = INSTALLER.read_text()
        install_line = re.search(r"apt-get install (python3-venv [^\n]*) -y\n", script)
        packages = install_line.group(1).split()

        self.assertIn("libncurses-dev", packages)
        self.assertIn("xz-utils", packages)
        self.assertNotIn("libncurses5-dev", packages)
        self.assertNotIn("libncursesw5-dev", packages)

    def test_system_packages_include_fribidi_for_the_profile_share_card(self):
        # Pillow's wheels load FriBiDi at runtime for Raqm, which shapes non-Latin names on the share card.
        script = INSTALLER.read_text()
        packages = re.search(r"apt-get install (python3-venv [^\n]*) -y\n", script).group(1).split()

        self.assertIn("libfribidi0", packages)

    def test_application_role_owns_its_database(self):
        # PostgreSQL 15 and later let only the database owner create tables in the
        # public schema, and Ubuntu 24.04 ships PostgreSQL 16.
        script = INSTALLER.read_text()
        create_role = script.index("CREATE USER mediacms ")
        create_database = script.index("CREATE DATABASE mediacms OWNER mediacms")

        self.assertLess(create_role, create_database)

    def test_installer_runs_as_the_documented_command(self):
        # deploy/README.md runs it as `sudo ./install.sh`.
        self.assertTrue(os.access(INSTALLER, os.X_OK))

    def test_installer_leaves_certbot_storage_to_a_single_certbot_run(self):
        script = INSTALLER.read_text()

        self.assertNotRegex(script, r"(?m)^\s*(mkdir|cp|install)\b[^\n]*/etc/letsencrypt")
        self.assertIn("cp deploy/mediacms.io_fullchain.pem /etc/cinematacms/tls/placeholder-fullchain.pem", script)
        self.assertIn("cp deploy/mediacms.io_privkey.pem /etc/cinematacms/tls/placeholder-privkey.pem", script)
        self.assertEqual(script.count("certbot --nginx"), 1)

    def test_installer_preserves_url_separately_from_certificate_domain(self):
        script = INSTALLER.read_text()

        self.assertIn('FRONTEND_DOMAIN="${FRONTEND_HOST#http://}"', script)
        self.assertIn('export CINEMATACMS_APP_FRONTEND_HOST="$FRONTEND_DOMAIN"', script)
        self.assertIn('--domain "$FRONTEND_DOMAIN"', script)

    def test_installer_loads_runtime_environment_before_django_commands(self):
        # Management commands need the same settings and keys as the services.
        script = installer_steps()

        load = script.index("\ncreate_runtime_environment /etc/cinematacms/app.env\n")
        self.assertLess(load, script.index("./scripts/build_frontend.sh"))
        self.assertLess(load, script.index("manage.py"))

    def new_server_app_env(self, check_broker=False, **installer_environment):
        """Write the runtime environment as the installer does in a shell that holds these settings."""
        app_env = self.test_root / "app.env"
        app_env.unlink(missing_ok=True)
        steps = f'render_and_load_app_env "{app_env}" && give_broker_a_database_of_its_own "{app_env}"'
        if check_broker:
            # The application opens logs/app.json.log when it starts, and the installer creates the directory first.
            steps += f' && mkdir -p logs && require_broker_database_apart_from_cache "{app_env}"'
        result = self.run_installer_function(
            steps,
            env={
                **ENVIRONMENT_WITHOUT_APPLICATION_SETTINGS,
                # The installer runs these steps inside the virtual environment of the application.
                "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
                "FRONTEND_DOMAIN": "video.example.org",
                **installer_environment,
            },
        )
        settings = dict(line.split("=", 1) for line in app_env.read_text().splitlines()) if app_env.exists() else {}
        return result, settings

    def test_a_new_server_keeps_the_celery_queues_out_of_the_cache_database(self):
        result, settings = self.new_server_app_env(check_broker=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(settings["REDIS_LOCATION"], "redis://127.0.0.1:6379/1")
        self.assertEqual(settings["CELERY_BROKER_URL"], "redis://127.0.0.1:6379/2")

    def test_a_new_server_keeps_the_broker_that_its_operator_names(self):
        result, settings = self.new_server_app_env(
            REDIS_LOCATION="redis://cache.example:6379/4", CELERY_BROKER_URL="redis://queues.example:6379/0"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(settings["REDIS_LOCATION"], "redis://cache.example:6379/4")
        self.assertEqual(settings["CELERY_BROKER_URL"], "redis://queues.example:6379/0")

    def test_a_new_server_with_its_own_cache_gets_the_next_database_of_that_server_as_its_broker(self):
        for cache, broker in {
            "redis://127.0.0.1:6379/2": "redis://127.0.0.1:6379/3",
            "redis://:secret@cache.example:6380/4": "redis://:secret@cache.example:6380/5",
            "redis://cache.example": "redis://cache.example/1",
            "redis://127.0.0.1:6379/%31": "redis://127.0.0.1:6379/2",
            # A Redis server has 16 databases unless its configuration says otherwise.
            "redis://127.0.0.1:6379/15": "redis://127.0.0.1:6379/0",
        }.items():
            with self.subTest(cache=cache):
                result, settings = self.new_server_app_env(REDIS_LOCATION=cache)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(settings["REDIS_LOCATION"], cache)
                self.assertEqual(settings["CELERY_BROKER_URL"], broker)

    def test_the_application_accepts_the_broker_that_the_installer_derives(self):
        result, settings = self.new_server_app_env(check_broker=True, REDIS_LOCATION="redis://127.0.0.1:6379/+7")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(settings["CELERY_BROKER_URL"], "redis://127.0.0.1:6379/8")

    def test_installer_stops_at_a_cache_url_that_it_cannot_derive_a_broker_from(self):
        for cache in (
            "rediss://cache.example:6379/1",
            "unix:///run/redis/redis.sock?db=1",
            "redis://cache.example:6379/1?socket_timeout=5",
            "redis://cache.example:6379/1?db=one",
        ):
            with self.subTest(cache=cache):
                result, settings = self.new_server_app_env(REDIS_LOCATION=cache)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("set CELERY_BROKER_URL", result.stderr)
                self.assertNotIn("CELERY_BROKER_URL", settings)

    def test_installer_checks_the_broker_that_the_services_get_and_not_the_one_of_its_shell(self):
        # The runtime environment file carries no separate read or write URL, so the services use CELERY_BROKER_URL.
        cache = "redis://127.0.0.1:6379/1"
        result, settings = self.new_server_app_env(
            check_broker=True,
            REDIS_LOCATION=cache,
            CELERY_BROKER_URL=cache,
            CELERY_BROKER_READ_URL="redis://127.0.0.1:6379/2",
            CELERY_BROKER_WRITE_URL="redis://127.0.0.1:6379/2",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cms.W001", result.stderr)
        self.assertIn("set CELERY_BROKER_URL", result.stderr)

    def broker_check_env(self, check_exit, check_output=""):
        fake_bin = self.test_root / "check-bin"
        fake_bin.mkdir()
        python = fake_bin / "python"
        python.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$*" > "{self.test_root}/check-command"\n'
            f'env > "{self.test_root}/check-environment"\n'
            f"echo {shlex.quote(check_output)}\n"
            f"exit {check_exit}\n"
        )
        python.chmod(python.stat().st_mode | stat.S_IXUSR)
        return {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}", "CELERY_BROKER_READ_URL": "redis://shell/9"}

    def test_installer_stops_when_the_application_reports_a_broker_in_the_cache_database(self):
        app_env = self.test_root / "app.env"
        app_env.write_text("REDIS_LOCATION=redis://127.0.0.1:6379/1\nCELERY_BROKER_URL=redis://127.0.0.1:6379/1\n")
        warning = "?: (cms.W001) The Celery broker and the cache share Redis database 1 of 127.0.0.1:6379"

        result = self.run_installer_function(
            f'require_broker_database_apart_from_cache "{app_env}"',
            env=self.broker_check_env(check_exit=1, check_output=warning),
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(warning, result.stderr)
        self.assertIn("set CELERY_BROKER_URL", result.stderr)
        self.assertEqual(
            (self.test_root / "check-command").read_text().strip(),
            "manage.py check --tag celery_broker --fail-level WARNING",
        )
        checked_with = (self.test_root / "check-environment").read_text()
        self.assertIn("CELERY_BROKER_URL=redis://127.0.0.1:6379/1\n", checked_with)
        self.assertNotIn("CELERY_BROKER_READ_URL", checked_with)

    def test_installer_stops_when_redis_does_not_report_an_empty_broker_database(self):
        app_env = self.test_root / "app.env"
        app_env.write_text("REDIS_LOCATION=redis://127.0.0.1:6379/1\nCELERY_BROKER_URL=redis://127.0.0.1:6379/2\n")
        reading = "redis://127.0.0.1:6379/2 holds 3 keys"

        result = self.run_installer_function(
            f'require_empty_broker_database "{app_env}"',
            env=self.broker_check_env(check_exit=1, check_output=reading),
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reading, result.stdout + result.stderr)
        self.assertIn("needs an empty Redis database", result.stderr)
        self.assertTrue((self.test_root / "check-command").read_text().startswith("manage.py shell -c "))
        checked_with = (self.test_root / "check-environment").read_text()
        self.assertIn("CELERY_BROKER_URL=redis://127.0.0.1:6379/2\n", checked_with)
        self.assertNotIn("CELERY_BROKER_READ_URL", checked_with)

    def test_installer_continues_when_redis_reports_an_empty_broker_database(self):
        app_env = self.test_root / "app.env"
        app_env.write_text("REDIS_LOCATION=redis://127.0.0.1:6379/1\nCELERY_BROKER_URL=redis://127.0.0.1:6379/2\n")

        result = self.run_installer_function(
            f'require_empty_broker_database "{app_env}"', env=self.broker_check_env(check_exit=0)
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_installer_tells_a_check_that_did_not_run_from_a_broker_in_the_cache_database(self):
        app_env = self.test_root / "app.env"
        app_env.write_text("REDIS_LOCATION=redis://127.0.0.1:6379/1\nCELERY_BROKER_URL=redis://127.0.0.1:6379/2\n")
        crash = "ValueError: Unable to configure handler 'json_file'"

        result = self.run_installer_function(
            f'require_broker_database_apart_from_cache "{app_env}"',
            env=self.broker_check_env(check_exit=1, check_output=crash),
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(crash, result.stderr)
        self.assertIn("did not run", result.stderr)
        self.assertNotIn("set CELERY_BROKER_URL", result.stderr)

    def test_installer_stops_at_a_runtime_environment_that_the_check_cannot_load(self):
        result = self.run_installer_function(
            f'require_broker_database_apart_from_cache "{self.test_root}/missing.env"',
            env=self.broker_check_env(check_exit=0),
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not run", result.stderr)
        self.assertFalse((self.test_root / "check-command").exists())

    def test_installer_continues_when_the_broker_has_a_database_of_its_own(self):
        app_env = self.test_root / "app.env"
        app_env.write_text("REDIS_LOCATION=redis://127.0.0.1:6379/1\nCELERY_BROKER_URL=redis://127.0.0.1:6379/2\n")

        result = self.run_installer_function(
            f'require_broker_database_apart_from_cache "{app_env}"', env=self.broker_check_env(check_exit=0)
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def application_app_env(self, broker):
        app_env = self.test_root / "app.env"
        app_env.write_text(f"SECRET_KEY=test-key\nREDIS_LOCATION=redis://127.0.0.1:1/1\nCELERY_BROKER_URL={broker}\n")
        return app_env

    def test_installer_stops_when_the_application_finds_a_key_in_the_broker_database(self):
        # Kombu reads %32 as database 2, so the application asks database 2 and not database 0.
        redis = FakeRedisServer(self, {0: {}, 2: {"another-application": 1}})

        result = self.run_installer_function(
            f'mkdir -p logs && require_empty_broker_database "{self.application_app_env(redis.url("%32"))}"',
            env={**os.environ, "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"},
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"{redis.printed_url(2)} holds 1 keys", result.stderr)
        self.assertIn("needs an empty Redis database", result.stderr)
        self.assertEqual(redis.selected_databases(), {2})

    def test_installer_continues_when_the_application_finds_the_broker_database_empty(self):
        redis = FakeRedisServer(self, {0: {"another-application": 1}, 2: {}})

        result = self.run_installer_function(
            f'mkdir -p logs && require_empty_broker_database "{self.application_app_env(redis.url("%32"))}"',
            env={**os.environ, "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"},
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(redis.selected_databases(), {2})

    def create_runtime_environment(self, app_env, **installer_environment):
        # The application opens logs/app.json.log when it starts, and the installer creates the directory first.
        return self.run_installer_function(
            f'mkdir -p logs && create_runtime_environment "{app_env}"',
            env={
                **ENVIRONMENT_WITHOUT_APPLICATION_SETTINGS,
                # The installer runs this step inside the virtual environment of the application.
                "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
                "FRONTEND_DOMAIN": "video.example.org",
                **installer_environment,
            },
        )

    def test_a_new_server_gets_its_runtime_environment_once_its_broker_database_is_empty(self):
        redis = FakeRedisServer(self, {1: {"cached-page": 1}, 2: {}})
        app_env = self.test_root / "etc" / "app.env"

        result = self.create_runtime_environment(app_env, REDIS_LOCATION=redis.url(1))

        self.assertEqual(result.returncode, 0, result.stderr)
        settings = dict(line.split("=", 1) for line in app_env.read_text().splitlines())
        self.assertEqual(settings["CELERY_BROKER_URL"], redis.url(2))
        self.assertEqual(sorted(path.name for path in app_env.parent.iterdir()), ["app.env"])

    def test_a_new_server_gets_no_runtime_environment_while_its_broker_fails_a_check(self):
        for name, databases, broker, report in (
            ("a key in the broker database", {1: {}, 2: {"another-application": 1}}, None, "needs an empty"),
            ("a server without the broker database", {1: {}}, None, "needs an empty"),
            ("the broker in the cache database", {1: {}}, 1, "cms.W001"),
        ):
            with self.subTest(name):
                redis = FakeRedisServer(self, databases)
                app_env = self.test_root / name / "app.env"
                settings = {"REDIS_LOCATION": redis.url(1)}
                if broker is not None:
                    settings["CELERY_BROKER_URL"] = redis.url(broker)

                failed = self.create_runtime_environment(app_env, **settings)
                # A restart or another run of the installer would otherwise take the rejected broker from the file.
                self.assertFalse(app_env.exists())
                databases[2] = {}
                settings.pop("CELERY_BROKER_URL", None)
                rerun = self.create_runtime_environment(app_env, **settings)

                self.assertNotEqual(failed.returncode, 0)
                self.assertIn(report, failed.stderr)
                self.assertEqual(rerun.returncode, 0, rerun.stderr)
                self.assertIn(f"CELERY_BROKER_URL={redis.url(2)}\n", app_env.read_text())

    def test_a_new_server_gets_no_runtime_environment_while_its_broker_is_in_the_database_of_a_cache_query(self):
        # django-redis keeps the ";" in the URL, so the cache connects to database 2, and a cache clear empties it.
        redis = FakeRedisServer(self, {0: {}, 2: {}})
        app_env = self.test_root / "etc" / "app.env"

        result = self.create_runtime_environment(
            app_env, REDIS_LOCATION=f"{redis.url(0)}?client_name=cache;node&db=2", CELERY_BROKER_URL=redis.url(2)
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cms.W001", result.stderr)
        self.assertFalse(app_env.exists())

    def test_an_installer_run_on_an_existing_server_keeps_the_broker_of_its_runtime_environment(self):
        # The queued tasks of the server are in the database that its file names or implies.
        redis = FakeRedisServer(self, {1: {"queued-task": 1}, 2: {}})
        for name, broker, installer_environment in (
            ("an implied broker", "", {}),
            ("a named broker", f"CELERY_BROKER_URL={redis.url(1)}\n", {}),
        ):
            with self.subTest(name):
                app_env = self.test_root / name / "app.env"
                app_env.parent.mkdir()
                app_env.write_text(f"SECRET_KEY=kept\nREDIS_LOCATION={redis.url(1)}\n{broker}")

                result = self.create_runtime_environment(app_env, **installer_environment)

                self.assertEqual(result.returncode, 0, result.stderr)
                written = app_env.read_text().splitlines(keepends=True)
                redis_settings = "".join(line for line in written if "REDIS_LOCATION" in line or "BROKER" in line)
                self.assertEqual(redis_settings, f"{broker}REDIS_LOCATION={redis.url(1)}\n")
                self.assertIn("SECRET_KEY=kept\n", written)
                self.assertEqual(redis.commands, [])

    def test_an_installer_run_on_an_existing_server_renders_its_runtime_environment_as_main_does(self):
        # The services of this server read REDIS_LOCATION from the checkout's .env, and the installer's shell
        # exports the same URL. Main writes the shell's URL into the file, so the broker stays in database 5.
        redis = FakeRedisServer(self, {5: {"queued-task": 1}})
        installer_environment = {"REDIS_LOCATION": redis.url(5)}
        seeded = self.test_root / "seeded" / "app.env"
        subprocess.run(
            [
                sys.executable,
                "deploy/render-app-env.py",
                "--output",
                seeded,
                "--domain",
                "x",
                "--otel-enabled",
                "false",
            ],
            cwd=PROJECT_ROOT,
            env=ENVIRONMENT_WITHOUT_APPLICATION_SETTINGS,
            check=True,
        )
        without_redis_settings = "".join(
            line for line in seeded.read_text().splitlines(keepends=True) if not line.startswith("REDIS_LOCATION=")
        )
        app_env, rendered_by_main = (self.test_root / name / "app.env" for name in ("installer", "main"))
        for path in (app_env, rendered_by_main):
            path.parent.mkdir()
            path.write_text(without_redis_settings)

        result = self.create_runtime_environment(app_env, **installer_environment)
        subprocess.run(
            # The command of main's install.sh, with the environment that the installer step receives.
            ["python3", "deploy/render-app-env.py", "--output", rendered_by_main, "--domain", "video.example.org"]
            + ["--otel-enabled", "false"],
            cwd=PROJECT_ROOT,
            env={**ENVIRONMENT_WITHOUT_APPLICATION_SETTINGS, **installer_environment},
            check=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"REDIS_LOCATION={redis.url(5)}\n", app_env.read_text())
        self.assertEqual(app_env.read_text(), rendered_by_main.read_text())
        self.assertEqual(redis.commands, [])

    def test_installer_settles_the_broker_database_before_a_task_can_be_queued(self):
        steps = installer_steps()
        redis_runs = steps.index("\nensure_services_ready\n")
        log_directory = steps.index("\nmkdir -p logs\n")
        create = steps.index("\ncreate_runtime_environment /etc/cinematacms/app.env\n")

        self.assertLess(redis_runs, create)
        # The application opens its log file when it starts, so its checks fail without the directory.
        self.assertLess(log_directory, create)
        self.assertLess(create, steps.index("manage.py"))

    def test_non_interactive_dry_run_rejects_portal_name_with_backslash(self):
        result = self.run_installer(
            "--non-interactive",
            "--domain",
            "video.example.org",
            "--portal-name",
            "Example\\",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--dry-run",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--portal-name may contain", result.stderr)

    def test_bento4_fake_python_has_valid_shebang(self):
        self.bento4_env()

        python = self.test_root / "bento4-bin" / "python3"
        self.assertTrue(python.read_bytes().startswith(b"#!/bin/sh\n"))

    def test_runtime_settings_read_observability_environment(self):
        env = os.environ.copy()
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "cms.ci_settings",
                "OTEL_ENABLED": "true",
                "OTEL_SERVICE_NAME": "cinematacms-deploy-test",
                "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:14318/v1/traces",
                "OTEL_TRACES_SAMPLER_ARG": "0.25",
            }
        )
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "from django.conf import settings; "
                    "print(settings.OTEL_ENABLED); "
                    "print(settings.OTEL_SERVICE_NAME); "
                    "print(settings.OTEL_EXPORTER_OTLP_ENDPOINT); "
                    "print(settings.OTEL_TRACES_SAMPLER_ARG)"
                ),
            ],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            ["True", "cinematacms-deploy-test", "http://127.0.0.1:14318/v1/traces", "0.25"],
        )

    def test_ssl_frontend_host_is_https_for_any_frontend_scheme(self):
        for frontend_host in ("https://video.example.org", "http://video.example.org", "video.example.org"):
            with self.subTest(frontend_host=frontend_host):
                env = os.environ.copy()
                env.update({"DJANGO_SETTINGS_MODULE": "cms.ci_settings", "FRONTEND_HOST": frontend_host})
                result = subprocess.run(
                    [sys.executable, "-c", "from django.conf import settings; print(settings.SSL_FRONTEND_HOST)"],
                    cwd=PROJECT_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "https://video.example.org")

    def test_frontend_host_defaults_to_https_and_sets_the_allauth_link_scheme(self):
        for frontend_host, expected in (
            (None, ["https://cinemata.org", "https"]),
            ("video.example.org", ["https://video.example.org", "https"]),
            ("http://localhost:8000", ["http://localhost:8000", "http"]),
        ):
            with self.subTest(frontend_host=frontend_host):
                env = os.environ.copy()
                env.pop("FRONTEND_HOST", None)
                env["DJANGO_SETTINGS_MODULE"] = "cms.ci_settings"
                if frontend_host is not None:
                    env["FRONTEND_HOST"] = frontend_host
                result = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        (
                            "from django.conf import settings; "
                            "print(settings.FRONTEND_HOST); "
                            "print(settings.ACCOUNT_DEFAULT_HTTP_PROTOCOL)"
                        ),
                    ],
                    cwd=PROJECT_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), expected)

    def test_runtime_settings_fall_back_for_invalid_sampler_value(self):
        env = os.environ.copy()
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "cms.ci_settings",
                "OTEL_TRACES_SAMPLER_ARG": "0,25",
            }
        )
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from django.conf import settings; print(settings.OTEL_TRACES_SAMPLER_ARG)",
            ],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "1.0")

    def test_non_interactive_mode_rejects_missing_required_option(self):
        result = self.run_installer(
            "--non-interactive",
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--dry-run",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--observability is required with --non-interactive", result.stderr)

    def test_interactive_dry_run_prompts_for_missing_options(self):
        result = self.run_installer(
            "--dry-run",
            input_text="video.example.org\nExample Video\ncloudflare\nlocal\n",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("domain=video.example.org", result.stdout)
        self.assertIn("portal_name=Example Video", result.stdout)
        self.assertIn("proxy=cloudflare", result.stdout)
        self.assertIn("observability=local", result.stdout)


FAKE_NVM_INSTALLER = """\
mkdir -p "$HOME/.nvm"
cat > "$HOME/.nvm/nvm.sh" <<'NVM'
nvm() {
    case "$1" in
        install)
            bin="$NVM_DIR/versions/node/v$2.1.0/bin"
            mkdir -p "$bin"
            cat > "$bin/node" <<'NODE'
#!/bin/sh
[ "$1" = -p ] || { echo v26.1.0; exit; }
exec "$FAKE_PYTHON" -c 'import json, sys; print(json.load(open(sys.argv[1]))["packageManager"])' "$3"
NODE
            cat > "$bin/npm" <<'NPM'
#!/bin/sh
[ "$1 $2" = "install --global" ] || { echo v26.1.0; exit; }
printf '%s\\n' "npm $*" >> "$FAKE_COMMAND_LOG"
version=${3#pnpm@}
printf '#!/bin/sh\\necho %s\\n' "${FAKE_PNPM_VERSION:-${version%%+*}}" > "$(dirname "$0")/pnpm"
chmod +x "$(dirname "$0")/pnpm"
NPM
            cp "$bin/node" "$bin/npx"
            chmod +x "$bin/node" "$bin/npm" "$bin/npx" ;;
        use) PATH="$NVM_DIR/versions/node/v$2.1.0/bin:$PATH" ;;
        which) echo "$NVM_DIR/versions/node/v$2.1.0/bin/node" ;;
    esac
}
NVM
"""

FAKE_CURL = """\
#!/bin/sh
while [ "$#" -gt 0 ]; do
    if [ "$1" = "-o" ]; then cp "$FAKE_NVM_INSTALLER" "$2"; fi
    shift
done
"""


def has_gnu_find_and_rsync():
    find = shutil.which("find")
    if not find or not shutil.which("rsync"):
        return False
    return "GNU" in subprocess.run([find, "--version"], capture_output=True, text=True).stdout


@unittest.skipUnless(has_gnu_find_and_rsync(), "the README's commands target the GNU tools of Ubuntu")
class MediaRollbackRunbookTests(unittest.TestCase):
    """Run the media sync and media restore blocks of deploy/README.md, with local directories as the two machines."""

    FIRST = "20260101-0100"
    SECOND = "20260102-0100"

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.media = directory / "server" / "media_files"
        self.backups = directory / "server" / "backups"
        self.other_machine = directory / "other-machine"
        self.rebuilt = directory / "rebuilt-server"
        self.media.mkdir(parents=True)
        self.other_machine.mkdir()
        self.rebuilt.mkdir()
        section = DEPLOY_README.read_text().split("#### Copy the media files\n")[1].split("\n#### ")[0]
        blocks = re.findall(r"^```bash\n(.*?)^```$", section, re.M | re.S)
        self.sync_block = next(block for block in blocks if "--backup-dir" in block)
        self.restore_block = next(block for block in blocks if "media-restore" in block)

    def write(self, name, content):
        path = self.media / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def back_up_media(self, generation):
        # "Copy everything off the server" creates the generation's directory on the other machine.
        (self.backups / generation).mkdir(parents=True)
        (self.other_machine / "cinematacms-upgrade" / generation).mkdir(parents=True)
        script = self.sync_block.replace("/home/cinemata/cinematacms/media_files", str(self.media))
        script = script.replace("<user>@<backup-host>:", f"{self.other_machine}/")
        result = subprocess.run(
            ["bash", "-c", script],
            env={**os.environ, "BACKUP": str(self.backups / generation)},
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "MEDIA SYNC OK")

    def restore_media(self, generation):
        # The block runs on the machine that gets the media and reads the other machine through rsync only.
        script = self.restore_block.replace("<generation>", generation)
        script = script.replace("<user>@<backup-host>:", f"{self.other_machine}/")
        return subprocess.run(["bash", "-c", script], cwd=self.rebuilt, capture_output=True, text=True)

    def restored_files(self):
        root = self.rebuilt / "media-restore"
        return {str(path.relative_to(root)): path.read_text() for path in root.rglob("*") if path.is_file()}

    def test_a_restore_holds_the_files_of_its_generation_and_no_later_upload(self):
        self.write("original/film.mp4", "first cut")
        self.write("original/name with spaces\nand a newline.vtt", "subtitles")
        self.back_up_media(self.FIRST)
        self.write("original/film.mp4", "the second, longer cut")
        self.write("original/later upload.mp4", "added after the first generation")
        self.write("hls/new/segment.ts", "added after the first generation")
        self.back_up_media(self.SECOND)

        result = self.restore_media(self.FIRST)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "MEDIA OK")
        self.assertEqual(
            self.restored_files(),
            {"original/film.mp4": "first cut", "original/name with spaces\nand a newline.vtt": "subtitles"},
        )

    def test_a_restore_without_the_list_of_media_files_stops(self):
        self.write("original/film.mp4", "first cut")
        self.back_up_media(self.FIRST)
        (self.other_machine / "cinematacms-upgrade" / self.FIRST / "media-files.list").unlink()

        result = self.restore_media(self.FIRST)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"STOP: no list of media files for {self.FIRST}", result.stdout)
        self.assertNotIn("MEDIA OK", result.stdout)
        self.assertFalse((self.rebuilt / "media-restore").exists())

    @unittest.skipIf(os.geteuid() == 0, "root reads a directory without read permission")
    def test_a_restore_that_cannot_list_the_replaced_files_stops(self):
        self.write("original/film.mp4", "first cut")
        self.back_up_media(self.FIRST)
        self.write("original/film.mp4", "the second, longer cut")
        self.back_up_media(self.SECOND)
        replaced = self.other_machine / "cinemata-media-replaced"
        replaced.chmod(0)
        self.addCleanup(replaced.chmod, 0o700)

        result = self.restore_media(self.FIRST)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("STOP: cannot list cinemata-media-replaced", result.stdout)
        self.assertNotIn("MEDIA OK", result.stdout)

    def test_a_restore_holds_the_files_of_its_generation_when_no_later_sync_replaced_any(self):
        self.write("original/film.mp4", "first cut")
        self.back_up_media(self.FIRST)

        result = self.restore_media(self.FIRST)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "MEDIA OK")
        self.assertEqual(self.restored_files(), {"original/film.mp4": "first cut"})

    def test_a_restore_that_lacks_a_listed_file_stops(self):
        self.write("original/film.mp4", "first cut")
        self.back_up_media(self.FIRST)
        (self.other_machine / "cinemata-media" / "original" / "film.mp4").unlink()

        result = self.restore_media(self.FIRST)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("original/film.mp4", result.stdout)
        self.assertNotIn("MEDIA OK", result.stdout)


def readme_section(heading):
    return DEPLOY_README.read_text().split(f"{heading}\n")[1].split("\n#### ")[0]


def readme_bash_blocks(section):
    return re.findall(r"^```bash\n(.*?)^```$", section, re.M | re.S)


class ApplicationDatabaseRunbookTests(unittest.TestCase):
    """The backup reads the application's database from app.env and keeps it for the restore test."""

    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app_env = self.directory / "app.env"
        blocks = readme_bash_blocks(readme_section("#### Dump the databases"))
        self.block = next(block for block in blocks if "APP_DB=" in block)
        restore_blocks = readme_bash_blocks(readme_section("#### Test the restore"))
        self.restore_setup = next(block for block in restore_blocks if "APP_DB=" in block)

    def run_backup_setup(self):
        script = self.block.replace("/var/backups", str(self.directory / "backups"))
        script = script.replace("/etc/cinematacms/app.env", str(self.app_env)).replace("sudo ", "")
        script += 'echo "APP_DB=$APP_DB BACKUP=$BACKUP"\n'
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        values = dict(item.split("=", 1) for item in result.stdout.splitlines()[-1].split())
        return values["APP_DB"], Path(values["BACKUP"])

    def test_the_database_named_in_app_env_is_the_application_database(self):
        self.app_env.write_text('DATABASE_PORT=5433\nDATABASE_NAME="cinemata_site"\n')

        app_db, backup = self.run_backup_setup()

        self.assertEqual(app_db, "cinemata_site")
        self.assertEqual((backup / "app-db.txt").read_text(), "cinemata_site\n")

    def test_quotes_inside_the_database_name_are_kept(self):
        # systemd's EnvironmentFile removes the surrounding quotes and keeps the ones inside.
        self.app_env.write_text('DATABASE_NAME="director\'s_cut"\n')

        app_db, _ = self.run_backup_setup()

        self.assertEqual(app_db, "director's_cut")

    def test_a_single_quoted_database_name_loses_its_quotes(self):
        self.app_env.write_text("DATABASE_NAME='cinemata_site'\n")

        app_db, _ = self.run_backup_setup()

        self.assertEqual(app_db, "cinemata_site")

    def test_an_app_env_that_cannot_be_read_stops_without_naming_a_database(self):
        script = self.block.replace("/var/backups", str(self.directory / "backups"))
        script = script.replace("/etc/cinematacms/app.env", str(self.app_env)).replace("sudo ", "")
        script += 'echo "APP_DB=[$APP_DB]"\n'

        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)

        self.assertIn(f"STOP: cannot read {self.app_env}", result.stdout)
        self.assertEqual(result.stdout.splitlines()[-1], "APP_DB=[]")
        self.assertEqual(list((self.directory / "backups").rglob("app-db.txt")), [])

    def test_without_a_database_name_the_application_default_is_used(self):
        # cms/settings.py falls back to mediacms when DATABASE_NAME is unset.
        self.app_env.write_text("DATABASE_PORT=5432\n")

        app_db, _ = self.run_backup_setup()

        self.assertEqual(app_db, "mediacms")

    def test_the_restore_test_reads_the_database_from_the_backup(self):
        self.app_env.write_text("DATABASE_NAME=cinemata_site\n")
        _, backup = self.run_backup_setup()
        lines = [line for line in self.restore_setup.splitlines() if line.startswith(("BACKUP=", "APP_DB="))]
        script = "\n".join(lines).replace("<backup directory>", str(backup)) + '\necho "$APP_DB"\n'

        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)

        self.assertEqual(result.stdout.strip(), "cinemata_site", result.stderr)


@unittest.skipUnless(has_gnu_find_and_rsync(), "the README's commands target the GNU tools of Ubuntu")
class CopyBackupRunbookTests(unittest.TestCase):
    """Run "Copy everything off the server" with a local directory as the other machine."""

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.backup = directory / "server" / "cinematacms-upgrade" / "20260101-0100"
        self.other_machine = directory / "other-machine"
        self.backup.mkdir(parents=True)
        self.other_machine.mkdir()
        for name, content in {
            "databases.txt": "mediacms\npostgres\n",
            "mediacms.dump": "dump",
            "files.tar.gz": "archive",
            "files.ok": "",
        }.items():
            (self.backup / name).write_text(content)
        (self.block,) = readme_bash_blocks(readme_section("#### Copy everything off the server"))

    def copy(self):
        script = self.block.replace("<user>@<backup-host>:", f"{self.other_machine}/")
        return subprocess.run(
            ["bash", "-c", script],
            env={**os.environ, "BACKUP": str(self.backup), "APP_DB": "mediacms"},
            capture_output=True,
            text=True,
        )

    def test_the_backup_arrives_whole_with_its_checksums(self):
        result = self.copy()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "COPY OK")
        copied = self.other_machine / "cinematacms-upgrade" / "20260101-0100"
        self.assertEqual((copied / "mediacms.dump").read_text(), "dump")
        check = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=copied, capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_a_copy_that_differs_on_the_other_machine_stops(self):
        self.assertEqual(self.copy().returncode, 0)
        # A later run finds a damaged copy: same size and time, other content.
        copied = self.other_machine / "cinematacms-upgrade" / "20260101-0100" / "mediacms.dump"
        stat = copied.stat()
        copied.write_text("DUMP")
        os.utime(copied, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        script = self.block.replace("<user>@<backup-host>:", f"{self.other_machine}/")
        script = re.sub(r"^rsync -a --relative .*$", "", script, flags=re.M)

        result = subprocess.run(
            ["bash", "-c", script],
            env={**os.environ, "BACKUP": str(self.backup), "APP_DB": "mediacms"},
            capture_output=True,
            text=True,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("STOP: these files differ on the other machine:", result.stdout)
        self.assertIn("mediacms.dump", result.stdout)
        self.assertNotIn("COPY OK", result.stdout)

    def test_a_backup_whose_archive_did_not_finish_is_not_copied(self):
        (self.backup / "files.ok").unlink()

        result = self.copy()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("STOP: the file archive did not finish", result.stdout)
        self.assertFalse((self.other_machine / "cinematacms-upgrade").exists())


def has_e2fsprogs():
    return all(shutil.which(tool) for tool in ("mkfs.ext4", "e2image", "e2fsck", "dumpe2fs", "blkid", "findmnt"))


@unittest.skipUnless(has_e2fsprogs() and has_gnu_find_and_rsync(), "needs e2fsprogs and the GNU tools of Ubuntu")
class FileSystemImageRunbookTests(unittest.TestCase):
    """Run "Image the file systems to a second disk" on file system images in place of devices."""

    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.directory / "root.fs"
        self.efi = self.directory / "efi.part"
        self.images = self.directory / "data-disk" / "images"
        self.bin = self.directory / "bin"
        self.bin.mkdir()
        subprocess.run(["truncate", "-s", "64M", str(self.root)], check=True)
        subprocess.run(
            ["mkfs.ext4", "-q", "-F", "-d", str(self.make_tree({"etc/os-release": "old"})), str(self.root)], check=True
        )
        self.efi.write_bytes(b"EFI" * 4096)
        section = readme_section("#### Image the file systems to a second disk")
        blocks = readme_bash_blocks(section)
        self.image_block = next(block for block in blocks if "IMAGES OK" in block)
        self.write_block = next(block for block in blocks if "WRITE OK" in block)

    def make_tree(self, files):
        tree = Path(tempfile.mkdtemp(dir=self.directory))
        for name, content in files.items():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_text(content)
        return tree

    def fake_mdadm(self, active, members):
        mdadm = self.bin / "mdadm"
        mdadm.write_text(f"#!/bin/sh\necho '   Raid Devices : {members}'\necho ' Active Devices : {active}'\n")
        mdadm.chmod(0o755)

    def run_block(self, block, **env):
        variables = {
            "HOP": "22.04-to-24.04",
            "IMAGES": str(self.images),
            "FILESYSTEMS": f"root:{self.root}",
            "EFI_PARTS": str(self.efi),
            **env,
        }
        return subprocess.run(
            ["bash", "-c", block],
            env={**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", **variables},
            capture_output=True,
            text=True,
        )

    def read_root(self, name):
        return subprocess.run(["debugfs", "-R", f"cat /{name}", str(self.root)], capture_output=True, text=True).stdout

    def test_a_written_back_image_returns_the_file_system_and_efi_partition_to_the_imaged_state(self):
        result = self.run_block(self.image_block)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("IMAGE OK: root", result.stdout)
        self.assertIn(f"IMAGE OK: efi-{self.efi.name}", result.stdout)
        image_dir = result.stdout.splitlines()[-1].removeprefix("IMAGES OK: ")
        # The hop replaces the file system and the boot loader.
        subprocess.run(
            ["mkfs.ext4", "-q", "-F", "-d", str(self.make_tree({"etc/os-release": "new"})), str(self.root)], check=True
        )
        self.efi.write_bytes(b"NEW" * 4096)

        result = self.run_block(self.write_block.replace("<directory from IMAGES OK>", image_dir))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1], "WRITE OK")
        self.assertEqual(self.read_root("etc/os-release"), "old")
        self.assertEqual(self.efi.read_bytes(), b"EFI" * 4096)

    def test_the_size_of_a_large_file_system_is_a_whole_number_of_bytes(self):
        # Older mawk releases, such as the one in Ubuntu 22.04, print large products in exponent form.
        (line,) = [line for line in self.image_block.splitlines() if line.startswith("fs_bytes()")]
        dumpe2fs = self.bin / "dumpe2fs"
        dumpe2fs.write_text(
            "#!/bin/sh\necho 'Block count:              244056320'\necho 'Block size:               4096'\n"
        )
        dumpe2fs.chmod(0o755)
        result = subprocess.run(
            ["bash", "-c", f"{line}\nfs_bytes /dev/fake"],
            env={**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.stdout.strip(), str(244056320 * 4096), result.stderr)

    def test_an_array_that_runs_on_fewer_than_all_its_disks_is_not_imaged(self):
        self.fake_mdadm(active=1, members=2)

        result = self.run_block(self.image_block)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"STOP: {self.root} runs on 1 of its 2 disks", result.stdout)
        self.assertFalse(self.images.exists())

    def test_a_device_without_an_ext_file_system_is_not_imaged(self):
        other = self.directory / "other.fs"
        other.write_bytes(bytes(1 << 20))

        result = self.run_block(self.image_block, FILESYSTEMS=f"root:{other}")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"STOP: {other} is not an ext2, ext3 or ext4 file system", result.stdout)

    def test_a_cut_efi_image_is_not_written_back(self):
        result = self.run_block(self.image_block)
        image_dir = Path(result.stdout.splitlines()[-1].removeprefix("IMAGES OK: "))
        efi_image = image_dir / f"efi-{self.efi.name}.img"
        efi_image.write_bytes(efi_image.read_bytes()[:100])
        self.efi.write_bytes(b"NEW" * 4096)
        root_before = self.root.read_bytes()

        result = self.run_block(self.write_block.replace("<directory from IMAGES OK>", str(image_dir)))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("STOP: an EFI image changed after it was taken", result.stdout)
        self.assertEqual(self.efi.read_bytes(), b"NEW" * 4096)
        self.assertEqual(self.root.read_bytes(), root_before)

    def test_a_damaged_image_is_not_written_back(self):
        result = self.run_block(self.image_block)
        image_dir = Path(result.stdout.splitlines()[-1].removeprefix("IMAGES OK: "))
        with open(image_dir / "root.img", "r+b") as image:
            image.seek(1024)
            image.write(bytes(1024))
        before = self.root.read_bytes()

        result = self.run_block(self.write_block.replace("<directory from IMAGES OK>", str(image_dir)))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("STOP: root.img does not pass e2fsck", result.stdout)
        self.assertEqual(self.root.read_bytes(), before)


class BrokerSwitchRunbookTests(unittest.TestCase):
    """Tie "Switch an existing server to a broker database of its own" in deploy/README.md to the worker units."""

    WORKER_UNITS = sorted((PROJECT_ROOT / "deploy").glob("celery_*.service"))

    def section(self):
        readme = DEPLOY_README.read_text()
        return readme.split("### Switch an existing server to a broker database of its own\n")[1].split("\n## ")[0]

    def consumed_queues(self):
        queues = [
            re.search(r'^Environment=CELERY_QUEUE="(\w+)"$', unit.read_text(), re.M) for unit in self.WORKER_UNITS
        ]
        return [queue.group(1) for queue in queues if queue]

    def deploy_restarted_units(self):
        return re.search(r"systemctl restart (mediacms [a-z_ ]+)\n", UPDATER.read_text()).group(1).split()

    def run_runbook_function(self, call, app_env_lines, new_broker=""):
        """Run a shell function of the runbook as root does, with the application of this checkout as www-data."""
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app_env = directory / "app.env"
        app_env.write_text(f"SECRET_KEY=test-key\n{app_env_lines}")
        systemd_run = directory / "systemd-run"
        systemd_run.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_SYSTEMD_RUN}" "$@"\n')
        systemd_run.chmod(0o755)
        definitions = "".join(re.findall(r"^\w+\(\) \{\n.*?^\}\n", self.section(), re.M | re.S))
        definitions = (
            definitions.replace("/etc/cinematacms/app.env", str(app_env))
            .replace("/home/cinemata/venv/bin", str(Path(sys.executable).parent))
            .replace("/home/cinemata/cinematacms", str(PROJECT_ROOT))
        )
        # The application opens logs/app.json.log when it starts.
        (PROJECT_ROOT / "logs").mkdir(exist_ok=True)
        result = subprocess.run(
            ["bash", "-c", f"{definitions}\n{call}"],
            # as_app runs the application in its checkout, wherever root's shell is.
            cwd=directory,
            env={"PATH": f"{directory}:{os.environ['PATH']}", "NEW_BROKER": new_broker},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return sorted(line for line in result.stdout.splitlines() if " holds " in line)

    def test_the_task_count_reads_every_list_of_every_broker_that_the_application_uses(self):
        # Kombu keeps the highest priority under the queue name, and each other step in a list of its own.
        queue_lists = [
            f"{queue}{RedisChannel.sep}{step}" if step else queue
            for queue in self.consumed_queues()
            for step in PRIORITY_STEPS
        ]
        tasks = dict.fromkeys(queue_lists, 1) | {"unacked": 2, "cached-page": 5}
        broker, reads, writes = (FakeRedisServer(self, {0: {}, 3: dict(tasks)}) for _ in range(3))
        every_task = len(queue_lists) + 2

        for name, settings, expected in (
            ("a broker URL", f"CELERY_BROKER_URL={broker.url(3)}", [broker]),
            (
                "a read URL",
                f"CELERY_BROKER_URL={broker.url(3)}\nCELERY_BROKER_READ_URL={reads.url('%33')}",
                [reads, broker],
            ),
            (
                "a write URL",
                f"CELERY_BROKER_URL={broker.url(3)}\nCELERY_BROKER_WRITE_URL={writes.url(3)}",
                [broker, writes],
            ),
        ):
            with self.subTest(name):
                counted = self.run_runbook_function("count_tasks", f"{settings}\n")

                self.assertEqual(
                    counted, sorted(f"{server.printed_url(3)} holds {every_task} tasks" for server in expected)
                )

    def test_the_task_count_reads_app_env_as_the_services_do(self):
        # systemd keeps the "&" in this value, where a shell would run the assignment before it in the background.
        broker = FakeRedisServer(self, {0: {}})
        writes = FakeRedisServer(self, {3: {"email_tasks": 1}})

        counted = self.run_runbook_function(
            "count_tasks",
            f"CELERY_BROKER_URL={broker.url(0)}\nCELERY_BROKER_WRITE_URL={writes.url(3)}?heartbeat=5&login_method=AMQPLAIN\n",
        )

        self.assertEqual(
            counted, sorted([f"{broker.printed_url(0)} holds 0 tasks", f"{writes.printed_url(3)} holds 1 tasks"])
        )

    def test_the_key_count_reads_the_database_that_the_application_connects_to(self):
        # Kombu reads %32 as database 2.
        redis = FakeRedisServer(self, {0: {"cached-page": 1}, 2: {}})

        counted = self.run_runbook_function("count_new_broker_keys", "", new_broker=redis.url("%32"))

        self.assertEqual(counted, [f"{redis.printed_url(2)} holds 0 keys"])

    def test_no_unit_sends_a_task_between_the_last_count_and_the_switch(self):
        section = self.section()
        switch = section.index('echo "CELERY_BROKER_URL=$NEW_BROKER" >> /etc/cinematacms/app.env')
        before, after = section[:switch], section[switch:]
        stops = list(re.finditer(r"^ +systemctl stop ([a-z_ ]+)$", before, re.M))
        warm_stop = re.search(r'^ +workers="([a-z_ ]+)"$', before, re.M)

        stopped = " ".join(stop.group(1) for stop in stops).split() + warm_stop.group(1).split()
        self.assertEqual(sorted(stopped), sorted(self.deploy_restarted_units()))
        self.assertRegex(before[max(stops[-1].end(), warm_stop.end()) :], r"\n +count_tasks\n")
        self.assertNotRegex(before, r"(?m)^ +systemctl (?:start|restart) ")
        self.assertRegex(after, r"(?m)^ +systemctl start ")

    def test_the_runbook_lets_each_worker_finish_the_task_it_runs(self):
        # A task can start after the last check, such as the media_init that an upload queues with a countdown.
        # The stop of a unit also signals the pool processes, which ends their tasks, and Restart= brings back a
        # worker that exits, so the runbook turns the restart off and sends SIGTERM to each Celery process alone.
        section = self.section()
        first_start = section.index("systemctl start ")
        workers = [unit for unit in self.WORKER_UNITS if "CELERY_QUEUE=" in unit.read_text()]

        warm_stop = re.search(r'^ +workers="([a-z_ ]+)"$', section, re.M)
        self.assertEqual(sorted(warm_stop.group(1).split()), sorted(unit.stem for unit in workers))
        restart_off = section.index(
            """printf '[Service]\\nRestart=no\\n' > "/run/systemd/system/$unit.service.d/broker-switch.conf\""""
        )
        restart_back = section.index(
            "rm -f /run/systemd/system/celery_{long,short,whisper,email}.service.d/broker-switch.conf"
        )
        self.assertLess(restart_off, restart_back)
        self.assertLess(restart_back, first_start)
        for unit in workers:
            with self.subTest(unit.name):
                text = unit.read_text()
                pid_file = re.search(r'^Environment=CELERYD_PID_FILE="(.+)"$', text, re.M).group(1)
                self.assertIn("--pidfile=${CELERYD_PID_FILE}", text)
                self.assertIn(f'pid="$(cat "{pid_file.replace("%n", "$unit.service")}")"', section)
                self.assertNotRegex(section, rf"(?m)^ +systemctl (?:stop|kill) [a-z_ ]*\b{unit.stem}\b")

    def test_the_runbook_signals_a_worker_only_once_no_worker_consumes_a_queue_or_holds_a_task(self):
        # A worker that shuts down stops the ffmpeg of the task that it runs (files.tasks.worker_shutdown_handler),
        # and a transcription then ends without a retry. So every worker stops consuming first, and the SIGTERM
        # follows a bounded wait that passes only when each worker consumes no queue and holds no task.
        section = self.section()
        workers = [unit for unit in self.WORKER_UNITS if "CELERY_QUEUE=" in unit.read_text()]
        nodes = sorted(re.search(r" -n (\w+)@%H ", unit.read_text()).group(1) for unit in workers)

        restart_off = section.index("Restart=no")
        cancel = re.search(
            r'^ +for queue in ([a-z_ ]+); do\n +as_app celery -A cms control --timeout 10 cancel_consumer "\$queue"\n',
            section,
            re.M,
        )
        self.assertEqual(sorted(cancel.group(1).split()), sorted(self.consumed_queues()))
        wait = re.search(
            r'^ +deadline=\$\(\(SECONDS \+ [0-9 *]+\)\)\n +until worker_tasks; do\n +\[ "\$SECONDS" -lt "\$deadline" \]'
            r" \|\| break\n +sleep \d+\n +done\n +count_tasks\n +worker_tasks\n",
            section,
            re.M,
        )
        signal = section.index('kill -TERM "$pid"')
        self.assertLess(restart_off, cancel.start())
        self.assertLess(cancel.end(), wait.start())
        self.assertLess(wait.end(), signal)
        self.assertRegex(section[signal:], r"\n +count_tasks\n")

        definition = re.search(r"^worker_tasks\(\) \{\n.*?^\}\n", section, re.M | re.S).group(0)
        # A held task moves from scheduled to reserved to active. Asked in that order, a task that moves between
        # two questions still shows in a later answer. Asked the other way, it can show in none.
        asked_in_order = [definition.index(f"inspect.{reply}()") for reply in ("scheduled", "reserved", "active")]
        self.assertEqual(asked_in_order, sorted(asked_in_order))
        self.assertLess(definition.index("inspect.active_queues()"), asked_in_order[0])
        asked = re.search(r"for worker in \(([^)]*)\):", definition).group(1)
        self.assertEqual(sorted(re.findall(r'"(\w+)"', asked)), nodes)

        # A task that ends after the cancel can queue another one, which only its own worker may take.
        resume = re.search(
            r"^ +for worker in ([a-z ]+); do\n"
            r' +as_app celery -A cms control --timeout 10 add_consumer "\$\{worker\}_tasks" -d "\$worker@\$\(hostname\)"\n',
            section,
            re.M,
        )
        self.assertEqual(sorted(resume.group(1).split()), nodes)
        for unit in workers:
            with self.subTest(unit.name):
                node = re.search(r" -n (\w+)@%H ", unit.read_text()).group(1)
                self.assertIn(f'Environment=CELERY_QUEUE="{node}_tasks"', unit.read_text())

    def test_the_runbook_lets_task_sending_commands_end_before_the_drain(self):
        # A management command such as backfill_video_sprites keeps sending tasks to the old broker
        # after every worker has stopped, so the runbook checks that none runs before step 1.
        section = self.section()
        self.assertLess(section.index("pgrep -af 'manage\\.py'"), section.index("1. Turn maintenance mode on"))

    def test_the_runbook_waits_for_every_worker(self):
        workers = [re.search(r" -n (\w+)@%H ", unit.read_text()) for unit in self.WORKER_UNITS]
        workers = [worker.group(1) for worker in workers if worker]

        self.assertEqual(len(workers), len(self.consumed_queues()))
        for worker in workers:
            self.assertIn(f"`{worker}@`", self.section())

    def test_the_runbook_starts_every_unit_that_a_deploy_restarts(self):
        started = re.findall(r"^ +systemctl (?:start|restart) ([a-z_ ]+)$", self.section(), re.M)

        self.assertEqual(sorted(" ".join(started).split()), sorted(self.deploy_restarted_units()))


class NodeInstallerTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.link_dir = self.root / "usr-local-bin"
        self.link_dir.mkdir()
        self.fake_bin = self.root / "bin"
        self.fake_bin.mkdir()
        self.write_executable(self.fake_bin / "id", "#!/bin/sh\necho 0\n")
        self.write_executable(self.fake_bin / "apt-get", "#!/bin/sh\nexit 0\n")
        self.write_executable(self.fake_bin / "curl", FAKE_CURL)
        self.nvm_installer = self.root / "nvm-installer.sh"
        self.nvm_installer.write_text(FAKE_NVM_INSTALLER)
        self.new_bin = self.home / ".nvm" / "versions" / "node" / "v26.1.0" / "bin"
        self.command_log = self.root / "commands.log"

    def write_executable(self, path, content):
        path.write_text(content)
        path.chmod(0o755)

    def run_node_installer(self, *arguments, **changes):
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(self.home),
                "PATH": f"{self.fake_bin}:{env['PATH']}",
                "NODE_LINK_DIR": str(self.link_dir),
                "NVM_INSTALL_TMP": str(self.root / "nvm-install.sh"),
                "FAKE_NVM_INSTALLER": str(self.nvm_installer),
                "FAKE_COMMAND_LOG": str(self.command_log),
                "FAKE_PYTHON": sys.executable,
                **changes,
            }
        )
        return subprocess.run(
            ["bash", str(NODE_INSTALLER), *arguments],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def package_file(self, package_manager):
        path = self.root / "package.json"
        path.write_text(json.dumps({"packageManager": package_manager}))
        return str(path)

    def test_rerun_moves_existing_links_to_the_new_release_line(self):
        old_bin = self.root / "old-node" / "bin"
        old_bin.mkdir(parents=True)
        for tool in ("node", "npm", "npx", "pnpm"):
            self.write_executable(old_bin / tool, "#!/bin/sh\necho v22.0.0\n")
            (self.link_dir / tool).symlink_to(old_bin / tool)

        result = self.run_node_installer()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for tool in ("node", "npm", "npx", "pnpm"):
            self.assertEqual((self.link_dir / tool).resolve(), (self.new_bin / tool).resolve())
        self.assertIn("Node.js version: v26.1.0", result.stdout)

    def test_the_pnpm_version_comes_from_the_frontend_package(self):
        pinned = json.loads((PROJECT_ROOT / "frontend" / "package.json").read_text())["packageManager"]

        result = self.run_node_installer()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.command_log.read_text().splitlines(), [f"npm install --global {pinned}"])
        self.assertIn(f"pnpm version: {pinned.removeprefix('pnpm@')}", result.stdout)

    def test_another_pnpm_version_than_the_pinned_one_fails_the_installation(self):
        result = self.run_node_installer(self.package_file("pnpm@12.1.0"), FAKE_PNPM_VERSION="11.0.0")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("is 11.0.0, expected 12.1.0", result.stdout)

    def test_the_version_check_ignores_the_integrity_suffix(self):
        result = self.run_node_installer(self.package_file("pnpm@12.1.0+sha512.deadbeef"))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            self.command_log.read_text().splitlines(), ["npm install --global pnpm@12.1.0+sha512.deadbeef"]
        )

    def test_a_package_file_of_an_npm_release_is_rejected(self):
        result = self.run_node_installer(self.package_file("npm@11.20.0"))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected pnpm as packageManager", result.stdout)
        self.assertFalse((self.link_dir / "node").exists())

    def test_a_missing_package_file_stops_before_any_installation(self):
        self.write_executable(self.fake_bin / "apt-get", '#!/bin/sh\necho apt-get >> "$FAKE_COMMAND_LOG"\n')

        result = self.run_node_installer(str(self.root / "missing.json"))

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing.json not found", result.stdout)
        self.assertFalse(self.command_log.exists())

    def test_second_run_keeps_the_links_on_the_new_release_line(self):
        first = self.run_node_installer()
        second = self.run_node_installer()

        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual((self.link_dir / "node").resolve(), (self.new_bin / "node").resolve())


class PostgresqlUpgradeScriptTests(unittest.TestCase):
    CLUSTER_14 = "14 main 5432 online postgres /var/lib/postgresql/14/main /var/log/postgresql/postgresql-14-main.log"

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = Path(self.temp_dir.name)
        fake_bin = root / "bin"
        fake_bin.mkdir()
        self.command_log = root / "commands.log"
        self.command_log.touch()
        commands = {
            "id": "printf '0\\n'",
            "pg_lsclusters": 'printf "%s\\n" "$FAKE_CLUSTERS"',
            "runuser": 'case "$*" in *pg_stat_activity*) [ -z "$FAKE_CLIENTS" ] || printf "%s\\n" "$FAKE_CLIENTS" ;; esac',
            "pg_upgradecluster": "exit 0",
            "pg_createcluster": "exit 1",
            "apt-get": 'printf "apt-get-env %s %s\\n" "${DEBIAN_FRONTEND:-unset}" "${UCF_FORCE_CONFFOLD:-unset}" >> "$FAKE_COMMAND_LOG"',
            "curl": 'while [ "$#" -gt 0 ]; do [ "$1" = "-o" ] && printf key > "$2"; shift; done',
            "gpg": f'printf "pub:-:4096:1:0:0:::-:::scSC::::::23::0:\\nfpr:::::::::{PGDG_FINGERPRINT}:\\n"',
        }
        for name, result in commands.items():
            command = fake_bin / name
            command.write_text(f'#!/bin/sh\nprintf "%s\\n" "{name} $*" >> "$FAKE_COMMAND_LOG"\n{result}\n')
            command.chmod(command.stat().st_mode | stat.S_IXUSR)
        self.env = os.environ.copy()
        self.createcluster_conf = root / "createcluster.conf"
        self.createcluster_conf.write_text("#create_main_cluster = true\n")
        os_release = root / "os-release"
        os_release.write_text('ID=ubuntu\nVERSION_ID="22.04"\nVERSION_CODENAME=jammy\n')
        self.env.pop("DEBIAN_FRONTEND", None)
        self.env.pop("UCF_FORCE_CONFFOLD", None)
        self.env.update(
            {
                "CINEMATA_CREATECLUSTER_CONF": str(self.createcluster_conf),
                "CINEMATA_OS_RELEASE_FILE": str(os_release),
                "CINEMATA_PGDG_KEYRING": str(root / "pgdg" / "apt.postgresql.org.asc"),
                "CINEMATA_PGDG_SOURCES_LIST": str(root / "pgdg.list"),
                "FAKE_COMMAND_LOG": str(self.command_log),
                "FAKE_CLUSTERS": self.CLUSTER_14,
                "FAKE_CLIENTS": "",
                "PATH": f"{fake_bin}:{self.env['PATH']}",
            }
        )

    def run_upgrade_script(self, command, **env_updates):
        return subprocess.run(
            ["bash", str(POSTGRESQL_UPGRADE_SCRIPT), command],
            cwd=PROJECT_ROOT,
            env=self.env | env_updates,
            text=True,
            capture_output=True,
            check=False,
        )

    def commands_run(self):
        return [line.split()[0] for line in self.command_log.read_text().splitlines()]

    def test_upgrade_refuses_while_a_database_client_is_connected(self):
        result = self.run_upgrade_script("upgrade", FAKE_CLIENTS="mediacms uwsgi local")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("still connected:\nmediacms uwsgi local", result.stderr)
        self.assertNotIn("pg_upgradecluster", self.commands_run())

    def test_upgrade_refuses_when_more_than_one_cluster_could_be_upgraded(self):
        clusters = f"{self.CLUSTER_14}\n15 other 5433 online postgres /var/lib/postgresql/15/other /var/log/x.log"

        result = self.run_upgrade_script("upgrade", FAKE_CLUSTERS=clusters)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("more than one cluster could be upgraded", result.stderr)
        self.assertNotIn("pg_upgradecluster", self.commands_run())

    def test_upgrade_refuses_when_the_target_cluster_already_exists(self):
        clusters = f"{self.CLUSTER_14}\n18 main 5433 down postgres /var/lib/postgresql/18/main /var/log/x.log"

        result = self.run_upgrade_script("upgrade", FAKE_CLUSTERS=clusters)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cluster 18/main already exists", result.stderr)
        self.assertNotIn("pg_upgradecluster", self.commands_run())

    def test_prepare_installs_without_prompting_and_keeps_the_modified_createcluster_conf(self):
        # prepare edits createcluster.conf before apt upgrades postgresql-common,
        # whose ucf prompt would otherwise wait on a terminal forever.
        result = self.run_upgrade_script("prepare")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pg_createcluster", self.commands_run())
        apt_environments = [
            line for line in self.command_log.read_text().splitlines() if line.startswith("apt-get-env")
        ]
        self.assertEqual(apt_environments, ["apt-get-env noninteractive 1", "apt-get-env noninteractive 1"])
        self.assertIn("create_main_cluster = false", self.createcluster_conf.read_text())

    def test_prepare_refuses_before_installing_when_the_target_cluster_already_exists(self):
        clusters = f"{self.CLUSTER_14}\n18 main 5433 online postgres /var/lib/postgresql/18/main /var/log/x.log"

        result = self.run_upgrade_script("prepare", FAKE_CLUSTERS=clusters)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cluster 18/main already exists", result.stderr)
        self.assertNotIn("apt-get", self.commands_run())


class LocalObservabilityInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.fake_bin = Path(self.temp_dir.name) / "bin"
        self.command_log = Path(self.temp_dir.name) / "commands.log"
        self.fake_bin.mkdir()
        self._write_fake_command("prometheus", "exit 0")
        self._write_fake_command("otelcol-contrib", "exit 0")
        self._write_fake_command(
            "id",
            """
            if [ "$#" -eq 1 ] && [ "$1" = "-u" ]; then
                printf '0\\n'
                exit 0
            fi
            if [ "${FAKE_USER_EXISTS:-0}" = "1" ]; then
                printf '999\\n'
                exit 0
            fi
            exit 1
            """,
        )
        self._write_fake_command(
            "getent",
            """
            [ "${FAKE_GROUP_EXISTS:-0}" = "1" ]
            """,
        )
        self._write_fake_command("groupadd", "exit 0")
        self._write_fake_command("useradd", "exit 0")
        self._write_fake_command(
            "systemctl",
            """
            case "$1" in
                show)
                    if [ "${FAKE_MISSING_UNITS:-0}" = "1" ]; then
                        printf 'not-found\\n'
                    else
                        printf 'loaded\\n'
                    fi
                    ;;
                disable)
                    [ "${FAKE_DISABLE_FAIL_SERVICE:-}" != "$3" ]
                    ;;
                is-active)
                    [ "${FAKE_ACTIVE_SERVICE:-}" = "$3" ]
                    ;;
            esac
            """,
        )

    def _write_fake_command(self, name, body):
        command = self.fake_bin / name
        command.write_text(
            "#!/bin/sh\nprintf '%s\\n' \"" + name + ' $*" >> "$FAKE_COMMAND_LOG"\n' + textwrap.dedent(body).lstrip()
        )
        command.chmod(command.stat().st_mode | stat.S_IXUSR)

    def run_installer(self, *args, env_updates=None):
        env = os.environ.copy()
        env.update(
            {
                "FAKE_COMMAND_LOG": str(self.command_log),
                "PATH": f"{self.fake_bin}:{env['PATH']}",
            }
        )
        if env_updates:
            env.update(env_updates)
        return subprocess.run(
            ["bash", str(LOCAL_OBSERVABILITY_INSTALLER), *args],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_missing_group_is_created_before_the_service_user(self):
        result = self.run_installer("--no-service-changes")

        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.command_log.read_text().splitlines()
        groupadd = commands.index("groupadd --system otelcol-contrib")
        useradd = commands.index(
            "useradd --system --gid otelcol-contrib --home-dir /nonexistent --shell /usr/sbin/nologin otelcol-contrib"
        )
        self.assertLess(groupadd, useradd)

    def test_existing_service_shutdown_failure_aborts_installation(self):
        result = self.run_installer(
            env_updates={
                "FAKE_USER_EXISTS": "1",
                "FAKE_GROUP_EXISTS": "1",
                "FAKE_DISABLE_FAIL_SERVICE": "prometheus",
            }
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not stop package service prometheus", result.stderr)

    def test_service_that_remains_active_aborts_installation(self):
        result = self.run_installer(
            env_updates={
                "FAKE_USER_EXISTS": "1",
                "FAKE_GROUP_EXISTS": "1",
                "FAKE_ACTIVE_SERVICE": "prometheus",
            }
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("package service prometheus is still active", result.stderr)

    def test_missing_package_services_are_ignored(self):
        result = self.run_installer(
            env_updates={
                "FAKE_USER_EXISTS": "1",
                "FAKE_GROUP_EXISTS": "1",
                "FAKE_MISSING_UNITS": "1",
            }
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("systemctl disable", self.command_log.read_text())


def sed_is_gnu_sed():
    sed = shutil.which("sed")
    return bool(sed) and "GNU" in subprocess.run([sed, "--version"], capture_output=True, text=True).stdout


only_with_gnu_sed = unittest.skipUnless(sed_is_gnu_sed(), "the README's commands target the GNU sed of Ubuntu")


class ApplyReleaseConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.deploy_root = Path(self.temp_dir.name) / "root"
        self.fake_bin = Path(self.temp_dir.name) / "bin"
        self.command_log = Path(self.temp_dir.name) / "commands.log"
        self.observability_installer = Path(self.temp_dir.name) / "install-observability"
        self.fake_bin.mkdir()
        self.deploy_root.mkdir()
        # An existing install whose virtualenv is the home directory itself.
        legacy_python = self.deploy_root / "home/cinemata/bin/python"
        legacy_python.parent.mkdir(parents=True)
        legacy_python.write_text("#!/bin/sh\n")
        legacy_python.chmod(0o755)
        self._write_fake_command("systemctl")
        self._write_fake_command("chgrp")
        self._write_fake_command(
            "nginx",
            # Like nginx -T, print each file once under its own name. The installed main file is a stand-in.
            'if [ "$1" = -T ]; then cd "$CINEMATA_DEPLOY_ROOT"; echo "# configuration file /etc/nginx/nginx.conf:"; '
            'echo "http { ${FAKE_NGINX_HTTP:-} include conf.d/*.conf; include /etc/nginx/sites-enabled/*; }"; '
            "for file in etc/nginx/conf.d/*.conf etc/nginx/snippets/*.conf etc/nginx/sites-enabled/*; do "
            'echo "# configuration file /$file:"; cat "$file"; echo; done; fi; exit "${FAKE_NGINX_EXIT:-0}"',
        )
        self._write_fake_command("prometheus")
        self._write_fake_command("otelcol-contrib")
        self.observability_installer.write_text(
            textwrap.dedent(
                """\
                #!/bin/sh
                echo "install-observability" >> "$FAKE_COMMAND_LOG"
                for command in prometheus otelcol-contrib; do
                    printf '#!/bin/sh\\nexit 0\\n' > "$FAKE_BIN/$command"
                    chmod +x "$FAKE_BIN/$command"
                done
                """
            )
        )
        self.observability_installer.chmod(self.observability_installer.stat().st_mode | stat.S_IXUSR)

    def _write_fake_command(self, name, extra=""):
        path = self.fake_bin / name
        path.write_text(
            textwrap.dedent(
                f"""\
                #!/bin/sh
                echo "{name} $*" >> "$FAKE_COMMAND_LOG"
                {extra}
                """
            )
        )
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def run_updater(self, *args, nginx_exit="0", nginx_http=""):
        env = os.environ.copy()
        env.update(
            {
                "CINEMATA_DEPLOY_ROOT": str(self.deploy_root),
                "CINEMATA_SKIP_ROOT_CHECK": "1",
                "FAKE_COMMAND_LOG": str(self.command_log),
                "FAKE_NGINX_EXIT": nginx_exit,
                "FAKE_NGINX_HTTP": nginx_http,
                "FAKE_BIN": str(self.fake_bin),
                "PATH": f"{self.fake_bin}:{env['PATH']}",
                "CINEMATA_OBSERVABILITY_INSTALLER": str(self.observability_installer),
            }
        )
        return subprocess.run(
            ["bash", str(UPDATER), *args],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_fake_observability_installer_has_valid_shebang(self):
        self.assertTrue(self.observability_installer.read_bytes().startswith(b"#!/bin/sh\n"))

    def test_first_apply_persists_config_and_installs_managed_files(self):
        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "cloudflare",
            "--observability",
            "local",
            "--no-restart",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        config = (self.deploy_root / "etc/cinematacms/deployment.env").read_text()
        self.assertIn("CINEMATA_DOMAIN=video.example.org", config)
        self.assertIn("CINEMATA_PROXY=cloudflare", config)
        self.assertIn("CINEMATA_OBSERVABILITY=local", config)
        self.assertTrue((self.deploy_root / "etc/nginx/snippets/cinematacms-metrics.conf").is_file())
        observability_snippet = (self.deploy_root / "etc/nginx/snippets/cinematacms-metrics.conf").read_text()
        self.assertIn("location = /internal/observability/error-probe", observability_snippet)
        self.assertIn("limit_except POST", observability_snippet)
        self.assertIn("allow 127.0.0.1;", observability_snippet)
        self.assertIn("allow ::1;", observability_snippet)
        self.assertIn("deny all;", observability_snippet)
        self.assertTrue((self.deploy_root / "etc/nginx/conf.d/cinematacms-http.conf").is_file())
        self.assertTrue((self.deploy_root / "etc/nginx/conf.d/cloudflare_real_ip.conf").is_file())
        self.assertTrue((self.deploy_root / "etc/cinematacms/prometheus.yml").is_file())
        self.assertTrue((self.deploy_root / "etc/cinematacms/otelcol-contrib.yml").is_file())
        app_env_path = self.deploy_root / "etc/cinematacms/app.env"
        app_env = app_env_path.read_text()
        self.assertIn("OTEL_ENABLED=true", app_env)
        self.assertIn("FRONTEND_HOST=https://video.example.org", app_env)
        self.assertRegex(app_env, r"TELEMETRY_WORKER_ID=[0-9a-f-]{36}")
        self.assertRegex(app_env, r"TELEMETRY_WORKER_HMAC_KEY=[A-Za-z0-9_-]{40,}")
        self.assertRegex(app_env, r"EMAIL_RECIPIENT_HMAC_KEY=[A-Za-z0-9_-]{40,}")
        self.assertRegex(app_env, r"MEDIA_ACTION_IP_HMAC_KEY=[A-Za-z0-9_-]{40,}")
        self.assertFalse((self.deploy_root / "etc/cinematacms/observability.env").exists())
        for unit in (
            "mediacms",
            "cinematacms-ws",
            "celery_long",
            "celery_short",
            "celery_whisper",
            "celery_email",
            "celery_beat",
        ):
            unit_text = (self.deploy_root / f"etc/systemd/system/{unit}.service").read_text()
            self.assertIn("EnvironmentFile=/etc/cinematacms/app.env", unit_text)
        site = (self.deploy_root / "etc/nginx/sites-available/mediacms.io").read_text()
        self.assertIn("server_name video.example.org;", site)
        # Certbot refuses to create a lineage over an existing live directory.
        self.assertNotIn("/etc/letsencrypt/", site)
        self.assertIn("ssl_certificate  /etc/cinematacms/tls/placeholder-fullchain.pem;", site)
        self.assertIn("ssl_certificate_key  /etc/cinematacms/tls/placeholder-privkey.pem;", site)
        self.assertEqual(site.count("cinematacms-metrics.conf"), 2)
        self.assertEqual(site.count("cinematacms-rate-limits.conf"), 2)
        self.assertEqual(site.count("include /etc/nginx/snippets/cinematacms-websocket.conf;"), 2)
        self.assertTrue((self.deploy_root / "etc/nginx/snippets/cinematacms-rate-limits.conf").is_file())
        self.assertEqual(
            (self.deploy_root / "etc/nginx/snippets/cinematacms-websocket.conf").read_text(),
            (PROJECT_ROOT / "deploy/nginx/cinematacms-websocket.conf").read_text(),
        )
        self.assertEqual(
            (self.deploy_root / "etc/nginx/conf.d/cinematacms-ws-upstream.conf").read_text(),
            (PROJECT_ROOT / "deploy/nginx/cinematacms-ws-upstream.conf").read_text(),
        )
        logrotate = (self.deploy_root / "etc/logrotate.d/cinematacms-nginx").read_text()
        self.assertIn("/var/log/cinematacms/nginx/*.log", logrotate)
        log_dir = self.deploy_root / "var/log/cinematacms/nginx"
        self.assertEqual(stat.S_IMODE(log_dir.stat().st_mode), 0o750)
        # nginx workers run as www-data and must reopen the logs after rotation.
        self.assertIn(f"chgrp www-data {log_dir}", self.command_log.read_text())
        self.assertIn("ssl_ecdh_curve X25519:P-256:P-384;", site)
        self.assertIn("nginx -t", self.command_log.read_text())
        self.assertNotIn("systemctl enable --now", self.command_log.read_text())

    def test_managed_observability_enables_tracing_without_local_collector(self):
        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "managed",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        config = (self.deploy_root / "etc/cinematacms/deployment.env").read_text()
        app_env = (self.deploy_root / "etc/cinematacms/app.env").read_text()
        self.assertIn("CINEMATA_OBSERVABILITY=managed", config)
        self.assertIn("OTEL_ENABLED=true", app_env)
        commands = self.command_log.read_text()
        self.assertNotIn("install-observability", commands)
        self.assertIn(
            "systemctl disable --now cinematacms-prometheus cinematacms-otelcol",
            commands,
        )
        self.assertFalse((self.deploy_root / "etc/cinematacms/prometheus.yml").exists())
        self.assertFalse((self.deploy_root / "etc/cinematacms/otelcol-contrib.yml").exists())

    def install_full_stack_collector_unit(self):
        unit = self.deploy_root / "etc/systemd/system/cinematacms-otelcol.service"
        unit.parent.mkdir(parents=True, exist_ok=True)
        full_stack_unit = (PROJECT_ROOT / "deploy/observability/templates/cinematacms-otelcol.service").read_text()
        unit.write_text(full_stack_unit)
        return unit, full_stack_unit

    def test_managed_observability_keeps_the_full_stack_collector_unit(self):
        unit, full_stack_unit = self.install_full_stack_collector_unit()

        for restart in ([], ["--no-restart"]):
            with self.subTest(restart=restart):
                result = self.run_updater(
                    "--domain", "video.example.org", "--proxy", "none", "--observability", "managed", *restart
                )

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(unit.read_text(), full_stack_unit)

    def test_managed_observability_leaves_the_full_stack_collector_running(self):
        self.install_full_stack_collector_unit()

        result = self.run_updater("--domain", "video.example.org", "--proxy", "none", "--observability", "managed")

        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.command_log.read_text().splitlines()
        self.assertIn("systemctl disable --now cinematacms-prometheus", commands)
        self.assertFalse([command for command in commands if "cinematacms-otelcol" in command], commands)

    def test_apply_restarts_active_application_services(self):
        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.command_log.read_text().splitlines()
        application_services = (
            "mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat"
        )
        self.assertIn(f"systemctl enable {application_services}", commands)
        # cinematacms-ws is PartOf mediacms, so the restart of mediacms restarts it.
        self.assertIn(
            "systemctl restart mediacms celery_long celery_short celery_whisper celery_email celery_beat", commands
        )
        self.assertNotIn(f"systemctl enable --now {application_services}", commands)

    def test_application_service_restart_failure_aborts_apply(self):
        self._write_fake_command(
            "systemctl",
            """
            if [ "$1" = "restart" ]; then
                exit 23
            fi
            """,
        )

        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
        )

        self.assertNotEqual(result.returncode, 0)
        commands = self.command_log.read_text().splitlines()
        self.assertIn(
            "systemctl restart mediacms celery_long celery_short celery_whisper celery_email celery_beat",
            commands,
        )
        self.assertNotIn("systemctl reload-or-restart nginx", commands)

    def test_no_restart_performs_no_service_lifecycle_actions(self):
        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        lifecycle_actions = {"enable", "disable", "start", "stop", "restart", "reload-or-restart"}
        systemctl_commands = (
            command.split()[1]
            for command in self.command_log.read_text().splitlines()
            if command.startswith("systemctl ")
        )
        self.assertTrue(lifecycle_actions.isdisjoint(systemctl_commands))

    WEB_WORKERS = "CINEMATA_WEB_WORKERS"
    CELERY_POOL_SIZES = {
        "long": "CINEMATA_CELERY_LONG_CONCURRENCY",
        "short": "CINEMATA_CELERY_SHORT_CONCURRENCY",
        "email": "CINEMATA_CELERY_EMAIL_CONCURRENCY",
        "whisper": "CINEMATA_CELERY_WHISPER_CONCURRENCY",
    }

    def celery_worker_arguments(self, pool, overrides, units=PROJECT_ROOT / "deploy"):
        """Run the start command of a Celery unit and return what Celery receives.

        systemd applies the Environment= lines of a unit first and the values of
        its EnvironmentFile= over them. The overrides stand for those values.
        """
        unit = (units / f"celery_{pool}.service").read_text()
        environment = dict(re.findall(r'^Environment=(\w+)="?([^"\n]*)"?$', unit, re.MULTILINE))
        start_command = re.search(r"^ExecStart=/bin/sh -c '(.*)'$", unit, re.MULTILINE).group(1)
        recorder = Path(self.temp_dir.name) / "celery"
        recorder.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$0.arguments"\n')
        recorder.chmod(recorder.stat().st_mode | stat.S_IXUSR)
        subprocess.run(
            ["/bin/sh", "-c", start_command],
            env={**environment, **overrides, "CELERY_BIN": str(recorder)},
            check=True,
        )
        return Path(f"{recorder}.arguments").read_text().splitlines()

    def celery_pool_size(self, pool, overrides, **unit_source):
        sizes = [
            argument.removeprefix("--concurrency=")
            for argument in self.celery_worker_arguments(pool, overrides, **unit_source)
            if argument.startswith("--concurrency=")
        ]
        # Celery keeps the last value of an option that is given twice.
        return sizes[-1]

    def web_workers(self, environment):
        """Ask gunicorn for the worker count that deploy/gunicorn.conf.py gives it."""
        return gunicorn_settings(environment)["workers"]

    def render_app_env(self, existing):
        output = Path(self.temp_dir.name) / "app.env"
        output.write_text(existing)
        result = subprocess.run(
            [
                sys.executable,
                str(APP_ENV_RENDERER),
                "--output",
                str(output),
                "--domain",
                "video.example.org",
                "--otel-enabled",
                "false",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return result, output.read_text()

    def test_an_update_leaves_the_broker_of_a_running_server_where_it_is(self):
        # An update that named another broker would leave the queued tasks behind in the old one.
        app_env = self.deploy_root / "etc/cinematacms/app.env"
        app_env.parent.mkdir(parents=True, exist_ok=True)
        cache = "REDIS_LOCATION=redis://127.0.0.1:6379/1\n"
        for name, broker in (("without a broker setting", ""), ("with one", "CELERY_BROKER_URL=redis://q.example/5\n")):
            with self.subTest(name), mock.patch.dict(os.environ, ENVIRONMENT_WITHOUT_APPLICATION_SETTINGS, clear=True):
                app_env.write_text(cache + broker)

                result = self.run_updater(
                    "--domain", "video.example.org", "--proxy", "none", "--observability", "none", "--no-restart"
                )

                self.assertEqual(result.returncode, 0, result.stderr)
                redis_settings = [line for line in app_env.read_text().splitlines(keepends=True) if "REDIS" in line]
                broker_settings = [line for line in app_env.read_text().splitlines(keepends=True) if "BROKER" in line]
                self.assertEqual(redis_settings, [cache])
                self.assertEqual("".join(broker_settings), broker)

    def test_app_env_drops_a_hand_set_sentry_release(self):
        result, app_env = self.render_app_env(
            "SENTRY_DSN=http://public@127.0.0.1:8001/1\nSENTRY_RELEASE=cinematacms@v0.0.1\n"
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SENTRY_DSN=http://public@127.0.0.1:8001/1", app_env)
        self.assertNotIn("SENTRY_RELEASE", app_env)

    def test_celery_pools_keep_their_sizes_and_options_without_an_override(self):
        released = {
            "long": ("4", ["-Ofair", "--prefetch-multiplier=1"]),
            "short": ("10", ["--soft-time-limit=300"]),
            "email": ("4", ["--prefetch-multiplier=1"]),
            "whisper": ("1", ["-Ofair", "--prefetch-multiplier=1"]),
        }
        for pool, (size, options) in released.items():
            with self.subTest(pool=pool):
                arguments = self.celery_worker_arguments(pool, {})

                self.assertEqual(
                    [argument for argument in arguments if argument.startswith("--concurrency")],
                    [f"--concurrency={size}"],
                )
                self.assertLessEqual(set(options), set(arguments))
                self.assertEqual(arguments[-2:], ["-Q", f"{pool}_tasks"])

    def test_app_env_sets_the_size_of_each_celery_pool(self):
        for pool, key in self.CELERY_POOL_SIZES.items():
            with self.subTest(pool=pool):
                self.assertEqual(self.celery_pool_size(pool, {key: "3"}), "3")

    def test_drop_in_that_sets_celeryd_opts_still_sets_the_pool_size(self):
        drop_in = {"CELERYD_OPTS": "-Ofair --prefetch-multiplier=1 --concurrency=2"}

        self.assertEqual(self.celery_pool_size("long", drop_in), "2")

    def test_web_keeps_eight_workers_without_an_override(self):
        self.assertEqual(self.web_workers({}), "8")

    def test_app_env_sets_the_web_worker_count(self):
        self.assertEqual(self.web_workers({self.WEB_WORKERS: "4"}), "4")

    def test_small_host_process_budget_survives_a_second_apply(self):
        first = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        budget = {self.WEB_WORKERS: "4", **dict.fromkeys(self.CELERY_POOL_SIZES.values(), "1")}
        budget[self.CELERY_POOL_SIZES["short"]] = "2"
        app_env_path = self.deploy_root / "etc/cinematacms/app.env"
        app_env_path.write_text(app_env_path.read_text() + "".join(f"{key}={value}\n" for key, value in budget.items()))
        web_allocator = "[Service]\nEnvironment=MALLOC_MMAP_THRESHOLD_=131072\n"
        drop_in = self.deploy_root / "etc/systemd/system/mediacms.service.d/allocator.conf"
        drop_in.parent.mkdir()
        drop_in.write_text(web_allocator)

        second = self.run_updater()

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(drop_in.read_text(), web_allocator)
        app_env = dict(line.split("=", 1) for line in app_env_path.read_text().splitlines())
        self.assertEqual(self.web_workers({self.WEB_WORKERS: app_env[self.WEB_WORKERS]}), "4")
        installed_units = {"units": self.deploy_root / "etc/systemd/system"}
        self.assertEqual(
            {pool: self.celery_pool_size(pool, app_env, **installed_units) for pool in self.CELERY_POOL_SIZES},
            {"long": "1", "short": "2", "email": "1", "whisper": "1"},
        )

    def test_invalid_process_count_stops_the_apply_before_any_restart(self):
        first = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        app_env_path = self.deploy_root / "etc/cinematacms/app.env"
        app_env_path.write_text(app_env_path.read_text() + f"{self.WEB_WORKERS}=\n")

        second = self.run_updater()

        self.assertNotEqual(second.returncode, 0)
        self.assertIn(self.WEB_WORKERS, second.stderr)
        self.assertNotIn("systemctl restart", self.command_log.read_text())

    def test_renderer_rejects_a_process_count_that_is_not_a_positive_integer(self):
        for value in ("", "0", "-1", "1.5", "four", "4 # web", "4 4", '"4'):
            with self.subTest(value=value):
                existing = f"{self.WEB_WORKERS}={value}\n"

                result, app_env = self.render_app_env(existing)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(self.WEB_WORKERS, result.stderr)
                self.assertEqual(app_env, existing)

    def test_renderer_checks_every_process_count(self):
        for key in (self.WEB_WORKERS, *self.CELERY_POOL_SIZES.values()):
            with self.subTest(key=key):
                result, _ = self.render_app_env(f"{key}=0\n")

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)

    def test_renderer_accepts_a_plain_or_quoted_process_count(self):
        for value in ("1", "12", '"4"', "'4'"):
            with self.subTest(value=value):
                result, app_env = self.render_app_env(f"{self.WEB_WORKERS}={value}\n")

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"{self.WEB_WORKERS}={value}\n", app_env)

    def test_installed_mediacms_unit_uses_systemd_process_shutdown(self):
        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        unit = (self.deploy_root / "etc/systemd/system/mediacms.service").read_text()
        self.assertNotIn("ExecStop=", unit)
        self.assertNotIn("killall", unit)
        self.assertIn("KillMode=mixed", unit)
        stop_timeout = int(re.search(r"(?m)^TimeoutStopSec=(\d+)s$", unit).group(1))
        # Gunicorn must finish its graceful stop before systemd kills what is left.
        self.assertLess(int(gunicorn_settings({})["graceful_timeout"]), stop_timeout)

    def test_installed_mediacms_unit_queues_an_nginx_reload_once_gunicorn_listens(self):
        """The first deploy of gunicorn runs the previous release's restart_script.sh.

        That script restarts nginx only after every Celery unit, and not at all when the
        deploy fails after this unit is installed. The unit queues the reload and does
        not wait for it, so its start never depends on nginx's jobs.
        """
        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        unit = (self.deploy_root / "etc/systemd/system/mediacms.service").read_text()
        self.assertRegex(unit, r"(?m)^ExecStartPost=\+/bin/systemctl --no-block try-reload-or-restart nginx\.service$")
        self.assertNotRegex(unit, r"(?m)^ExecStartPre=.*nginx")

    def test_installed_celery_long_unit_sends_sigterm_only_to_celery(self):
        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        unit = (self.deploy_root / "etc/systemd/system/celery_long.service").read_text()
        # A shell left as the main process would take the SIGTERM and die, and
        # systemd would then SIGKILL the encodes before they can retry.
        self.assertRegex(unit, r"(?m)^ExecStart=/bin/sh -c 'exec \$\{CELERY_BIN\} ")
        self.assertIn("\nKillMode=mixed\n", unit)
        self.assertNotIn("ExecStop=", unit)

    def apply_without_restart(self):
        return self.run_updater(
            "--domain", "video.example.org", "--proxy", "none", "--observability", "none", "--no-restart"
        )

    def installed_programs(self):
        """The program each installed unit starts, as a path of the server."""
        programs = {}
        for unit in ("mediacms", "celery_long", "celery_short", "celery_whisper", "celery_email", "celery_beat"):
            text = (self.deploy_root / f"etc/systemd/system/{unit}.service").read_text()
            celery = re.search(r'(?m)^Environment=CELERY_BIN="([^"]+)"$', text)
            programs[unit] = celery[1] if celery else shlex.split(re.search(r"(?m)^ExecStart=(.*)$", text)[1])[0]
        return programs

    def test_apply_links_the_virtualenv_of_an_older_install_for_every_unit(self):
        legacy_bin = self.deploy_root / "home/cinemata/bin"
        for program in ("gunicorn", "celery"):
            (legacy_bin / program).write_text("#!/bin/sh\n")

        result = self.apply_without_restart()

        self.assertEqual(result.returncode, 0, result.stderr)
        link = self.deploy_root / "home/cinemata/venv"
        self.assertEqual(os.readlink(link), str(self.deploy_root / "home/cinemata"))
        for unit, program in self.installed_programs().items():
            with self.subTest(unit=unit):
                self.assertTrue(program.startswith("/home/cinemata/venv/bin/"), program)
                self.assertTrue((self.deploy_root / program.lstrip("/")).is_file(), program)

    def test_apply_keeps_the_virtualenv_that_the_link_names(self):
        venv = self.deploy_root / "home/cinemata/venvs/py3.14"
        (venv / "bin").mkdir(parents=True)
        link = self.deploy_root / "home/cinemata/venv"
        link.symlink_to(venv)

        result = self.apply_without_restart()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.readlink(link), str(venv))

    def test_apply_installs_no_unit_when_no_virtualenv_can_be_linked(self):
        (self.deploy_root / "home/cinemata/bin/python").unlink()

        result = self.apply_without_restart()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("holds no virtualenv", result.stderr)
        self.assertFalse((self.deploy_root / "home/cinemata/venv").exists())
        self.assertFalse((self.deploy_root / "etc/systemd/system/mediacms.service").exists())

    def test_uwsgi_ini_does_not_run_os_after_fork_hooks(self):
        """With py-call-osafterfork, uWSGI 2.0 workers abort on Python 3.13 and later (unbit/uwsgi#2710).

        The uWSGI unit of the last uWSGI release can still start uwsgi.ini on Python 3.14.
        """
        options = [
            line.split("=")[0].strip()
            for line in (PROJECT_ROOT / "uwsgi.ini").read_text().splitlines()
            if "=" in line and not line.lstrip().startswith((";", "#"))
        ]
        self.assertNotIn("py-call-osafterfork", options)

    def test_second_apply_reuses_saved_config_without_duplicate_nginx_include(self):
        first = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        app_env_path = self.deploy_root / "etc/cinematacms/app.env"
        original_app_env = app_env_path.read_text()
        app_env_path.write_text(original_app_env + "EMAIL_HOST=smtp.example.org\n")
        site_path = self.deploy_root / "etc/nginx/sites-available/mediacms.io"
        site_path.write_text(site_path.read_text() + "# retained Certbot configuration\n")

        second = self.run_updater("--no-restart")

        self.assertEqual(second.returncode, 0, second.stderr)
        site = site_path.read_text()
        self.assertEqual(site.count("cinematacms-metrics.conf"), 2)
        self.assertEqual(site.count("cinematacms-rate-limits.conf"), 2)
        self.assertEqual(site.count("cinematacms-websocket.conf"), 2)
        self.assertIn("# retained Certbot configuration", site)
        updated_app_env = app_env_path.read_text()
        self.assertIn("EMAIL_HOST=smtp.example.org", updated_app_env)
        for key in (
            "TELEMETRY_WORKER_ID",
            "TELEMETRY_WORKER_HMAC_KEY",
            "EMAIL_RECIPIENT_HMAC_KEY",
            "MEDIA_ACTION_IP_HMAC_KEY",
        ):
            original_value = next(line for line in original_app_env.splitlines() if line.startswith(f"{key}="))
            self.assertIn(original_value, updated_app_env)
        self.assertFalse((self.deploy_root / "etc/nginx/conf.d/cloudflare_real_ip.conf").exists())

    def test_apply_adds_the_websocket_location_to_each_server_of_an_earlier_site(self):
        site_path = self.apply_new_site()
        include = "    include /etc/nginx/snippets/cinematacms-websocket.conf;\n"
        site_path.write_text(site_path.read_text().replace(include, ""))

        second = self.run_updater("--no-restart")
        third = self.run_updater("--no-restart")

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(third.returncode, 0, third.stderr)
        site = site_path.read_text()
        self.assertEqual(site.count(include), 2)
        self.assertEqual(site.count(include + "    location / {"), 2)

    GUNICORN_PASS = (
        "        include /etc/nginx/snippets/cinematacms-proxy.conf;\n"
        "        proxy_read_timeout 900s;\n"
        "        proxy_send_timeout 300s;\n"
        "        proxy_request_buffering on;\n"
        f"        {APPLICATION_PASS}\n"
    )
    # The application locations of earlier releases, before and after they set an upload policy.
    UWSGI_PASSES = {
        "uwsgi without upload policy": (
            "        include /etc/nginx/sites-enabled/uwsgi_params;\n        uwsgi_pass 127.0.0.1:9000;\n"
        ),
        "uwsgi with upload policy": (
            "        include /etc/nginx/sites-enabled/uwsgi_params;\n"
            "        uwsgi_read_timeout 900s;\n"
            "        uwsgi_send_timeout 300s;\n"
            "        uwsgi_request_buffering on;\n"
            "        uwsgi_pass 127.0.0.1:9000;\n"
        ),
    }

    def apply_new_site(self):
        result = self.run_updater(
            "--domain", "video.example.org", "--proxy", "none", "--observability", "none", "--no-restart"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.deploy_root / "etc/nginx/sites-available/mediacms.io"

    def test_second_apply_moves_a_uwsgi_site_to_gunicorn_and_a_third_changes_nothing(self):
        site_path = self.apply_new_site()
        released_site = site_path.read_text()
        self.assertEqual(released_site.count(self.GUNICORN_PASS), 2)
        uwsgi_params = self.deploy_root / "etc/nginx/sites-enabled/uwsgi_params"

        for name, uwsgi_pass in self.UWSGI_PASSES.items():
            with self.subTest(name):
                site_path.write_text(
                    released_site.replace(self.GUNICORN_PASS, uwsgi_pass).replace(" cinematacms;", ";")
                )
                uwsgi_params.write_text("uwsgi_param  QUERY_STRING  $query_string;\n")

                converted = self.run_updater("--no-restart")

                self.assertEqual(converted.returncode, 0, converted.stderr)
                self.assertEqual(site_path.read_text(), released_site)
                self.assertFalse(uwsgi_params.exists())

                again = self.run_updater("--no-restart")

                self.assertEqual(again.returncode, 0, again.stderr)
                self.assertEqual(site_path.read_text(), released_site)

    def test_apply_sends_a_converted_uwsgi_site_to_the_address_gunicorn_listens_on(self):
        site_path = self.apply_new_site()
        uwsgi_site = site_path.read_text().replace(self.GUNICORN_PASS, self.UWSGI_PASSES["uwsgi with upload policy"])
        site_path.write_text(uwsgi_site)

        result = self.run_updater("--no-restart")

        self.assertEqual(result.returncode, 0, result.stderr)
        upstreams = nginx_upstreams(self.deploy_root / "etc/nginx/conf.d")
        targets = proxy_pass_targets(site_path.read_text())
        self.assertEqual(len(targets), 2)
        self.assertEqual({upstreams[target] for target in targets}, {gunicorn_bind()})

    def test_apply_drops_hand_set_body_limits_only_from_locations_that_pass_to_the_app(self):
        site_path = self.apply_new_site()
        released_site = site_path.read_text()
        static = "    location /static/ {\n"
        self.assertEqual(released_site.count("    location / {\n"), 2)
        self.assertEqual(released_site.count(static), 2)
        edited_site = (
            released_site.replace(
                "    location / {\n", "    location / {\n        client_max_body_size 100M; # upload limit\n"
            )
            .replace(static, static + "        client_max_body_size 1M;\n")
            .replace("    server_name ", "    client_max_body_size 50M;\n    server_name ")
        )
        site_path.write_text(edited_site)

        result = self.run_updater("--no-restart")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            site_path.read_text(),
            edited_site.replace(
                "    location / {\n        client_max_body_size 100M; # upload limit\n", "    location / {\n"
            ),
        )

    def test_apply_stops_at_a_uwsgi_pass_to_another_server_before_it_reloads_anything(self):
        site_path = self.apply_new_site()
        foreign_site = site_path.read_text().replace(
            "    location / {",
            "    location /legacy/ {\n        uwsgi_pass 127.0.0.1:9100;\n    }\n\n    location / {",
            1,
        )
        site_path.write_text(foreign_site)
        self.command_log.write_text("")

        result = self.run_updater("--no-restart")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("uWSGI server other than 127.0.0.1:9000", result.stderr)
        self.assertEqual(site_path.read_text(), foreign_site)
        self.assertNotIn("systemctl", self.command_log.read_text())

    def test_apply_writes_one_proxy_policy_for_a_hand_edited_location(self):
        site_path = self.apply_new_site()
        released_site = site_path.read_text()
        policy_after_pass = (
            "        include /etc/nginx/snippets/cinematacms-proxy.conf;\n"
            f"        {APPLICATION_PASS}\n"
            "        proxy_read_timeout 900s;\n"
            "        proxy_send_timeout 300s;\n"
            "        proxy_request_buffering on;\n"
        )
        comment = "        # uploads can take minutes\n\n"
        comment_in_policy = self.GUNICORN_PASS.replace(
            "        proxy_send_timeout", comment + "        proxy_send_timeout"
        )

        for name, edited_location, converted_location in (
            ("policy after the pass", policy_after_pass, self.GUNICORN_PASS),
            ("comment among the policy", comment_in_policy, comment + self.GUNICORN_PASS),
        ):
            with self.subTest(name):
                site_path.write_text(released_site.replace(self.GUNICORN_PASS, edited_location))
                converted_site = released_site.replace(self.GUNICORN_PASS, converted_location)

                for run in ("first", "second"):
                    result = self.run_updater("--no-restart")

                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(site_path.read_text(), converted_site, run)

    @only_with_gnu_sed
    def test_the_readme_rollback_restores_the_uwsgi_site_that_apply_converted(self):
        site_path = self.apply_new_site()
        uwsgi_site = site_path.read_text().replace(self.GUNICORN_PASS, self.UWSGI_PASSES["uwsgi with upload policy"])
        site_path.write_text(uwsgi_site)
        converted = self.run_updater("--no-restart")
        self.assertEqual(converted.returncode, 0, converted.stderr)
        installed_site = "/etc/nginx/sites-available/mediacms.io"
        site_rollback = re.search(
            rf"^sed -i \\\n(?:  .*\n)+?  {re.escape(installed_site)}$", DEPLOY_README.read_text(), re.MULTILINE
        ).group(0)

        subprocess.run(["bash", "-c", site_rollback.replace(installed_site, shlex.quote(str(site_path)))], check=True)

        self.assertEqual(site_path.read_text(), uwsgi_site)

    def test_the_readme_rollback_loads_the_runtime_environment_before_django_runs(self):
        # cms/settings.py reads SECRET_KEY from app.env. Without it collectstatic is unknown to manage.py.
        script = re.search(
            r"^Save the following script as `/root/rollback-to-uwsgi\.sh`.*?```bash\n(.*?)```",
            DEPLOY_README.read_text(),
            re.MULTILINE | re.DOTALL,
        ).group(1)

        loads_environment = script.index("set -a; source /etc/cinematacms/app.env; set +a")
        self.assertLess(loads_environment, script.index("install_python_requirements"))
        self.assertLess(loads_environment, script.index("roll_back_static_release"))

    def test_apply_renders_again_the_full_stack_files_that_reach_the_web_server(self):
        self.apply_new_site()
        full_stack = self.deploy_root / "etc/cinematacms-observability"
        full_stack.mkdir()
        (full_stack / "stack.env").write_text(
            "APP_METRICS_PORT=8123\nAPP_LOG_PATH=/srv/logs/app.json.log\nAPP_SERVICE_LOG_DIR=/srv/logs\n"
        )
        app_metrics = self.deploy_root / "etc/nginx/conf.d/cinematacms-app-metrics.conf"
        app_metrics.write_text(
            "server {\n    listen 127.0.0.1:8123;\n"
            "    location = /metrics {\n        include uwsgi_params;\n        uwsgi_pass 127.0.0.1:9000;\n    }\n}\n"
        )
        rotation = full_stack / "app-logs.logrotate"
        rotation.write_text('/srv/logs/*.log {\n  postrotate\n    touch "/srv/logs/.uwsgi-logreopen"\n  endscript\n}\n')

        result = self.run_updater("--no-restart")

        self.assertEqual(result.returncode, 0, result.stderr)
        listener = app_metrics.read_text()
        self.assertIn("listen 127.0.0.1:8123;", listener)
        self.assertEqual(listener.count(APPLICATION_PASS), 2)
        self.assertNotIn("uwsgi", listener)
        rendered_rotation = rotation.read_text()
        self.assertIn("/srv/logs/errorlog.txt", rendered_rotation)
        self.assertIn("systemctl show --property=MainPID --value mediacms.service", rendered_rotation)
        self.assertNotIn("uwsgi", rendered_rotation)

    def test_apply_writes_no_full_stack_file_where_that_stack_is_absent(self):
        self.apply_new_site()

        self.assertFalse((self.deploy_root / "etc/nginx/conf.d/cinematacms-app-metrics.conf").exists())
        self.assertFalse((self.deploy_root / "etc/cinematacms-observability").exists())

    def test_second_apply_upgrades_legacy_access_log_and_http_policy(self):
        site_path = self.apply_new_site()
        site_path.write_text(site_path.read_text().replace(" cinematacms;", ";"))

        second = self.run_updater("--no-restart")

        self.assertEqual(second.returncode, 0, second.stderr)
        site = site_path.read_text()
        self.assertEqual(site.count("access_log /var/log/cinematacms/nginx/mediacms.io.access.log cinematacms;"), 2)
        http_policy = (self.deploy_root / "etc/nginx/conf.d/cinematacms-http.conf").read_text()
        self.assertIn("client_body_timeout 300s;", http_policy)
        self.assertIn("log_format cinematacms", http_policy)

    def test_second_apply_replaces_legacy_access_log_format_without_dropping_options(self):
        first = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )
        self.assertEqual(first.returncode, 0, first.stderr)

        site_path = self.deploy_root / "etc/nginx/sites-available/mediacms.io"
        legacy_directive = (
            "access_log /var/log/nginx/mediacms.io.access.log combined buffer=32k gzip flush=5m if=$loggable;"
        )
        legacy_site = site_path.read_text().replace(
            "access_log /var/log/cinematacms/nginx/mediacms.io.access.log cinematacms;",
            legacy_directive,
        )
        self.assertEqual(legacy_site.count(legacy_directive), 2)
        site_path.write_text(legacy_site)

        second = self.run_updater("--no-restart")

        self.assertEqual(second.returncode, 0, second.stderr)
        migrated_directive = (
            "access_log /var/log/cinematacms/nginx/mediacms.io.access.log cinematacms "
            "buffer=32k gzip flush=5m if=$loggable;"
        )
        site = site_path.read_text()
        self.assertEqual(site.count(migrated_directive), 2)
        self.assertNotIn(legacy_directive, site)

    def test_second_apply_moves_legacy_site_logs_under_the_retention_policy(self):
        site_path = self.deploy_root / "etc/nginx/sites-available/mediacms.io"
        site_path.parent.mkdir(parents=True)
        site_path.write_text(
            "server {\n"
            "    access_log /var/log/nginx/mediacms.io.access.log;\n"
            "    error_log  /var/log/nginx/mediacms.io.error.log  warn;\n"
            "    location / { return 200; }\n"
            "}\n"
        )

        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        site = site_path.read_text()
        self.assertIn("access_log /var/log/cinematacms/nginx/mediacms.io.access.log cinematacms;", site)
        self.assertIn("error_log  /var/log/cinematacms/nginx/mediacms.io.error.log  warn;", site)
        self.assertNotIn("/var/log/nginx/mediacms.io.", site)
        self.assertEqual(site.count("include /etc/nginx/snippets/cinematacms-rate-limits.conf;"), 1)
        self.assertLess(site.index("cinematacms-rate-limits.conf"), site.index("location / {"))

    def test_a_release_stops_when_nginx_serves_media_files_without_the_application(self):
        site_path = self.apply_new_site()
        good_site = site_path.read_text()
        link = Path(self.temp_dir.name) / "films"
        link.symlink_to(PROJECT_ROOT / "media_files")
        for exposed in (
            "location /media { alias /home/cinemata/cinematacms/media_files; }",
            "location /media/original {\n  alias /home/cinemata/cinematacms/media_files/original;\n}",
            f"location /files/ {{ root {PROJECT_ROOT}; }}",
            'location ~ "^/m/(.*)$" { alias "/home/cinemata/cinematacms/media_files/$1"; }',
            "location /a/ { location /a/b/ { alias /home/cinemata/cinematacms/media_files/; } }",
            "location ~ ^/m(/.*)$ { alias /home/cinemata/cinematacms/media_files$1; }",
            f"location /s/ {{ alias {PROJECT_ROOT}/static_collected/../; }}",
            'set $m "/home/cinemata/cinematacms/media_files"; location /v/ { alias $m/; }',
            f"location /l/ {{ alias {link}/; }}",
            f"location ~ ^/l(/.*)$ {{ alias {link}$1; }}",
        ):
            with self.subTest(exposed=exposed):
                site = good_site.replace("    location /static/ {", f"    {exposed}\n    location /static/ {{", 1)
                self.assertNotEqual(site, good_site)
                site_path.write_text(site)
                result = self.run_updater("--no-restart")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("without `internal`", result.stderr)
                self.assertEqual(site_path.read_text(), site)

    def test_a_release_stops_when_nginx_sends_requests_to_the_internal_media_location(self):
        site_path = self.apply_new_site()
        rewrite = "    location /m/ { rewrite ^/m/(.*)$ /internal/media/$1 last; }\n    location /static/ {"
        site_path.write_text(site_path.read_text().replace("    location /static/ {", rewrite, 1))
        result = self.run_updater("--no-restart")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("sends requests to /internal/media", result.stderr)

    def test_the_media_check_covers_a_media_directory_on_another_disk(self):
        project = Path(self.temp_dir.name) / "project"
        disk = Path(self.temp_dir.name) / "disk"
        project.mkdir()
        disk.mkdir()
        (project / "media_files").symlink_to(disk)
        for served, exit_code in ((project, 1), (disk, 1), (project / "static", 0)):
            with self.subTest(served=served):
                result = subprocess.run(
                    [sys.executable, PROJECT_ROOT / "deploy/nginx-media-policy.py", "check", project / "media_files"],
                    input=f"# configuration file /etc/nginx/nginx.conf:\nhttp {{ server {{ root {served}; }} }}\n",
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, exit_code, result.stderr)

    def test_the_media_check_reads_each_included_file_where_nginx_does(self):
        site_path = self.apply_new_site()
        good_site = site_path.read_text()
        snippet = self.deploy_root / "etc/nginx/snippets/extra.conf"
        include = "include /etc/nginx/snippets/extra.conf;"
        in_static = good_site.replace("    location /static/ {", f"    location /static/ {{ {include}", 1)
        in_media = good_site.replace("        internal;", f"        internal; {include}", 1)
        media_alias = "        alias /home/cinemata/cinematacms/media_files/original/;\n"
        for site, text, error in (
            (in_static, "expires 1y;", None),
            (in_static, "internal;", None),
            (in_static, "alias /home/cinemata/cinematacms/media_files/;", "without `internal`"),
            (in_media, 'add_header Cache-Control "public";', "sets its own cache header"),
            (in_media.replace(media_alias, "", 1), media_alias, None),
        ):
            with self.subTest(text=text, media=site != in_static):
                snippet.write_text(text)
                if text.startswith("alias"):
                    site = site.replace("        alias /home/cinemata/cinematacms/static_collected/;\n", "", 1)
                site_path.write_text(site)
                result = self.run_updater("--no-restart")
                self.assertEqual(result.returncode, 1 if error else 0, result.stderr)
                self.assertIn(error or "", result.stderr)

    def test_a_release_stops_when_an_http_expiry_reaches_media_files(self):
        site_path = self.apply_new_site()
        result = self.run_updater("--no-restart", nginx_http="expires 30d;")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("sets its own cache header", result.stderr)

        site_path.write_text(site_path.read_text().replace("        internal;", "        internal; expires off;"))
        result = self.run_updater("--no-restart", nginx_http="expires 30d;")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(site_path.read_text().count("expires off;"), 4)

    def test_a_release_stops_when_nginx_labels_media_files_for_caches(self):
        site_path = self.apply_new_site()
        good_site = site_path.read_text()
        for old, new in (
            ("    gzip on;\n", "    gzip on;\n    expires 30d;\n"),
            ("        internal;\n", '        internal;\n        add_header Cache-Control "public";\n'),
            ("        internal;\n", "        internal;\n        if ($arg_a) { expires 1y; }\n"),
            ("        internal;\n", "        internal;\n        location ~ mp4$ { expires 1y; }\n"),
            (
                "        add_header X-Content-Type-Options nosniff;\n    }\n",
                '    }\n    add_header CDN-Cache-Control "public";\n',
            ),
        ):
            with self.subTest(new=new):
                site_path.write_text(good_site.replace(old, new, 1))
                result = self.run_updater("--no-restart")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("sets its own cache header", result.stderr)

    def test_a_release_removes_the_expiry_of_media_files_and_no_other(self):
        site_path = self.apply_new_site()
        good_site = site_path.read_text()
        static = "        alias /home/cinemata/cinematacms/static_collected/;\n"
        kept = good_site.replace(static, f"{static}        expires 1y;\n")
        site_path.write_text(kept.replace("        internal;\n", "        internal;\n        expires 1y;\n"))

        result = self.run_updater("--no-restart")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(site_path.read_text(), kept)
        self.assertEqual(kept.count("expires 1y;"), 2)

    def test_second_apply_updates_legacy_tls_curves(self):
        first = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )
        self.assertEqual(first.returncode, 0, first.stderr)

        site_path = self.deploy_root / "etc/nginx/sites-available/mediacms.io"
        site_path.write_text(
            site_path.read_text().replace(
                "ssl_ecdh_curve X25519:P-256:P-384;",
                "ssl_ecdh_curve secp521r1:secp384r1;",
            )
        )

        second = self.run_updater("--no-restart")

        self.assertEqual(second.returncode, 0, second.stderr)
        site = site_path.read_text()
        self.assertIn("ssl_ecdh_curve X25519:P-256:P-384;", site)
        self.assertNotIn("ssl_ecdh_curve secp521r1:secp384r1;", site)

    def test_apply_adds_tls_curves_to_each_https_server_block(self):
        site_path = self.deploy_root / "etc/nginx/sites-available/mediacms.io"
        site_path.parent.mkdir(parents=True)
        site_path.write_text(
            textwrap.dedent(
                """\
                server {
                    listen 443 ssl;
                    location / { return 200; }
                }
                server {
                    listen 443 ssl;
                    location / { return 200; }
                }
                """
            )
        )

        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            site_path.read_text().count("ssl_ecdh_curve X25519:P-256:P-384;"),
            2,
        )

    def test_first_apply_migrates_and_removes_legacy_observability_environment(self):
        legacy_path = self.deploy_root / "etc/cinematacms/observability.env"
        legacy_path.parent.mkdir(parents=True)
        legacy_path.write_text("OTEL_SERVICE_NAMESPACE=legacy-namespace\n")

        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "local",
            "--no-restart",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "OTEL_SERVICE_NAMESPACE=legacy-namespace",
            (self.deploy_root / "etc/cinematacms/app.env").read_text(),
        )
        self.assertFalse(legacy_path.exists())

    def test_legacy_python_settings_are_translated_to_supported_environment_keys(self):
        legacy = Path(self.temp_dir.name) / "local_settings.py"
        output = Path(self.temp_dir.name) / "app.env"
        legacy.write_text(
            "CORS_ALLOW_ALL_ORIGINS = False\n"
            "CORS_ALLOWED_ORIGINS = ['https://video.example.org']\n"
            "CACHES = {'default': {'LOCATION': 'redis://cache.example/4'}}\n"
            "DJANGO_ADMIN_URL = 'private-admin/'\n"
            "MAINTENANCE_MODE = True\n"
            "RECAPTCHA_PRIVATE_KEY = 'private-placeholder'\n"
            "SENTRY_DSN = 'http://public@127.0.0.1:8001/1'\n"
            "SENTRY_ENVIRONMENT = 'staging'\n"
            "SENTRY_RELEASE = 'cinematacms@test'\n"
            "SENTRY_SAMPLE_RATE = 1.0\n"
            "ERROR_TRACKING_DIAGNOSTICS_ENABLED = False\n"
            "ERROR_TRACKING_DIAGNOSTICS_TOKEN = 'diagnostic-placeholder'\n"
            "ERROR_TRACKING_DIAGNOSTICS_RATE_LIMIT = 50\n"
            "ERROR_TRACKING_DIAGNOSTICS_RATE_WINDOW_SECONDS = 3600\n"
            "SECURE_HSTS_SECONDS = 31536000\n"
            "UI_VARIANT_ALLOWED = ['legacy', 'revamp']\n"
            "UI_VARIANT_DEFAULT = 'legacy'\n"
            "UI_VARIANT_REVAMP_PAGES = []\n"
            "UPLOAD_MAX_SIZE = 123456\n"
            "WHISPER_MODEL = 'large-v3'\n"
            "WHISPER_CPP_DIR = '/opt/whisper'\n"
            "WHISPER_CPP_COMMAND = '/opt/whisper/whisper-cli'\n"
            "WHISPER_CPP_MODEL = '/opt/whisper/model.bin'\n"
        )

        env = os.environ.copy()
        for key in (
            "CORS_ALLOW_ALL_ORIGINS",
            "CORS_ALLOWED_ORIGINS",
            "DJANGO_ADMIN_URL",
            "MAINTENANCE_MODE",
            "RECAPTCHA_PRIVATE_KEY",
            "REDIS_LOCATION",
            "SECURE_HSTS_SECONDS",
            "UI_VARIANT_ALLOWED",
            "UPLOAD_MAX_SIZE",
            "WHISPER_CPP_COMMAND",
            "WHISPER_CPP_DIR",
            "WHISPER_CPP_MODEL",
            "WHISPER_MODEL",
            "WHISPER_MODEL_SIZE",
        ):
            env.pop(key, None)

        result = subprocess.run(
            [
                sys.executable,
                str(APP_ENV_RENDERER),
                "--output",
                str(output),
                "--domain",
                "video.example.org",
                "--otel-enabled",
                "false",
                "--legacy-local-settings",
                str(legacy),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        migrated = output.read_text()
        self.assertIn("CORS_ALLOW_ALL_ORIGINS=false", migrated)
        self.assertIn("CORS_ALLOWED_ORIGINS=https://video.example.org", migrated)
        self.assertIn("REDIS_LOCATION=redis://cache.example/4", migrated)
        self.assertIn("DJANGO_ADMIN_URL=private-admin/", migrated)
        self.assertIn("MAINTENANCE_MODE=true", migrated)
        self.assertIn("RECAPTCHA_PRIVATE_KEY=private-placeholder", migrated)
        self.assertIn("SENTRY_DSN=http://public@127.0.0.1:8001/1", migrated)
        self.assertIn("SENTRY_ENVIRONMENT=staging", migrated)
        self.assertNotIn("SENTRY_RELEASE", migrated)
        self.assertIn("SENTRY_SAMPLE_RATE=1.0", migrated)
        self.assertIn("ERROR_TRACKING_DIAGNOSTICS_ENABLED=false", migrated)
        self.assertIn("ERROR_TRACKING_DIAGNOSTICS_TOKEN=diagnostic-placeholder", migrated)
        self.assertIn("ERROR_TRACKING_DIAGNOSTICS_RATE_LIMIT=50", migrated)
        self.assertIn("ERROR_TRACKING_DIAGNOSTICS_RATE_WINDOW_SECONDS=3600", migrated)
        self.assertIn("SECURE_HSTS_SECONDS=31536000", migrated)
        self.assertNotIn("UI_VARIANT_ALLOWED=", migrated)
        self.assertNotIn("UI_VARIANT_DEFAULT=", migrated)
        self.assertNotIn("UI_VARIANT_REVAMP_PAGES=", migrated)
        self.assertIn("UPLOAD_MAX_SIZE=123456", migrated)
        self.assertIn("WHISPER_MODEL_SIZE=large-v3", migrated)
        self.assertIn("WHISPER_CPP_DIR=/opt/whisper", migrated)
        self.assertIn("WHISPER_CPP_COMMAND=/opt/whisper/whisper-cli", migrated)
        self.assertIn("WHISPER_CPP_MODEL=/opt/whisper/model.bin", migrated)

    def test_rendered_environment_loads_in_the_installer_shell(self):
        output = Path(self.temp_dir.name) / "app.env"
        render = subprocess.run(
            [
                sys.executable,
                str(APP_ENV_RENDERER),
                "--output",
                str(output),
                "--domain",
                "video.example.org",
                "--otel-enabled",
                "false",
            ],
            capture_output=True,
            text=True,
            check=False,
            # A fresh install has no runtime settings in its environment; the renderer would copy them.
            env={"PATH": os.environ["PATH"], "CINEMATACMS_APP_PORTAL_NAME": "Example Video"},
        )
        self.assertEqual(render.returncode, 0, render.stderr)

        loaded = subprocess.run(
            [
                "bash",
                "-c",
                'set -a; . "$1"; set +a; printf "%s\\n" "$PORTAL_NAME" "$SECRET_KEY" "$EMAIL_RECIPIENT_HMAC_KEY"',
                "load",
                str(output),
            ],
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": os.environ["PATH"]},
        )

        self.assertEqual(loaded.returncode, 0, loaded.stderr)
        portal_name, secret_key, email_key = loaded.stdout.splitlines()
        self.assertEqual(portal_name, "Example Video")
        self.assertGreaterEqual(len(secret_key), 40)
        self.assertGreaterEqual(len(email_key), 40)

    def test_unknown_legacy_setting_stops_migration_without_printing_its_value(self):
        legacy = Path(self.temp_dir.name) / "local_settings.py"
        output = Path(self.temp_dir.name) / "app.env"
        legacy.write_text("CLIENT_ONLY_SETTING = 'do-not-print-this-value'\n")

        result = subprocess.run(
            [
                sys.executable,
                str(APP_ENV_RENDERER),
                "--output",
                str(output),
                "--domain",
                "video.example.org",
                "--otel-enabled",
                "false",
                "--legacy-local-settings",
                str(legacy),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CLIENT_ONLY_SETTING", result.stderr)
        self.assertNotIn("do-not-print-this-value", result.stderr)
        self.assertFalse(output.exists())

    def test_destructured_unknown_legacy_setting_stops_migration(self):
        legacy = Path(self.temp_dir.name) / "local_settings.py"
        output = Path(self.temp_dir.name) / "app.env"
        legacy.write_text("DEBUG, CLIENT_ONLY_SETTING = False, 'private-value'\n")

        result = subprocess.run(
            [
                sys.executable,
                str(APP_ENV_RENDERER),
                "--output",
                str(output),
                "--domain",
                "video.example.org",
                "--otel-enabled",
                "false",
                "--legacy-local-settings",
                str(legacy),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CLIENT_ONLY_SETTING", result.stderr)
        self.assertNotIn("private-value", result.stderr)
        self.assertFalse(output.exists())

    def render_mp4hls_command(self, *, legacy_sdk, configured=""):
        """Render app.env from a checkout and return its MP4HLS_COMMAND and the command of the checkout's old SDK."""
        checkout = Path(self.temp_dir.name).resolve() / "mp4hls-checkout"
        renderer = checkout / "deploy" / "render-app-env.py"
        renderer.parent.mkdir(parents=True)
        shutil.copy(APP_ENV_RENDERER, renderer)
        legacy_command = checkout / "Bento4-SDK-1-6-0-632.x86_64-unknown-linux" / "bin" / "mp4hls"
        if legacy_sdk:
            legacy_command.parent.mkdir(parents=True)
            legacy_command.touch()
        output = checkout / "app.env"
        output.write_text(configured)

        result = subprocess.run(
            [
                sys.executable,
                str(renderer),
                "--output",
                str(output),
                "--domain",
                "video.example.org",
                "--otel-enabled",
                "false",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=ENVIRONMENT_WITHOUT_APPLICATION_SETTINGS,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        rendered = dict(line.split("=", 1) for line in output.read_text().splitlines())
        return rendered.get("MP4HLS_COMMAND"), str(legacy_command)

    def test_server_with_the_old_bento4_sdk_keeps_using_it(self):
        command, legacy_command = self.render_mp4hls_command(legacy_sdk=True)

        self.assertEqual(command, legacy_command)

    def test_server_without_the_old_bento4_sdk_uses_the_default_mp4hls_command(self):
        command, _ = self.render_mp4hls_command(legacy_sdk=False)

        self.assertIsNone(command)

    def test_configured_mp4hls_command_wins_over_the_old_bento4_sdk(self):
        command, _ = self.render_mp4hls_command(legacy_sdk=True, configured="MP4HLS_COMMAND=/usr/bin/mp4hls\n")

        self.assertEqual(command, "/usr/bin/mp4hls")

    def test_failed_nginx_validation_restores_existing_site(self):
        site_path = self.deploy_root / "etc/nginx/sites-available/mediacms.io"
        site_path.parent.mkdir(parents=True)
        original = "server {\n    location / { return 200; }\n}\n"
        site_path.write_text(original)

        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "cloudflare",
            "--observability",
            "none",
            "--no-restart",
            nginx_exit="1",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("nginx validation failed", result.stderr)
        self.assertEqual(site_path.read_text(), original)
        self.assertFalse((self.deploy_root / "etc/nginx/conf.d/cinematacms-http.conf").exists())

    def test_managed_file_write_failure_restores_previous_config(self):
        config_path = self.deploy_root / "etc/cinematacms/deployment.env"
        config_path.parent.mkdir(parents=True)
        original = (
            "CINEMATA_DOMAIN=video.example.org\n"
            "CINEMATA_PROXY=none\n"
            "CINEMATA_OBSERVABILITY=none\n"
            "# preserve this line\n"
        )
        config_path.write_text(original)
        self._write_fake_command("install", "exit 17")

        result = self.run_updater(
            "--proxy",
            "cloudflare",
            "--no-restart",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(config_path.read_text(), original)

    def test_local_mode_installs_missing_observability_binaries(self):
        (self.fake_bin / "prometheus").unlink()
        (self.fake_bin / "otelcol-contrib").unlink()

        result = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "local",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("install-observability", self.command_log.read_text())

    def test_saved_domain_cannot_change_through_release_updater(self):
        first = self.run_updater(
            "--domain",
            "video.example.org",
            "--proxy",
            "none",
            "--observability",
            "none",
            "--no-restart",
        )
        self.assertEqual(first.returncode, 0, first.stderr)

        second = self.run_updater(
            "--domain",
            "other.example.org",
            "--no-restart",
        )

        self.assertNotEqual(second.returncode, 0)
        self.assertIn("Certbot and nginx", second.stderr)


class PythonRuntimeMigrationTests(unittest.TestCase):
    RUNTIME_VENV = "/home/cinemata/venvs/py3.14"
    LEGACY_VENV = "/home/cinemata"
    REQUIREMENTS = "/home/cinemata/cinematacms/requirements.txt"
    # The files of each dbm backend: gnu writes one, ndbm adds .db, dumb .dat,
    # .dir and .bak, and sqlite3 (Python 3.13+) adds -shm and -wal.
    BEAT_SCHEDULE_FILES = tuple(
        f"home/cinemata/cinematacms/celerybeat-schedule{suffix}"
        for suffix in ("", ".db", ".dat", ".dir", ".bak", "-shm", "-wal")
    )

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        # readlink -f answers with the resolved path, which differs from a temporary path on macOS.
        self.deploy_root = Path(self.temp_dir.name).resolve() / "root"
        self.fake_bin = Path(self.temp_dir.name) / "bin"
        self.command_log = Path(self.temp_dir.name) / "commands.log"
        self.runtime_template = Path(self.temp_dir.name) / "python-3.14-venv"
        self.fake_bin.mkdir()
        self.write_venv(self.deploy_root / self.LEGACY_VENV.lstrip("/"), "3.10.12")
        self.write_venv(self.runtime_template, "3.14.0")
        write_tree(
            self.deploy_root,
            {
                self.REQUIREMENTS.lstrip("/"): "django\n",
                "etc/cinematacms/app.env": "CINEMATA_SERVICE_SETTING=from-app-env\n",
            },
        )
        uv_version = re.search(r"(?m)^UV_VERSION=(\S+)$", MIGRATOR.read_text())[1]
        self.write_command(
            self.deploy_root / "opt/cinematacms/bin/uv",
            textwrap.dedent(
                f"""\
                [ "$1" != --version ] || {{ echo "uv {uv_version}"; exit 0; }}
                log "uv $*"
                if [ "$1" = venv ]; then
                    for venv; do :; done
                    mkdir -p "$venv" && cp -R "$FAKE_RUNTIME_VENV/." "$venv/"
                fi
                """
            ),
        )
        self.write_command(
            self.fake_bin / "runuser",
            'log "runuser $* with $CINEMATA_SERVICE_SETTING in $PWD"\nshift 3\n"$@" || exit\nexit "$FAKE_CHECK_EXIT"',
        )
        self.write_command(self.fake_bin / "chown", 'log "chown $*"\nexit "$FAKE_CHOWN_EXIT"')
        beat_schedule_state = '[ -e "$FAKE_BEAT_SCHEDULE" ] && schedule=present || schedule=absent\n'
        self.write_command(
            self.fake_bin / "systemctl",
            f'{beat_schedule_state}log "systemctl $* with the beat schedule $schedule"',
        )
        self.write_command(
            self.deploy_root / "home/cinemata/cinematacms/deploy/apply-release-config.sh",
            f"{beat_schedule_state}"
            'log "apply-release-config $* while venv -> $(readlink "$FAKE_VENV_LINK") '
            'with the beat schedule $schedule"\n'
            'exit "$FAKE_APPLY_EXIT"',
        )

    def write_command(self, path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'#!/bin/sh\nlog() {{ printf \'%s\\n\' "$*" >> "$FAKE_COMMAND_LOG"; }}\n{body}\n')
        path.chmod(0o755)

    def write_venv(self, venv, version):
        self.write_command(
            venv / "bin/python",
            f'case "$1" in --version) echo "Python {version}" ;; -c) ;; *) log "$0 $*" ;; esac',
        )
        self.write_command(venv / "bin/pip", 'log "$0 $*"')

    def environment(self, check_exit="0", apply_exit="0", chown_exit="0"):
        env = os.environ.copy()
        env.update(
            {
                "CINEMATA_DEPLOY_ROOT": str(self.deploy_root),
                "CINEMATA_SKIP_ROOT_CHECK": "1",
                "FAKE_COMMAND_LOG": str(self.command_log),
                "FAKE_RUNTIME_VENV": str(self.runtime_template),
                "FAKE_VENV_LINK": str(self.venv_link),
                "FAKE_BEAT_SCHEDULE": str(self.deploy_root / self.BEAT_SCHEDULE_FILES[0]),
                "FAKE_CHECK_EXIT": check_exit,
                "FAKE_APPLY_EXIT": apply_exit,
                "FAKE_CHOWN_EXIT": chown_exit,
                "PATH": f"{self.fake_bin}:{env['PATH']}",
            }
        )
        return env

    def migrate(self, *arguments, check_exit="0", apply_exit="0", chown_exit="0"):
        self.command_log.write_text("")
        result = subprocess.run(
            ["bash", str(MIGRATOR), *arguments],
            env=self.environment(check_exit, apply_exit, chown_exit),
            capture_output=True,
            text=True,
            check=False,
        )
        commands = self.command_log.read_text().replace(str(self.deploy_root), "").splitlines()
        return result, commands

    @property
    def venv_link(self):
        return self.deploy_root / "home/cinemata/venv"

    def link_target(self, link):
        return os.readlink(link).replace(str(self.deploy_root), "")

    def write_beat_schedule(self):
        write_tree(self.deploy_root, dict.fromkeys(self.BEAT_SCHEDULE_FILES, "schedule\n"))

    def remaining_beat_schedule_files(self):
        return [name for name in self.BEAT_SCHEDULE_FILES if (self.deploy_root / name).exists()]

    def checks_and_restarts_on(self, venv, switches_virtualenv=True):
        schedule_at_restart = "absent" if switches_virtualenv else "present"
        return [
            f"runuser -u www-data -- {venv}/bin/python manage.py check with from-app-env in /home/cinemata/cinematacms",
            f"{venv}/bin/python manage.py check",
            *(["systemctl stop celery_beat with the beat schedule present"] if switches_virtualenv else []),
            "chown -R www-data: /home/cinemata/venvs",
            "chown -h www-data: /home/cinemata/venv",
            f"apply-release-config  while venv -> {venv} with the beat schedule {schedule_at_restart}",
        ]

    def test_migration_builds_and_checks_the_new_virtualenv_before_the_services_use_it(self):
        self.write_beat_schedule()
        result, commands = self.migrate()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            commands,
            [
                "uv python install --no-config --no-bin 3.14",
                f"uv venv --no-project --no-config --managed-python --seed --clear --python 3.14 {self.RUNTIME_VENV}",
                f"{self.RUNTIME_VENV}/bin/pip install --disable-pip-version-check -r {self.REQUIREMENTS}",
                *self.checks_and_restarts_on(self.RUNTIME_VENV),
            ],
        )
        self.assertEqual(self.link_target(self.venv_link), self.RUNTIME_VENV)
        self.assertEqual(self.link_target(self.deploy_root / "home/cinemata/venvs/previous"), self.LEGACY_VENV)
        self.assertIn("now runs on Python 3.14.0", result.stdout)
        self.assertEqual(self.remaining_beat_schedule_files(), [])
        self.assertIn("Removed the celery beat schedule", result.stdout)

    def test_failed_check_leaves_the_services_on_the_virtualenv_they_use(self):
        self.write_beat_schedule()
        result, commands = self.migrate(check_exit="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.link_target(self.venv_link), self.LEGACY_VENV)
        self.assertFalse((self.deploy_root / "home/cinemata/venvs/previous").is_symlink())
        self.assertFalse(
            [command for command in commands if command.startswith(("chown", "systemctl", "apply-release-config"))]
        )
        self.assertEqual(self.remaining_beat_schedule_files(), list(self.BEAT_SCHEDULE_FILES))

    def test_failed_restart_starts_the_stopped_beat_again(self):
        self.write_beat_schedule()
        result, commands = self.migrate(apply_exit="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            commands[-3:],
            [
                "chown -h www-data: /home/cinemata/venv",
                f"apply-release-config  while venv -> {self.RUNTIME_VENV} with the beat schedule absent",
                "systemctl start celery_beat with the beat schedule absent",
            ],
        )

    def test_failed_switch_after_beat_stops_starts_beat_again_and_stops_there(self):
        self.write_beat_schedule()
        result, commands = self.migrate(chown_exit="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            commands[-3:],
            [
                "systemctl stop celery_beat with the beat schedule present",
                "chown -R www-data: /home/cinemata/venvs",
                "systemctl start celery_beat with the beat schedule absent",
            ],
        )

    def test_second_migration_builds_nothing_and_keeps_the_previous_virtualenv(self):
        first, _ = self.migrate()
        self.assertEqual(first.returncode, 0, first.stderr)

        self.write_beat_schedule()
        second, commands = self.migrate()

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(
            commands,
            [
                "uv python install --no-config --no-bin 3.14",
                f"{self.RUNTIME_VENV}/bin/pip install --disable-pip-version-check -r {self.REQUIREMENTS}",
                *self.checks_and_restarts_on(self.RUNTIME_VENV, switches_virtualenv=False),
            ],
        )
        self.assertEqual(self.remaining_beat_schedule_files(), list(self.BEAT_SCHEDULE_FILES))
        self.assertEqual(self.link_target(self.venv_link), self.RUNTIME_VENV)
        self.assertEqual(self.link_target(self.deploy_root / "home/cinemata/venvs/previous"), self.LEGACY_VENV)

    def test_rollback_brings_the_previous_virtualenv_up_to_date_before_it_switches(self):
        migration, _ = self.migrate()
        self.assertEqual(migration.returncode, 0, migration.stderr)

        for attempt, switches_virtualenv in (("first", True), ("second", False)):
            with self.subTest(attempt=attempt):
                self.write_beat_schedule()
                rollback, commands = self.migrate("--rollback")

                self.assertEqual(rollback.returncode, 0, rollback.stderr)
                self.assertEqual(
                    commands,
                    [
                        f"{self.LEGACY_VENV}/bin/pip install --disable-pip-version-check -r {self.REQUIREMENTS}",
                        *self.checks_and_restarts_on(self.LEGACY_VENV, switches_virtualenv),
                    ],
                )
                self.assertEqual(self.link_target(self.venv_link), self.LEGACY_VENV)
                self.assertIn("now runs on Python 3.10.12", rollback.stdout)
                kept = [] if switches_virtualenv else list(self.BEAT_SCHEDULE_FILES)
                self.assertEqual(self.remaining_beat_schedule_files(), kept)

    def test_failed_rollback_check_leaves_the_services_on_the_new_virtualenv(self):
        migration, _ = self.migrate()
        self.assertEqual(migration.returncode, 0, migration.stderr)

        self.write_beat_schedule()
        rollback, commands = self.migrate("--rollback", check_exit="1")

        self.assertNotEqual(rollback.returncode, 0)
        self.assertEqual(self.link_target(self.venv_link), self.RUNTIME_VENV)
        self.assertFalse([command for command in commands if command.startswith(("systemctl", "apply-release-config"))])
        self.assertEqual(self.remaining_beat_schedule_files(), list(self.BEAT_SCHEDULE_FILES))

    def test_rollback_without_a_previous_virtualenv_changes_nothing(self):
        result, commands = self.migrate("--rollback")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no earlier virtualenv is known", result.stderr)
        self.assertEqual(commands, [])

    def test_adoption_links_a_missing_link_to_the_legacy_virtualenv_and_nothing_else(self):
        venv = self.deploy_root / self.RUNTIME_VENV.lstrip("/")
        for existing, expected in ((None, self.LEGACY_VENV), (venv, self.RUNTIME_VENV)):
            with self.subTest(existing=existing):
                self.venv_link.unlink(missing_ok=True)
                if existing:
                    self.write_venv(existing, "3.14.0")
                    self.venv_link.symlink_to(existing)

                result, commands = self.migrate("--adopt-legacy-venv")

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(commands, [])
                self.assertEqual(self.link_target(self.venv_link), expected)

    def test_adoption_refuses_a_link_whose_virtualenv_is_gone(self):
        gone = self.deploy_root / "home/cinemata/venvs/py3.13"
        self.venv_link.symlink_to(gone)

        result, _ = self.migrate("--adopt-legacy-venv")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("which does not exist", result.stderr)
        self.assertEqual(os.readlink(self.venv_link), str(gone))

    def test_uv_whose_checksum_differs_from_the_pin_is_not_installed(self):
        uv = self.deploy_root / "opt/cinematacms/bin/uv"
        uv.unlink()
        self.write_command(self.fake_bin / "uname", "echo x86_64")
        self.write_command(
            self.fake_bin / "curl",
            'while [ "$1" != --output ]; do shift; done\nprintf "not uv" > "$2"',
        )

        result, commands = self.migrate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match the checksum pinned", result.stderr)
        self.assertFalse(uv.exists())
        self.assertEqual(self.link_target(self.venv_link), self.LEGACY_VENV)
        self.assertEqual(commands, [])

    def test_missing_uv_is_not_reported_as_a_failure_by_the_installer(self):
        # install.sh sources this file and reports every command that fails, even in a
        # command substitution. Only the checksum mismatch below is a failure.
        self.deploy_root.joinpath("opt/cinematacms/bin/uv").unlink()
        self.write_command(self.fake_bin / "uname", "echo x86_64")
        self.write_command(
            self.fake_bin / "curl",
            'while [ "$1" != --output ]; do shift; done\nprintf "not uv" > "$2"',
        )
        installer = textwrap.dedent(
            f"""\
            set -Eeuo pipefail
            trap 'echo "installation failed at line $LINENO" >&2; exit 1' ERR
            source "{MIGRATOR}"
            install_uv
            """
        )

        result = subprocess.run(
            ["bash", "-c", installer],
            env=self.environment(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )

        before_download, _, _ = result.stdout.partition("Installing uv")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match the checksum pinned", result.stdout)
        self.assertNotIn("installation failed", before_download)


class FrontendArtifactTests(unittest.TestCase):
    COMMIT = "a" * 40
    OTHER_COMMIT = "b" * 40

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = Path(self.temp_dir.name)
        self.build = root / "build"
        self.artifact = root / "artifact"
        self.archive = self.artifact / "frontend-build.tar.gz"
        self.metadata = self.artifact / "frontend-build.json"
        self.target = root / "host" / "build"

    def pack(self):
        return run_frontend_artifact_tool(
            "pack", "--build-dir", self.build, "--commit", self.COMMIT, "--output-dir", self.artifact
        )

    def unpack(self, commit=COMMIT):
        return run_frontend_artifact_tool(
            "unpack", "--artifact-dir", self.artifact, "--commit", commit, "--target", self.target
        )

    def write_artifact(self, members):
        self.artifact.mkdir()
        with tarfile.open(self.archive, "w:gz") as tar:
            for member, content in members:
                if isinstance(member, str):
                    member = tarfile.TarInfo(member)
                    member.size = len(content)
                tar.addfile(member, io.BytesIO(content))
        self.record_archive_checksum()

    def record_archive_checksum(self):
        sha256 = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.metadata.write_text(json.dumps({"commit": self.COMMIT, "sha256": sha256}))

    def assert_rejected(self, result, message):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertFalse(self.target.exists())
        if self.target.parent.exists():
            self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_unpacked_artifact_holds_the_whole_build_with_its_hidden_manifest(self):
        files = write_frontend_build(self.build, "console.log('new')")

        self.assertEqual(self.pack().returncode, 0)
        result = self.unpack()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(".vite/manifest.json", files)
        self.assertEqual(read_tree(self.target), files)

    def test_artifact_records_its_commit_and_the_checksum_of_its_archive(self):
        write_frontend_build(self.build, "console.log('new')")

        self.assertEqual(self.pack().returncode, 0)

        self.assertEqual(sorted(path.name for path in self.artifact.iterdir()), [self.metadata.name, self.archive.name])
        self.assertEqual(
            json.loads(self.metadata.read_text()),
            {"commit": self.COMMIT, "sha256": hashlib.sha256(self.archive.read_bytes()).hexdigest()},
        )

    def test_pack_rejects_a_build_without_a_manifest(self):
        write_frontend_build(self.build, "console.log('new')")
        (self.build / ".vite/manifest.json").unlink()

        result = self.pack()

        self.assertEqual(result.returncode, 1)
        self.assertIn("the build has no .vite/manifest.json", result.stderr)
        self.assertFalse(self.artifact.exists())

    def test_pack_rejects_a_manifest_that_references_a_missing_file(self):
        write_frontend_build(self.build, "console.log('new')")
        (self.build / "assets/base-3c4d.css").unlink()

        result = self.pack()

        self.assertEqual(result.returncode, 1)
        self.assertIn("assets/base-3c4d.css", result.stderr)
        self.assertFalse(self.artifact.exists())

    def change_manifest_chunk(self, chunk_key, field, value):
        manifest_path = self.build / ".vite/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest[chunk_key][field] = value
        manifest_path.write_text(json.dumps(manifest))

    def test_pack_rejects_a_manifest_that_imports_a_chunk_it_does_not_list(self):
        # django-vite follows `imports` when it renders a page and raises on a key the manifest lacks.
        for chunk_key in ("src/entries/base.js", "_vendor-5e6f.js"):
            for field in ("imports", "dynamicImports"):
                with self.subTest(chunk_key=chunk_key, field=field):
                    write_frontend_build(self.build, "console.log('new')")
                    self.change_manifest_chunk(chunk_key, field, ["_gone.js"])

                    result = self.pack()

                    self.assertEqual(result.returncode, 1)
                    self.assertIn("Error: ", result.stderr)
                    self.assertIn("_gone.js", result.stderr)
                    self.assertFalse(self.artifact.exists())

    def test_pack_rejects_a_reference_list_that_is_not_a_list_of_names(self):
        for field in ("css", "assets", "imports", "dynamicImports"):
            for value in ("assets/base-1a2b.js", [None], None):
                with self.subTest(field=field, value=value):
                    write_frontend_build(self.build, "console.log('new')")
                    self.change_manifest_chunk("src/entries/base.js", field, value)

                    result = self.pack()

                    self.assertEqual(result.returncode, 1)
                    self.assertIn(
                        f"Error: .vite/manifest.json chunk 'src/entries/base.js' has a {field}", result.stderr
                    )
                    self.assertFalse(self.artifact.exists())

    def test_unpack_rejects_an_archive_whose_manifest_imports_a_chunk_it_does_not_list(self):
        manifest = json.dumps({"src/entries/base.js": {"file": "assets/base-1a2b.js", "imports": ["_gone.js"]}})
        self.write_artifact([(".vite/manifest.json", manifest.encode()), ("assets/base-1a2b.js", b"export {}")])

        self.assert_rejected(self.unpack(), "_gone.js")

    def test_unpack_rejects_an_artifact_built_from_another_commit(self):
        write_frontend_build(self.build, "console.log('new')")
        self.assertEqual(self.pack().returncode, 0)

        self.assert_rejected(self.unpack(commit=self.OTHER_COMMIT), f"not from {self.OTHER_COMMIT}")

    def test_unpack_rejects_an_archive_that_differs_from_its_recorded_checksum(self):
        write_frontend_build(self.build, "console.log('new')")
        self.assertEqual(self.pack().returncode, 0)
        with open(self.archive, "ab") as archive:
            archive.write(b"\0")

        self.assert_rejected(self.unpack(), "records another")

    def test_unpack_rejects_an_artifact_with_a_file_missing(self):
        for missing in ("frontend-build.tar.gz", "frontend-build.json"):
            with self.subTest(missing=missing):
                shutil.rmtree(self.artifact, ignore_errors=True)
                write_frontend_build(self.build, "console.log('new')")
                self.assertEqual(self.pack().returncode, 0)
                (self.artifact / missing).unlink()

                self.assert_rejected(self.unpack(), f"cannot open {missing}")

    def test_unpack_rejects_an_archive_delivered_as_a_symlink(self):
        write_frontend_build(self.build, "console.log('new')")
        self.assertEqual(self.pack().returncode, 0)
        elsewhere = self.artifact.parent / "elsewhere.tar.gz"
        self.archive.rename(elsewhere)
        self.archive.symlink_to(elsewhere)

        self.assert_rejected(self.unpack(), "cannot open frontend-build.tar.gz")

    def test_unpack_rejects_an_archive_without_a_manifest(self):
        self.write_artifact([("assets/base-1a2b.js", b"console.log('new')")])

        self.assert_rejected(self.unpack(), "the build has no .vite/manifest.json")

    def test_unpack_rejects_an_archive_whose_manifest_references_a_missing_file(self):
        manifest = json.dumps({"src/entries/base.js": {"file": "assets/base-1a2b.js"}}).encode()
        self.write_artifact([(".vite/manifest.json", manifest)])

        self.assert_rejected(self.unpack(), "assets/base-1a2b.js")

    def test_unpack_rejects_archive_members_that_leave_the_target(self):
        link = tarfile.TarInfo("assets/link.js")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/hostname"
        for name, member in (
            ("parent directory", "../escaped.js"),
            ("absolute path", "/tmp/cinemata-escaped.js"),
            ("symlink", link),
        ):
            with self.subTest(name):
                shutil.rmtree(self.artifact, ignore_errors=True)
                self.write_artifact([(member, b"")])

                self.assert_rejected(self.unpack(), "Error: ")
                self.assertFalse((self.target.parent / "escaped.js").exists())

    def test_unpack_replaces_a_target_left_by_an_interrupted_run(self):
        files = write_frontend_build(self.build, "console.log('new')")
        self.assertEqual(self.pack().returncode, 0)
        (self.target / "assets").mkdir(parents=True)
        (self.target / "assets/stale.js").write_text("stale")

        result = self.unpack()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(read_tree(self.target), files)

    def test_unpacked_files_are_newer_than_files_collected_before_the_deploy(self):
        # collectstatic leaves a collected file alone when it is not older than its source, so a file
        # that kept the build time of an earlier commit would never replace the copy served now.
        members = []
        for name, content in (
            (".vite/manifest.json", json.dumps({"src/entries/base.js": {"file": "lib/video.js"}}).encode()),
            ("lib/video.js", b"video"),
        ):
            member = tarfile.TarInfo(name)
            member.size = len(content)
            member.mtime = 0
            members.append((member, content))
        self.write_artifact(members)
        collected_before_the_deploy = time.time() - 60

        result = self.unpack()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater((self.target / "lib/video.js").stat().st_mtime, collected_before_the_deploy)


class StaticFilesSettingsTests(unittest.TestCase):
    PRINTS_WHAT_DJANGO_READS_FROM_THE_SETTINGS = (
        "import json; "
        "from django.conf import settings; "
        "print(json.dumps({"
        "'collected': settings.STATIC_ROOT, "
        "'sources': settings.STATICFILES_DIRS, "
        "'manifest': settings.DJANGO_VITE['default']['manifest_path']"
        "}))"
    )

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.test_root = Path(self.temp_dir.name)

    def collect_static_files(self, *, collectstatic, served_build=str(FRONTEND_BUILD)):
        fake_bin = self.test_root / "bin"
        fake_bin.mkdir()
        python = fake_bin / "python"
        python.write_text(f"#!/bin/sh\n{collectstatic}\n")
        python.chmod(0o755)
        temporary_files = self.test_root / "tmp"
        temporary_files.mkdir()
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{fake_bin}:{env['PATH']}",
                "SECRET_KEY": "placeholder-for-tests",
                "TMPDIR": str(temporary_files),
            }
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                'source "$1"; FRONTEND_BUILD=$2; collect_static_files /srv/release/build /srv/release/collected',
                "restart-test",
                str(RESTART_SCRIPT),
                served_build,
            ],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return result, list(temporary_files.iterdir())

    def django_reads_the_settings(self):
        return f"exec {shlex.quote(sys.executable)} -c {shlex.quote(self.PRINTS_WHAT_DJANGO_READS_FROM_THE_SETTINGS)}"

    def test_collect_run_reads_the_build_and_writes_the_destination_that_it_names(self):
        result, left_behind = self.collect_static_files(collectstatic=self.django_reads_the_settings())

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout.strip().splitlines()[-1]),
            {
                "collected": "/srv/release/collected",
                "sources": ["/srv/release/build", str(PROJECT_ROOT / "static")],
                "manifest": "/srv/release/build/.vite/manifest.json",
            },
        )
        self.assertEqual(left_behind, [])

    def test_collect_run_stops_when_the_settings_do_not_collect_the_served_build(self):
        # The run would otherwise collect the served build into the release.
        result, left_behind = self.collect_static_files(
            collectstatic=self.django_reads_the_settings(), served_build="frontend/build/elsewhere"
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"does not name {PROJECT_ROOT / 'frontend/build/elsewhere'}", result.stderr)
        self.assertNotIn("/srv/release", result.stdout)
        self.assertEqual(left_behind, [])

    def test_collect_run_reports_a_collectstatic_that_failed(self):
        result, left_behind = self.collect_static_files(collectstatic="exit 7")

        self.assertEqual(result.returncode, 7)
        self.assertEqual(left_behind, [])


class RestartScriptTests(unittest.TestCase):
    # The mediacms units of the uWSGI releases. Their restart_script.sh restarts the unit when a
    # deploy to this release stops before apply-release-config.sh installs the gunicorn unit.
    UWSGI_RELEASE_EXEC_STARTS = (
        "/home/cinemata/bin/uwsgi --ini /home/cinemata/cinematacms/uwsgi.ini",
        "/home/cinemata/venv/bin/uwsgi --ini /home/cinemata/cinematacms/uwsgi.ini --virtualenv /home/cinemata/venv",
    )

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.test_root = Path(self.temp_dir.name)

    def test_a_deploy_from_a_uwsgi_release_that_stops_early_can_restart_uwsgi(self):
        for exec_start in self.UWSGI_RELEASE_EXEC_STARTS:
            with self.subTest(exec_start=exec_start):
                arguments = shlex.split(exec_start)
                installed_ini = Path(arguments[arguments.index("--ini") + 1])
                ini = PROJECT_ROOT / installed_ini.relative_to("/home/cinemata/cinematacms")
                settings = {
                    tuple(part.strip() for part in line.split("=", 1))
                    for line in ini.read_text().splitlines()
                    if "=" in line and not line.startswith("#")
                }
                if "--virtualenv" not in arguments:
                    self.assertIn(("virtualenv", "/home/cinemata"), settings)

                self.assertIn(("module", "cms.wsgi"), settings)
                self.assertIn(("socket", "127.0.0.1:9000"), settings)

    def run_restart_functions(self, arguments, *, then=""):
        fake_bin = self.test_root / "bin"
        fake_bin.mkdir(exist_ok=True)
        command_log = self.test_root / "commands.log"
        git = fake_bin / "git"
        git.write_text('#!/bin/sh\nprintf \'%s\\n\' "git $*" >> "$FAKE_COMMAND_LOG"\n')
        git.chmod(git.stat().st_mode | stat.S_IXUSR)
        env = os.environ.copy()
        env.update(
            {
                "FAKE_COMMAND_LOG": str(command_log),
                "PATH": f"{fake_bin}:{env['PATH']}",
            }
        )
        command = 'source "$1"; shift; parse_restart_args "$@"'
        if then:
            command += f"; {then}"
        result = subprocess.run(
            ["bash", "-c", command, "restart-test", str(RESTART_SCRIPT), *arguments],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        commands = command_log.read_text().splitlines() if command_log.exists() else []
        return result, commands

    def git(self, directory, *arguments):
        return subprocess.run(
            ["git", "-C", str(directory), *arguments],
            env=GIT_ENVIRONMENT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def host_clone_two_commits_behind_its_origin(self):
        origin = self.test_root / "origin"
        origin.mkdir()
        self.git(origin, "init", "--quiet")
        self.git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")

        def commit(subject):
            self.git(origin, "commit", "--quiet", "--allow-empty", "--message", subject)
            return self.git(origin, "rev-parse", "HEAD")

        first = commit("first")
        host = self.test_root / "host"
        self.git(self.test_root, "clone", "--quiet", str(origin), str(host))
        return host, [first, commit("second"), commit("third")]

    def select_release_on(self, host, revision):
        return subprocess.run(
            [
                "bash",
                "-c",
                'source "$1"; shift; parse_restart_args "$@"; select_release; echo "restart continued"',
                "restart-test",
                str(RESTART_SCRIPT),
                "--revision",
                revision,
            ],
            cwd=host,
            env=GIT_ENVIRONMENT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_restart_installs_frontend_dependencies_and_builds_workspace_packages(self):
        fake_bin = self.test_root / "bin"
        fake_bin.mkdir(exist_ok=True)
        command_log = self.test_root / "commands.log"
        pnpm = fake_bin / "pnpm"
        pnpm.write_text('#!/bin/sh\nprintf \'%s\\n\' "pnpm $*" >> "$FAKE_COMMAND_LOG"\n')
        pnpm.chmod(pnpm.stat().st_mode | stat.S_IXUSR)
        env = os.environ.copy()
        env.update(
            {
                "FAKE_COMMAND_LOG": str(command_log),
                "PATH": f"{fake_bin}:{env['PATH']}",
            }
        )

        result = subprocess.run(
            ["bash", "-c", 'source "$1"; prepare_frontend_workspace', "restart-test", str(RESTART_SCRIPT)],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            command_log.read_text().splitlines(),
            [
                "pnpm install --frozen-lockfile --package-import-method=clone-or-copy",
                "pnpm run build:packages",
            ],
        )

    def test_restart_installs_and_starts_every_application_unit(self):
        script = RESTART_SCRIPT.read_text()
        units = "mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat"

        self.assertIn("set -e", script)
        self.assertIn("deploy/apply-release-config.sh --no-restart", script)
        configure_position = script.index("deploy/apply-release-config.sh --no-restart")
        load_position = script.index("source /etc/cinematacms/app.env")
        migrate_position = script.index("python manage.py migrate")
        self.assertLess(configure_position, load_position)
        self.assertLess(load_position, migrate_position)
        self.assertIn(f"for unit in {units}; do", script)
        self.assertIn('install -m 0644 "deploy/$unit.service" "/etc/systemd/system/$unit.service"', script)
        self.assertIn(f"systemctl enable {units}", script)
        self.assertIn("\n  systemctl restart mediacms ", script)
        self.assertIn("\n  systemctl restart celery_long celery_short celery_whisper celery_email celery_beat ", script)

    def _reset_app_ownership(self, *, group_exists):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "logs").mkdir()
            fake_bin = root / "bin"
            fake_bin.mkdir()
            command_log = root / "commands.log"
            for name in ("chown", "chgrp", "find"):
                fake = fake_bin / name
                fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "{command_log}"\n')
                fake.chmod(0o755)
            getent = fake_bin / "getent"
            getent.write_text(f"#!/bin/sh\nexit {0 if group_exists else 2}\n")
            getent.chmod(0o755)
            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env['PATH']}"
            subprocess.run(
                ["bash", "-c", 'source "$1"; reset_app_ownership', "restart-test", str(RESTART_SCRIPT)],
                cwd=root,
                env=env,
                check=True,
            )
            return command_log.read_text().splitlines()

    def test_ownership_reset_never_takes_the_collector_group_off_the_logs(self):
        # The Collector rereads a log from its first line after losing read access to it,
        # so handing the logs to www-data's group, even for the length of a recursive chown, duplicates them.
        commands = self._reset_app_ownership(group_exists=True)

        self.assertEqual(len(commands), 2)
        self.assertRegex(
            commands[0], r"^find /home/cinemata/ -path \S+/logs -prune -o -exec chown -h www-data: \{\} \+$"
        )
        self.assertEqual(commands[1], "chown -R www-data:cinematacms-observability logs")

    def test_ownership_reset_without_the_observability_stack(self):
        self.assertEqual(self._reset_app_ownership(group_exists=False), ["chown -R www-data. /home/cinemata/"])

    def test_rollback_never_takes_the_collector_group_off_the_logs(self):
        script = (PROJECT_ROOT / "rollback.sh").read_text()

        self.assertIn(
            'find "$CINEMATA_HOME/" -path "$REPO_DIR/logs" -prune -o -exec chown -h www-data: {} +',
            script,
        )
        self.assertIn('chown -R www-data:cinematacms-observability "$REPO_DIR/logs"', script)
        self.assertNotIn("chgrp -R", script)

    def test_rollback_restarts_every_unit_a_deploy_restarts(self):
        rollback = (PROJECT_ROOT / "rollback.sh").read_text()

        self.assertIn('source "$REPO_DIR/restart_script.sh"', rollback)
        self.assertLess(rollback.index('source "$REPO_DIR/restart_script.sh"'), rollback.index("git checkout"))
        self.assertIn("\nrestart_application_services\n", rollback)
        self.assertNotRegex(rollback, r"(?m)^\s*systemctl restart (?!nginx$)")

    def test_deploy_scripts_link_a_legacy_virtualenv_before_they_activate_the_link(self):
        for script in ("restart_script.sh", "rollback.sh"):
            with self.subTest(script=script):
                text = (PROJECT_ROOT / script).read_text()

                self.assertNotIn("/home/cinemata/bin/", text)
                self.assertLess(
                    text.index("deploy/migrate-python-runtime.sh --adopt-legacy-venv\n"),
                    text.index("/venv/bin/activate"),
                )

    def test_rollback_to_a_commit_without_versioned_virtualenvs_needs_the_legacy_virtualenv(self):
        rollback = (PROJECT_ROOT / "rollback.sh").read_text()
        guard = 'if ! git cat-file -e "${TARGET_SHA}:deploy/migrate-python-runtime.sh" 2>/dev/null &&\n'
        guard += '  [ ! "${CINEMATA_HOME}/venv" -ef "$CINEMATA_HOME" ]; then\n'

        self.assertIn(guard, rollback)
        self.assertIn("migrate-python-runtime.sh --rollback", rollback[rollback.index(guard) :])
        self.assertLess(rollback.index(guard), rollback.index('if [ "$DRY_RUN" -eq 1 ]'))
        self.assertLess(rollback.index(guard), rollback.index("git checkout --detach"))

    def test_required_checks_pass_only_when_every_python_passes(self):
        jobs = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]

        for required, per_python in (
            ("pre-commit", "pre-commit-per-python"),
            ("backend-tests", "backend-tests-per-python"),
        ):
            with self.subTest(required=required):
                matrix = jobs[per_python]["strategy"]["matrix"]
                pythons = matrix.get("python") or [leg["python"] for leg in matrix["include"]]
                self.assertEqual(pythons, ["3.14"])
                self.assertIs(jobs[per_python]["strategy"]["fail-fast"], False)
                self.assertEqual(jobs[per_python]["env"]["UV_PYTHON"], "${{ matrix.python }}")
                self.assertEqual(jobs[required]["needs"], per_python)
                self.assertEqual(jobs[required]["if"], "always()")
                (step,) = jobs[required]["steps"]
                self.assertEqual(step["env"], {"RESULT": f"${{{{ needs.{per_python}.result }}}}"})
                self.assertEqual(step["run"], 'test "$RESULT" = success')
        self.assertEqual(jobs["pre-commit"]["name"], "Pre-commit (lint & format)")
        self.assertEqual(jobs["backend-tests"]["name"], "Backend Tests")
        self.assertIn("backend-tests", jobs["deploy-dev"]["needs"])
        self.assertIn("pre-commit", jobs["deploy-dev"]["needs"])

    def test_backend_coverage_comes_from_one_python(self):
        job = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]["backend-tests-per-python"]
        (upload,) = (step for step in job["steps"] if step.get("uses", "").startswith("actions/upload-artifact@"))

        self.assertEqual(upload["if"], "matrix.uploads-coverage")
        self.assertEqual(upload["with"]["name"], "backend-coverage-${{ github.sha }}")
        self.assertEqual(
            [leg["python"] for leg in job["strategy"]["matrix"]["include"] if leg["uploads-coverage"]], ["3.14"]
        )

    def run_with_service_restart_armed(self, command, *, failing_systemctl=""):
        fake_bin = self.test_root / "bin"
        fake_bin.mkdir(exist_ok=True)
        command_log = self.test_root / "commands.log"
        systemctl = fake_bin / "systemctl"
        systemctl.write_text(
            '#!/bin/sh\nprintf \'%s\\n\' "systemctl $*" >> "$FAKE_COMMAND_LOG"\n'
            '[ "systemctl $*" != "$FAKE_FAILING_SYSTEMCTL" ]\n'
        )
        systemctl.chmod(systemctl.stat().st_mode | stat.S_IXUSR)
        env = os.environ.copy()
        env.update(
            {
                "FAKE_COMMAND_LOG": str(command_log),
                "FAKE_FAILING_SYSTEMCTL": failing_systemctl,
                "PATH": f"{fake_bin}:{env['PATH']}",
            }
        )
        result = subprocess.run(
            [
                "bash",
                "-c",
                f'source "$1"; trap restart_application_services_after_interrupted_deploy EXIT; {command}',
                "restart-test",
                str(RESTART_SCRIPT),
            ],
            cwd=self.test_root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        commands = command_log.read_text().splitlines() if command_log.exists() else []
        return result, commands

    def test_deploy_that_stops_after_packages_change_restarts_every_application_unit(self):
        # A process that keeps running mixes the modules it already imported with the new packages on disk.
        expected = ["systemctl daemon-reload", *APPLICATION_RESTART]

        signalled_during_a_step = "sh -c 'kill -{} $PPID; sleep 1'"
        for command, status in (
            ("exit 7", 7),
            ("false", 1),
            (signalled_during_a_step.format("TERM"), -15),
            (signalled_during_a_step.format("HUP"), -1),
        ):
            with self.subTest(command=command):
                (self.test_root / "commands.log").unlink(missing_ok=True)

                result, commands = self.run_with_service_restart_armed(command)

                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(commands, expected)

    def test_signal_to_the_deploy_shell_restarts_services_after_the_installer_finishes(self):
        # A signal can reach the deploy shell alone, for example its own kill, while pip keeps writing packages.
        pip = self.test_root / "bin" / "pip"
        pip.parent.mkdir(exist_ok=True)
        pip.write_text(
            '#!/bin/sh\nkill -"$FAKE_SIGNAL" "$PPID"\nsleep 1\nprintf \'%s\\n\' "pip finished" >> "$FAKE_COMMAND_LOG"\n'
        )
        pip.chmod(pip.stat().st_mode | stat.S_IXUSR)

        for signal_name, status in (("TERM", -15), ("HUP", -1)):
            with self.subTest(signal=signal_name):
                (self.test_root / "commands.log").unlink(missing_ok=True)
                os.environ["FAKE_SIGNAL"] = signal_name
                self.addCleanup(os.environ.pop, "FAKE_SIGNAL", None)

                result, commands = self.run_with_service_restart_armed("install_python_requirements")

                self.assertEqual(result.returncode, status, result.stderr)
                self.assertEqual(commands, ["pip finished", "systemctl daemon-reload", *APPLICATION_RESTART])

    def test_a_failed_nginx_reload_fails_the_deploy_and_still_restarts_celery(self):
        result, commands = self.run_with_service_restart_armed(
            "restart_application_services; trap - EXIT", failing_systemctl="systemctl reload-or-restart nginx"
        )

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(commands[: len(APPLICATION_RESTART)], APPLICATION_RESTART)
        self.assertEqual(commands[len(APPLICATION_RESTART) :], ["systemctl daemon-reload", *APPLICATION_RESTART])
        self.assertIn("Restart them by hand", result.stderr)

    def test_deploy_restarts_services_once_packages_may_have_changed(self):
        script = RESTART_SCRIPT.read_text()
        main = script[script.index("main() {") :]
        arm = "trap restart_application_services_after_interrupted_deploy EXIT\n"

        self.assertLess(main.index("\nselect_release\n"), main.index(arm))
        self.assertLess(main.index(arm), main.index("\ninstall_python_requirements\n"))
        self.assertNotIn("pip install", main)
        self.assertLess(main.index("\nrestart_application_services\n"), main.index("trap - EXIT"))
        self.assertNotIn("systemctl restart", main)
        self.assertNotIn("nginx", main[main.index("trap - EXIT") :])

    def test_rollback_loads_the_runtime_environment_before_it_changes_anything(self):
        # cms/settings.py reads SECRET_KEY from app.env. Without it collectstatic is unknown to manage.py.
        rollback = (PROJECT_ROOT / "rollback.sh").read_text()
        loads_environment = rollback.index("\nsource /etc/cinematacms/app.env\nset +a\n")

        self.assertLess(loads_environment, rollback.index('\ngit checkout --detach "$TARGET_SHA"\n'))
        self.assertLess(loads_environment, rollback.index('\nroll_back_static_release "$TARGET_SHA"\n'))

    def test_rollback_restarts_services_once_packages_may_have_changed(self):
        rollback = (PROJECT_ROOT / "rollback.sh").read_text()
        arm = "trap restart_application_services_after_interrupted_deploy EXIT\n"

        # A refused checkout changes no package, so it restarts nothing.
        self.assertLess(rollback.index('\ngit checkout --detach "$TARGET_SHA"\n'), rollback.index(arm))
        self.assertLess(rollback.index(arm), rollback.index("\ninstall_python_requirements\n"))
        self.assertNotIn("pip install", rollback)
        self.assertLess(rollback.index("\nrestart_application_services\n"), rollback.index("trap - EXIT"))
        self.assertNotIn("nginx", rollback[rollback.index("trap - EXIT") :])

    def rollback_progress_on(self, host, *, head, served, target, deployed):
        self.git(host, "checkout", "--quiet", "--detach", head)
        release = host / "static_releases" / "release.test"
        release.mkdir(parents=True, exist_ok=True)
        (release / "REVISION").write_text(f"{served}\n")
        current = host / "static_releases" / "current"
        current.unlink(missing_ok=True)
        current.symlink_to("release.test")
        return subprocess.run(
            ["bash", "-c", 'source "$1"; shift; rollback_progress "$@"', "rollback-test", str(RESTART_SCRIPT)]
            + [target, deployed],
            cwd=host,
            env=GIT_ENVIRONMENT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_rollback_progress_from_the_checkout_and_the_served_frontend(self):
        host, (target, deployed, elsewhere) = self.host_clone_two_commits_behind_its_origin()
        self.git(host, "fetch", "--quiet", "origin", deployed, elsewhere)

        for head, served, progress in (
            (deployed, deployed, "pending"),
            # The checkout moved, then the frontend restore stopped, for example on a failed build.
            (target, deployed, "interrupted"),
            (target, target, "complete"),
            (elsewhere, deployed, "diverged"),
        ):
            with self.subTest(progress=progress):
                result = self.rollback_progress_on(host, head=head, served=served, target=target, deployed=deployed)

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), progress)

    def test_rollback_resumes_an_interrupted_rollback(self):
        rollback = (PROJECT_ROOT / "rollback.sh").read_text()
        decision = rollback[rollback.index('case "$(rollback_progress') :]
        decision = decision[: decision.index("esac")]

        self.assertRegex(decision, r"complete\)[^;]*exit 0")
        self.assertRegex(decision, r"diverged\)[^;]*exit 1")
        self.assertNotRegex(decision, r"interrupted\)[^;]*exit")

    def test_restart_can_deploy_an_exact_revision(self):
        host, (_, second, _) = self.host_clone_two_commits_behind_its_origin()

        result = self.select_release_on(host, second)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("restart continued", result.stdout)
        self.assertEqual(self.git(host, "rev-parse", "HEAD"), second)

    def test_restart_deploys_a_checkout_that_another_user_owns(self):
        # The deploy runs git as root in a checkout that www-data owns. Git's test switch makes it
        # treat the clone as owned by another user, as on a server with no safe.directory entry.
        host, (_, second, _) = self.host_clone_two_commits_behind_its_origin()
        environment = GIT_ENVIRONMENT | {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}

        def deploy(steps):
            return subprocess.run(
                [
                    "bash",
                    "-c",
                    f'source "$1"; parse_restart_args --revision "$2"; {steps}; echo "restart continued"',
                    "restart-test",
                    str(RESTART_SCRIPT),
                    second,
                ],
                cwd=host,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

        untrusted = deploy("select_release")
        self.assertNotEqual(untrusted.returncode, 0)
        self.assertIn("dubious ownership", untrusted.stderr)

        trusted = deploy("trust_checkout; select_release")
        self.assertEqual(trusted.returncode, 0, trusted.stderr)
        self.assertIn("restart continued", trusted.stdout)
        self.assertEqual(self.git(host, "rev-parse", "HEAD"), second)

    def test_restart_and_rollback_trust_the_checkout_before_their_first_git_call(self):
        script = RESTART_SCRIPT.read_text()
        main = script[script.index("main() {") :]
        trusted = main.index("\ncd cinematacms\ntrust_checkout\n")
        self.assertLess(trusted, main.index("\nadopt_served_frontend\n"))
        self.assertLess(trusted, main.index("git rev-parse"))

        rollback = (PROJECT_ROOT / "rollback.sh").read_text()
        trusted = rollback.index('source "$REPO_DIR/restart_script.sh"\ntrust_checkout\n')
        self.assertLess(trusted, rollback.index("\nif ! git "))

    def test_every_git_command_of_the_deploy_guide_trusts_the_checkout(self):
        # The guide's commands run git as root in a checkout that www-data owns, which git refuses
        # without a safe.directory entry, and a server need not have one in root's git config.
        guide = (PROJECT_ROOT / "deploy" / "README.md").read_text()
        blocks = re.findall(r"```bash\n(.*?)```", guide, re.DOTALL)
        untrusted = []
        for block in blocks:
            trusted_from = block.find("export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory")
            for match in re.finditer(r"(?<![\w./-])git (?!config)", block):
                line = block[block.rfind("\n", 0, match.start()) + 1 : block.find("\n", match.start())]
                if "safe.directory" not in line and not 0 <= trusted_from < match.start():
                    untrusted.append(line.strip())

        self.assertEqual(untrusted, [])

    def test_the_guide_passes_checkout_trust_to_a_restart_script_that_predates_it(self):
        guide = (PROJECT_ROOT / "deploy" / "README.md").read_text()
        deploy = guide[guide.index("checkout --detach e2cbc426") :]
        deploy = deploy[: deploy.index("```")]

        self.assertIn('GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$PWD"', deploy)
        self.assertIn("./restart_script.sh --no-pull", deploy)

    def test_restart_refuses_a_revision_that_the_checkout_already_contains(self):
        # `git merge --ff-only` succeeds here and moves nothing, so the deploy would report the
        # requested commit while the server runs a later one.
        host, (_, second, third) = self.host_clone_two_commits_behind_its_origin()
        self.git(host, "pull", "--quiet", "--ff-only")

        result = self.select_release_on(host, second)

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("restart continued", result.stdout)
        self.assertIn(second, result.stderr)
        self.assertIn(third, result.stderr)
        self.assertEqual(self.git(host, "rev-parse", "HEAD"), third)

    def test_restart_rejects_invalid_revision(self):
        result, commands = self.run_restart_functions(["--revision", "not-a-commit"])

        self.assertEqual(result.returncode, 2)
        self.assertIn("full 40-character lowercase commit SHA", result.stderr)
        self.assertEqual(commands, [])

    def test_restart_rejects_trailing_arguments_for_each_mode(self):
        revision = "a" * 40

        for arguments in (["--no-pull", "extra"], ["--revision", revision, "extra"]):
            with self.subTest(arguments=arguments):
                result, commands = self.run_restart_functions(arguments)

                self.assertEqual(result.returncode, 2)
                self.assertEqual(commands, [])

    def test_restart_accepts_a_frontend_artifact_only_for_an_exact_revision(self):
        revision = "a" * 40

        result, _ = self.run_restart_functions(
            ["--revision", revision, "--frontend-artifact", "/srv/artifact"],
            then='printf "%s\\n" "$DEPLOY_REVISION" "$FRONTEND_ARTIFACT_DIR"',
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [revision, "/srv/artifact"])

        for arguments in (
            ["--frontend-artifact", "/srv/artifact"],
            ["--no-pull", "--frontend-artifact", "/srv/artifact"],
            ["--revision", revision, "--frontend-artifact"],
            ["--revision", revision, "--frontend-artifact", "relative/artifact"],
            ["--revision", revision, "--frontend-artifact", "/srv/artifact", "extra"],
        ):
            with self.subTest(arguments=arguments):
                result, commands = self.run_restart_functions(arguments)

                self.assertEqual(result.returncode, 2)
                self.assertEqual(commands, [])

    def test_restart_builds_from_source_when_no_artifact_is_given(self):
        for arguments in ([], ["--no-pull"], ["--revision", "a" * 40]):
            with self.subTest(arguments=arguments):
                result, _ = self.run_restart_functions(arguments, then='printf "[%s]\\n" "$FRONTEND_ARTIFACT_DIR"')

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "[]\n")

    def run_deploy_step(self, *, host_has_option="0", restart_exit="0", transfer_directory=None):
        sha = "c" * 40
        workflow = yaml.safe_load(CI_WORKFLOW.read_text())
        (step,) = (step for step in workflow["jobs"]["deploy-dev"]["steps"] if step["name"] == "Deploy via SSH")
        self.assertEqual(
            step["env"], {"DEPLOY_TARGET": "${{ secrets.DEPLOY_DEV_USER }}@${{ secrets.DEPLOY_DEV_HOST }}"}
        )
        fake_bin = self.test_root / "bin"
        fake_bin.mkdir()
        command_log = self.test_root / "commands.log"
        ssh = fake_bin / "ssh"
        ssh.write_text(
            textwrap.dedent(
                """\
                #!/bin/sh
                shift
                printf '%s\\n' "ssh $*" >> "$FAKE_COMMAND_LOG"
                case "$*" in
                    "grep -q -- \\"--frontend-artifact\\""*) exit "$FAKE_HOST_HAS_OPTION" ;;
                    "mktemp -d "*) echo "$FAKE_TRANSFER_DIRECTORY" ;;
                    *restart_script.sh*) exit "$FAKE_RESTART_EXIT" ;;
                esac
                """
            )
        )
        scp = fake_bin / "scp"
        scp.write_text('#!/bin/sh\nprintf \'%s\\n\' "scp $*" >> "$FAKE_COMMAND_LOG"\n')
        for fake in (ssh, scp):
            fake.chmod(0o755)
        env = os.environ.copy()
        env.update(
            {
                "DEPLOY_SHA": sha,
                "DEPLOY_TARGET": "deployer@dev.example.org",
                "RUNNER_TEMP": "/runner",
                "FAKE_COMMAND_LOG": str(command_log),
                "FAKE_HOST_HAS_OPTION": host_has_option,
                "FAKE_RESTART_EXIT": restart_exit,
                "FAKE_TRANSFER_DIRECTORY": transfer_directory or "/tmp/cinemata-frontend-artifact.Ab12Cd34",
                "PATH": f"{fake_bin}:{env['PATH']}",
            }
        )
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"].replace("${{ github.sha }}", sha)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return result, command_log.read_text().splitlines()

    def test_deployer_sends_the_artifact_and_restarts_with_it(self):
        result, commands = self.run_deploy_step()

        directory = "/tmp/cinemata-frontend-artifact.Ab12Cd34"
        restart = "sudo /home/cinemata/cinematacms/restart_script.sh"
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            commands[1:],
            [
                "ssh mktemp -d /tmp/cinemata-frontend-artifact.XXXXXXXX",
                "scp /runner/frontend-artifact/frontend-build.tar.gz /runner/frontend-artifact/frontend-build.json"
                f" deployer@dev.example.org:{directory}/",
                f"ssh {restart} --revision {'c' * 40} --frontend-artifact {directory}",
                f"ssh rm -rf -- {directory}",
            ],
        )

    def test_deployer_removes_the_transferred_artifact_after_a_failed_restart(self):
        result, commands = self.run_deploy_step(restart_exit="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(commands[-1], "ssh rm -rf -- /tmp/cinemata-frontend-artifact.Ab12Cd34")

    def test_deployer_builds_on_a_host_whose_restart_script_predates_the_artifact(self):
        result, commands = self.run_deploy_step(host_has_option="1")

        after_the_probe = "\n".join(commands[1:])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"sudo /home/cinemata/cinematacms/restart_script.sh --revision {'c' * 40};", after_the_probe)
        self.assertNotIn("--frontend-artifact", after_the_probe)
        self.assertNotIn("scp ", after_the_probe)

    def test_deployer_does_not_build_on_the_host_after_a_failed_connection(self):
        result, commands = self.run_deploy_step(host_has_option="255")

        self.assertEqual(result.returncode, 255)
        self.assertEqual(len(commands), 1)

    def test_deployer_rejects_an_unexpected_transfer_directory(self):
        result, commands = self.run_deploy_step(transfer_directory="/home/cinemata/cinematacms; reboot")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(commands), 2)

    def test_frontend_artifact_is_published_only_for_a_push_to_main(self):
        steps = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]["frontend-build"]["steps"]
        names = [step["name"] for step in steps]
        package = steps[names.index("Package frontend build")]
        upload = steps[names.index("Upload frontend build")]

        self.assertLess(names.index("Build frontend"), names.index("Package frontend build"))
        self.assertLess(names.index("Package frontend build"), names.index("Upload frontend build"))
        self.assertNotIn("if", package)
        self.assertIn('--commit "$GITHUB_SHA"', package["run"])
        self.assertEqual(upload["if"], "github.event_name == 'push' && github.ref == 'refs/heads/main'")
        self.assertEqual(upload["with"]["name"], "frontend-build-${{ github.sha }}")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")

    def test_deployer_verifies_the_artifact_of_the_deployed_commit_before_it_connects(self):
        steps = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]["deploy-dev"]["steps"]
        names = [step["name"] for step in steps]
        download = steps[names.index("Download frontend build")]
        verify = steps[names.index("Verify frontend build")]

        self.assertEqual(download["with"]["name"], "frontend-build-${{ github.sha }}")
        self.assertIn("deploy/frontend-artifact.py unpack", verify["run"])
        self.assertIn('--commit "$DEPLOY_SHA"', verify["run"])
        self.assertLess(names.index("Download frontend build"), names.index("Verify frontend build"))
        self.assertLess(names.index("Verify frontend build"), names.index("Setup SSH"))

    def test_workflow_grants_no_permission_for_the_artifact(self):
        workflow = yaml.safe_load(CI_WORKFLOW.read_text())
        job_permissions = {name: job["permissions"] for name, job in workflow["jobs"].items() if "permissions" in job}
        (checkout,) = (
            step
            for step in workflow["jobs"]["deploy-dev"]["steps"]
            if step.get("uses", "").startswith("actions/checkout@")
        )

        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(job_permissions, {"deploy-dev": {"contents": "read", "deployments": "write"}})
        self.assertIs(checkout["with"]["persist-credentials"], False)

    def test_deployer_uses_the_authorized_restart_boundary(self):
        workflow = CI_WORKFLOW.read_text()
        restart = "sudo /home/cinemata/cinematacms/restart_script.sh"

        self.assertEqual(workflow.count(restart), 3)
        self.assertIn(f"{restart} --revision ${{{{ github.sha }}}}", workflow)
        self.assertIn(f'{restart} --revision "$DEPLOY_SHA" --frontend-artifact "$artifact_dir"', workflow)
        self.assertNotIn("sudo git", workflow)
        self.assertNotIn("sudo env", workflow)
        self.assertNotIn("local_settings_example.py", workflow)
        self.assertNotIn("Materialize CI local_settings", workflow)


only_linux_swaps_a_directory_for_a_link = unittest.skipUnless(
    sys.platform == "linux", "exchange-paths.py needs renameat2, which only Linux has"
)


class StaticReleaseTests(unittest.TestCase):
    OLD_REVISION = "0" * 40
    NEW_REVISION = "a" * 40
    UNITS = "mediacms cinematacms-ws celery_long celery_short celery_whisper celery_email celery_beat"
    # Changes nothing on a host whose /home/cinemata/venv exists.
    LINKS_A_LEGACY_VENV = "deploy/migrate-python-runtime.sh --adopt-legacy-venv"
    ACTIVATE = (
        "adopt_served_frontend\nnew_static_release\nunpack_frontend_artifact\n"
        "collect_static_release\nactivate_static_release"
    )
    # rollback.sh never reads the arguments of a deploy, and it stops at an unset variable.
    ROLL_BACK = textwrap.dedent(
        """\
        export DEPLOY_SHELL=$$
        source "$1"; shift
        set -Eeuo pipefail
        trap 'echo "Error at ${BASH_SOURCE[0]}:${LINENO}" >&2; exit 1' ERR
        adopt_served_frontend
        roll_back_static_release "$1"
        echo "rollback continued"
        """
    )
    OLD_COLLECTED = {
        "assets/base-1a2b.js": "console.log('old')",
        "assets/retired-0f0f.js": "export {}",
        "admin/css/base.css": "admin",
    }

    # cms/settings.py names the directories that are served, as the one of every commit does.
    SETTINGS = textwrap.dedent(
        """\
        import os

        BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        STATIC_ROOT = os.path.join(BASE_DIR, "static_collected")
        STATICFILES_DIRS = [
            os.path.join(BASE_DIR, "frontend", "build", "production", "static"),
            os.path.join(BASE_DIR, "static"),
        ]
        DJANGO_VITE = {"default": {"manifest_path": os.path.join(STATICFILES_DIRS[0], ".vite", "manifest.json")}}
        """
    )
    # Django takes the destination and the build from the settings module that the run names.
    COLLECTSTATIC_READS_THE_SETTINGS = (
        "import importlib, os, shlex\n"
        'settings = importlib.import_module(os.environ.get("DJANGO_SETTINGS_MODULE", "cms.settings"))\n'
        'print("STATIC_ROOT=" + shlex.quote(settings.STATIC_ROOT))\n'
        'print("FRONTEND_BUILD_DIR=" + shlex.quote(settings.STATICFILES_DIRS[0]))\n'
    )
    # collectstatic copies the visible files of the build into STATIC_ROOT.
    COLLECTSTATIC_COLLECTS_THE_BUILD = 'cp -R "$FRONTEND_BUILD_DIR/assets" "$FRONTEND_BUILD_DIR/lib" "$STATIC_ROOT/"'
    # Vite writes into build.outDir of vite.config.js unless the command names another directory.
    NPM_RUNS_VITE = textwrap.dedent(
        """\
        [ "$1 $2" = "run build" ] || exit 0
        out_dir=build/production/static
        while [ "$#" -gt 0 ]; do
          [ "$1" != --outDir ] || out_dir=$2
          shift
        done
        """
    )
    VITE_BUILDS_THE_SOURCE = 'mkdir -p "$out_dir" && cp -R "$FAKE_SERVER_HOME/source-build/." "$out_dir/"'
    # collectstatic can collect what this build leaves, so only the exit status stops the deploy.
    VITE_STOPS_HALFWAY = textwrap.dedent(
        """\
        mkdir -p "$out_dir/assets" "$out_dir/lib"
        printf 'console.l' > "$out_dir/assets/base-1a2b.js"
        exit 1
        """
    )
    # The run stops here until the test lets it go on. It then writes to the paths that it got
    # when it started, as text, so each write resolves the links as they are at that moment.
    WAITS_FOR_A_LATER_DEPLOY = textwrap.dedent(
        """\
        touch "$FAKE_SERVER_HOME/writer-waits"
        read -r _ < "$FAKE_SERVER_HOME/resume-writer"
        """
    )
    COLLECTSTATIC_FINISHES_AFTER_A_LATER_DEPLOY = WAITS_FOR_A_LATER_DEPLOY + textwrap.dedent(
        """\
        rm -f "$STATIC_ROOT/lib/Inter/inter.woff2"
        mkdir -p "$STATIC_ROOT/assets"
        printf late > "$STATIC_ROOT/assets/late.js"
        touch "$FAKE_SERVER_HOME/writer-finished"
        """
    )
    VITE_FINISHES_AFTER_A_LATER_DEPLOY = WAITS_FOR_A_LATER_DEPLOY + textwrap.dedent(
        """\
        mkdir -p "$out_dir/.vite" "$out_dir/assets"
        printf '{}' > "$out_dir/.vite/manifest.json"
        printf late > "$out_dir/assets/late.js"
        touch "$FAKE_SERVER_HOME/writer-finished"
        """
    )
    # collectstatic deletes each changed file in STATIC_ROOT and writes it again, so a run that
    # stops halfway, on a full disk for example, leaves a file missing and another cut short.
    COLLECTSTATIC_LEAVES_ITS_DESTINATION_INCOMPLETE = textwrap.dedent(
        """\
        rm -f "$STATIC_ROOT/assets/retired-0f0f.js"
        printf 'console.l' > "$STATIC_ROOT/assets/base-1a2b.js"
        """
    )
    COLLECTSTATIC_STOPS_HALFWAY = COLLECTSTATIC_LEAVES_ITS_DESTINATION_INCOMPLETE + "exit 1"
    COLLECTSTATIC_WRITES_AFTER_THE_DEPLOY_GOT_A_SIGNAL = (
        COLLECTSTATIC_LEAVES_ITS_DESTINATION_INCOMPLETE
        + textwrap.dedent(
            """\
        kill -{signal} "$DEPLOY_SHELL"
        sleep 1
        printf late > "$STATIC_ROOT/assets/late.js"
        """
        )
    )
    COLLECTSTATIC_WRITES_WHILE_THE_NEXT_DEPLOY_RUNS = textwrap.dedent(
        """\
        (
          sleep 2
          mkdir -p "$STATIC_ROOT/assets"
          printf late > "$STATIC_ROOT/assets/late.js"
          touch "$FAKE_SERVER_HOME/late-write-done"
        ) > /dev/null 2>&1 &
        kill -KILL "$DEPLOY_SHELL"
        """
    )
    KILLS_THE_DEPLOY_AFTER_THE_CHOSEN_STEP = textwrap.dedent(
        """\
        echo step >> "$FAKE_STEP_LOG"
        [ "$(grep -c step "$FAKE_STEP_LOG")" != "$KILL_DEPLOY_AFTER_STEP" ] || kill -KILL "$DEPLOY_SHELL"
        """
    )
    # main() names these paths of a real server. Every other step is a command that PATH resolves.
    RUN_MAIN_OFF_THE_SERVER = textwrap.dedent(
        """\
        export DEPLOY_SHELL=$$
        source "$1"; shift
        cd() { if [ "$1" = /home/cinemata ]; then builtin cd "$FAKE_SERVER_HOME"; else builtin cd "$@"; fi; }
        source() { case "$1" in /home/cinemata/venv/bin/activate | /etc/cinematacms/app.env) ;; *) builtin source "$@" ;; esac; }
        mkdir() { [ "$*" = "-p /var/log/cinemata" ] || command mkdir "$@"; }
        # DeploymentHealthCheckTests runs the check against fakes of the services.
        verify_deployment_health() { echo verify_deployment_health >> "$FAKE_COMMAND_LOG"; }
        main "$@"
        """
    )

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.test_root = Path(self.temp_dir.name)

    def write_stand_in(self, path, name, body):
        # A run that still waits keeps reading the file that it started from.
        replacement = path.with_name(f"{path.name}.replacement")
        replacement.write_text(f'#!/bin/sh\nprintf \'%s\\n\' "{name} $*" >> "$FAKE_COMMAND_LOG"\n{body}\n')
        replacement.chmod(0o755)
        replacement.replace(path)

    def collectstatic_becomes(self, body):
        read_the_settings = (
            f"settings=$({shlex.quote(sys.executable)} -c {shlex.quote(self.COLLECTSTATIC_READS_THE_SETTINGS)})"
        )
        self.write_stand_in(
            self.test_root / "bin" / "python",
            "python",
            f'[ "$2" = collectstatic ] || exit 0\n{read_the_settings} || exit 64\neval "$settings"\n{body}',
        )

    def vite_becomes(self, body):
        self.write_stand_in(self.test_root / "bin" / "npm", "npm", self.NPM_RUNS_VITE + body)

    def host_checkout(self, **other_commands):
        checkout = self.test_root / "cinematacms"
        (checkout / "deploy").mkdir(parents=True)
        for tool in (FRONTEND_ARTIFACT_TOOL, PATH_EXCHANGE_TOOL):
            shutil.copy(tool, checkout / "deploy")
        (checkout / "frontend").mkdir()
        write_tree(checkout / "cms", {"__init__.py": "", "settings.py": self.SETTINGS})
        (self.test_root / "tmp").mkdir()
        os.mkfifo(self.test_root / "resume-writer")
        self.addCleanup(self.let_a_writer_that_still_waits_go_on, self.test_root / "resume-writer")
        self.source_build = write_frontend_build(self.test_root / "source-build", "console.log('source')")
        fake_bin = self.test_root / "bin"
        fake_bin.mkdir()
        commands = {
            "git": '[ "$*" != "rev-parse HEAD" ] || echo "$FAKE_HEAD"',
            "id": "echo 0",
            **dict.fromkeys(("make", "pip", "pnpm", "chown", "sync", "install", "systemctl"), "exit 0"),
            **other_commands,
        }
        for name, body in commands.items():
            self.write_stand_in(fake_bin / name, name, body)
        self.collectstatic_becomes(self.COLLECTSTATIC_COLLECTS_THE_BUILD)
        self.vite_becomes(self.VITE_BUILDS_THE_SOURCE)
        for script in ("deploy/apply-release-config.sh", "deploy/migrate-python-runtime.sh"):
            self.write_stand_in(checkout / script, script, "exit 0")
        return checkout

    def host_whose_deploy_can_be_killed_after_each_step(self):
        real_commands = ("mkdir", "rm", "mv", "mktemp", "chmod", "ln", "readlink", "cp", "cat", "python3")
        steps = {
            name: f'{shutil.which(name)} "$@" || exit\n{self.KILLS_THE_DEPLOY_AFTER_THE_CHOSEN_STEP}'
            for name in real_commands
        }
        stand_ins = dict.fromkeys(("chown", "sync"), self.KILLS_THE_DEPLOY_AFTER_THE_CHOSEN_STEP)
        checkout = self.host_checkout(**steps, **stand_ins)
        self.collectstatic_becomes(
            f"{self.COLLECTSTATIC_COLLECTS_THE_BUILD}\n{self.KILLS_THE_DEPLOY_AFTER_THE_CHOSEN_STEP}"
        )
        return checkout

    def serve_from_directories(self, checkout):
        old_build = write_frontend_build(checkout / FRONTEND_BUILD, "console.log('old')")
        write_tree(checkout / COLLECTED_STATIC, self.OLD_COLLECTED)
        return self.OLD_COLLECTED, old_build

    def serve_from_a_release(self, checkout):
        release = checkout / STATIC_RELEASES / "release.old"
        old_build = write_frontend_build(release / "build", "console.log('old')")
        write_tree(release / "collected", self.OLD_COLLECTED)
        (release / "REVISION").write_text(f"{self.OLD_REVISION}\n")
        (checkout / STATIC_RELEASES / "current").symlink_to("release.old")
        (checkout / COLLECTED_STATIC).symlink_to(STATIC_RELEASES / "current/collected")
        (checkout / FRONTEND_BUILD).parent.mkdir(parents=True)
        (checkout / FRONTEND_BUILD).symlink_to(Path("../../..") / STATIC_RELEASES / "current/build")
        return self.OLD_COLLECTED, old_build

    def served(self, checkout):
        return read_tree(checkout / COLLECTED_STATIC), read_tree(checkout / FRONTEND_BUILD)

    def served_after_a_deploy_of(self, build, *, over=OLD_COLLECTED):
        collected = {name: content for name, content in build.items() if not name.startswith(".vite/")}
        return over | collected, build

    def linked_release(self, checkout, link):
        return os.readlink(checkout / STATIC_RELEASES / link)

    def assert_host_keeps_only_the_releases_it_links_to(self, checkout):
        releases = sorted(path.name for path in (checkout / STATIC_RELEASES).glob("release.*"))
        links = sorted(path.name for path in (checkout / STATIC_RELEASES).iterdir() if path.is_symlink())
        self.assertEqual(releases, sorted({self.linked_release(checkout, link) for link in links}))
        self.assertEqual(list(checkout.rglob("*.new")), [])
        self.assertTrue((checkout / COLLECTED_STATIC).is_symlink())
        self.assertTrue((checkout / FRONTEND_BUILD).is_symlink())

    def environment(self, **changes):
        env = os.environ.copy()
        for inherited in ("CINEMATA_PREV_SHA", "DJANGO_SETTINGS_MODULE", "PYTHONPATH"):
            env.pop(inherited, None)
        env.update(
            {
                "FAKE_COMMAND_LOG": str(self.test_root / "commands.log"),
                "FAKE_SERVER_HOME": str(self.test_root),
                "FAKE_STEP_LOG": os.devnull,
                "KILL_DEPLOY_AFTER_STEP": "never",
                "PATH": f"{self.test_root / 'bin'}:{env['PATH']}",
                "TMPDIR": str(self.test_root / "tmp"),
                **changes,
            }
        )
        return env

    def bash(self, command, arguments):
        return ["bash", "-c", command, "restart-test", str(RESTART_SCRIPT), *arguments]

    def run_bash(self, command, arguments, *, cwd, **environment):
        command_log = self.test_root / "commands.log"
        command_log.unlink(missing_ok=True)
        result = subprocess.run(
            self.bash(command, arguments),
            cwd=cwd,
            env=self.environment(**environment),
            capture_output=True,
            text=True,
            check=False,
        )
        commands = command_log.read_text().splitlines() if command_log.exists() else []
        return result, [command.rstrip() for command in commands]

    def start_bash(self, command, arguments, *, cwd, **environment):
        # A writer that outlives the run would keep a pipe open, so the output goes to a file.
        with (self.test_root / "interrupted-run.log").open("w") as output:
            return subprocess.Popen(
                self.bash(command, arguments),
                cwd=cwd,
                env=self.environment(**environment),
                stdout=output,
                stderr=subprocess.STDOUT,
            )

    def run_restart_functions(self, checkout, steps, *arguments, **environment):
        command = (
            f'export DEPLOY_SHELL=$$\nsource "$1"; shift; parse_restart_args "$@"\n{steps}\necho "restart continued"'
        )
        return self.run_bash(command, arguments, cwd=checkout, **environment)

    def run_restart_main(self, *arguments, checked_out=NEW_REVISION):
        result, commands = self.run_bash(
            self.RUN_MAIN_OFF_THE_SERVER, arguments, cwd=self.test_root, FAKE_HEAD=checked_out
        )
        git_commands = [command for command in commands if command.startswith("git ")]
        steps = [command for command in commands if not command.startswith(("git ", "id "))]
        return result, steps, git_commands

    def start_restart_main(self, *arguments):
        return self.start_bash(self.RUN_MAIN_OFF_THE_SERVER, arguments, cwd=self.test_root, FAKE_HEAD="b" * 40)

    def roll_back(self, checkout, revision, **environment):
        return self.run_bash(self.ROLL_BACK, [revision], cwd=checkout, **environment)

    def start_rollback(self, checkout, revision):
        return self.start_bash(self.ROLL_BACK, [revision], cwd=checkout)

    def wait_for(self, path):
        deadline = time.monotonic() + 30
        while not path.exists():
            if time.monotonic() > deadline:
                self.fail(f"{path.name} never appeared:\n{(self.test_root / 'interrupted-run.log').read_text()}")
            time.sleep(0.01)

    def let_a_writer_that_still_waits_go_on(self, gate):
        # Opening the gate fails while no writer reads from it.
        try:
            opened = os.open(gate, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as no_writer_reads:
            if no_writer_reads.errno != errno.ENXIO:
                raise
            return False
        with os.fdopen(opened, "w") as resume:
            resume.write("go on\n")
        return True

    def let_the_waiting_writer_finish(self):
        deadline = time.monotonic() + 30
        while not self.let_a_writer_that_still_waits_go_on(self.test_root / "resume-writer"):
            if time.monotonic() > deadline:
                self.fail("No writer waited.")
            time.sleep(0.01)
        self.wait_for(self.test_root / "writer-finished")

    def kill_the_run_while_its_writer_waits(self, run):
        self.wait_for(self.test_root / "writer-waits")
        run.kill()
        run.wait()

    def release(self, checkout, link):
        release = checkout / STATIC_RELEASES / link
        return read_tree(release / "collected"), read_tree(release / "build")

    def pack_frontend(self, script="console.log('new')", *, built_from=NEW_REVISION):
        build = self.test_root / "ci-build"
        artifact = self.test_root / "artifact"
        for earlier in (build, artifact):
            shutil.rmtree(earlier, ignore_errors=True)
        files = write_frontend_build(build, script)
        pack_frontend_artifact(build, built_from, artifact)
        return artifact, files

    def deploy_artifact(self, checkout, script="console.log('new')", *, revision=NEW_REVISION, **environment):
        artifact, build = self.pack_frontend(script, built_from=revision)
        result, commands = self.run_restart_functions(
            checkout, self.ACTIVATE, "--revision", revision, "--frontend-artifact", str(artifact), **environment
        )
        return result, commands, build

    def test_prebuilt_frontend_is_served_from_a_new_release_without_npm(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)

        result, commands, new_build = self.deploy_artifact(checkout)

        releases = checkout / STATIC_RELEASES
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("restart continued", result.stdout)
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(new_build))
        self.assertEqual((releases / "current/REVISION").read_text().strip(), self.NEW_REVISION)
        self.assertEqual(
            commands,
            [
                "python manage.py collectstatic --noinput",
                f"chown -R www-data: {STATIC_RELEASES / self.linked_release(checkout, 'current')}",
                "sync",
            ],
        )
        self.assertEqual(self.linked_release(checkout, "previous"), "release.old")
        self.assertEqual(
            (read_tree(releases / "release.old/collected"), read_tree(releases / "release.old/build")), old_frontend
        )
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    def test_new_release_keeps_the_bundles_that_open_pages_still_request(self):
        checkout = self.host_checkout()
        self.serve_from_a_release(checkout)
        # collectstatic skips a source that is older than its collected copy, so a copy with a new
        # time would hide a file that the checkout changed a moment before the deploy copied it.
        collected_an_hour_ago = int(time.time()) - 3600
        admin_styles = checkout / STATIC_RELEASES / "release.old/collected/admin/css/base.css"
        os.utime(admin_styles, (collected_an_hour_ago, collected_an_hour_ago))

        result, _, new_build = self.deploy_artifact(checkout)

        served = checkout / COLLECTED_STATIC
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("assets/retired-0f0f.js", new_build)
        self.assertEqual((served / "assets/retired-0f0f.js").read_text(), "export {}")
        self.assertEqual(int((served / "admin/css/base.css").stat().st_mtime), collected_an_hour_ago)

    def test_release_belongs_to_the_web_server_and_is_on_disk_before_it_is_served(self):
        records_the_served_release = 'echo "serving $(readlink static_releases/current)" >> "$FAKE_COMMAND_LOG"'
        checkout = self.host_checkout(chown=records_the_served_release, sync=records_the_served_release)
        self.serve_from_a_release(checkout)

        result, commands, _ = self.deploy_artifact(checkout)

        new_release = checkout / STATIC_RELEASES / self.linked_release(checkout, "current")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(new_release.name, "release.old")
        self.assertEqual(
            commands[1:],
            [
                f"chown -R www-data: {STATIC_RELEASES / new_release.name}",
                "serving release.old",
                "sync",
                "serving release.old",
            ],
        )
        self.assertEqual(stat.S_IMODE(new_release.stat().st_mode), 0o755)

    def test_copy_of_the_served_directories_is_on_disk_before_they_become_links(self):
        checkout = self.host_checkout(
            sync='[ -L static_collected ] || echo "static_collected is a directory" >> "$FAKE_COMMAND_LOG"'
        )
        self.serve_from_directories(checkout)

        _, commands, _ = self.deploy_artifact(checkout)

        copied = next(index for index, command in enumerate(commands) if command.startswith("chown "))
        self.assertEqual(commands[copied + 1 : copied + 3], ["sync", "static_collected is a directory"])

    def test_web_server_can_enter_the_releases_whatever_the_umask_of_the_deploy(self):
        checkout = self.host_checkout()
        artifact, _ = self.pack_frontend()

        result, _ = self.run_restart_functions(
            checkout,
            f"umask 077\n{self.ACTIVATE}",
            "--revision",
            self.NEW_REVISION,
            "--frontend-artifact",
            str(artifact),
        )

        releases = checkout / STATIC_RELEASES
        self.assertEqual(result.returncode, 0, result.stderr)
        for entered in (releases, releases / "current", releases / "previous"):
            self.assertEqual(stat.S_IMODE(entered.stat().st_mode), 0o755, entered)

    def run_restart_main_on_a_host_without_pnpm(self, *arguments):
        (self.test_root / "bin" / "pnpm").unlink()
        without_pnpm = [
            directory for directory in os.environ["PATH"].split(os.pathsep) if not (Path(directory) / "pnpm").exists()
        ]
        return self.run_bash(
            self.RUN_MAIN_OFF_THE_SERVER,
            arguments,
            cwd=self.test_root,
            FAKE_HEAD=self.NEW_REVISION,
            PATH=os.pathsep.join([str(self.test_root / "bin"), *without_pnpm]),
        )

    def test_restart_on_a_host_without_pnpm_stops_before_it_changes_anything(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)

        result, commands = self.run_restart_main_on_a_host_without_pnpm("--revision", self.NEW_REVISION)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Run install-nodejs.sh from the commit you are deploying.", result.stderr)
        self.assertEqual(commands, ["id -u"])
        self.assertEqual(self.served(checkout), old_frontend)

    @only_linux_swaps_a_directory_for_a_link
    def test_restart_with_a_prebuilt_frontend_needs_no_pnpm(self):
        checkout = self.host_checkout()
        self.serve_from_a_release(checkout)
        artifact, new_build = self.pack_frontend()

        result, _ = self.run_restart_main_on_a_host_without_pnpm(
            "--revision", self.NEW_REVISION, "--frontend-artifact", str(artifact)
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(new_build))

    def test_rejected_artifact_leaves_the_served_frontend_unchanged(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)
        artifact, _ = self.pack_frontend(built_from="b" * 40)

        result, commands = self.run_restart_functions(
            checkout, self.ACTIVATE, "--revision", self.NEW_REVISION, "--frontend-artifact", str(artifact)
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("restart continued", result.stdout)
        self.assertIn(f"not from {self.NEW_REVISION}", result.stderr)
        self.assertEqual(commands, [])
        self.assertEqual(self.served(checkout), old_frontend)
        self.assertEqual(self.linked_release(checkout, "current"), "release.old")

    def test_failed_collectstatic_leaves_the_served_frontend_unchanged(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)
        self.collectstatic_becomes(self.COLLECTSTATIC_STOPS_HALFWAY)

        result, _, _ = self.deploy_artifact(checkout)

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("restart continued", result.stdout)
        self.assertEqual(self.served(checkout), old_frontend)
        self.assertEqual(self.linked_release(checkout, "current"), "release.old")

    def test_deploy_deletes_the_release_that_a_stopped_deploy_left_unfinished(self):
        checkout = self.host_checkout()
        self.serve_from_a_release(checkout)
        self.collectstatic_becomes(self.COLLECTSTATIC_STOPS_HALFWAY)
        self.deploy_artifact(checkout)
        self.assertEqual(len(list((checkout / STATIC_RELEASES).glob("release.*"))), 2)
        self.collectstatic_becomes(self.COLLECTSTATIC_COLLECTS_THE_BUILD)

        result, _, new_build = self.deploy_artifact(checkout)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(new_build))
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    def test_host_keeps_the_served_release_and_the_one_before_it(self):
        checkout = self.host_checkout()
        self.serve_from_a_release(checkout)

        for script in ("console.log('second')", "console.log('third')"):
            result, _, _ = self.deploy_artifact(checkout, script)
            self.assertEqual(result.returncode, 0, result.stderr)

        releases = checkout / STATIC_RELEASES
        self.assertEqual((releases / "current/build/assets/base-1a2b.js").read_text(), "console.log('third')")
        self.assertEqual((releases / "previous/build/assets/base-1a2b.js").read_text(), "console.log('second')")
        self.assertFalse((releases / "release.old").exists())
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    def assert_run_killed_at_any_step_serves_one_whole_frontend(self, prepare, run):
        every_host = self.test_root
        for step in range(1, 100):
            with self.subTest(killed_after_step=step):
                self.test_root = every_host / f"killed-after-step-{step}"
                self.test_root.mkdir()
                checkout = self.host_whose_deploy_can_be_killed_after_each_step()
                frontend_before, frontend_after = prepare(checkout)

                killed, _ = run(
                    checkout, FAKE_STEP_LOG=str(self.test_root / "steps.log"), KILL_DEPLOY_AFTER_STEP=str(step)
                )
                if killed.returncode == 0:
                    break
                self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stderr)
                self.assertIn(self.served(checkout), [frontend_before, frontend_after])

                retried, _ = run(checkout)

                self.assertEqual(retried.returncode, 0, retried.stderr)
                self.assertEqual(self.served(checkout), frontend_after)
                self.assert_host_keeps_only_the_releases_it_links_to(checkout)
        else:
            self.fail("The run was still killed after 99 steps.")
        self.assertGreater(step, 10, "Too few steps killed the run.")

    def assert_deploy_killed_at_any_step_serves_one_whole_frontend(self, serve):
        def serve_the_old_frontend(checkout):
            old_frontend = serve(checkout)
            _, new_build = self.pack_frontend()
            return old_frontend, self.served_after_a_deploy_of(new_build)

        self.assert_run_killed_at_any_step_serves_one_whole_frontend(
            serve_the_old_frontend, lambda checkout, **kill: self.deploy_artifact(checkout, **kill)[:2]
        )

    def test_deploy_killed_at_any_step_serves_the_old_frontend_or_the_new_one(self):
        self.assert_deploy_killed_at_any_step_serves_one_whole_frontend(self.serve_from_a_release)

    def test_rollback_killed_at_any_step_serves_the_reverted_frontend_or_the_restored_one(self):
        def serve_the_frontend_that_the_rollback_reverts(checkout):
            old_collected, old_build = self.serve_from_a_release(checkout)
            deployed, _, _ = self.deploy_artifact(checkout)
            self.assertEqual(deployed.returncode, 0, deployed.stderr)
            reverted_collected, reverted_build = self.served(checkout)
            return (reverted_collected, reverted_build), (reverted_collected | old_collected, old_build)

        self.assert_run_killed_at_any_step_serves_one_whole_frontend(
            serve_the_frontend_that_the_rollback_reverts,
            lambda checkout, **kill: self.roll_back(checkout, self.OLD_REVISION, **kill),
        )

    def test_collectstatic_that_outlives_a_killed_deploy_cannot_change_the_served_frontend(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)
        self.collectstatic_becomes(self.COLLECTSTATIC_WRITES_AFTER_THE_DEPLOY_GOT_A_SIGNAL.format(signal="KILL"))

        killed, _, _ = self.deploy_artifact(checkout)

        self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stderr)
        self.assertEqual(len(list((checkout / STATIC_RELEASES).glob("release.*/collected/assets/late.js"))), 1)
        self.assertEqual(self.served(checkout), old_frontend)

    def test_deploy_of_the_same_commit_does_not_serve_what_a_killed_deploy_collected(self):
        checkout = self.host_checkout()
        self.serve_from_a_release(checkout)
        self.collectstatic_becomes(self.COLLECTSTATIC_WRITES_WHILE_THE_NEXT_DEPLOY_RUNS)
        killed, _, _ = self.deploy_artifact(checkout)
        self.collectstatic_becomes(self.COLLECTSTATIC_COLLECTS_THE_BUILD)

        retried, _, new_build = self.deploy_artifact(checkout)
        late_write_done = self.test_root / "late-write-done"
        for _ in range(100):
            if late_write_done.exists():
                break
            time.sleep(0.1)

        self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stderr)
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertTrue(late_write_done.exists())
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(new_build))

    def assert_writer_that_outlives_its_run_cannot_change_a_later_release(self, checkout, start_run):
        old_frontend = self.release(checkout, "current")
        run = start_run()
        self.kill_the_run_while_its_writer_waits(run)
        self.collectstatic_becomes(self.COLLECTSTATIC_COLLECTS_THE_BUILD)
        self.vite_becomes(self.VITE_BUILDS_THE_SOURCE)

        deployed, _, new_build = self.deploy_artifact(checkout)
        self.let_the_waiting_writer_finish()

        new_frontend = self.served_after_a_deploy_of(new_build)
        self.assertEqual(deployed.returncode, 0, deployed.stderr)
        self.assertEqual(self.served(checkout), new_frontend)
        self.assertEqual((checkout / STATIC_RELEASES / "current/REVISION").read_text().strip(), self.NEW_REVISION)
        self.assertEqual(self.release(checkout, "previous"), old_frontend)

        # The writer made its directory again after the deploy deleted it.
        deployed_again, _, newer_build = self.deploy_artifact(checkout, "console.log('newer')", revision="d" * 40)

        self.assertEqual(deployed_again.returncode, 0, deployed_again.stderr)
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(newer_build, over=new_frontend[0]))
        self.assertEqual(self.release(checkout, "previous"), new_frontend)
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    def test_collectstatic_that_outlives_a_source_deploy_cannot_change_a_later_release(self):
        checkout = self.host_checkout()
        self.serve_from_a_release(checkout)
        self.collectstatic_becomes(self.COLLECTSTATIC_FINISHES_AFTER_A_LATER_DEPLOY)

        self.assert_writer_that_outlives_its_run_cannot_change_a_later_release(
            checkout, lambda: self.start_restart_main("--no-pull")
        )

    def test_vite_that_outlives_a_source_deploy_cannot_change_a_later_release(self):
        checkout = self.host_checkout()
        self.serve_from_a_release(checkout)
        self.vite_becomes(self.VITE_FINISHES_AFTER_A_LATER_DEPLOY)

        self.assert_writer_that_outlives_its_run_cannot_change_a_later_release(
            checkout, lambda: self.start_restart_main("--no-pull")
        )

    def test_collectstatic_that_outlives_a_rollback_cannot_change_a_later_release(self):
        checkout = self.host_checkout()
        self.serve_from_a_release(checkout)
        self.collectstatic_becomes(self.COLLECTSTATIC_FINISHES_AFTER_A_LATER_DEPLOY)

        self.assert_writer_that_outlives_its_run_cannot_change_a_later_release(
            checkout, lambda: self.start_rollback(checkout, "c" * 40)
        )

    def test_restart_with_a_prebuilt_frontend_keeps_every_other_step(self):
        before_the_frontend = [
            self.LINKS_A_LEGACY_VENV,
            "pip install -r requirements.txt",
            "deploy/apply-release-config.sh --no-restart",
        ]
        after_the_frontend = [
            "python manage.py migrate",
            "python manage.py backfill_media_storage_usage",
            "chown -R www-data. /home/cinemata/",
            *(
                f"install -m 0644 deploy/{unit}.service /etc/systemd/system/{unit}.service"
                for unit in self.UNITS.split()
            ),
            "systemctl daemon-reload",
            f"systemctl enable {self.UNITS}",
            *APPLICATION_RESTART,
            "verify_deployment_health",
        ]
        checkout = self.host_checkout()
        self.serve_from_a_release(checkout)
        artifact, new_build = self.pack_frontend()

        source_build, source_build_steps, _ = self.run_restart_main("--revision", self.NEW_REVISION)
        source_release = STATIC_RELEASES / self.linked_release(checkout, "current")
        prebuilt, prebuilt_steps, _ = self.run_restart_main(
            "--revision", self.NEW_REVISION, "--frontend-artifact", str(artifact)
        )

        self.assertEqual(source_build.returncode, 0, source_build.stderr)
        self.assertEqual(
            source_build_steps,
            [
                *before_the_frontend,
                "pnpm install --frozen-lockfile --package-import-method=clone-or-copy",
                "pnpm run build:packages",
                f"npm run build -- --outDir {checkout / source_release / 'build'} --emptyOutDir",
                "python manage.py collectstatic --noinput",
                f"chown -R www-data: {source_release}",
                "sync",
                *after_the_frontend,
            ],
        )
        self.assertEqual(prebuilt.returncode, 0, prebuilt.stderr)
        self.assertEqual(
            prebuilt_steps,
            [
                *before_the_frontend,
                "python manage.py collectstatic --noinput",
                f"chown -R www-data: {STATIC_RELEASES / self.linked_release(checkout, 'current')}",
                "sync",
                *after_the_frontend,
            ],
        )
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(new_build))

    def test_restart_changes_nothing_when_the_checkout_does_not_reach_the_revision(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)
        artifact, _ = self.pack_frontend()

        result, steps, _ = self.run_restart_main(
            "--revision", self.NEW_REVISION, "--frontend-artifact", str(artifact), checked_out="b" * 40
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(steps, [self.LINKS_A_LEGACY_VENV])
        self.assertEqual(self.served(checkout), old_frontend)

    def test_restart_checks_the_artifact_before_it_moves_the_checkout(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)
        artifact, _ = self.pack_frontend(built_from="b" * 40)

        result, steps, git_commands = self.run_restart_main(
            "--revision", self.NEW_REVISION, "--frontend-artifact", str(artifact)
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"not from {self.NEW_REVISION}", result.stderr)
        self.assertEqual(git_commands, [])
        self.assertEqual(steps, [self.LINKS_A_LEGACY_VENV])
        self.assertEqual(self.served(checkout), old_frontend)

    def test_deploy_signalled_during_collectstatic_restarts_the_services_on_the_old_frontend(self):
        records_the_frontend_at_the_restart = textwrap.dedent(
            """\
            if [ "$1 $2" = "restart mediacms" ]; then
              cp -RL static_collected "$FAKE_SERVER_HOME/collected-at-restart"
              cp -RL frontend/build/production/static "$FAKE_SERVER_HOME/build-at-restart"
            fi
            """
        )
        every_host = self.test_root
        for name in ("TERM", "HUP"):
            with self.subTest(signal=name):
                self.test_root = every_host / name
                self.test_root.mkdir()
                checkout = self.host_checkout(systemctl=records_the_frontend_at_the_restart)
                old_frontend = self.serve_from_a_release(checkout)
                self.collectstatic_becomes(self.COLLECTSTATIC_WRITES_AFTER_THE_DEPLOY_GOT_A_SIGNAL.format(signal=name))
                artifact, _ = self.pack_frontend()

                result, steps, _ = self.run_restart_main(
                    "--revision", self.NEW_REVISION, "--frontend-artifact", str(artifact)
                )

                self.assertEqual(result.returncode, -getattr(signal, f"SIG{name}"), result.stderr)
                self.assertEqual(
                    steps[-len(APPLICATION_RESTART) - 1 :], ["systemctl daemon-reload", *APPLICATION_RESTART]
                )
                self.assertEqual(
                    (
                        read_tree(self.test_root / "collected-at-restart"),
                        read_tree(self.test_root / "build-at-restart"),
                    ),
                    old_frontend,
                )
                self.assertEqual(self.served(checkout), old_frontend)

    def test_first_prebuilt_frontend_on_a_new_host_is_served_from_a_release(self):
        checkout = self.host_checkout()

        result, _, new_build = self.deploy_artifact(checkout)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(new_build, over={}))
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    @only_linux_swaps_a_directory_for_a_link
    def test_first_prebuilt_frontend_moves_the_served_directories_into_releases(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_directories(checkout)

        result, _, new_build = self.deploy_artifact(checkout)

        releases = checkout / STATIC_RELEASES
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(new_build))
        self.assertEqual(
            (read_tree(releases / "previous/collected"), read_tree(releases / "previous/build")), old_frontend
        )
        self.assertFalse((releases / "previous/REVISION").exists())
        self.assertEqual(stat.S_IMODE((releases / "previous").stat().st_mode), 0o755)
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    @only_linux_swaps_a_directory_for_a_link
    def test_first_prebuilt_frontend_killed_at_any_step_serves_the_old_frontend_or_the_new_one(self):
        self.assert_deploy_killed_at_any_step_serves_one_whole_frontend(self.serve_from_directories)

    @only_linux_swaps_a_directory_for_a_link
    def test_failed_first_prebuilt_frontend_keeps_serving_what_the_directories_held(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_directories(checkout)
        self.collectstatic_becomes(self.COLLECTSTATIC_STOPS_HALFWAY)

        result, _, _ = self.deploy_artifact(checkout)

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.served(checkout), old_frontend)

    def test_host_that_cannot_swap_its_directories_is_left_as_it_was(self):
        cannot_swap = f'[ "$1" != deploy/exchange-paths.py ] || exit 1\nexec {shutil.which("python3")} "$@"'
        for frontend in ("source", "prebuilt"):
            with self.subTest(frontend=frontend):
                self.test_root = Path(self.temp_dir.name) / frontend
                self.test_root.mkdir()
                checkout = self.host_checkout(python3=cannot_swap)
                old_frontend = self.serve_from_directories(checkout)
                artifact, _ = self.pack_frontend()
                prebuilt = ["--frontend-artifact", str(artifact)] if frontend == "prebuilt" else []

                result, steps, git_commands = self.run_restart_main("--revision", self.NEW_REVISION, *prebuilt)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"Error: {COLLECTED_STATIC} is still a directory.", result.stderr)
                self.assertIn("deploy/README.md", result.stderr)
                self.assertEqual(git_commands, [])
                self.assertEqual(
                    [step for step in steps if step.startswith(("pip ", "npm ", "pnpm ", "systemctl "))], []
                )
                self.assertEqual(self.served(checkout), old_frontend)
                self.assertFalse((checkout / COLLECTED_STATIC).is_symlink())
                self.assertFalse((checkout / FRONTEND_BUILD).is_symlink())

    @only_linux_swaps_a_directory_for_a_link
    def test_deploy_keeps_serving_a_directory_that_replaced_a_link(self):
        # `make frontend-clean` deletes the link, and the build after it writes a directory in its place.
        checkout = self.host_checkout()
        _, old_build = self.serve_from_a_release(checkout)
        built_by_hand = {"assets/base-9f9f.js": "console.log('by hand')"}
        (checkout / COLLECTED_STATIC).unlink()
        write_tree(checkout / COLLECTED_STATIC, built_by_hand)
        self.collectstatic_becomes(self.COLLECTSTATIC_STOPS_HALFWAY)

        result, _, _ = self.deploy_artifact(checkout)

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.served(checkout), (built_by_hand, old_build))
        self.assertTrue((checkout / COLLECTED_STATIC).is_symlink())

    @only_linux_swaps_a_directory_for_a_link
    def test_path_exchange_swaps_a_directory_and_a_link(self):
        (self.test_root / "release").mkdir()
        (self.test_root / "served").mkdir()
        (self.test_root / "served.new").symlink_to("release")

        result = subprocess.run(
            [sys.executable, str(PATH_EXCHANGE_TOOL), "served.new", "served"],
            cwd=self.test_root,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.readlink(self.test_root / "served"), "release")
        self.assertFalse((self.test_root / "served.new").is_symlink())
        self.assertTrue((self.test_root / "served.new").is_dir())

    def test_path_exchange_reports_a_path_it_cannot_swap(self):
        (self.test_root / "served").mkdir()

        result = subprocess.run(
            [sys.executable, str(PATH_EXCHANGE_TOOL), "served.new", "served"],
            cwd=self.test_root,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("Error: ", result.stderr)
        self.assertTrue((self.test_root / "served").is_dir())

    def test_source_build_is_served_from_a_new_release(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)

        result, steps, _ = self.run_restart_main("--revision", self.NEW_REVISION)

        releases = checkout / STATIC_RELEASES
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("make quick-build", steps)
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(self.source_build))
        self.assertEqual(self.linked_release(checkout, "previous"), "release.old")
        self.assertEqual(self.release(checkout, "previous"), old_frontend)
        self.assertEqual((releases / "previous/REVISION").read_text().strip(), self.OLD_REVISION)
        # Only a checked artifact proves which commit a build came from.
        self.assertFalse((releases / "current/REVISION").exists())
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    @only_linux_swaps_a_directory_for_a_link
    def test_source_build_moves_the_served_directories_into_releases(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_directories(checkout)

        result, _, _ = self.run_restart_main("--revision", self.NEW_REVISION)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(self.source_build))
        self.assertEqual(self.release(checkout, "previous"), old_frontend)
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    def test_source_build_that_stops_halfway_is_never_served(self):
        for stops_halfway in ("vite", "collectstatic"):
            with self.subTest(stops_halfway=stops_halfway):
                self.test_root = Path(self.temp_dir.name) / stops_halfway
                self.test_root.mkdir()
                checkout = self.host_checkout()
                old_frontend = self.serve_from_a_release(checkout)
                if stops_halfway == "vite":
                    self.vite_becomes(self.VITE_STOPS_HALFWAY)
                else:
                    self.collectstatic_becomes(self.COLLECTSTATIC_STOPS_HALFWAY)

                result, steps, _ = self.run_restart_main("--revision", self.NEW_REVISION)

                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("python manage.py migrate", steps)
                self.assertEqual(self.served(checkout), old_frontend)
                self.assertEqual(self.linked_release(checkout, "current"), "release.old")

    def host_after_a_deploy(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)
        deployed, _, _ = self.deploy_artifact(checkout)
        self.assertEqual(deployed.returncode, 0, deployed.stderr)
        return checkout, old_frontend, self.served(checkout), self.linked_release(checkout, "current")

    def test_rollback_serves_the_build_of_the_release_before_the_deploy_without_a_build(self):
        checkout, (_, old_build), _, reverted_release = self.host_after_a_deploy()

        result, commands = self.roll_back(checkout, self.OLD_REVISION)

        releases = checkout / STATIC_RELEASES
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("rollback continued", result.stdout)
        self.assertEqual(read_tree(checkout / FRONTEND_BUILD), old_build)
        self.assertEqual((releases / "current/REVISION").read_text().strip(), self.OLD_REVISION)
        self.assertEqual(self.linked_release(checkout, "previous"), reverted_release)
        self.assertEqual(
            commands, [f"chown -R www-data: {STATIC_RELEASES / self.linked_release(checkout, 'current')}", "sync"]
        )
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    def test_rollback_keeps_the_bundles_that_the_running_services_still_render(self):
        # A service renders the bundle names of the manifest that it read until it restarts.
        checkout, (old_collected, _), (reverted_collected, _), _ = self.host_after_a_deploy()
        only_in_the_reverted_release = "assets/player-7a8b.js"
        in_both_releases = "assets/base-1a2b.js"
        self.assertNotIn(only_in_the_reverted_release, old_collected)
        self.assertNotEqual(reverted_collected[in_both_releases], old_collected[in_both_releases])

        self.roll_back(checkout, self.OLD_REVISION)

        served_collected = read_tree(checkout / COLLECTED_STATIC)
        self.assertEqual(served_collected, reverted_collected | old_collected)
        self.assertIn(only_in_the_reverted_release, served_collected)
        self.assertEqual(served_collected[in_both_releases], old_collected[in_both_releases])

    def test_rollback_of_a_rollback_serves_the_reverted_release_again(self):
        checkout, _, (reverted_collected, reverted_build), _ = self.host_after_a_deploy()
        self.roll_back(checkout, self.OLD_REVISION)
        rolled_back_collected, _ = self.served(checkout)

        result, _ = self.roll_back(checkout, self.NEW_REVISION)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.served(checkout), (rolled_back_collected | reverted_collected, reverted_build))
        self.assertEqual((checkout / STATIC_RELEASES / "current/REVISION").read_text().strip(), self.NEW_REVISION)
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    def test_rollback_to_the_served_commit_changes_no_link(self):
        checkout, _, served, served_release = self.host_after_a_deploy()

        result, commands = self.roll_back(checkout, self.NEW_REVISION)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(commands, [])
        self.assertEqual(self.served(checkout), served)
        self.assertEqual(self.linked_release(checkout, "current"), served_release)
        self.assertEqual(self.linked_release(checkout, "previous"), "release.old")

    def test_rollback_of_a_deploy_that_never_served_its_frontend_keeps_the_served_release(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_a_release(checkout)
        self.collectstatic_becomes(self.COLLECTSTATIC_STOPS_HALFWAY)
        self.deploy_artifact(checkout)

        result, _ = self.roll_back(checkout, self.OLD_REVISION)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.served(checkout), old_frontend)
        self.assertEqual(self.linked_release(checkout, "current"), "release.old")
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    def test_rollback_builds_from_source_without_a_release_of_its_target(self):
        checkout, _, reverted_frontend, reverted_release = self.host_after_a_deploy()

        result, commands = self.roll_back(checkout, "c" * 40)

        releases = checkout / STATIC_RELEASES
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.served(checkout), self.served_after_a_deploy_of(self.source_build, over=reverted_frontend[0])
        )
        self.assertEqual(self.linked_release(checkout, "previous"), reverted_release)
        self.assertEqual(self.release(checkout, "previous"), reverted_frontend)
        self.assertFalse((releases / "current/REVISION").exists())
        self.assertRegex(commands[0], r"^npm run build -- --outDir \S+/build --emptyOutDir$")
        self.assertEqual(commands[1], "python manage.py collectstatic --noinput")
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    @only_linux_swaps_a_directory_for_a_link
    def test_rollback_on_a_host_that_serves_from_directories_builds_into_a_release(self):
        checkout = self.host_checkout()
        old_frontend = self.serve_from_directories(checkout)

        result, _ = self.roll_back(checkout, "c" * 40)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.served(checkout), self.served_after_a_deploy_of(self.source_build))
        self.assertEqual(self.release(checkout, "previous"), old_frontend)
        self.assert_host_keeps_only_the_releases_it_links_to(checkout)

    def test_rollback_that_stops_halfway_serves_the_frontend_that_it_found(self):
        cannot_copy_every_file = textwrap.dedent(
            f"""\
            if [ "$2" = static_releases/previous/collected/. ]; then
              printf 'console.l' > "$3/assets/base-1a2b.js"
              exit 1
            fi
            exec {shutil.which("cp")} "$@"
            """
        )
        for stops_halfway, revision in (("cp", self.OLD_REVISION), ("vite", "c" * 40), ("collectstatic", "c" * 40)):
            with self.subTest(stops_halfway=stops_halfway):
                self.test_root = Path(self.temp_dir.name) / stops_halfway
                self.test_root.mkdir()
                checkout, _, reverted_frontend, reverted_release = self.host_after_a_deploy()
                if stops_halfway == "cp":
                    self.write_stand_in(self.test_root / "bin" / "cp", "cp", cannot_copy_every_file)
                elif stops_halfway == "vite":
                    self.vite_becomes(self.VITE_STOPS_HALFWAY)
                else:
                    self.collectstatic_becomes(self.COLLECTSTATIC_STOPS_HALFWAY)

                result, _ = self.roll_back(checkout, revision)

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn("rollback continued", result.stdout)
                self.assertEqual(self.served(checkout), reverted_frontend)
                self.assertEqual(self.linked_release(checkout, "current"), reverted_release)
                self.assertEqual(self.linked_release(checkout, "previous"), "release.old")

    def test_rollback_restores_the_frontend_between_the_packages_and_the_restart(self):
        rollback = (PROJECT_ROOT / "rollback.sh").read_text()
        # A plain statement: `set -e` does not stop a failed step of a function that an `if` tests.
        restore = '\nroll_back_static_release "$TARGET_SHA"\n'

        self.assertLess(rollback.index("\nadopt_served_frontend\n"), rollback.index("\ngit checkout "))
        self.assertLess(rollback.index("\ninstall_python_requirements\n"), rollback.index(restore))
        self.assertLess(rollback.index(restore), rollback.index("\nrestart_application_services\n"))
        self.assertNotIn("make quick-build", rollback)

    def test_restart_links_the_directory_that_django_collects_into_and_nginx_serves(self):
        result, _ = self.run_restart_functions(self.test_root, 'printf "%s\\n" "$COLLECTED_STATIC" "$FRONTEND_BUILD"')
        collected_static, frontend_build = result.stdout.splitlines()[:2]
        settings = (PROJECT_ROOT / "cms" / "settings.py").read_text()

        self.assertEqual((collected_static, frontend_build), (str(COLLECTED_STATIC), str(FRONTEND_BUILD)))
        self.assertIn(f'os.path.join(BASE_DIR, "{collected_static}")', settings)
        self.assertIn('BASE_DIR, "' + '", "'.join(Path(frontend_build).parts) + '"', settings)
        self.assertIn(
            f"alias /home/cinemata/cinematacms/{collected_static}/;",
            (PROJECT_ROOT / "deploy" / "mediacms.io").read_text(),
        )


class LocalGrafanaInstallerTests(unittest.TestCase):
    def test_installer_help_documents_the_public_url(self):
        result = subprocess.run(
            ["bash", str(LOCAL_GRAFANA_INSTALLER), "--help"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--public-url URL", result.stdout)
        self.assertIn("127.0.0.1:3000", result.stdout)

        installer = LOCAL_GRAFANA_INSTALLER.read_text()
        self.assertIn("admin reset-admin-password --password-from-stdin", installer)
        self.assertIn("EnvironmentFile=-${bootstrap_env}", installer)
        self.assertNotIn("GF_SECURITY_ADMIN_PASSWORD__FILE", installer)

    def test_dashboard_queries_use_documented_metrics(self):
        dashboard = json.loads((PROJECT_ROOT / "deploy/grafana/overview.json").read_text())
        coverage = json.loads((PROJECT_ROOT / "config/observability/coverage.json").read_text())
        queries = "\n".join(target["expr"] for panel in dashboard["panels"] for target in panel["targets"])

        for metric in (
            "cinematacms_http_requests_total",
            "cinematacms_http_request_duration_seconds",
            "cinematacms_celery_queue_depth",
            "cinematacms_celery_beat_freshness_timestamp_seconds",
        ):
            self.assertIn(metric, coverage["metric_schemas"])
            self.assertIn(metric, queries)

    def test_nginx_example_keeps_loopback_metrics_outside_https_redirect(self):
        nginx_config = (PROJECT_ROOT / "deploy/grafana/nginx.conf.example").read_text()

        self.assertIn(
            "listen 127.0.0.1:8081;",
            nginx_config,
        )
        self.assertIn(
            "include /etc/nginx/snippets/cinematacms-metrics.conf;",
            nginx_config,
        )
        self.assertIn("ssl_ecdh_curve X25519:P-256:P-384;", nginx_config)


# Answers each URL with the next response that FAKE_HTTP lists for the first key the URL contains,
# repeating the last one. A code of 0 is a connection that fails, and an unlisted URL answers 404.
FAKE_HTTP_CURL = """\
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

arguments = sys.argv[1:]
with open(os.environ["FAKE_COMMAND_LOG"], "a") as log:
    log.write("curl " + " ".join(arguments) + "\\n")
url = arguments[-1]
responses = json.loads(os.environ["FAKE_HTTP"])
key = next((key for key in responses if key in url), None)
code, body = 404, "Not Found"
if key is not None:
    counter = Path(os.environ["FAKE_COUNTERS"]) / key.replace("/", "_")
    calls = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(calls + 1))
    code, body = responses[key][min(calls, len(responses[key]) - 1)]
if code == 0:
    sys.exit(7)
if "--output" not in arguments:
    sys.stdout.write(body)
if "--write-out" in arguments:
    template = arguments[arguments.index("--write-out") + 1]
    sys.stdout.write(template.replace("\\\\n", "\\n").replace("%{http_code}", str(code)))
"""


class DeploymentHealthCheckTests(unittest.TestCase):
    HOST = "web1"
    UNITS = (
        "mediacms",
        "cinematacms-ws",
        "nginx",
        "celery_long",
        "celery_short",
        "celery_whisper",
        "celery_email",
        "celery_beat",
    )
    WORKERS = tuple(f"{worker}@web1" for worker in ("short", "long", "whisper", "email"))
    ASSET = "assets/base-abc123.js"
    OK = '{"status": "ok"}'
    HEALTHY_HTTP = {
        "/health/live": [[200, OK]],
        "/health/ready": [[200, '{"status": "ok", "checks": {"database": {"ok": true, "detail": "ok"}}}']],
        f"/static/{ASSET}": [[200, "console.log(1)"]],
    }

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.test_root = Path(self.temp_dir.name)
        self.host = self.test_root / "cinematacms"
        upstream = self.host / "deploy" / "nginx" / "cinematacms-upstream.conf"
        upstream.parent.mkdir(parents=True)
        upstream.write_text("upstream cinematacms_app {\n    server 127.0.0.1:9123;\n}\n")
        self.manifest = self.host / STATIC_RELEASES / "current" / "build" / ".vite" / "manifest.json"
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text(
            json.dumps(
                {
                    "src/styles.css": {"file": "assets/styles-def456.css"},
                    "src/entries/base.js": {"file": self.ASSET, "isEntry": True},
                }
            )
        )

    def fake(self, name, text):
        command = self.test_root / "bin" / name
        command.parent.mkdir(exist_ok=True)
        command.write_text(text)
        command.chmod(0o755)

    def verify(self, *, http=None, inactive_units=(), celery_replies=None, frontend_host=""):
        """Runs verify_deployment_health against fakes and returns its result and the commands it ran."""
        command_log = self.test_root / "commands.log"
        command_log.unlink(missing_ok=True)
        counters = self.test_root / "counters"
        shutil.rmtree(counters, ignore_errors=True)
        counters.mkdir()
        logged = 'printf \'%s\\n\' "$(basename "$0") $*" >> "$FAKE_COMMAND_LOG"\n'
        self.fake("curl", FAKE_HTTP_CURL)
        self.fake("sleep", f"#!/bin/sh\n{logged}")
        self.fake("hostname", f"#!/bin/sh\necho {self.HOST}\n")
        self.fake(
            "systemctl",
            f'#!/bin/sh\n{logged}for unit in $FAKE_INACTIVE_UNITS; do [ "$3" != "$unit" ] || exit 3; done\n',
        )
        self.fake("runuser", f'#!/bin/sh\n{logged}[ "$1 $2 $3" = "-u www-data --" ] || exit 1\nshift 3\nexec "$@"\n')
        # Each run prints the next reply, repeating the last one. An empty reply is a ping that no worker answered.
        self.fake(
            "celery",
            textwrap.dedent(
                f"""\
                #!/bin/sh
                {logged}calls=$(cat "$FAKE_COUNTERS/celery" 2>/dev/null || echo 0)
                echo $((calls + 1)) > "$FAKE_COUNTERS/celery"
                reply=$(printf '%s\\n' "$FAKE_CELERY_REPLIES" | sed -n "$((calls + 1))p")
                [ -n "$reply" ] || reply=$(printf '%s\\n' "$FAKE_CELERY_REPLIES" | tail -n 1)
                [ "$reply" != "{{}}" ] || {{ echo "Error: No nodes replied within time constraint" >&2; exit 69; }}
                echo "$reply"
                """
            ),
        )
        if celery_replies is None:
            celery_replies = [{worker: {"ok": "pong"} for worker in self.WORKERS}]
        env = os.environ.copy()
        env.pop("FRONTEND_HOST", None)
        if frontend_host:
            env["FRONTEND_HOST"] = frontend_host
        env.update(
            {
                "FAKE_COMMAND_LOG": str(command_log),
                "FAKE_COUNTERS": str(counters),
                "FAKE_HTTP": json.dumps(self.HEALTHY_HTTP if http is None else http),
                "FAKE_INACTIVE_UNITS": " ".join(inactive_units),
                "FAKE_CELERY_REPLIES": "\n".join(json.dumps(reply) for reply in celery_replies),
                "PATH": f"{self.test_root / 'bin'}:{env['PATH']}",
            }
        )
        result = subprocess.run(
            ["bash", "-c", 'source "$1"; set -e; verify_deployment_health', "restart-test", str(RESTART_SCRIPT)],
            cwd=self.host,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        commands = command_log.read_text().splitlines() if command_log.exists() else []
        return result, commands

    def assert_fails_with_rollback_guidance(self, result, commands):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("sudo /home/cinemata/cinematacms/rollback.sh", result.stderr)
        self.assertFalse([command for command in commands if "rollback" in command])
        # The issue bounds the wait for a restarting site at 30 seconds.
        waited = sum(int(command.split()[1]) for command in commands if command.startswith("sleep "))
        self.assertLessEqual(waited, 30)

    def test_a_healthy_deploy_passes_every_probe(self):
        result, commands = self.verify()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("rollback.sh", result.stderr)
        requested = [command.split()[-1] for command in commands if command.startswith("curl ")]
        self.assertEqual(
            requested,
            [
                "http://127.0.0.1:9123/health/live",
                "http://127.0.0.1:9123/health/ready",
                f"https://127.0.0.1/static/{self.ASSET}",
            ],
        )
        for unit in self.UNITS:
            self.assertIn(f"systemctl is-active --quiet {unit}", commands)
        (ping,) = [command for command in commands if command.startswith("celery ")]
        self.assertIn("inspect ping --timeout=5", ping)
        self.assertIn(f"--destination {','.join(self.WORKERS)}", ping)
        self.assertIn("runuser -u www-data --", "\n".join(commands))

    def test_static_asset_probe_sends_sni_and_host_when_frontend_host_is_set(self):
        result, commands = self.verify(frontend_host="https://dev.cinemata.org")

        self.assertEqual(result.returncode, 0, result.stderr)
        (static_probe,) = [command for command in commands if f"/static/{self.ASSET}" in command]
        self.assertIn("--resolve dev.cinemata.org:443:127.0.0.1", static_probe)
        self.assertTrue(static_probe.endswith(f"https://dev.cinemata.org/static/{self.ASSET}"), static_probe)

    def test_the_health_probes_name_the_site_so_allowed_hosts_may_leave_out_loopback(self):
        _, commands = self.verify(frontend_host="https://films.example.org:8443/")
        probes = [command for command in commands if "/health/" in command]
        self.assertEqual(len(probes), 2)
        for command in probes:
            self.assertIn("--header Host: films.example.org --write-out", command)

        for frontend_host in ("", "http://127.0.0.1"):
            _, commands = self.verify(frontend_host=frontend_host)
            self.assertFalse([command for command in commands if "Host:" in command], frontend_host)

    def test_the_probes_ask_gunicorn_as_https_so_an_ssl_redirect_does_not_answer(self):
        _, commands = self.verify()

        for command in commands:
            if "/health/" in command:
                self.assertIn("--header X-Forwarded-Proto: https", command)

    def test_a_site_that_becomes_ready_within_the_wait_passes(self):
        http = dict(self.HEALTHY_HTTP)
        http["/health/live"] = [[0, ""], [200, self.OK]]
        http["/health/ready"] = [[503, '{"status": "fail"}'], [200, self.OK]]

        result, _ = self.verify(http=http)

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_health_endpoint_that_does_not_answer_ok_fails_the_deploy(self):
        for path, response in (
            ("/health/ready", [503, '{"status": "fail", "checks": {"database": "fail"}}']),
            ("/health/ready", [200, '{"status": "fail"}']),
            ("/health/ready", [200, "<html>not json</html>"]),
            ("/health/live", [500, "Server Error"]),
            ("/health/live", [0, ""]),
        ):
            with self.subTest(path=path, response=response):
                http = dict(self.HEALTHY_HTTP)
                http[path] = [response]

                result, commands = self.verify(http=http)

                self.assert_fails_with_rollback_guidance(result, commands)
                self.assertIn(path, result.stderr)
                self.assertFalse([command for command in commands if command.startswith("celery ")])

    def test_a_static_asset_that_nginx_does_not_serve_fails_the_deploy(self):
        for response in ([404, "Not Found"], [403, "Forbidden"]):
            with self.subTest(response=response):
                http = dict(self.HEALTHY_HTTP)
                http[f"/static/{self.ASSET}"] = [response]

                result, commands = self.verify(http=http)

                self.assert_fails_with_rollback_guidance(result, commands)
                self.assertIn(f"/static/{self.ASSET}", result.stderr)

    def test_a_missing_manifest_fails_the_deploy(self):
        self.manifest.unlink()

        result, commands = self.verify()

        self.assert_fails_with_rollback_guidance(result, commands)
        self.assertIn("manifest.json", result.stderr)

    def test_any_inactive_unit_fails_the_deploy(self):
        for unit in self.UNITS:
            with self.subTest(unit=unit):
                result, commands = self.verify(inactive_units=[unit])

                self.assert_fails_with_rollback_guidance(result, commands)
                self.assertIn(f"{unit} is not active", result.stderr)

    def test_a_celery_worker_that_does_not_answer_fails_the_deploy(self):
        everyone = {worker: {"ok": "pong"} for worker in self.WORKERS}
        for missing in (*self.WORKERS, "all"):
            with self.subTest(missing=missing):
                reply = {} if missing == "all" else {k: v for k, v in everyone.items() if k != missing}

                result, commands = self.verify(celery_replies=[reply])

                self.assert_fails_with_rollback_guidance(result, commands)

    def test_workers_that_answer_within_the_wait_pass(self):
        everyone = {worker: {"ok": "pong"} for worker in self.WORKERS}

        result, _ = self.verify(celery_replies=[{}, {self.WORKERS[0]: {"ok": "pong"}}, everyone])

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_restart_checks_health_before_it_reports_success(self):
        script = RESTART_SCRIPT.read_text()
        main = script[script.index("\nmain() {") :]

        restart = main.index("\nrestart_application_services\n")
        verify = main.index("\nverify_deployment_health\n")
        self.assertLess(restart, verify)
        # The EXIT trap still restarts the services when the check fails.
        self.assertLess(verify, main.index("\ntrap - EXIT\n"))
        self.assertLess(verify, main.index("completed successfully"))


class DeployDevSmokeTestTests(unittest.TestCase):
    TOKEN = "s3cret-token"

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.test_root = Path(self.temp_dir.name)

    def steps(self):
        return yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]["deploy-dev"]["steps"]

    def run_smoke_test(self, *, site_url="https://dev.example.org", token="", http=None):
        (step,) = (step for step in self.steps() if step["name"] == "Smoke-test the dev site")
        self.assertEqual(
            step["env"],
            {
                "DEV_SITE_URL": "${{ vars.DEPLOY_DEV_SITE_URL }}",
                "HEALTH_READY_TOKEN": "${{ secrets.DEPLOY_DEV_HEALTH_READY_TOKEN }}",
            },
        )
        fake = self.test_root / "bin" / "curl"
        fake.parent.mkdir(exist_ok=True)
        fake.write_text(FAKE_HTTP_CURL)
        fake.chmod(0o755)
        command_log = self.test_root / "commands.log"
        command_log.unlink(missing_ok=True)
        counters = self.test_root / "counters"
        shutil.rmtree(counters, ignore_errors=True)
        counters.mkdir()
        ok = [[200, "ok"]]
        env = os.environ.copy()
        env.update(
            {
                "DEV_SITE_URL": site_url,
                "HEALTH_READY_TOKEN": token,
                "FAKE_COMMAND_LOG": str(command_log),
                "FAKE_COUNTERS": str(counters),
                # The homepage key matches every URL, so it comes last.
                "FAKE_HTTP": json.dumps(http or {"/health/live": ok, "/health/ready": ok, "dev.example.org": ok}),
                "PATH": f"{fake.parent}:{env['PATH']}",
            }
        )
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return result, command_log.read_text().splitlines() if command_log.exists() else []

    def test_the_smoke_test_runs_after_the_deploy_and_before_its_status(self):
        names = [step["name"] for step in self.steps()]

        smoke = names.index("Smoke-test the dev site")
        self.assertLess(names.index("Deploy via SSH"), smoke)
        self.assertLess(smoke, names.index("Set deployment success"))

    def test_a_healthy_site_passes(self):
        result, commands = self.run_smoke_test(token=self.TOKEN)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        requested = [command.split()[-1] for command in commands]
        self.assertEqual(
            requested,
            [
                "https://dev.example.org/health/live",
                "https://dev.example.org/health/ready",
                "https://dev.example.org/",
            ],
        )
        with_token = [command.split()[-1] for command in commands if f"X-Healthcheck-Token: {self.TOKEN}" in command]
        self.assertEqual(with_token, ["https://dev.example.org/health/ready"])

    def test_no_token_header_is_sent_without_the_secret(self):
        result, commands = self.run_smoke_test()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse([command for command in commands if "X-Healthcheck-Token" in command])

    def test_a_probe_that_does_not_answer_200_fails_the_deploy(self):
        ok = [[200, "ok"]]
        for failing in ("/health/live", "/health/ready", "dev.example.org"):
            with self.subTest(failing=failing):
                http = {"/health/live": ok, "/health/ready": ok, "dev.example.org": ok}
                http[failing] = [[503, '{"status": "fail"}']]

                result, _ = self.run_smoke_test(http=http)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("answered 503", result.stdout)

    def test_the_smoke_test_fails_without_a_site_url(self):
        for site_url in ("", "http://dev.example.org", "https://dev.example.org/path", "https://dev.example.org extra"):
            with self.subTest(site_url=site_url):
                result, commands = self.run_smoke_test(site_url=site_url)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("DEPLOY_DEV_SITE_URL", result.stdout)
                self.assertEqual(commands, [])


if __name__ == "__main__":
    unittest.main()
