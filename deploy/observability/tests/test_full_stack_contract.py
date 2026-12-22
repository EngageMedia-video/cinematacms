import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from unittest import mock

import yaml
from celery import Celery

ROOT = Path(__file__).resolve().parents[3]
OBSERVABILITY = ROOT / "deploy" / "observability"
# Stands in for the gunicorn master: creates the file named by its argument, then
# appends a line to it for each SIGUSR1.
WEB_SERVER_RECORDING_USR1 = """
import signal, sys, time
received = sys.argv[1]
def record(*_):
    with open(received, "a") as out:
        out.write("USR1\\n")
signal.signal(signal.SIGUSR1, record)
open(received, "w").close()
while True:
    time.sleep(1)
"""


def nginx_error_redactor():
    """Apply the nginx-only body statements of transform/privacy, in file order, to one line."""
    collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
    literal = r'"((?:[^"\\]|\\.)*)"'
    nginx_only = r' where IsString\(log\.body\) and resource\.attributes\["service\.name"\] == "nginx"'
    replace_statement = re.compile(rf"""^\s+- 'replace_pattern\(log\.body, {literal}, {literal}\){nginx_only}'$""")

    def ottl_string(escaped):
        return json.loads(f'"{escaped}"')

    steps = []
    for statement in collector.splitlines():
        replace = replace_statement.match(statement)
        if replace:
            pattern = re.compile(ottl_string(replace[1]))
            replacement = re.sub(r"\$\$(\d)", r"\\\1", ottl_string(replace[2]))
            steps.append(lambda line, pattern=pattern, replacement=replacement: pattern.sub(replacement, line))
        elif 'resource.attributes["service.name"] == "nginx"' in statement and re.search(
            r"- '(?:replace_pattern|set)\(log\.body, \"", statement
        ):
            raise AssertionError(f"this helper cannot apply an nginx body statement: {statement}")
    assert steps, "nginx error lines need field redactions in transform/privacy"

    def redact(line):
        for step in steps:
            line = step(line)
        return line

    return redact


def logged_error_messages(source, function_names):
    """Text of every logger.error call in the named functions and their _named helpers, each value as X."""
    messages = []
    for function in ast.parse(source).body:
        if not (isinstance(function, ast.FunctionDef) and function.name.lstrip("_") in function_names):
            continue
        for call in ast.walk(function):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "error"
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "logger"
            ):
                continue
            template = call.args[0]
            if isinstance(template, ast.JoinedStr):
                messages.append(
                    "".join(part.value if isinstance(part, ast.Constant) else "X" for part in template.values)
                )
            else:
                messages.append(re.sub(r"%[sd]", "X", template.value))
    return messages


def write_stub(path, script):
    path.write_text(f"#!/bin/sh\n{textwrap.dedent(script).strip()}\n")
    path.chmod(0o755)


class FakeVictoriaMetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["query"][0]
        self.server.queries.append(query)
        is_promql = "$" not in query and "_msg:" not in query and "| stats" not in query
        self.send_response(200 if is_promql else 422)
        self.end_headers()
        self.wfile.write(json.dumps({"status": "success" if is_promql else "error"}).encode())

    def log_message(self, *args):
        pass


class FakeVictoriaMetrics(ThreadingHTTPServer):
    """Answers /api/v1/query like VictoriaMetrics: PromQL parses; LogsQL and Grafana macros do not."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), FakeVictoriaMetricsHandler)
        self.queries = []


class FullStackContractTests(unittest.TestCase):
    def test_application_contract_is_the_metric_source_of_truth(self):
        alertability = json.loads((ROOT / "config/observability/alertability.json").read_text())
        coverage = json.loads((ROOT / "config/observability/coverage.json").read_text())
        metric_schemas = coverage["metric_schemas"]

        for condition in alertability["conditions"]:
            self.assertIn(condition["signal"], metric_schemas)

    def test_collector_owns_all_signal_pipelines(self):
        config = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        victoria_unit = (OBSERVABILITY / "templates/victoriametrics.service").read_text()

        self.assertIn("prometheus/cinematacms", config)
        self.assertIn("delta_to_cumulative", config)
        self.assertNotIn("deltattocumulative", config)
        self.assertIn("file_storage", config)
        self.assertIn("directory: /var/lib/otelcol-contrib/cinematacms", config)
        self.assertNotIn("/var/lib/otelcol-contrib/cinemata\n", config)
        self.assertIn("sending_queue", config)
        self.assertIn("otlp_http/victoriametrics", config)
        self.assertIn("/opentelemetry/v1/metrics", config)
        self.assertIn("file_log/cinematacms", config)
        for receiver in (
            "file_log/mediacms",
            "file_log/nginx",
            "file_log/celery_long",
            "file_log/celery_short",
            "file_log/celery_whisper",
            "file_log/celery_email",
            "file_log/celery_beat",
        ):
            self.assertIn(receiver, config)
        self.assertIn("journald/services", config)
        self.assertIn("/insert/opentelemetry/v1/logs", config)
        self.assertIn("tail_sampling", config)
        self.assertIn("sampling_percentage: 10", config)
        self.assertIn("/insert/opentelemetry/v1/traces", config)
        self.assertIn("attributes/privacy", config)
        self.assertNotIn("fluent-bit", config.lower())
        self.assertNotIn("promscrape", victoria_unit)
        installer = (OBSERVABILITY / "install.sh").read_text()
        self.assertIn("export APP_METRICS_PORT APP_LOG_PATH", installer)
        self.assertIn("verify_journal_ingestion", installer)
        self.assertIn("Reloaded A high performance", installer)
        self.assertIn("trap on_error ERR", installer)
        self.assertIn("prepare_application_log", installer)
        self.assertIn('own_app_log "$APP_LOG_PATH"', installer)
        self.assertIn('chown -h www-data:cinematacms-observability "$path"', installer)
        self.assertNotRegex(installer, r'(?m)^\s+(touch|chmod \d+) "\$path"$', "root would follow a swapped link")
        self.assertIn("usermod -a -G adm otelcol-contrib", installer)
        self.assertIn("printf 'APP_SERVICE_LOG_DIR=%q\\n'", installer)
        self.assertIn("prepare_service_logs", installer)
        self.assertIn("errorlog.txt celery_long.log celery_short.log", installer)
        self.assertIn('install -d -m 2750 -o www-data -g cinematacms-observability "$APP_SERVICE_LOG_DIR"', installer)
        self.assertIn("--connect-timeout 5 --max-time 15", installer)
        self.assertIn("GRAFANA_URL must use loopback HTTP or HTTPS", installer)
        self.assertIn("postgres-exporter.env", installer)
        self.assertIn("redis-exporter.env", installer)
        self.assertIn("celery-exporter.env", installer)

    def test_collector_keeps_running_and_buffering_while_storage_is_down(self):
        unit = (OBSERVABILITY / "templates/cinematacms-otelcol.service").read_text()
        directives = {}
        for line in unit.splitlines():
            key, separator, value = line.partition("=")
            if separator:
                directives.setdefault(key, []).extend(value.split())
        storage_units = {"victoriametrics.service", "victorialogs.service", "victoriatraces.service"}

        # Requires, BindsTo and PartOf stop the collector with a storage unit, and Restart=on-failure does not
        # start it again because a dependency stop is not a failure.
        for stopping_dependency in ("Requires", "BindsTo", "PartOf"):
            self.assertFalse(storage_units & set(directives.get(stopping_dependency, [])), stopping_dependency)
        self.assertLessEqual(storage_units, set(directives["Wants"]))
        self.assertLessEqual(storage_units, set(directives["After"]))

        # While storage is down the collector holds every signal in its disk queue and retries without a deadline.
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        self.assertIn("storage: file_storage", collector)
        self.assertIn("max_elapsed_time: 0s", collector)
        for exporter in ("otlp_http/victorialogs", "otlp_http/victoriatraces"):
            exporter_config = collector.split(f"  {exporter}:\n", 1)[1].split("\n  otlp_http/", 1)[0]
            self.assertIn("sending_queue: *persistent_queue", exporter_config)
            self.assertIn("retry_on_failure: *retry_forever", exporter_config)

    def test_collector_group_is_inherited_by_new_and_rotated_log_files(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        rotation = (OBSERVABILITY / "templates/app-logs.logrotate").read_text()
        setgid_directory = "install -d -m 2750 -o www-data -g cinematacms-observability"

        self.assertIn(f'{setgid_directory} "$log_directory"', installer)
        self.assertIn(f'{setgid_directory} "$APP_SERVICE_LOG_DIR"', installer)
        self.assertRegex(rotation, r"(?m)^\s+su www-data cinematacms-observability$")
        self.assertRegex(rotation, r"(?m)^\s+create 0640 www-data cinematacms-observability$")

    def render_unprivileged_app_log_rotation(self, app_log_path, service_log_dir):
        rendered = self.render_app_log_rotation(app_log_path, service_log_dir)
        rendered = rendered.replace("  su www-data cinematacms-observability\n", "")
        rendered = rendered.replace("runuser -u www-data -- ", "")
        return rendered.replace("create 0640 www-data cinematacms-observability", "create 0640")

    def render_app_log_rotation(self, app_log_path, service_log_dir):
        result = subprocess.run(
            [
                "bash",
                "-c",
                'source "$1"; load_config; render_app_log_rotation',
                "bash",
                str(OBSERVABILITY / "install.sh"),
            ],
            env={
                **os.environ,
                "APP_LOG_PATH": app_log_path,
                "APP_SERVICE_LOG_DIR": service_log_dir,
                "INCIDENT_REFERENCE_LOOKUP_TOKEN": "token",
                "GRAFANA_API_TOKEN": "token",
            },
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout

    def test_rotation_lists_the_collector_log_once_and_only_when_the_patterns_miss_it(self):
        service_patterns = ["/srv/logs/*.log", "/srv/logs/errorlog.txt"]
        for app_log_path, service_log_dir, extra_patterns in (
            ("/srv/logs/app.json.log", "/srv/logs", []),
            ("/srv/logs/app.json.log", "/srv/logs/", []),
            ("/srv/logs/errorlog.txt", "/srv/logs", []),
            ("/var/app/app.json.log", "/srv/logs", ["/var/app/app.json.log"]),
            ("/srv/logs/app.json", "/srv/logs", ["/srv/logs/app.json"]),
            ("/srv/logs/sub/app.json.log", "/srv/logs", ["/srv/logs/sub/app.json.log"]),
            ("/srv/logs/.app.log", "/srv/logs", ["/srv/logs/.app.log"]),
        ):
            with self.subTest(app_log_path=app_log_path, service_log_dir=service_log_dir):
                rendered = self.render_app_log_rotation(app_log_path, service_log_dir)

                self.assertEqual(rendered.split("{")[0].split(), service_patterns + extra_patterns)

    @unittest.skipUnless(shutil.which("logrotate"), "logrotate is not installed")
    def test_rotation_accepts_a_collector_log_outside_the_service_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            service_logs = Path(directory) / "logs"
            collector_logs = Path(directory) / "collector"
            for logs in (service_logs, collector_logs):
                logs.mkdir()
            live = collector_logs / "app.json.log"
            live.write_text("x" * 200)
            config = Path(directory) / "rotate.conf"
            config.write_text(self.render_unprivileged_app_log_rotation(str(live), str(service_logs)))
            config.chmod(0o644)

            subprocess.run(
                ["logrotate", "--force", "--state", str(Path(directory) / "state"), str(config)],
                check=True,
            )

            self.assertEqual((collector_logs / "app.json.log.1").read_text(), "x" * 200)

    def test_installer_installs_logrotate_before_validating_its_config(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        packages = re.search(r"apt-get install -y (acl ca-certificates [^\n]+)\n", installer).group(1).split()

        self.assertIn("logrotate --debug", installer)
        self.assertIn("logrotate", packages)

    def test_only_the_hourly_unit_rotates_the_app_logs_with_a_state_file_of_its_own(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        service = (OBSERVABILITY / "templates/cinematacms-app-logs-rotate.service").read_text()
        policy = installer[installer.index("install_disk_policy() {") :]
        policy = policy[: policy.index("\n}\n")]
        legacy_config = "/etc/logrotate.d/cinematacms-app-logs"

        # The system logrotate.service reads /etc/logrotate.d with the default state file. Sharing that
        # file with the hourly unit makes the loser of a simultaneous start exit 3 and rotate nothing.
        self.assertNotIn(f"> {legacy_config}", installer)
        self.assertIn(f'rm -f "{legacy_config}"', policy)
        self.assertNotIn("/etc/logrotate.d", service)
        state_file = re.search(r"(?m)^ExecStart=/usr/sbin/logrotate -s (\S+) ", service).group(1)
        self.assertNotEqual(state_file, "/var/lib/logrotate/status")

    def test_disk_usage_is_capped_by_journald_logrotate_and_storage_flags(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        environment = (OBSERVABILITY / "observability.env.example").read_text()
        templates = OBSERVABILITY / "templates"
        journald = (templates / "journald-cinematacms.conf").read_text()
        app_logs = (templates / "app-logs.logrotate").read_text()

        self.assertFalse((ROOT / "deploy/mediacms_logrorate").exists())
        for setting in (
            "SystemMaxUse=${JOURNAL_MAX_USE}",
            "SystemMaxFileSize=${JOURNAL_MAX_FILE}",
            "MaxRetentionSec=${JOURNAL_MAX_RETENTION}",
        ):
            self.assertIn(setting, journald)
        for persistent_cap, volatile_cap in (
            ("SystemMaxUse", "RuntimeMaxUse"),
            ("SystemMaxFileSize", "RuntimeMaxFileSize"),
        ):
            cap_value = re.search(rf"^{persistent_cap}=(.+)$", journald, re.MULTILINE).group(1)
            self.assertRegex(
                journald,
                rf"(?m)^{volatile_cap}={re.escape(cap_value)}$",
                f"{volatile_cap} must mirror {persistent_cap} so the cap holds when journald runs volatile",
            )
        self.assertNotIn("Storage=", journald)
        for variable in ("JOURNAL_MAX_USE", "JOURNAL_MAX_FILE", "JOURNAL_MAX_RETENTION"):
            self.assertIn(f"{variable}=", environment)
            self.assertIn(f'"${{{variable}:-', installer)
        self.assertIn("journalctl --disk-usage", installer)
        for directive in ("maxsize 100M", "errorlog.txt"):
            self.assertIn(directive, app_logs)
        for target in ("journald.conf.d/cinematacms.conf", "${ETC_DIR}/app-logs.logrotate"):
            self.assertIn(target, installer)

        policy = installer[installer.index("install_disk_policy() {") :]
        policy = policy[: policy.index("\n}\n")]
        self.assertIn('logrotate --debug "${ETC_DIR}/app-logs.logrotate"', policy)
        self.assertLess(policy.index("logrotate --debug"), policy.index("systemctl restart systemd-journald"))

        for unit, flags in {
            "victoriametrics.service": ("-storage.minFreeDiskSpaceBytes=${STORAGE_MIN_FREE_DISK}",),
            "victorialogs.service": (
                "-retention.maxDiskSpaceUsageBytes=${LOGS_MAX_DISK}",
                "-storage.minFreeDiskSpaceBytes=${STORAGE_MIN_FREE_DISK}",
            ),
            "victoriatraces.service": (
                "-retention.maxDiskSpaceUsageBytes=${TRACES_MAX_DISK}",
                "-storage.minFreeDiskSpaceBytes=${STORAGE_MIN_FREE_DISK}",
            ),
        }.items():
            text = (templates / unit).read_text()
            for flag in flags:
                self.assertIn(flag, text, unit)

        rules = (templates / "alerts.yml").read_text()
        for alert in (
            "CinemataHostFilesystemWarning",
            "CinemataHostFilesystemFreeLow",
            "CinemataMetricsIngestionStalled",
        ):
            self.assertIn(f"alert: {alert}", rules)

    def test_storage_floor_alerts_do_not_depend_on_samples_the_floor_stops(self):
        rules = (OBSERVABILITY / "templates/alerts.yml").read_text()
        environment = (OBSERVABILITY / "observability.env.example").read_text()

        # Below the floor VictoriaMetrics rejects the Collector's writes, so vm_storage_is_read_only never arrives.
        expressions = re.findall(r"(?m)^\s+expr: (.*)$", rules)
        self.assertFalse([expr for expr in expressions if "vm_storage_is_read_only" in expr])
        stalled = re.search(r"alert: CinemataMetricsIngestionStalled\n\s+expr: (.*)\n", rules).group(1)
        self.assertRegex(stalled, r'^absent_over_time\(up\{service\.name="victoriametrics"\}\[\d+m\]\)$')

        floor_gib = int(re.search(r'(?m)^STORAGE_MIN_FREE_DISK="(\d+)GiB"$', environment).group(1))
        free_low = re.search(r"alert: CinemataHostFilesystemFreeLow\n\s+expr: '(.*)'\n", rules).group(1)
        # The threshold follows the floor VictoriaMetrics enforces, so a raised STORAGE_MIN_FREE_DISK moves it.
        threshold = re.search(
            r"< on\(\) group_left\(\) \(max\(vm_free_disk_space_limit_bytes\) \+ (\d+) or on\(\) vector\((\d+)\)\)$",
            free_low,
        )
        self.assertIsNotNone(threshold, free_low)
        margin, fallback = (int(value) for value in threshold.groups())
        self.assertEqual(margin, 4 * 2**30)
        self.assertGreater(fallback, floor_gib * 2**30, "without the series the alert must fire before writes stop")

        # A store reaches its write floor on the mount that holds it, and that mount can be the data path or any
        # ancestor of it, so the alert has to watch the path and every ancestor.
        selector = re.search(r'mountpoint=~"([^"]*)"', free_low).group(1)
        units = sorted((OBSERVABILITY / "templates").glob("victoria*.service"))
        self.assertEqual(len(units), 3, units)
        for unit in units:
            data_path = re.search(r"-storageDataPath=(\S+)", unit.read_text()).group(1)
            candidate_mounts = [data_path, *(str(parent) for parent in PurePosixPath(data_path).parents)]
            for mount in candidate_mounts:
                self.assertIsNotNone(re.fullmatch(selector, mount), f"{unit.name}: {mount} is not in {selector}")

    def test_collector_reads_the_rotated_copy_so_a_restart_across_rotation_loses_no_lines(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        rotation = (OBSERVABILITY / "templates/app-logs.logrotate").read_text()

        # delaycompress keeps the .1 copy uncompressed, which the collector can only read as plain text.
        # nodateext keeps its .1 name when a host enables dateext globally.
        for directive in ("compress", "delaycompress", "nodateext"):
            self.assertRegex(rotation, rf"(?m)^\s+{directive}$")

        def includes(receiver):
            declaration = re.search(rf'(?m)^  {re.escape(receiver)}:\n    include: (\[".*"\])$', collector)
            return json.loads(declaration.group(1))

        service_logs = {
            "file_log/mediacms": "errorlog.txt",
            "file_log/celery_long": "celery_long.log",
            "file_log/celery_short": "celery_short.log",
            "file_log/celery_whisper": "celery_whisper.log",
            "file_log/celery_email": "celery_email.log",
            "file_log/celery_beat": "beatcelery_beat.log",
        }
        for receiver, filename in service_logs.items():
            live = "${env:APP_SERVICE_LOG_DIR}/" + filename
            self.assertEqual(includes(receiver), [live, live + ".1"], receiver)
        self.assertEqual(
            includes("file_log/cinematacms"), ["${env:APP_LOG_PATH}", "${env:APP_LOG_PATH}.1"], "file_log/cinematacms"
        )
        nginx_directories = ["/var/log/nginx", "/var/log/cinematacms/nginx"]
        for receiver, pattern in (("file_log/nginx_access", "*access.log"), ("file_log/nginx_error", "*error.log")):
            live = [f"{d}/{pattern}" for d in nginx_directories]
            self.assertEqual(includes(receiver), [*live, *[f"{path}.1" for path in live]], receiver)

    def test_log_records_carry_the_time_the_line_was_written_not_the_time_it_was_read(self):
        receivers = yaml.safe_load((OBSERVABILITY / "templates/otelcol.yml").read_text())["receivers"]
        django_time_zone = re.search(r'(?m)^TIME_ZONE = "(.+)"$', (ROOT / "cms/settings.py").read_text()).group(1)

        def time_parsers(receiver):
            return {
                operator["id"]: operator
                for operator in receivers[receiver]["operators"]
                if operator["type"] == "time_parser"
            }

        # Django sets TZ from TIME_ZONE, so Python's logging writes the app's lines in local time.
        app = time_parsers("file_log/cinematacms")
        self.assertEqual(
            {name: (p["parse_from"], p["layout_type"], p["layout"], p["location"]) for name, p in app.items()},
            {
                "parse_application_time": (
                    "attributes.timestamp",
                    "strptime",
                    "%Y-%m-%d %H:%M:%S,%L",
                    django_time_zone,
                ),
                "parse_rotation_marker_time": (
                    "attributes.timestamp",
                    "gotime",
                    "2006-01-02T15:04:05.999999999Z07:00",
                    "UTC",
                ),
            },
        )
        nginx_access = time_parsers("file_log/nginx_access")["parse_nginx_access_time"]
        self.assertEqual(nginx_access["parse_from"], "attributes.time_local")
        self.assertEqual(nginx_access["layout"], "%d/%b/%Y:%H:%M:%S %z")
        self.assertNotIn("location", nginx_access, "the line carries its own offset")
        # nginx writes its error log in the host's local time and runs on the host the Collector reads from.
        nginx_error = time_parsers("file_log/nginx_error")["parse_nginx_error_time"]
        self.assertEqual(nginx_error["parse_from"], "attributes.log_time")
        self.assertEqual(nginx_error["layout"], "%Y/%m/%d %H:%M:%S")
        self.assertEqual(nginx_error["location"], "Local")

    def test_a_line_whose_time_cannot_be_read_is_still_delivered(self):
        receivers = yaml.safe_load((OBSERVABILITY / "templates/otelcol.yml").read_text())["receivers"]

        for name, receiver in receivers.items():
            if not name.startswith("file_log/"):
                continue
            for operator in receiver["operators"]:
                with self.subTest(receiver=name, operator=operator.get("id", operator["type"])):
                    self.assertIn(operator.get("on_error", "send"), ("send", "send_quiet"))
                    self.assertNotIn(operator["type"], ("filter", "router"))

    def test_the_rotation_marker_and_application_lines_each_reach_the_parser_that_reads_their_format(self):
        receivers = yaml.safe_load((OBSERVABILITY / "templates/otelcol.yml").read_text())["receivers"]
        rotation = (OBSERVABILITY / "templates/app-logs.logrotate").read_text()
        operators = {operator.get("id"): operator for operator in receivers["file_log/cinematacms"]["operators"]}

        def selects(operator_id, timestamp):
            guard = re.fullmatch(
                r'attributes\.timestamp != nil and attributes\.timestamp matches "(.+)"', operators[operator_id]["if"]
            ).group(1)
            return re.search(guard, timestamp) is not None

        self.assertIn("""'+{"timestamp":"%FT%T.%NZ","level":"INFO","event":"log_rotated"}'""", rotation)
        marker = "2026-11-02T21:53:13.476397453Z"
        application = "2026-11-02 21:53:13,969"
        self.assertTrue(selects("parse_rotation_marker_time", marker))
        self.assertFalse(selects("parse_rotation_marker_time", application))
        self.assertTrue(selects("parse_application_time", application))
        self.assertFalse(selects("parse_application_time", marker))

    def test_every_app_log_writer_follows_the_rename_of_a_rotation(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        rotation = (OBSERVABILITY / "templates/app-logs.logrotate").read_text()
        installer = (OBSERVABILITY / "install.sh").read_text()
        settings = (ROOT / "cms/settings.py").read_text()

        # A log truncated in place drops the lines written after the last read, and a Collector that
        # reads past the size of the finished .1 copy ingests the whole copy again.
        self.assertNotIn("copytruncate", rotation)
        self.assertNotIn("on_truncate", collector)

        self.assertEqual(settings.count('"class": "logging.handlers.WatchedFileHandler"'), 2)
        self.assertNotIn('"class": "logging.FileHandler"', settings)

        # The rotation signals the web unit, whose gunicorn writes errorlog.txt in the rotated directory.
        main_pid_of_web_unit = r'(?m)^\s+web_server_pid="\$\(systemctl show --property=MainPID --value (\S+)\)"$'
        web_unit = re.search(main_pid_of_web_unit, rotation).group(1)
        unit = (ROOT / "deploy" / web_unit).read_text()
        gunicorn_config = re.search(r"(?m)^ExecStart=\S+/gunicorn --config /home/cinemata/cinematacms/(\S+) ", unit)
        errorlog = re.search(r'(?m)^errorlog = "(\S+)"$', (ROOT / gunicorn_config.group(1)).read_text()).group(1)
        self.assertEqual(Path(errorlog).name, "errorlog.txt")
        self.assertIn(f'APP_LOG_PATH="${{APP_LOG_PATH:-{Path(errorlog).parent}/app.json.log}}"', installer)
        # The master reopens the log after the signal. As root it would follow a link that www-data planted.
        self.assertIn("\nUser=www-data\n", unit)

    def wait_until(self, condition, timeout=5):
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > deadline:
                self.fail(f"the condition did not hold within {timeout} s")
            time.sleep(0.02)

    def rotate_twice_with_web_server(self, main_pid, after_each_rotation=lambda rotations: None):
        """Rotate a log twice with a systemctl stub that reports main_pid as the web unit's main PID."""
        with tempfile.TemporaryDirectory() as directory:
            logs = Path(directory) / "logs"
            logs.mkdir()
            live = logs / "app.json.log"
            live.write_text("x" * 2000)
            open_inode = live.stat().st_ino
            config = Path(directory) / "rotate.conf"
            config.write_text(self.render_unprivileged_app_log_rotation(str(live), str(logs)))
            config.chmod(0o644)
            stubs = Path(directory) / "bin"
            stubs.mkdir()
            systemctl = stubs / "systemctl"
            systemctl.write_text(f"#!/bin/sh\necho {main_pid}\n")
            systemctl.chmod(0o755)

            def rotate():
                subprocess.run(
                    ["logrotate", "--force", "--state", str(Path(directory) / "state"), str(config)],
                    check=True,
                    capture_output=True,
                    env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"},
                )

            rotate()
            after_each_rotation(1)

            rotated = logs / "app.json.log.1"
            self.assertEqual(rotated.stat().st_ino, open_inode)
            self.assertEqual(rotated.stat().st_size, 2000)
            self.assertEqual(live.stat().st_mode & 0o777, 0o640)

            # Two logs that start alike would share a Collector fingerprint.
            first_marker = live.read_text()
            self.assertEqual(json.loads(first_marker)["event"], "log_rotated")
            rotate()
            after_each_rotation(2)
            self.assertNotEqual(live.read_text(), first_marker)

    @unittest.skipUnless(shutil.which("logrotate"), "logrotate is not installed")
    def test_rotation_keeps_the_open_file_as_the_rotated_copy_and_signals_the_web_server(self):
        with tempfile.TemporaryDirectory() as directory:
            received = Path(directory) / "received"
            web_server = subprocess.Popen([sys.executable, "-c", WEB_SERVER_RECORDING_USR1, str(received)])
            self.addCleanup(web_server.wait)
            self.addCleanup(web_server.kill)
            self.wait_until(received.exists)

            self.rotate_twice_with_web_server(
                web_server.pid,
                lambda rotations: self.wait_until(lambda: received.read_text().count("USR1") == rotations),
            )

    @unittest.skipUnless(shutil.which("logrotate"), "logrotate is not installed")
    def test_rotation_succeeds_while_the_web_server_is_stopped(self):
        self.rotate_twice_with_web_server(0)

    def test_rotation_scripts_touch_the_www_data_directory_only_as_www_data(self):
        rotation = (OBSERVABILITY / "templates" / "app-logs.logrotate").read_text()
        script = rotation[rotation.index("postrotate\n") : rotation.index("endscript")]
        commands = [line for line in map(str.strip, script.splitlines()[1:]) if line and not line.startswith("#")]
        log_commands = [command for command in commands if "$1" in command or "APP_SERVICE_LOG_DIR" in command]

        self.assertTrue(log_commands)
        for command in log_commands:
            self.assertIn("runuser -u www-data -- ", command)
        for command in commands:
            self.assertNotIn(">>", command, "a root shell opens the target of a redirect")
            self.assertNotRegex(command, r"(?<![\w-])/(?!dev/null)", "a root command names a path")

    def test_installer_refuses_a_linked_app_log_instead_of_taking_ownership_of_its_target(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "root-owned.conf"
            target.write_text("untouched")
            target.chmod(0o600)
            link = Path(directory) / "app.json.log"
            link.symlink_to(target)

            result = subprocess.run(
                ["bash", "-c", 'source "$1"; own_app_log "$2"', "bash", str(OBSERVABILITY / "install.sh"), str(link)],
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("symlink", result.stderr)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def test_maxsize_is_checked_hourly_by_a_timer_the_installer_runs_and_verifies(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        templates = OBSERVABILITY / "templates"
        unit = "cinematacms-app-logs-rotate"
        service = (templates / f"{unit}.service").read_text()
        timer = (templates / f"{unit}.timer").read_text()

        self.assertIn("Type=oneshot", service)
        self.assertIn(
            "ExecStart=/usr/sbin/logrotate -s /var/lib/logrotate/cinematacms-app-logs.status"
            " /etc/cinematacms-observability/app-logs.logrotate\n",
            service,
        )
        self.assertNotIn("ProtectHome", service, "the application logs live under /home")
        self.assertIn("OnCalendar=hourly", timer)
        self.assertRegex(timer, r"(?m)^RandomizedDelaySec=\d+(min|s)$")
        self.assertIn("WantedBy=timers.target", timer)

        for step, expected in {
            "install_configuration() {": (f"{unit}; do", f"{unit}.timer"),
            "validate_configuration() {": (f"{unit}.service", f"{unit}.timer"),
            "start_services() {": (f"enable --now {unit}.timer",),
            "verify_installation() {": (f"{unit}.timer",),
        }.items():
            body = installer[installer.index(step) :]
            body = body[: body.index("\n}\n")]
            for fragment in expected:
                self.assertIn(fragment, body, step)

    def test_overview_shows_in_flight_work_and_unconsumed_queues(self):
        dashboard = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        panels = {panel["title"]: panel for panel in dashboard["panels"]}

        active_work = " ".join(target["expr"] for target in panels["Celery active work and latency"]["targets"])
        self.assertIn("sum by (hostname) (celery_worker_tasks_active)", active_work)
        self.assertNotIn("by (worker)", active_work)
        exporter_queues = " ".join(target["expr"] for target in panels["Celery exporter queues"]["targets"])
        self.assertIn("celery_active_worker_count", exporter_queues)
        self.assertIn('redis_key_size{key="celery"}', exporter_queues)
        self.assertIn('redis_key_size{key="unacked"}', exporter_queues)

    def test_overview_summarises_waiting_and_in_flight_queue_work(self):
        dashboard = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        panels = {panel["title"]: panel for panel in dashboard["panels"]}

        waiting = " ".join(target["expr"] for target in panels["Queue depth now"]["targets"])
        self.assertIn("cinematacms_celery_queue_depth", waiting)
        self.assertIn('redis_key_size{key="celery"}', waiting)
        in_flight = " ".join(target["expr"] for target in panels["Queue in flight"]["targets"])
        self.assertIn('redis_key_size{key="unacked"}', in_flight)
        self.assertIn("celery_worker_tasks_active", in_flight)
        self.assertNotIn("celery_task_received_total", in_flight)

    def test_overview_fallbacks_need_a_live_producer(self):
        dashboard = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        fallback_targets = [
            (panel["title"], target)
            for panel in dashboard["panels"]
            for target in panel.get("targets", [])
            if "vector(0)" in target.get("expr", "")
        ]

        self.assertGreater(len(fallback_targets), 20)
        for title, target in fallback_targets:
            with self.subTest(panel=title, expr=target["expr"]):
                self.assertRegex(target["expr"], r'and on\(\) up\{service\.name="[a-z-]+"\} == 1\)?$')
        producers_by_panel = {
            "Firing alerts by rule": "vmalert",
            "Queue in flight": "(redis|celery)",
            "Collector queue and export failures": "otelcol-contrib",
            "Cache health": "cinematacms",
        }
        for title, producer in producers_by_panel.items():
            with self.subTest(panel=title):
                for fallback_title, target in fallback_targets:
                    if fallback_title == title:
                        self.assertRegex(target["expr"], rf'up\{{service\.name="{producer}"\}}')

    def test_alert_and_queue_panels_fill_the_row_and_stay_readable_at_1366_pixels(self):
        dashboard = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        panels = {panel["title"]: panel for panel in dashboard["panels"]}
        alerts = panels["Firing alerts by rule"]
        depth = panels["Queue depth now"]
        in_flight = panels["Queue in flight"]

        row = [(panel["gridPos"]["x"], panel["gridPos"]["w"]) for panel in (alerts, depth, in_flight)]
        self.assertEqual(row, [(0, 10), (10, 7), (17, 7)])
        self.assertEqual(len({panel["gridPos"]["y"] for panel in (alerts, depth, in_flight)}), 1)

        self.assertEqual(in_flight["options"]["text"], {"titleSize": 14})
        self.assertEqual(in_flight["targets"][0]["legendFormat"], "reserved (unacked)")
        column_properties = {
            override["matcher"]["options"]: {prop["id"]: prop["value"] for prop in override["properties"]}
            for override in alerts["fieldConfig"]["overrides"]
        }
        self.assertEqual(column_properties["Firing"]["custom.width"], 50)
        self.assertEqual(column_properties["severity"]["custom.width"], 70)
        self.assertEqual(
            column_properties["alertname"]["mappings"],
            [{"type": "regex", "options": {"pattern": "^Cinemata(.*)$", "result": {"text": "$1"}}}],
        )

    def test_firing_alerts_table_converts_label_fields_to_columns(self):
        dashboard = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        panel = next(panel for panel in dashboard["panels"] if panel["title"] == "Firing alerts by rule")
        transformations = [transformation["id"] for transformation in panel["transformations"]]

        self.assertEqual(panel["type"], "table")
        self.assertEqual(transformations, ["labelsToFields", "organize"])
        self.assertEqual(panel["targets"][0]["format"], "table")
        self.assertTrue(panel["targets"][0]["instant"])
        self.assertTrue(
            panel["targets"][0]["expr"].startswith('sum by (alertname, severity) (ALERTS{alertstate="firing"})')
        )

    def test_healthy_but_silent_overview_panels_render_zero(self):
        dashboard = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        expressions = [
            target["expr"]
            for panel in dashboard["panels"]
            if panel.get("title") in {"Firing alerts by rule", "Cache health", "Telemetry contract health"}
            for target in panel.get("targets", [])
            if "cache_operations" not in target["expr"] and "cache_operation_duration" not in target["expr"]
        ]

        self.assertEqual(len(expressions), 4)
        for expression in expressions:
            self.assertIn(" or on() ", expression)

    def test_quantile_panels_do_not_turn_missing_data_into_zero_latency(self):
        dashboard = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        for panel in dashboard["panels"]:
            for target in panel.get("targets", []):
                if "histogram_quantile" in target.get("expr", ""):
                    self.assertNotIn("vector(0)", target["expr"], panel["title"])

    BROKER_SETTINGS_OF_CELERY = ("CELERY_BROKER_URL", "CELERY_BROKER_READ_URL", "CELERY_BROKER_WRITE_URL")
    # cms/settings.py stops without a secret key.
    APPLICATION_KEY = "SECRET_KEY=test-key\n"

    def installed_exporter_redis_url(self, app_env, redis_url=None, inherited_broker=None, checkout_env=None):
        """Run the installer up to its verification, and print the Redis URL that its exporters got.

        The application is a copy of the cms package of this checkout, so a .env of this checkout plays no part.
        """
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        checkout = directory / "cinematacms"
        shutil.copytree(ROOT / "cms", checkout / "cms", ignore=shutil.ignore_patterns("__pycache__", "tests"))
        if checkout_env is not None:
            (checkout / ".env").write_text(checkout_env)
        venv_bin = directory / "venv" / "bin"
        venv_bin.mkdir(parents=True)
        # The application imports its other packages from this checkout.
        (venv_bin / "python").write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" "$@"\n')
        # systemd runs it as www-data, with app.env loaded.
        system_bin = directory / "bin"
        system_bin.mkdir()
        (system_bin / "systemd-run").write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{ROOT / "tests" / "fake_systemd_run.py"}" "$@"\n'
        )
        for tool in (venv_bin / "python", system_bin / "systemd-run"):
            tool.chmod(0o755)
        environment = {
            name: value
            for name, value in os.environ.items()
            if name not in {"REDIS_LOCATION", "REDIS_URL", *self.BROKER_SETTINGS_OF_CELERY}
        }
        environment.update(
            {
                "PATH": f"{system_bin}:{os.environ['PATH']}",
                "APP_ENV_FILE": str(app_env),
                "APP_DIR": str(checkout),
                "APP_VENV": str(directory / "venv"),
                "INCIDENT_REFERENCE_LOOKUP_TOKEN": "token",
                "GRAFANA_API_TOKEN": "token",
            }
        )
        if redis_url is not None:
            environment["REDIS_URL"] = redis_url
        if inherited_broker is not None:
            environment.update(dict.fromkeys(("REDIS_LOCATION", *self.BROKER_SETTINGS_OF_CELERY), inherited_broker))
        as_root_on_a_managed_host = "id() { printf 0; }; require_managed_application_mode() { :; }"
        return subprocess.run(
            [
                "bash",
                "-c",
                f'source "$1"; {as_root_on_a_managed_host}; verify_installation() {{ printf "%s" "$REDIS_URL"; }}; '
                "main --verify-only",
                "bash",
                str(OBSERVABILITY / "install.sh"),
            ],
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_the_exporters_read_the_broker_that_the_application_environment_names(self):
        with tempfile.TemporaryDirectory() as directory:
            app_env = Path(directory) / "app.env"
            app_env.write_text(
                f"{self.APPLICATION_KEY}REDIS_LOCATION=redis://127.0.0.1:6379/1\nCELERY_BROKER_URL=redis://127.0.0.1:6379/2\n"
            )

            # The shell that runs the installer can hold a broker of its own, which the application never reads.
            followed = self.installed_exporter_redis_url(app_env, inherited_broker="redis://127.0.0.1:6379/9")
            explicit = self.installed_exporter_redis_url(app_env, redis_url="redis://queues.example:6379/7")

        self.assertEqual((followed.returncode, followed.stdout), (0, "redis://127.0.0.1:6379/2"), followed.stderr)
        self.assertEqual((explicit.returncode, explicit.stdout), (0, "redis://queues.example:6379/7"), explicit.stderr)

    def test_the_exporters_read_the_application_environment_as_the_services_do(self):
        # systemd keeps the "&" in this value, where a shell would run the assignment before it in the background.
        write_url = "redis://127.0.0.1:6379/3?heartbeat=5&login_method=AMQPLAIN"
        with tempfile.TemporaryDirectory() as directory:
            app_env = Path(directory) / "app.env"
            app_env.write_text(
                f"{self.APPLICATION_KEY}CELERY_BROKER_URL=redis://127.0.0.1:6379/2\nCELERY_BROKER_WRITE_URL={write_url}\n"
            )

            followed = self.installed_exporter_redis_url(app_env)

        self.assertEqual((followed.returncode, followed.stdout), (0, write_url), followed.stderr)

    def test_the_exporters_read_the_broker_that_the_checkout_environment_names(self):
        # The application takes each setting that app.env lacks from the .env of its checkout.
        with tempfile.TemporaryDirectory() as directory:
            app_env = Path(directory) / "app.env"
            app_env.write_text(f"{self.APPLICATION_KEY}REDIS_LOCATION=redis://127.0.0.1:6379/1\n")

            followed = self.installed_exporter_redis_url(
                app_env,
                checkout_env="REDIS_LOCATION=redis://127.0.0.1:6379/5\nCELERY_BROKER_URL=redis://127.0.0.1:6379/2\n",
            )

        self.assertEqual((followed.returncode, followed.stdout), (0, "redis://127.0.0.1:6379/2"), followed.stderr)

    def test_the_exporters_read_the_broker_that_celery_sends_the_tasks_to(self):
        base, other = "redis://127.0.0.1:6379/8", "redis://127.0.0.1:6379/9"
        for name, settings in {
            "a read and a write URL beside the broker URL": {
                "CELERY_BROKER_URL": base,
                "CELERY_BROKER_READ_URL": other,
                "CELERY_BROKER_WRITE_URL": other,
            },
            "a write URL beside the broker URL": {"CELERY_BROKER_URL": base, "CELERY_BROKER_WRITE_URL": other},
            "a read URL beside the broker URL": {"CELERY_BROKER_URL": base, "CELERY_BROKER_READ_URL": other},
            "a write URL alone": {"CELERY_BROKER_WRITE_URL": other},
        }.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                app_env = Path(directory) / "app.env"
                app_env.write_text(
                    self.APPLICATION_KEY + "".join(f"{setting}={url}\n" for setting, url in settings.items())
                )
                with mock.patch.dict(os.environ):
                    for setting in self.BROKER_SETTINGS_OF_CELERY:
                        os.environ.pop(setting, None)
                    os.environ.update(settings)
                    celery_sends_to = Celery(set_as_current=False).conf.broker_write_url

                # The shell that runs the installer can hold settings of its own, which the application never reads.
                followed = self.installed_exporter_redis_url(app_env, inherited_broker="redis://shell.example:6379/7")

                self.assertEqual((followed.returncode, followed.stdout), (0, celery_sends_to), followed.stderr)

    def test_the_exporters_of_a_server_that_names_no_broker_read_the_cache_database(self):
        for name, lines, expected in (
            ("a cache URL", "REDIS_LOCATION=redis://127.0.0.1:6379/4\n", "redis://127.0.0.1:6379/4"),
            ("no Redis URL", "PORTAL_NAME=Cinemata\n", "redis://127.0.0.1:6379/1"),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                app_env = Path(directory) / "app.env"
                app_env.write_text(self.APPLICATION_KEY + lines)

                # cms/settings.py gives the broker the cache URL, and the cache its default URL.
                followed = self.installed_exporter_redis_url(app_env, inherited_broker="redis://shell.example:6379/7")

                self.assertEqual((followed.returncode, followed.stdout), (0, expected), followed.stderr)

    def test_the_installer_stops_when_the_application_cannot_start_with_its_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            app_env = Path(directory) / "app.env"
            for name, path, lines in (
                # cms/settings.py stops without a secret key.
                ("an application environment without a secret key", app_env, "PORTAL_NAME=Cinemata\n"),
                ("no application environment", Path(directory) / "missing.env", None),
            ):
                with self.subTest(name):
                    if lines is not None:
                        path.write_text(f"{lines}CELERY_BROKER_URL=redis://127.0.0.1:6379/2\n")

                    result = self.installed_exporter_redis_url(path)

                    self.assertEqual((result.returncode, result.stdout), (1, ""))
                    self.assertIn("set REDIS_URL in the observability environment file", result.stderr)

    def test_redis_exporter_checks_queue_keys_in_the_broker_database(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        start = installer.index("redis_database_number() {")
        functions = installer[start : installer.index("prepare_application_log() {")]
        coverage = json.loads((ROOT / "config/observability/coverage.json").read_text())
        contract_queues = coverage["registries"]["celery_queues"]["values"]
        # "default" is the metric label for unrecognised routing keys, not a broker queue.
        expected_keys = ["celery", *(queue for queue in contract_queues if queue != "default"), "unacked"]

        self.assertIn("printf 'REDIS_EXPORTER_CHECK_SINGLE_KEYS=%q\\n' \"$(celery_queue_keys)\"", installer)
        for url, database in {
            "redis://127.0.0.1:6379/1": "db1",
            "redis://127.0.0.1:6379": "db0",
            "redis://127.0.0.1:6379/": "db0",
            "redis://127.0.0.1:6379/3/": "db3",
            "redis://:secret@127.0.0.1:6379/2?timeout=5": "db2",
            "redis://127.0.0.1:6379?timeout=5": "db0",
            "redis://127.0.0.1:6379/notanumber": "db0",
        }.items():
            result = subprocess.run(
                ["bash", "-c", f'{functions}\nREDIS_URL="$1"; celery_queue_keys', "bash", url],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.stdout, ",".join(f"{database}={key}" for key in expected_keys), url)

    def test_application_metrics_listener_is_loopback_only(self):
        nginx = (OBSERVABILITY / "templates/nginx-app-metrics.conf").read_text()
        installer = (OBSERVABILITY / "install.sh").read_text()

        self.assertIn("listen 127.0.0.1:${APP_METRICS_PORT};", nginx)
        self.assertIn("location = /metrics", nginx)
        self.assertIn("location = /internal/observability/references", nginx)
        self.assertEqual(nginx.count("proxy_pass http://cinematacms_app;"), 2)
        # The listener names the application's upstream, so nginx -t needs that upstream first.
        self.assertLess(
            installer.index("/etc/nginx/conf.d/cinematacms-upstream.conf"),
            installer.index("render_nginx_app_metrics > /etc/nginx/conf.d/cinematacms-app-metrics.conf"),
        )
        self.assertIn("render_nginx_app_metrics", installer)
        self.assertIn('content="${content//\\$\\{APP_METRICS_PORT\\}/$APP_METRICS_PORT}"', installer)
        self.assertIn("http://127.0.0.1:${APP_METRICS_PORT}/metrics", installer)
        self.assertIn("require_managed_application_mode", installer)
        self.assertIn("the local starter Prometheus service is active", installer)
        self.assertIn("rm -f /etc/grafana/provisioning/dashboards/cinematacms.yml", installer)
        self.assertIn("rm -f /etc/grafana/provisioning/datasources/cinematacms.yml", installer)

    def test_postgres_exporter_pins_the_stat_replication_bugfix_release(self):
        manifest = (OBSERVABILITY / "manifest.env").read_text()
        unit = (OBSERVABILITY / "templates/postgres-exporter.service").read_text()

        self.assertIn('POSTGRES_EXPORTER_VERSION="v0.20.1"', manifest)
        self.assertIn(
            'POSTGRES_EXPORTER_AMD64_SHA256="89d4f7e7920cad48fdc3133f789556ef5253c330a9f5fdace3bdb6344c0a8b5a"',
            manifest,
        )
        self.assertIn(
            'POSTGRES_EXPORTER_ARM64_SHA256="d5d86fb98bb1f26b088d1a6fda07fd6b6f035cb5d40492f75ec3bfebb5ddfe9d"',
            manifest,
        )
        self.assertIn("--config.file=/etc/cinematacms-observability/postgres-exporter.yml", unit)

    def test_log_redaction_covers_numeric_path_segments_and_keeps_dates(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        pattern = re.search(r'replace_pattern\(log\.body, "(.*)", "<redacted-path>"\)', collector).group(1)

        for body, redacted in (
            ("GET /media/123/original.mp4", "GET <redacted-path>"),
            ("open /home/cinemata/app/settings.py", "open <redacted-path>"),
            ("saved media_files/2026/11/01/clip.mp4", "saved media_files<redacted-path>"),
            ("2026/11/01 12:00:00 [error] 7#7", "2026/11/01 12:00:00 [error] 7#7"),
            ("[01/Nov/2026:12:00:00 +0000]", "[01/Nov/2026:12:00:00 +0000]"),
            ("HTTP/1.1 200", "HTTP/1.1 200"),
        ):
            with self.subTest(body=body):
                self.assertEqual(re.sub(pattern, "<redacted-path>", body), redacted)

        self.assertLess(collector.index("<redacted-path>"), collector.index("<redacted-id>"))

    def test_trace_pipeline_keeps_public_incident_context(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        installer = (OBSERVABILITY / "install.sh").read_text()

        for attribute in (
            '"domain.operation"',
            '"domain.outcome"',
            '"domain.reason_code"',
            '"email.delivery_id"',
            '"email.recipient_ref"',
            '"email.kind"',
            '"email.attempt"',
            '"cinematacms.actor_ref"',
        ):
            self.assertIn(attribute, collector)
        self.assertIn("key: domain.operation", collector)
        self.assertIn("key: domain.outcome", collector)
        self.assertNotIn("key: app.operation", collector)
        self.assertIn("domain.operation", installer)
        self.assertIn("email.recipient_ref", installer)
        self.assertIn("cinematacms.actor_ref", installer)

    def test_every_phase_has_a_service_or_provisioned_artifact(self):
        templates = OBSERVABILITY / "templates"
        required = {
            "victoriametrics.service",
            "victorialogs.service",
            "victoriatraces.service",
            "postgres-exporter.service",
            "redis-exporter.service",
            "nginx-prometheus-exporter.service",
            "celery-exporter.service",
            "alertmanager.service",
            "vmalert.service",
            "cinematacms-app-logs-rotate.service",
            "cinematacms-app-logs-rotate.timer",
            "grafana-datasources.yml",
            "grafana-logs.json",
            "grafana-overview.json",
            "grafana-traces.json",
            "grafana-incidents.json",
            "grafana-server-health.json",
        }
        self.assertTrue(required.issubset({path.name for path in templates.iterdir()}))

    def test_dashboards_cover_required_incident_views_without_addresses(self):
        dashboard = (OBSERVABILITY / "templates/grafana-overview.json").read_text()
        parsed = json.loads(dashboard)
        titles = {panel["title"] for panel in parsed["panels"]}
        self.assertTrue(
            {
                "Celery overview",
                "Media pipeline",
                "Email delivery",
                "Web and API",
                "Scheduled jobs",
                "Telemetry health",
                "External services",
            }.issubset(titles)
        )
        self.assertNotIn("@", dashboard)
        self.assertIn("recipient_ref", dashboard)

        for context in ("$task_id", "$delivery_uuid", "$trace_id", "$recipient_ref", "$actor_ref"):
            self.assertIn(context, dashboard)
        self.assertIn("${__from}", dashboard)
        self.assertIn("${__to}", dashboard)
        self.assertIn("Running logs dashboard", dashboard)
        expressions = [
            target["expr"] for panel in parsed["panels"] for target in panel.get("targets", []) if "expr" in target
        ]
        self.assertTrue(any('queue="whisper_tasks"' in expr for expr in expressions))
        self.assertNotIn('avg(rate({__name__="system.cpu.time"', dashboard)
        self.assertIn("node_filesystem_avail_bytes", dashboard)
        self.assertIn("or vector(0)", dashboard)
        alerts = (OBSERVABILITY / "templates/alerts.yml").read_text()
        self.assertIn("absent_over_time(cinematacms_scheduled_job_last_success_timestamp_seconds[15m])", alerts)
        self.assertIn("> on(scheduled_job) cinematacms_scheduled_job_absence_threshold_seconds", alerts)
        self.assertIn("max by (service_role) (cinematacms_celery_worker_heartbeat_timestamp_seconds) > 120", alerts)
        self.assertTrue(
            any(
                "max by (service_role) (cinematacms_celery_worker_heartbeat_timestamp_seconds)" in expr
                for expr in expressions
            )
        )
        self.assertIn("clamp_min(sum(pg_settings_max_connections), 1)", alerts)

    def test_overview_shows_chunk_finalisation_outcomes_from_metrics_and_logs(self):
        overview = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        panels = {panel["title"]: panel for panel in overview["panels"]}
        media_pipeline_row = panels["Media pipeline"]["gridPos"]["y"]
        next_row = min(
            panel["gridPos"]["y"]
            for panel in overview["panels"]
            if panel["type"] == "row" and panel["gridPos"]["y"] > media_pipeline_row
        )

        lost_race_expr = panels["Chunk finalisation lost races"]["targets"][0]["expr"]
        for selector in ('operation="chunking"', 'outcome="skipped"', 'reason_code="lock_held"'):
            self.assertIn(selector, lost_race_expr)
        self.assertIn("vector(0)", lost_race_expr)

        outcomes = panels["Chunk finalisation outcomes"]
        events = panels["Chunk finalisation events"]
        for panel in (outcomes, events):
            self.assertEqual(panel["datasource"]["uid"], "victorialogs")
            self.assertIn('_msg:"cinematacms.media.pipeline"', panel["targets"][0]["expr"])
        self.assertIn("stats by (stage, outcome, reason_code)", outcomes["targets"][0]["expr"])
        self.assertEqual(events["type"], "logs")

        for title in ("Chunk finalisation lost races", "Chunk finalisation outcomes", "Chunk finalisation events"):
            position = panels[title]["gridPos"]
            self.assertGreater(position["y"], media_pipeline_row)
            self.assertLessEqual(position["y"] + position["h"], next_row)

    def test_overview_row_for_media_tools_follows_the_media_pipeline_and_stays_in_its_bounds(self):
        overview = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        panels = {panel["title"]: panel for panel in overview["panels"]}
        media_pipeline_row = panels["Media pipeline"]["gridPos"]["y"]
        rows = sorted((panel["gridPos"]["y"], panel["title"]) for panel in overview["panels"] if panel["type"] == "row")
        row_after_media_pipeline = rows[[title for _, title in rows].index("Media pipeline") + 1]
        self.assertEqual(row_after_media_pipeline[1], "FFmpeg, Bento4 and Whisper")
        tools_row = row_after_media_pipeline[0]
        next_row = rows[[title for _, title in rows].index("FFmpeg, Bento4 and Whisper") + 1][0]

        chunk_panels_end = max(
            panel["gridPos"]["y"] + panel["gridPos"]["h"]
            for title, panel in panels.items()
            if media_pipeline_row < panel["gridPos"]["y"] < tools_row
        )
        self.assertEqual(tools_row, chunk_panels_end)
        in_row = {title for title, panel in panels.items() if tools_row < panel["gridPos"]["y"] < next_row}
        self.assertEqual(
            in_row,
            {
                "Tool outcomes in range",
                "Tool runtime in range",
                "Tool outcomes over time",
                "Recent tool failures",
            },
        )
        for title in in_row:
            position = panels[title]["gridPos"]
            self.assertLessEqual(position["y"] + position["h"], next_row)

    def test_overview_names_the_tools_and_zero_fills_their_outcome_tiles(self):
        overview = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        panels = {panel["title"]: panel for panel in overview["panels"]}
        operations = {"FFmpeg": "encoding", "Bento4": "hls", "Whisper": "transcription"}
        tasks = {"FFmpeg": "encode_media", "Bento4": "create_hls", "Whisper": "whisper_transcribe"}

        outcomes = panels["Tool outcomes in range"]["targets"]
        self.assertEqual(
            [target["legendFormat"] for target in outcomes],
            [f"{tool} {event}" for tool in operations for event in ("succeeded", "failed", "retried", "task errors")],
        )
        for target in outcomes:
            tool, event = target["legendFormat"].split(" ", 1)
            self.assertTrue(target["instant"])
            self.assertIn("[$__range]", target["expr"])
            self.assertIn(" or on() (vector(0) and on() up{", target["expr"])
            if event == "task errors":
                self.assertIn(f'celery_task_failed_total{{name="{tasks[tool]}"}}', target["expr"])
            else:
                self.assertIn(
                    f'cinematacms_domain_outcomes_total{{operation="{operations[tool]}",outcome="{event}"}}',
                    target["expr"],
                )

        # Grafana scales the tile names down to 8 px at 1366 pixels unless the sizes are fixed.
        self.assertEqual(panels["Tool outcomes in range"]["options"]["text"], {"titleSize": 14, "valueSize": 44})

        over_time = panels["Tool outcomes over time"]["targets"]
        self.assertEqual(
            [target["legendFormat"] for target in over_time],
            [f"{tool} {{{{outcome}}}} {{{{reason_code}}}}" for tool in operations],
        )
        for target, operation in zip(over_time, operations.values(), strict=True):
            self.assertIn(f'cinematacms_domain_outcomes_total{{operation="{operation}"}}', target["expr"])
            self.assertIn("by (outcome, reason_code)", target["expr"])
            self.assertIn(" or on() (vector(0) and on() up{", target["expr"])

    def test_overview_runtime_percentiles_use_the_exporter_buckets_per_task(self):
        overview = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        runtime = next(panel for panel in overview["panels"] if panel["title"] == "Tool runtime in range")
        tasks = {"FFmpeg": "encode_media", "Bento4": "create_hls", "Whisper": "whisper_transcribe"}

        self.assertEqual(
            [target["legendFormat"] for target in runtime["targets"]],
            [f"{tool} {quantile}" for tool in tasks for quantile in ("p50", "p95")],
        )
        for target in runtime["targets"]:
            tool, quantile = target["legendFormat"].split(" ")
            self.assertTrue(target["instant"])
            self.assertTrue(
                target["expr"].startswith(f"histogram_quantile({int(quantile[1:]) / 100}, sum by (le) (increase(")
            )
            self.assertIn(f'celery_task_runtime_bucket{{name="{tasks[tool]}"}}[$__range]', target["expr"])
        self.assertEqual(runtime["fieldConfig"]["defaults"]["unit"], "s")

    def test_overview_lists_recent_tool_failures_from_the_media_worker_logs(self):
        overview = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        failures = next(panel for panel in overview["panels"] if panel["title"] == "Recent tool failures")
        expression = failures["targets"][0]["expr"]

        self.assertEqual(failures["type"], "logs")
        self.assertEqual(failures["datasource"]["uid"], "victorialogs")
        self.assertLessEqual(failures["targets"][0]["maxLines"], 200)
        for unit in ("celery_long.service", "celery_whisper.service"):
            self.assertIn(f'systemd.unit:"{unit}"', expression)
        # The main worker process logs a lost worker through the application log, which has no unit.
        self.assertTrue(
            expression.startswith('(logger.name:"celery.worker.request" AND _msg:"Task handler raised error") OR (')
        )
        # The worker units log plain text, so the failures are told apart by the messages the files/tasks/ modules write.
        message_pattern = re.search(r'_msg:~"(.*)"$', expression).group(1)
        tasks_source = "\n".join(path.read_text() for path in sorted((ROOT / "files/tasks").glob("*.py")))
        # whisper.cpp writes its progress to stderr on every run, and the subtitle cleanup error only
        # follows "Exception saving subtitle", which already lists the run.
        routine_error_prefixes = ("Whisper stderr:", "Error cleaning up subtitle")
        error_messages = logged_error_messages(tasks_source, ("encode_media", "create_hls", "whisper_transcribe"))
        for prefix in routine_error_prefixes:
            self.assertTrue(any(message.startswith(prefix) for message in error_messages), prefix)
        for message in error_messages:
            if message.startswith(routine_error_prefixes):
                self.assertNotRegex(message, message_pattern)
            else:
                self.assertRegex(message, message_pattern)
        # create_hls logs a missing media at info level and counts it as a failed outcome.
        self.assertIn('logger.info("failed to get media with friendly_token %s" % friendly_token)', tasks_source)
        for celery_line in (
            "Task create_hls[1f2e] raised unexpected: OSError()",
            "failed to get media with friendly_token abc123: Media matching query does not exist.",
            "failed to get media with friendly_token abc123",
            "Encoding 42 failed: media has no duration",
        ):
            self.assertRegex(celery_line, message_pattern)
        # Every Whisper run logs these, so matching them would list successful runs as failures.
        for routine in ("Whisper command path: /bin/whisper-cli", "Whisper stderr: whisper_init_from_file"):
            self.assertNotRegex(routine, message_pattern)

    def test_overview_panels_have_unique_titles_and_do_not_overlap(self):
        overview = json.loads((OBSERVABILITY / "templates/grafana-overview.json").read_text())
        titles = [panel["title"] for panel in overview["panels"]]
        self.assertEqual(len(titles), len(set(titles)))

        occupied = {}
        for panel in overview["panels"]:
            position = panel["gridPos"]
            self.assertLessEqual(position["x"] + position["w"], 24, panel["title"])
            for x in range(position["x"], position["x"] + position["w"]):
                for y in range(position["y"], position["y"] + position["h"]):
                    self.assertNotIn((x, y), occupied, f"{panel['title']} overlaps {occupied.get((x, y))}")
                    occupied[(x, y)] = panel["title"]

    def test_collector_keeps_the_log_fields_the_chunk_finalisation_panels_group_by(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        kept_log_fields = re.search(r"keep_keys\(log\.attributes, \[(.*?)\]\)", collector).group(1)

        for field in ("stage", "profile_id", "outcome", "reason_code"):
            self.assertIn(f'"{field}"', kept_log_fields)

    def test_dashboard_and_alert_queries_use_contracted_metric_names(self):
        coverage = json.loads((ROOT / "config/observability/coverage.json").read_text())
        query_files = (
            OBSERVABILITY / "templates/grafana-overview.json",
            OBSERVABILITY / "templates/alerts.yml",
        )
        query_text = "\n".join(path.read_text() for path in query_files)

        referenced = set(re.findall(r"cinematacms_[a-z0-9_]+", query_text))
        histogram_suffixes = ("_bucket", "_count", "_sum")
        normalized = {
            next(
                (name[: -len(suffix)] for suffix in histogram_suffixes if name.endswith(suffix)),
                name,
            )
            for name in referenced
        }
        self.assertEqual(normalized, set(coverage["metric_schemas"]))
        for metric in (
            "cinematacms_encoding_input_duration_seconds",
            "cinematacms_encoding_input_file_size_bytes",
        ):
            self.assertIn(metric, normalized)
            self.assertIn(f'"{metric}"', (ROOT / "files/metrics.py").read_text())
        for stale_label in ("service_name", "job_kind", "reason=", "route,", "state)"):
            self.assertNotIn(stale_label, query_text)

    def test_privacy_pipeline_keeps_sanitized_messages_and_allowlisted_context(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()

        self.assertIn("keep_keys(log.attributes", collector)
        self.assertIn("keep_keys(resource.attributes", collector)
        self.assertNotIn('set(log.body, "cinematacms.structured_log")', collector)
        self.assertIn('set(log.body, log.attributes["message"])', collector)
        self.assertIn('replace_pattern(log.body, "(?i)authorization', collector)
        self.assertIn('replace_pattern(log.body, "(?i)(password|passwd|token|secret|api[_-]?key)', collector)
        self.assertIn('replace_pattern(log.body, "[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+', collector)
        self.assertIn('set(log.attributes["logger.name"]', collector)
        self.assertIn('set(log.attributes["level"], log.severity_text)', collector)
        self.assertIn('log.attributes["exc_info"]', collector)
        self.assertIn("Substring(log.body, 0, 2048, true)", collector)
        self.assertIn("from: body._SYSTEMD_UNIT", collector)
        self.assertIn('to: attributes["systemd.unit"]', collector)
        self.assertIn("from: body.MESSAGE", collector)
        self.assertIn("to: body", collector)
        self.assertNotIn('"task_name"', collector)
        self.assertNotIn('"message"', re.search(r"keep_keys\(log\.attributes, \[(.*?)\]\)", collector).group(1))

    def test_nginx_access_logs_keep_upload_timings_without_raw_fields(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        kept = re.search(r"keep_keys\(log\.attributes, \[(.*?)\]\)", collector).group(1)

        self.assertIn('"/var/log/nginx/*access.log"', collector)
        self.assertIn('"/var/log/nginx/*error.log"', collector)
        self.assertNotIn("/*.log", collector)
        self.assertIn("file_log/nginx_access", collector)
        self.assertIn("file_log/nginx_error", collector)
        for field in ("request_time", "upstream_time", "request_length", "bytes_sent", "http.route"):
            self.assertIn(f'"{field}"', kept)
        for raw_field in ("request_path", "http_method", "remote_addr", "http_user_agent"):
            self.assertNotIn(f'"{raw_field}"', kept)
        self.assertIn('set(log.attributes["route_group"], "nginx_upload")', collector)
        self.assertIn('set(log.body, Concat([log.attributes["method"]', collector)

    def test_nginx_error_lines_drop_the_request_target_referrer_and_client_address(self):
        redact = nginx_error_redactor()

        prefix = "2026/10/30 10:00:00 [error] 12#12: *3 "
        fields = (
            'server: cinemata.example, request: "POST /secret-admin?token=abc123 HTTP/1.1", '
            'upstream: "http://127.0.0.1:9000/secret-admin?token=abc123", host: "cinemata.example", '
            'referrer: "https://other.example/page?user=jane"'
        )
        for client in ("203.0.113.9", "2001:db8::17"):
            redacted = redact(
                f"{prefix}upstream timed out (110: Connection timed out) while reading response header from upstream, client: {client}, {fields}"
            )
            for private in (client, "secret-admin", "abc123", "other.example", "jane"):
                self.assertNotIn(private, redacted)
            self.assertEqual(
                redacted,
                f"{prefix}upstream timed out (110: Connection timed out) while reading response header from upstream, "
                'client: <redacted-ip>, server: cinemata.example, request: "<redacted-request>"',
            )

        proxied = redact(
            f"{prefix}connect() failed (111: Connection refused) while connecting to upstream, client: 203.0.113.9, "
            'server: tools.example, request: "GET /dashboard?key=abc123 HTTP/1.1", '
            'upstream: "http://backend.internal:3000/dashboard?key=abc123", host: "tools.example"'
        )
        self.assertEqual(
            proxied,
            f"{prefix}connect() failed (111: Connection refused) while connecting to upstream, "
            'client: <redacted-ip>, server: tools.example, request: "<redacted-request>"',
        )

        no_tail_field = redact(
            f"{prefix}upstream timed out (110: Connection timed out) while reading response header from upstream, "
            "client: 203.0.113.9, server: cinemata.example"
        )
        self.assertEqual(
            no_tail_field,
            f"{prefix}upstream timed out (110: Connection timed out) while reading response header from upstream, "
            "client: <redacted-ip>, server: cinemata.example",
        )

        self.assertEqual(
            redact(f'{prefix}open() "/var/www/html/missing" failed (2: No such file or directory)'),
            f'{prefix}open() "/var/www/html/missing" failed (2: No such file or directory)',
        )

    def test_nginx_error_lines_hold_when_the_client_writes_quotes_and_fake_fields(self):
        redact = nginx_error_redactor()
        head = (
            "2026/10/30 10:00:00 [error] 12#12: *3 upstream timed out (110: Connection timed out) "
            "while reading response header from upstream, client: 203.0.113.9, server: cinemata.example, "
        )
        real_tail = 'upstream: "http://127.0.0.1:9000/a", host: "cinemata.example", referrer: "https://r.example/p"'
        redacted_head = head.replace("203.0.113.9", "<redacted-ip>")
        redacted_tail = 'request: "<redacted-request>"'

        # Everything from the first tail field to the end of the line is client-controlled text, so the
        # whole tail becomes one placeholder whatever the client wrote in it.
        hostile = {
            "quote_in_request": f'request: "GET /a?t=1" SENT_QUOTE_IN_REQUEST HTTP/1.1", {real_tail}',
            "quote_in_referrer": (
                'request: "GET /a HTTP/1.1", upstream: "http://127.0.0.1:9000/a", host: "cinemata.example", '
                'referrer: "https://r.example/p" SENT_QUOTE_IN_REFERRER x"'
            ),
            "fake_referrer_without_real_one": 'request: "GET /a", referrer: "SENT_FAKE_REFERRER HTTP/1.1"',
            "quote_in_upstream_uri": (
                'request: "GET /d HTTP/1.1", upstream: "http://127.0.0.1:3000/d" SENT_QUOTE_IN_UPSTREAM?x", '
                'host: "tools.example"'
            ),
            "request_without_following_fields": 'request: "GET /a" SENT_NO_FIELDS HTTP/1.1"',
            "request_cut_off_by_the_error_line_limit": 'request: "GET /a?t=SENT_CUT_OFF',
            "subrequest": (
                'request: "GET /a HTTP/1.1", subrequest: "/auth/SENT_SUBREQUEST", '
                'upstream: "http://127.0.0.1:3000/auth/SENT_SUBREQUEST_URI", host: "cinemata.example"'
            ),
            "fake_host_in_request": f'request: "GET /a", host: "SENT_FAKE_HOST", {real_tail}',
            "fake_referrer_in_request": f'request: "GET /a", referrer: "SENT_FAKE_REFERRER", {real_tail}',
            "fake_host_in_upstream_uri": (
                'request: "GET /d", upstream: "http://127.0.0.1:3000/", host: "SENT_FAKE_HOST", '
                'host: "cinemata.example"'
            ),
            "fake_server_in_request": f'request: "GET /a", server: "SENT_FAKE_SERVER", {real_tail}',
            "fake_client_in_request": f'request: "GET /a, client: SENT_FAKE_CLIENT", {real_tail}',
            "fake_field_before_the_real_one": (
                'request: "GET /a", host: "SENT_FAKE_HOST", upstream: "http://127.0.0.1:9000/a"'
            ),
            "fake_upstream_beside_the_real_one": (
                'request: "GET /a", upstream: "http://SENT_FAKE_UPSTREAM/x HTTP/1.1", '
                'upstream: "http://127.0.0.1:9000/a", host: "cinemata.example"'
            ),
            "lone_fake_upstream_with_client_text_as_host": (
                'request: "GET /x", upstream: "http://SENT_LONE_UPSTREAM-token=abc HTTP/1.1", host: "cinemata.example"'
            ),
            "lone_fake_host_with_client_text": 'request: "GET /a", host: "SENT_LONE_HOST HTTP/1.1"',
            "quote_in_host": 'request: "GET /a HTTP/1.1", host: "cinemata.example" SENT_QUOTE_IN_HOST x"',
            "upstream_without_scheme": (
                'request: "GET /a HTTP/1.1", upstream: "SENT_NO_SCHEME", host: "cinemata.example"'
            ),
            "tail_field_without_a_request_field": 'host: "SENT_HOST_ONLY.example"',
            "referrer_without_a_request_field": 'referrer: "https://SENT_REFERRER_ONLY.example/p"',
        }
        for name, fields in hostile.items():
            with self.subTest(name):
                redacted = redact(f"{head}{fields}")
                self.assertNotIn("SENT_", redacted)
                self.assertEqual(redacted, f"{redacted_head}{redacted_tail}")

        for survivor in (
            "upstream timed out (110: Connection timed out) while reading response header from upstream",
            "server: cinemata.example",
        ):
            self.assertIn(survivor, redact(f'{head}request: "GET /p?k=v HTTP/1.1", {real_tail}'))

    def test_nginx_error_lines_drop_a_fake_host_or_upstream_when_the_real_one_is_absent(self):
        redact = nginx_error_redactor()
        head = (
            "2026/10/30 10:00:00 [error] 12#12: *3 upstream timed out (110: Connection timed out) "
            "while reading response header from upstream, client: 203.0.113.9, server: cinemata.example, "
        )
        # nginx writes the request line unescaped, so a client can end it and add a field that looks
        # canonical. With no real field of that kind on the line, field shape cannot expose the fake.
        fakes = {
            "fake_host": 'request: "GET /a HTTP/1.1", host: "fakehostsentinel.example"',
            "fake_upstream": 'request: "GET /a HTTP/1.1", upstream: "http://fakeupstreamsentinel.example"',
        }
        for name, fields in fakes.items():
            with self.subTest(name):
                redacted = redact(f"{head}{fields}")
                self.assertNotIn("sentinel", redacted)

    def test_nginx_http_route_comes_from_a_fixed_set_of_templates(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        route_statements = re.findall(r'- (set\(log\.attributes\["http\.route"\].*)', collector)
        assignment = re.compile(
            r'set\(log\.attributes\["http\.route"\], "(?P<template>[^"$]+)"\)'
            r' where log\.attributes\["request_path"\] != nil'
            r'(?: and IsMatch\(log\.attributes\["request_path"\], "(?P<pattern>[^"]+)"\))?$'
        )
        rules = []
        for statement in route_statements:
            match = assignment.match(statement)
            self.assertIsNotNone(match, f"http.route must be a fixed template, not derived from the path: {statement}")
            rules.append((match.group("template"), match.group("pattern")))
        self.assertNotIn('replace_pattern(log.attributes["http.route"]', collector)

        def route_for(request_path):
            route = None
            for template, pattern in rules:
                if pattern is None or re.search(pattern, request_path):
                    route = template
            return route

        expected = {
            "/fu/tus/": "/fu/:resource",
            "/fu": "/fu/:resource",
            "/upload/": "/upload/:resource",
            "/api/v1/media/8f2c": "/api/:resource",
            "/media/original/user/x/video.mp4": "/media/:resource",
            "/static/js/app.js": "/static/:resource",
            "/metrics": "/metrics",
            "/nginx_status": "/nginx_status",
            "/": "/:other",
            "/wp-login.php": "/:other",
            "/s3cr3t-admin/": "/:other",
            "/s3cr3t-admin/auth/user/42/change/": "/:other",
            "/apiary": "/:other",
            "/fusion/x": "/:other",
            "/metrics/extra": "/:other",
        }
        for request_path, route in expected.items():
            with self.subTest(request_path=request_path):
                self.assertEqual(route_for(request_path), route)

    def test_collector_ingests_every_log_path_the_stock_site_config_writes(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        site = (ROOT / "deploy/mediacms.io").read_text()
        updater = (ROOT / "deploy/apply-release-config.sh").read_text()

        def includes(receiver):
            block = re.search(rf"  {receiver}:\n    include: \[(.*?)\]\n", collector, re.S).group(1)
            return re.findall(r'"([^"]+)"', block)

        rewritten_prefix = re.search(r'sub\([^,\n]+,\s*"(/var/log/cinematacms/nginx/mediacms\.io\.)"\)', updater).group(
            1
        )
        written = {"access": set(), "error": set()}
        for kind, path in re.findall(r"^\s*(access|error)_log\s+(\S+)", site, re.MULTILINE):
            written[kind].add(path)
        for kind in written:
            written[kind].add(f"{rewritten_prefix}{kind}.log")
        receivers = {"access": "file_log/nginx_access", "error": "file_log/nginx_error"}

        for kind, paths in written.items():
            other_receiver = receivers["error" if kind == "access" else "access"]
            for path in sorted(paths):
                with self.subTest(kind=kind, path=path):
                    own = [glob for glob in includes(receivers[kind]) if PurePosixPath(path).match(glob)]
                    self.assertTrue(own, f"{path} is not matched by any {receivers[kind]} include glob")
                    foreign = [glob for glob in includes(other_receiver) if PurePosixPath(path).match(glob)]
                    self.assertFalse(foreign, f"{path} must not be read by {other_receiver}")

    def test_installer_lets_only_the_collector_into_the_site_log_directory(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        updater = (ROOT / "deploy/apply-release-config.sh").read_text()
        function = re.search(r"\nprepare_nginx_site_logs\(\) \{\n(.*?)\n\}\n", installer, re.S).group(1)
        site_log_dir = re.search(r'^NGINX_SITE_LOG_DIR="(.+)"$', installer, re.MULTILINE).group(1)

        self.assertIn(f'NGINX_LOG_DIR="$(root_path {site_log_dir})"', updater)
        self.assertIn('install -d -m 0750 -g www-data "$NGINX_SITE_LOG_DIR"', function)
        self.assertIn('setfacl -R -m u:otelcol-contrib:rX "$NGINX_SITE_LOG_DIR"', function)
        self.assertIn('setfacl -d -m u:otelcol-contrib:rX "$NGINX_SITE_LOG_DIR"', function)
        self.assertNotIn("usermod -a -G www-data", installer)
        self.assertRegex(installer, r"prepare_service_logs\n\s+prepare_nginx_site_logs\n")
        self.assertRegex(installer, r"apt-get install -y acl ")
        self.assertIn(
            'runuser -u otelcol-contrib -- bash -c \'test -r "$1" -a -x "$1"\' bash "$NGINX_SITE_LOG_DIR"', installer
        )

    def run_log_verification(self, app_log, site_log_dir):
        """Run the installer's verify_log_ingestion with this user standing in for the collector."""
        stubs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # The /usr/bin/test of Ubuntu 26.04 (uutils) ignores supplementary groups, through which the collector reads
        # these logs. So an external test must not decide here: one on the PATH approves everything, and one that is
        # named by its full path refuses everything. Only the builtin of bash gives the right answer to both.
        write_stub(
            stubs / "runuser",
            """
            [ "$1 $2 $3" = "-u otelcol-contrib --" ] || exit 64
            shift 3
            case "$*" in *bin/test*|*'bin/['*) exit 1 ;; esac
            exec "$@"
            """,
        )
        write_stub(stubs / "test", "exit 0")
        # VictoriaLogs answers with the record that the check expects.
        write_stub(
            stubs / "curl",
            """
            case "$*" in
              *query=task_id:*)
                echo 'Worker completed installer diagnostic redacted redacted-email'
                echo '{"severity_text":"WARN","level":"WARN","logger.name":"installer.fixture"}' ;;
              *'query="forbidden_'*) ;;
              *) echo "$*" ;;
            esac
            """,
        )
        write_stub(stubs / "sleep", "exit 0")
        return subprocess.run(
            [
                "bash",
                "-c",
                'source "$1"; APP_LOG_PATH="$2"; NGINX_SITE_LOG_DIR="$3"; VICTORIALOGS_PORT=9428; verify_log_ingestion',
                "bash",
                str(OBSERVABILITY / "install.sh"),
                str(app_log),
                str(site_log_dir),
            ],
            env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
        )

    def collector_logs(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app_log = directory / "app.json.log"
        app_log.touch()
        site_log_dir = directory / "nginx"
        site_log_dir.mkdir()
        return app_log, site_log_dir

    def test_installer_accepts_logs_that_the_collector_can_read(self):
        result = self.run_log_verification(*self.collector_logs())

        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_installer_refuses_logs_that_the_collector_cannot_read(self):
        for unreadable, message in (
            (0, "Collector cannot read application log"),
            (1, "Collector cannot list nginx site log directory"),
        ):
            with self.subTest(message):
                logs = self.collector_logs()
                mode = logs[unreadable].stat().st_mode
                logs[unreadable].chmod(0)
                self.addCleanup(logs[unreadable].chmod, mode)

                result = self.run_log_verification(*logs)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_nginx_access_regex_extracts_timings_from_the_cinematacms_format(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        pattern = re.search(r"id: parse_nginx_access_request\n.*?regex: '(.*?)'\n", collector, re.S).group(1)
        regex = re.compile(pattern)

        timed_out = (
            '203.0.113.9 - - [30/Oct/2026:10:00:00 +0800] "POST /fu/tus/?upload=private-id HTTP/1.1" '
            '408 0 "https://cinemata.org/upload" "Mozilla/5.0 (X11)" "-" rt=300.001 urt=- rl=1048576'
        )
        fields = regex.match(timed_out).groupdict()
        self.assertEqual(fields["http_method"], "POST")
        self.assertEqual(fields["request_path"], "/fu/tus/")
        self.assertEqual(fields["status_code"], "408")
        self.assertEqual(fields["bytes_sent"], "0")
        self.assertEqual(fields["request_time"], "300.001")
        self.assertEqual(fields["upstream_time"], "-")
        self.assertEqual(fields["request_length"], "1048576")
        self.assertNotIn("private-id", "".join(v or "" for v in fields.values()))

        retried_upstream = timed_out.replace("408 0", "200 31").replace("urt=-", "urt=0.010, 0.120")
        self.assertEqual(regex.match(retried_upstream).group("upstream_time"), "0.010, 0.120")

        with_upload_id = timed_out + " uid=3f2b8c1e-9d4a-4e6b-8a57-1c0d2e3f4a5b"
        fields = regex.match(with_upload_id).groupdict()
        self.assertEqual(fields["upload_ref"], "3f2b8c1e-9d4a-4e6b-8a57-1c0d2e3f4a5b")
        self.assertEqual(fields["request_length"], "1048576")
        self.assertIsNone(regex.match(timed_out).group("upload_ref"))
        for unusable in ("-", "x" * 5000, "deadbeef", with_upload_id[-36:] + "0", with_upload_id[-36:].upper()):
            with self.subTest(uid=unusable[:40]):
                fields = regex.match(f"{timed_out} uid={unusable}").groupdict()
                self.assertIsNone(fields["upload_ref"])
                self.assertEqual(fields["request_length"], "1048576")

        combined_only = (
            '203.0.113.9 - - [30/Oct/2026:10:00:00 +0800] "POST /fu/tus/ HTTP/1.1" 403 146 "-" "Mozilla/5.0"'
        )
        fields = regex.match(combined_only).groupdict()
        self.assertEqual(fields["status_code"], "403")
        self.assertFalse(fields["request_time"])

    def test_nginx_access_line_the_parser_cannot_read_exports_only_a_fixed_body(self):
        collector_text = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        pattern = re.search(r"id: parse_nginx_access_request\n.*?regex: '(.*?)'\n", collector_text, re.S).group(1)
        regex = re.compile(pattern)
        prefix = "2001:db8::7 - - [30/Oct/2026:10:00:00 +0800]"
        suffix = '400 150 "https://referrer.example/p" "agent/1.0" "-" rt=0.000 urt=- rl=0'
        malformed = {
            "no request": f'{prefix} "-" {suffix}',
            "tls handshake bytes": f'{prefix} "\\x16\\x03\\x01\\x02\\x00\\x01\\x00" {suffix}',
            "space in target": f'{prefix} "GET /a b HTTP/1.1" {suffix}',
        }
        for shape, line in malformed.items():
            with self.subTest(shape=shape):
                self.assertIsNone(regex.match(line))
        self.assertIsNotNone(regex.match(f'{prefix} "GET /a HTTP/1.1" {suffix}'))

        access_receiver, error_receiver = re.search(
            r"  file_log/nginx_access:\n(.*?)\n  file_log/nginx_error:\n(.*?)\n  file_log/", collector_text, re.S
        ).groups()
        self.assertRegex(
            access_receiver,
            r"      - type: add\n"
            r"        id: replace_unparsed_nginx_access\n"
            r"        field: body\n"
            r"        value: <unparsed-nginx-access>\n"
            r"        if: attributes\.http_method == nil\n",
        )
        self.assertNotIn("field: body", error_receiver)

    def test_nginx_access_line_the_parser_cannot_read_keeps_its_status_and_timings(self):
        collector_text = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        access_receiver = re.search(
            r"  file_log/nginx_access:\n(.*?)\n  file_log/nginx_error:", collector_text, re.S
        ).group(1)
        self.assertEqual(
            re.findall(r"^        id: (\w+)$", access_receiver, re.MULTILINE),
            [
                "extract_nginx_access_time",
                "parse_nginx_access_time",
                "parse_nginx_access_request",
                "parse_unparsed_nginx_access_status",
                "replace_unparsed_nginx_access",
            ],
        )
        status_operator = re.search(
            r"      - type: regex_parser\n        id: parse_unparsed_nginx_access_status\n(?:        \S.*\n)+",
            access_receiver,
        ).group(0)
        self.assertIn("        parse_from: body\n", status_operator)
        self.assertIn("        parse_to: attributes\n", status_operator)
        self.assertIn("        on_error: send_quiet\n", status_operator)
        self.assertIn("        if: attributes.http_method == nil\n", status_operator)
        pattern = re.search(r"        regex: '(.*?)'\n", status_operator).group(1)
        self.assertNotIn(".*", pattern)
        regex = re.compile(pattern)
        self.assertEqual(
            set(regex.groupindex), {"status_code", "bytes_sent", "request_time", "upstream_time", "request_length"}
        )

        client = "2001:db8::SENT_IPV6"
        prefix = f"{client} - - [30/Oct/2026:10:00:00 +0800]"

        def compression(
            request,
            status,
            sent,
            referrer="https://referrer.example/SENT_REF",
            agent="agent/SENT_UA",
            timings="rt=0.000 urt=- rl=0",
        ):
            return f'{prefix} "{request}" {status} {sent} "{referrer}" "{agent}" "-" {timings}'

        unreadable_requests = {
            "no request line, 400": (
                compression("-", 400, 150, timings="rt=0.000 urt=- rl=0"),
                "400",
                "150",
                "0.000",
                "-",
                "0",
            ),
            "no request line, client timed out": (
                compression("-", 408, 0, timings="rt=60.001 urt=- rl=1048576"),
                "408",
                "0",
                "60.001",
                "-",
                "1048576",
            ),
            "escaped tls bytes": (
                compression("\\x16\\x03\\x01\\x02\\x00\\x01\\x00", 400, 150, timings="rt=0.001 urt=- rl=7"),
                "400",
                "150",
                "0.001",
                "-",
                "7",
            ),
            "space in target": (
                compression("GET /a b HTTP/1.1", 400, 150, timings="rt=0.002 urt=0.010, 0.120 rl=40"),
                "400",
                "150",
                "0.002",
                "0.010, 0.120",
                "40",
            ),
        }
        for shape, (line, status, sent, request_time, upstream_time, request_length) in unreadable_requests.items():
            with self.subTest(shape=shape):
                fields = regex.match(line).groupdict()
                self.assertEqual(
                    fields,
                    {
                        "status_code": status,
                        "bytes_sent": sent,
                        "request_time": request_time,
                        "upstream_time": upstream_time,
                        "request_length": request_length,
                    },
                )

        combined = f'{prefix} "-" 400 150 "https://referrer.example/SENT_REF" "agent/SENT_UA"'
        self.assertEqual(
            regex.match(combined).groupdict(),
            {
                "status_code": "400",
                "bytes_sent": "150",
                "request_time": None,
                "upstream_time": None,
                "request_length": None,
            },
        )

        forged_timings = " rt=9 urt=SECRET rl=9"
        for field in ("referrer", "agent"):
            with self.subTest(forged_in=field, format="combined"):
                forged = {"referrer": "https://referrer.example/SENT_REF", "agent": "agent/SENT_UA"}
                forged[field] += forged_timings
                line = f'{prefix} "-" 400 150 "{forged["referrer"]}" "{forged["agent"]}"'
                fields = regex.match(line).groupdict()
                self.assertEqual(
                    (fields["request_time"], fields["upstream_time"], fields["request_length"]), (None, None, None)
                )
            with self.subTest(forged_in=field, format="compression"):
                line = compression("-", 408, 0, timings="rt=3.000 urt=- rl=5", **{field: "client" + forged_timings})
                fields = regex.match(line).groupdict()
                self.assertEqual(
                    (fields["request_time"], fields["upstream_time"], fields["request_length"]), ("3.000", "-", "5")
                )

        captured = "".join(value or "" for value in regex.match(compression("-", 408, 0)).groupdict().values())
        for private in (client, "SENT_REF", "SENT_UA", "referrer.example", "agent/"):
            self.assertNotIn(private, captured)

    def test_nginx_upload_ref_is_kept_and_bounded_by_the_contract_pattern(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        kept = re.search(r"keep_keys\(log\.attributes, \[(.*?)\]\)", collector).group(1)
        contract = json.loads((ROOT / "config/observability/coverage.json").read_text())
        pattern = contract["log_correlation"]["upload_ref"]["pattern"]

        self.assertIn('"upload_ref"', kept)
        self.assertIn(f"(?P<upload_ref>{pattern})$", collector)

    def test_log_stats_queries_do_not_aggregate_timestamps(self):
        timestamp_aggregation = re.compile(r"\b\w+\(\s*_time\s*\)")

        for template in sorted((OBSERVABILITY / "templates").glob("grafana-*.json")):
            for panel in json.loads(template.read_text())["panels"]:
                if panel.get("datasource", {}).get("uid") != "victorialogs":
                    continue
                for target in panel.get("targets", []):
                    if target.get("queryType") in ("stats", "statsRange"):
                        with self.subTest(dashboard=template.name, panel=panel["title"]):
                            self.assertIsNone(timestamp_aggregation.search(target["expr"]), target["expr"])

    def test_upload_sessions_panel_lists_upload_started_events_of_the_resolved_user(self):
        incidents = json.loads((OBSERVABILITY / "templates/grafana-incidents.json").read_text())
        panel = next(p for p in incidents["panels"] if p["title"].startswith("Upload sessions of the resolved user"))
        target = panel["targets"][0]

        self.assertEqual(panel["type"], "logs")
        self.assertEqual(target["queryType"], "instant")
        self.assertIn('${lookup_ref.log_field}:"$lookup_ref"', target["expr"])
        self.assertIn('"cinematacms.upload.started"', target["expr"])

    def test_dashboards_search_logs_by_upload_ref(self):
        def variables_and_expressions(template):
            dashboard = json.loads((OBSERVABILITY / "templates" / template).read_text())
            variables = {variable["name"] for variable in dashboard["templating"]["list"]}
            expressions = [
                target["expr"]
                for panel in dashboard["panels"]
                for target in panel.get("targets", [])
                if "expr" in target
            ]
            return variables, expressions

        incident_variables, incident_expressions = variables_and_expressions("grafana-incidents.json")
        log_variables, log_expressions = variables_and_expressions("grafana-logs.json")

        self.assertIn("upload_ref", incident_variables)
        self.assertIn('upload_ref:"$upload_ref"', incident_expressions)
        self.assertTrue(any("service.name:nginx AND upload_ref:in(" in expr for expr in incident_expressions))
        self.assertIn("upload_ref", log_variables)
        self.assertTrue(any('upload_ref:"$upload_ref"' in expr for expr in log_expressions))

    def test_alert_inhibition_cannot_cross_alert_names(self):
        alertmanager = (OBSERVABILITY / "templates/alertmanager.yml").read_text()

        self.assertIn("equal: [alertname, service_name]", alertmanager)

    def test_alertmanager_verification_resolves_its_synthetic_alert(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        verify_alerting = re.search(r"^verify_alerting\(\) \{\n.*?^\}\n", installer, re.S | re.M).group(0)
        with tempfile.TemporaryDirectory() as directory:
            posted_alerts = Path(directory) / "posted"
            # Each POST appends its payload. A GET returns every alert posted so far.
            script = textwrap.dedent(
                f"""
                fail() {{ echo "$*" >&2; exit 1; }}
                curl() {{
                  local payload=""
                  while [ "$#" -gt 0 ]; do
                    [ "$1" = "--data-binary" ] && payload="$2"
                    shift
                  done
                  if [ -n "$payload" ]; then printf '%s\\n' "$payload" >>'{posted_alerts}'; else cat '{posted_alerts}'; fi
                }}
                ALERTMANAGER_PORT=9093
                {verify_alerting}
                verify_alerting
                """
            )
            result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            posts = [json.loads(line)[0] for line in posted_alerts.read_text().splitlines()]

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(posts), 2)
        created, resolved = posts
        self.assertNotIn("endsAt", created)
        self.assertEqual(resolved["labels"], created["labels"])
        self.assertRegex(resolved["endsAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_installer_sends_only_metric_panels_of_the_overview_to_victoriametrics(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        verifier = re.search(r"verify_dashboard_queries\(\) \{.*?<<'PY'\n(.*?)\nPY\n", installer, re.S).group(1)
        overview_path = OBSERVABILITY / "templates/grafana-overview.json"
        overview = json.loads(overview_path.read_text())
        metric_query_count = sum(
            "expr" in target
            for panel in overview["panels"]
            if panel.get("datasource", {}).get("uid") != "victorialogs"
            for target in panel.get("targets", [])
        )
        server = FakeVictoriaMetrics()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        result = subprocess.run(
            [sys.executable, "-", str(overview_path), str(server.server_port)],
            input=verifier,
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(server.queries), metric_query_count)

    def test_installer_verifies_the_provisioned_grafana_dashboard(self):
        installer = (OBSERVABILITY / "install.sh").read_text()

        self.assertIn("grafana-server", installer)
        self.assertIn("seq 1 90", installer)
        self.assertIn("/api/dashboards/uid/cinematacms-observability", installer)
        self.assertIn("/api/dashboards/uid/cinematacms-logs", installer)
        self.assertIn("/api/dashboards/uid/cinematacms-traces", installer)
        self.assertIn("/api/dashboards/uid/cinematacms-incidents", installer)
        self.assertIn("/api/dashboards/uid/cinematacms-server-health", installer)

    def test_server_health_dashboard_covers_host_resource_saturation(self):
        dashboard = (OBSERVABILITY / "templates/grafana-server-health.json").read_text()
        parsed = json.loads(dashboard)
        titles = {panel["title"] for panel in parsed["panels"]}

        self.assertEqual(parsed["uid"], "cinematacms-server-health")
        self.assertTrue(
            {
                "CPU usage",
                "Load average",
                "Memory and swap",
                "Filesystem usage",
                "Filesystem space available",
                "Disk I/O throughput",
                "Disk I/O latency",
                "Network throughput",
                "Network errors",
                "Host uptime",
                "Process states",
                "Disk operation rate",
            }.issubset(titles)
        )
        for metric in (
            "system.cpu.time",
            "system.cpu.load_average.1m",
            "system.memory.usage",
            "system.paging.usage",
            "node_filesystem_avail_bytes",
            "node_filesystem_size_bytes",
            "system.disk.io",
            "system.disk.operations",
            "system.disk.operation_time",
            "system.network.io",
            "system.network.errors",
            "system.uptime",
            "system.processes.count",
        ):
            self.assertIn(metric, dashboard)
        self.assertIn("cinematacms-incidents", dashboard)
        self.assertIn("cinematacms-logs", dashboard)
        self.assertIn('state=\\"idle\\"}[$__rate_interval])) / clamp_min(sum(rate(', dashboard)
        self.assertNotIn("system.paging.operations", dashboard)
        self.assertIn('mountpoint=\\"/\\"', dashboard)
        self.assertIn("scalar(clamp_min(sum(rate", dashboard)

        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        self.assertIn("system.filesystem.utilization:", collector)
        self.assertIn('targets: ["127.0.0.1:9100"]', collector)
        for scraper in ("disk", "load", "paging", "processes", "system"):
            self.assertIn(f"      {scraper}: {{}}", collector)
        installer = (OBSERVABILITY / "install.sh").read_text()
        for metric in (
            "system.cpu.time",
            "system.disk.io",
            "node_filesystem_avail_bytes",
            "system.network.io",
            "system.uptime",
        ):
            self.assertIn(metric, installer)

    def test_incident_dashboard_supports_every_operational_entry_point(self):
        dashboard = (OBSERVABILITY / "templates/grafana-incidents.json").read_text()
        parsed = json.loads(dashboard)

        self.assertEqual(parsed["uid"], "cinematacms-incidents")
        variable_names = {variable["name"] for variable in parsed["templating"]["list"]}
        self.assertTrue(
            {
                "lookup_kind",
                "lookup_value",
                "lookup_ref",
                "media_ref",
                "recipient_ref",
                "task_id",
                "delivery_uuid",
                "trace_id",
                "operation",
                "outcome",
                "reason_code",
                "route_group",
                "method",
                "status_code",
                "service",
                "severity",
            }.issubset(variable_names)
        )
        self.assertTrue(next(v for v in parsed["templating"]["list"] if v["name"] == "lookup_value")["skipUrlSync"])
        self.assertIn("yesoreyeram-infinity-datasource", dashboard)
        self.assertIn("actor_ref", dashboard)
        self.assertIn("recipient_ref", dashboard)
        self.assertIn("media_ref", dashboard)
        self.assertIn("systemd.unit", dashboard)
        self.assertNotIn("python manage.py", dashboard)

    def test_trace_dashboard_supports_discovery_and_log_correlation(self):
        dashboard = (OBSERVABILITY / "templates/grafana-traces.json").read_text()
        parsed = json.loads(dashboard)
        panels_by_title = {panel["title"]: panel for panel in parsed["panels"]}

        self.assertEqual(parsed["uid"], "cinematacms-traces")
        self.assertIn("Recent traces by service", panels_by_title)
        self.assertIn("Trace ID lookup", panels_by_title)
        self.assertIn("Correlated logs", dashboard)
        self.assertIn("/d/cinematacms-logs/", dashboard)

        self.assertEqual(panels_by_title["Recent traces by service"]["type"], "table")
        search_target = panels_by_title["Recent traces by service"]["targets"][0]
        self.assertEqual(search_target["queryType"], "search")
        self.assertEqual(search_target["service"], "$service")
        self.assertEqual(search_target["operation"], "$operation")
        self.assertEqual(search_target["tags"], "$tags")

        # A trace-by-ID query runs when the dashboard opens and the placeholder ID is answered with a 404,
        # so only search queries may query the trace datasource.
        for panel in parsed["panels"]:
            for target in panel.get("targets", []):
                self.assertEqual(target.get("queryType"), "search", panel["title"])
        lookup = panels_by_title["Trace ID lookup"]
        self.assertEqual(lookup["type"], "text")
        self.assertEqual(lookup["options"]["mode"], "markdown")
        explore_link = re.search(r"\]\((/explore\?[^)]+)\)", lookup["options"]["content"]).group(1)
        explore_query = urllib.parse.parse_qs(urllib.parse.urlparse(explore_link).query)
        self.assertEqual(explore_query["schemaVersion"], ["1"])
        pane = json.loads(explore_query["panes"][0].replace("${trace_id:percentencode}", "abc123"))["a"]
        self.assertEqual(pane["datasource"], "victoriatraces")
        self.assertEqual(pane["queries"][0]["query"], "abc123")
        self.assertEqual(pane["queries"][0]["datasource"], {"type": "jaeger", "uid": "victoriatraces"})
        self.assertNotIn("queryType", pane["queries"][0])
        self.assertIn("__enter_value__", dashboard)
        self.assertNotIn("@", dashboard)

    def test_every_trace_search_renders_as_a_table(self):
        # A search returns a list of traces. The traces panel draws one trace and reports "No data found in response".
        searches = [
            (dashboard_path.name, panel["title"], panel["type"])
            for dashboard_path in sorted((OBSERVABILITY / "templates").glob("grafana-*.json"))
            for panel in json.loads(dashboard_path.read_text())["panels"]
            if any(target.get("queryType") == "search" for target in panel.get("targets", []))
        ]

        self.assertTrue(searches)
        for dashboard_name, title, panel_type in searches:
            with self.subTest(dashboard=dashboard_name, panel=title):
                self.assertEqual(panel_type, "table")

    def test_incident_reference_trace_search_does_not_require_an_operation(self):
        incidents = json.loads((OBSERVABILITY / "templates/grafana-incidents.json").read_text())
        operation = next(variable for variable in incidents["templating"]["list"] if variable["name"] == "operation")
        panel = next(panel for panel in incidents["panels"] if panel["title"] == "Media and operation traces")
        reference_search, operation_search = panel["targets"]

        # The operation box defaults to a placeholder no span carries, so filtering on it hides every trace.
        self.assertEqual(operation["current"]["value"], "__none__")
        self.assertEqual(reference_search["tags"], "${lookup_ref.span_field}=$lookup_ref")
        self.assertEqual(reference_search["operation"], "")
        self.assertEqual(operation_search["tags"], "$trace_tags")
        self.assertEqual(operation_search["operation"], "$operation")

    def test_logs_dashboard_supports_filtering_and_safe_correlation(self):
        dashboard = (OBSERVABILITY / "templates/grafana-logs.json").read_text()
        parsed = json.loads(dashboard)
        titles = {panel["title"] for panel in parsed["panels"]}

        service_views = {
            "CinemataCMS application logs": 'service.name:"cinematacms"',
            "MediaCMS service logs": 'systemd.unit:"mediacms.service"',
            "Nginx service logs": 'systemd.unit:"nginx.service"',
            "Celery long worker logs": 'systemd.unit:"celery_long.service"',
            "Celery short worker logs": 'systemd.unit:"celery_short.service"',
            "Celery Whisper worker logs": 'systemd.unit:"celery_whisper.service"',
            "Celery email worker logs": 'systemd.unit:"celery_email.service"',
            "Celery beat logs": 'systemd.unit:"celery_beat.service"',
        }

        self.assertEqual(parsed["uid"], "cinematacms-logs")
        self.assertTrue(
            {
                "Log volume by severity",
                "Log volume by service or unit",
                "All services",
                "Errors and critical logs",
                "Correlation lookup",
            }.issubset(titles)
        )
        self.assertIn("${filter:raw}", dashboard)
        self.assertIn("severity_text", dashboard)
        self.assertIn("systemd.unit", dashboard)
        panels_by_title = {panel["title"]: panel for panel in parsed["panels"]}
        for title, service_filter in service_views.items():
            self.assertIn(title, panels_by_title)
            expressions = [target["expr"] for target in panels_by_title[title]["targets"]]
            self.assertTrue(any(service_filter in expression for expression in expressions))
            self.assertTrue(all("${filter:raw}" in expression for expression in expressions))
        self.assertEqual(parsed["refresh"], "5s")
        self.assertIn("ERROR|CRITICAL|FATAL", dashboard)
        self.assertIn("__enter_value__", dashboard)
        for context in ("$task_id", "$delivery_uuid", "$trace_id", "$recipient_ref", "$actor_ref"):
            self.assertIn(context, dashboard)
        self.assertNotIn("@", dashboard)

    def test_host_and_external_health_have_collection_dashboard_and_alerts(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        dashboard = (OBSERVABILITY / "templates/grafana-overview.json").read_text()
        alerts = (OBSERVABILITY / "templates/alerts.yml").read_text()

        self.assertIn("hostmetrics:", collector)
        self.assertIn("httpcheck/external:", collector)
        self.assertNotIn('avg(rate({__name__="system.cpu.time"', dashboard + alerts)
        self.assertIn("node_filesystem_avail_bytes", dashboard + alerts)
        for metric in (
            '"system.cpu.time"',
            '"system.memory.usage"',
            '"httpcheck.status"',
            '"httpcheck.tls.cert_remaining"',
        ):
            self.assertIn(metric, dashboard + alerts)

    def test_alert_rules_cover_the_public_alertability_contract(self):
        rules = (OBSERVABILITY / "templates/alerts.yml").read_text()
        alertability = json.loads((ROOT / "config/observability/alertability.json").read_text())
        for condition in alertability["conditions"]:
            self.assertIn(condition["signal"], rules)

    def test_a_stopped_backend_leaves_the_collector_and_vmalert_running(self):
        # Requires= stops the unit with its dependency, and starting the dependency does not bring it back.
        for unit in ("cinematacms-otelcol.service", "vmalert.service"):
            with self.subTest(unit=unit):
                template = (OBSERVABILITY / f"templates/{unit}").read_text()
                self.assertNotIn("Requires=", template)
                self.assertNotIn("BindsTo=", template)
                self.assertRegex(template, r"(?m)^Wants=.*victoriametrics\.service")

    def test_collector_export_alert_fires_on_a_backlog_that_never_drains(self):
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        rules = (OBSERVABILITY / "templates/alerts.yml").read_text()
        rule_tests = (OBSERVABILITY / "templates/alerts-tests.yml").read_text()
        expression = re.search(r"alert: CinemataCollectorExportFailures\n\s+expr: (.*)\n", rules).group(1)

        # The exporters retry forever, so during an outage no send fails: the data waits in the queue.
        self.assertIn("max_elapsed_time: 0s", collector)
        for failed_counter in (
            "otelcol_exporter_send_failed_metric_points",
            "otelcol_exporter_send_failed_log_records",
            "otelcol_exporter_send_failed_spans",
        ):
            self.assertIn(failed_counter, expression)
        # Between two batches the queue holds an item for a moment, so only a queue that stays non-empty counts.
        backlog = re.search(r"min_over_time\(otelcol_exporter_queue_size\[(\d+)m\]\) > 0", expression)
        self.assertIsNotNone(backlog, expression)
        self.assertGreaterEqual(int(backlog.group(1)), 5)
        self.assertIn("otelcol_exporter_queue_size", (OBSERVABILITY / "templates/grafana-overview.json").read_text())
        # vmalert-tool runs these when the stack is installed.
        self.assertRegex(rule_tests, r"series: 'otelcol_exporter_queue_size\{exporter=\"[^\"]+\"\}'\n\s+values: '0 1 0")
        self.assertRegex(
            rule_tests, r"series: 'otelcol_exporter_queue_size\{exporter=\"[^\"]+\"\}'\n\s+values: '0\+0x5 2\+1x"
        )

    def test_all_downloaded_archives_have_two_pinned_checksums(self):
        manifest = (OBSERVABILITY / "manifest.env").read_text()
        for component in (
            "OTELCOL",
            "VICTORIAMETRICS",
            "VICTORIALOGS",
            "VICTORIATRACES",
            "VMUTILS",
            "ALERTMANAGER",
            "POSTGRES_EXPORTER",
            "REDIS_EXPORTER",
            "NGINX_EXPORTER",
        ):
            self.assertIn(f"{component}_AMD64_SHA256", manifest)
            self.assertIn(f"{component}_ARM64_SHA256", manifest)

    def test_celery_exporter_installs_the_pinned_commit_with_the_system_python(self):
        manifest = (OBSERVABILITY / "manifest.env").read_text()
        # A full commit SHA, because the 0.12.2 tag declares Python <3.14 and Ubuntu 26.04 ships 3.14.
        commit = re.search(r'^CELERY_EXPORTER_COMMIT="([0-9a-f]{40})"$', manifest, re.MULTILINE)
        self.assertIsNotNone(commit, "CELERY_EXPORTER_COMMIT must be a full commit SHA")
        archive = f"https://github.com/danihodovic/celery-exporter/archive/{commit.group(1)}.tar.gz"
        # The interpreter of a virtual environment: it records each call, and its "pip show" fails.
        venv_python = '#!/bin/sh\necho "venv-python $*" >> "$CALLS"\n[ "$3" != show ]\n'

        for server in ("without an exporter", "with an exporter environment that pip cannot read"):
            with self.subTest(server):
                directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
                stubs = directory / "bin"
                stubs.mkdir()
                venv = directory / "install-root" / "celery-exporter"
                template = directory / "venv-python"
                write_stub(stubs / "apt-get", "exit 0")
                # "python3 -m venv DIR" is the only call that the system interpreter serves here.
                write_stub(
                    stubs / "python3",
                    f"""
                    echo "system-python3 $*" >> "$CALLS"
                    mkdir -p "$3/bin" && cp "{template}" "$3/bin/python"
                    """,
                )
                template.write_text(venv_python)
                template.chmod(0o755)
                if server != "without an exporter":
                    (venv / "bin").mkdir(parents=True)
                    shutil.copy(template, venv / "bin" / "python")
                calls = directory / "calls"

                result = subprocess.run(
                    [
                        "bash",
                        "-c",
                        'source "$1"; source "$SCRIPT_DIR/manifest.env"; INSTALL_ROOT="$2"; install_celery_exporter',
                        "bash",
                        str(OBSERVABILITY / "install.sh"),
                        str(venv.parent),
                    ],
                    env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "CALLS": str(calls)},
                    capture_output=True,
                    text=True,
                )

                self.assertEqual(result.returncode, 0, result.stderr)
                recorded = calls.read_text().splitlines()
                self.assertIn(f"system-python3 -m venv {venv}", recorded)
                installs = [call for call in recorded if call.startswith("venv-python -m pip install ")]
                self.assertEqual(len(installs), 1, recorded)
                self.assertIn(f" prometheus-exporter-celery @ {archive} ", installs[0])

    def test_celery_exporter_installs_the_redis_transport_dependencies(self):
        installer = (OBSERVABILITY / "install.sh").read_text()

        # kombu 5.7 imports packaging in its Redis transport but lists it only under the redis extra.
        self.assertRegex(
            installer, r'celery-exporter/archive/\$\{CELERY_EXPORTER_COMMIT\}\.tar\.gz" \\\n\s+"celery\[redis\]"'
        )

    def test_celery_exporter_runtime_buckets_cover_tasks_that_run_for_hours(self):
        unit = (OBSERVABILITY / "templates/celery-exporter.service").read_text()
        metrics_source = (ROOT / "files/metrics.py").read_text()
        application_buckets = re.search(
            r'"cinematacms_celery_task_duration_seconds",.*?buckets=\(([^)]*)\)', metrics_source, re.DOTALL
        ).group(1)
        # The exporter's default buckets stop at 10 seconds, which saturates every percentile of an encode.
        longest_task_bucket = 14400.0
        expected = [float(bound) for bound in application_buckets.split(",")] + [longest_task_bucket]

        configured = re.search(r"^ExecStart=.* --buckets=(\S+)", unit, re.MULTILINE)

        self.assertIsNotNone(configured, "the exporter must not run on its 10 second default buckets")
        self.assertEqual([float(bound) for bound in configured.group(1).split(",")], expected)

    def test_fixture_exposes_every_contracted_metric(self):
        result = subprocess.run(
            ["python3", str(OBSERVABILITY / "tests/serve_metrics_fixture.py"), "--dump"],
            check=True,
            capture_output=True,
            text=True,
        )
        coverage = json.loads((ROOT / "config/observability/coverage.json").read_text())

        for metric in coverage["metric_schemas"]:
            self.assertIn(metric, result.stdout)
        self.assertIn('le="0.025"', result.stdout)
        self.assertIn('queue="whisper_tasks"', result.stdout)

        fixture = (OBSERVABILITY / "tests/serve_metrics_fixture.py").read_text()
        self.assertIn("/internal/observability/references", fixture)
        self.assertIn("INCIDENT_REFERENCE_LOOKUP_TOKEN", fixture)

    def test_incident_lookup_requires_private_transport_and_authenticated_grafana(self):
        installer = (OBSERVABILITY / "install.sh").read_text()
        datasource = (OBSERVABILITY / "templates/grafana-datasources.yml").read_text()

        self.assertIn('[[ -n "$INCIDENT_REFERENCE_LOOKUP_TOKEN" ]]', installer)
        self.assertIn('[[ -n "$GRAFANA_API_TOKEN" ]]', installer)
        self.assertIn("reference lookup URL must use loopback HTTP or HTTPS", installer)
        self.assertIn("anonymous Grafana dashboard access must be disabled", installer)
        self.assertIn("secureJsonData:", datasource)
        self.assertIn("allowedHosts:", datasource)
        self.assertIn("chmod 0640 /etc/grafana/provisioning/datasources", installer)

    def test_structured_logs_link_their_trace_id_field_to_the_trace(self):
        datasources = yaml.safe_load((OBSERVABILITY / "templates/grafana-datasources.yml").read_text())["datasources"]
        logs = next(source for source in datasources if source["uid"] == "victorialogs")
        (trace_link,) = logs["jsonData"]["derivedFields"]

        # The VictoriaLogs plugin applies a regex matcher to the log message only. Cinemata logs carry the trace ID
        # in the trace_id field, so the link must read that field.
        self.assertEqual(trace_link["matcherType"], "label")
        self.assertEqual(trace_link["matcherRegex"], "trace_id")
        self.assertEqual(trace_link["datasourceUid"], "victoriatraces")
        collector = (OBSERVABILITY / "templates/otelcol.yml").read_text()
        self.assertRegex(collector, r'keep_keys\(log\.attributes, \[[^\]]*"trace_id"')


if __name__ == "__main__":
    unittest.main()
