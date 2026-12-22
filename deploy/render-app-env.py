#!/usr/bin/env python3
"""Create or update the systemd runtime environment without printing secrets."""

import argparse
import ast
import os
import re
import runpy
import secrets
import shlex
import uuid
from pathlib import Path

# cms/env_schema.py declares each variable this script writes, with its type and the default the application uses.
# This script runs alone under the host's python3, so it keeps its own lists; tests/test_env_schema.py holds them
# equal to the schema.
DIRECT_SETTINGS = (
    "SECRET_KEY",
    "PORTAL_NAME",
    "FRONTEND_HOST",
    "ALLOWED_HOSTS",
    "DEBUG",
    "DEFAULT_FROM_EMAIL",
    "EMAIL_HOST",
    "EMAIL_HOST_PASSWORD",
    "EMAIL_HOST_USER",
    "EMAIL_PORT",
    "EMAIL_USE_TLS",
    "ADMIN_EMAIL_LIST",
    "ACCOUNT_EMAIL_VERIFICATION",
    "LOCAL_INSTALL",
    "REDIS_LOCATION",
    "CELERY_BROKER_URL",
    "CELERY_RESULT_BACKEND",
    "CORS_ALLOW_ALL_ORIGINS",
    "CORS_ALLOWED_ORIGINS",
    "CSRF_COOKIE_DOMAIN",
    "CSRF_COOKIE_SAMESITE",
    "CSRF_COOKIE_SECURE",
    "CSRF_TRUSTED_ORIGINS",
    "DJANGO_ADMIN_URL",
    "EMAIL_TRANSPORT_BACKEND",
    "EMAIL_RECIPIENT_HMAC_KEY",
    "MEDIA_ACTION_IP_HMAC_KEY",
    "OBSERVABILITY_REFERENCE_HMAC_KEY",
    "OBSERVABILITY_REFERENCE_LOOKUP_TOKEN",
    "OBSERVABILITY_REFERENCE_ALLOWED_IPS",
    "OBSERVABILITY_REFERENCE_RATE_LIMIT",
    "OBSERVABILITY_REFERENCE_RATE_WINDOW_SECONDS",
    "OBSERVABILITY_REFERENCE_MAX_BODY_BYTES",
    "HEALTH_READY_TOKEN",
    "MFA_REQUIRED_ROLES",
    "MAINTENANCE_MODE",
    "MAINTENANCE_MODE_IGNORE_ADMIN_SITE",
    "MAINTENANCE_MODE_IGNORE_STAFF",
    "MAINTENANCE_MODE_IGNORE_SUPERUSER",
    "MAINTENANCE_MODE_IGNORE_URLS",
    "MAINTENANCE_MODE_RETRY_AFTER",
    "MAINTENANCE_MODE_TEMPLATE",
    "MP4HLS_COMMAND",
    "RECAPTCHA_PRIVATE_KEY",
    "RECAPTCHA_PUBLIC_KEY",
    "SENTRY_DSN",
    "SENTRY_ENVIRONMENT",
    "SENTRY_SAMPLE_RATE",
    "ERROR_TRACKING_DIAGNOSTICS_ENABLED",
    "ERROR_TRACKING_DIAGNOSTICS_TOKEN",
    "ERROR_TRACKING_DIAGNOSTICS_RATE_LIMIT",
    "ERROR_TRACKING_DIAGNOSTICS_RATE_WINDOW_SECONDS",
    "SECURE_CONTENT_TYPE_NOSNIFF",
    "SECURE_HSTS_INCLUDE_SUBDOMAINS",
    "SECURE_HSTS_PRELOAD",
    "SECURE_HSTS_SECONDS",
    "SECURE_REDIRECT_EXEMPT",
    "SECURE_SSL_REDIRECT",
    "SERVER_EMAIL",
    "SESSION_COOKIE_AGE",
    "SESSION_COOKIE_DOMAIN",
    "SESSION_COOKIE_NAME",
    "SESSION_COOKIE_SAMESITE",
    "SESSION_COOKIE_SECURE",
    "SITE_ID",
    "UPLOAD_MAX_FILES_NUMBER",
    "UPLOAD_MAX_SIZE",
    "USE_X_ACCEL_REDIRECT",
    "WHISPER_CPP_COMMAND",
    "WHISPER_CPP_DIR",
    "WHISPER_CPP_MODEL",
)

STRUCTURED_SETTINGS = {"CACHES", "DATABASES", "WHISPER_MODEL"}
NULLABLE_SETTINGS = {
    "CSRF_COOKIE_DOMAIN",
    "CSRF_COOKIE_SAMESITE",
    "CSRF_COOKIE_SECURE",
    "CSRF_TRUSTED_ORIGINS",
    "MAINTENANCE_MODE",
    "SESSION_COOKIE_DOMAIN",
    "SESSION_COOKIE_SAMESITE",
    "SESSION_COOKIE_SECURE",
}
# The renderer before cms/env_schema.py wrote None for a legacy local_settings.py value of None, as it still does
# for a variable outside NULLABLE_SETTINGS. The parsers then read None in these booleans and numbers as the
# default; the schema rejects it, so migrate_earlier_values leaves them unset, which reads as the same default.
NONE_READS_AS_DEFAULT = frozenset(
    {
        "DEBUG",
        "LOCAL_INSTALL",
        "SITE_ID",
        "CORS_ALLOW_ALL_ORIGINS",
        "SESSION_COOKIE_AGE",
        "SECURE_CONTENT_TYPE_NOSNIFF",
        "SECURE_HSTS_INCLUDE_SUBDOMAINS",
        "SECURE_HSTS_PRELOAD",
        "SECURE_HSTS_SECONDS",
        "SECURE_SSL_REDIRECT",
        "EMAIL_PORT",
        "EMAIL_USE_TLS",
        "USE_X_ACCEL_REDIRECT",
        "UPLOAD_MAX_SIZE",
        "UPLOAD_MAX_FILES_NUMBER",
        "MAINTENANCE_MODE_IGNORE_SUPERUSER",
        "MAINTENANCE_MODE_IGNORE_STAFF",
        "MAINTENANCE_MODE_IGNORE_ADMIN_SITE",
        "MAINTENANCE_MODE_RETRY_AFTER",
        "SENTRY_SAMPLE_RATE",
        "ERROR_TRACKING_DIAGNOSTICS_ENABLED",
        "ERROR_TRACKING_DIAGNOSTICS_RATE_LIMIT",
        "ERROR_TRACKING_DIAGNOSTICS_RATE_WINDOW_SECONDS",
        "OBSERVABILITY_REFERENCE_RATE_LIMIT",
        "OBSERVABILITY_REFERENCE_RATE_WINDOW_SECONDS",
        "OBSERVABILITY_REFERENCE_MAX_BODY_BYTES",
    }
)
IGNORED_LEGACY_SETTINGS = {
    "BASE_DIR",  # Derived from the checked-out application path.
    "SECURE_BROWSER_XSS_FILTER",  # Removed from supported Django settings.
    "SILKY_INTERCEPT_PERCENT",
    "SILKY_MAX_RECORDED_REQUESTS",
    "SILKY_MAX_REQUEST_BODY_SIZE",
    "SILKY_MAX_RESPONSE_BODY_SIZE",
    "SILKY_META",
    "SILKY_PYTHON_PROFILER",
    "SILKY_PYTHON_PROFILER_BINARY",  # django-silk is not installed.
    "SENTRY_RELEASE",  # Derived from the checkout when the application starts.
    "SSL_FRONTEND_HOST",  # Derived from FRONTEND_HOST.
    "UI_VARIANT_ALLOWED",  # Migrated pages always use the revamp UI.
    "UI_VARIANT_DEFAULT",
    "UI_VARIANT_REVAMP_PAGES",
    "UPLOAD_SUBDOMAIN",  # No application consumer exists.
}
# Optional overrides of the process counts in deploy/gunicorn.conf.py and the Celery units.
PROCESS_COUNT_SETTINGS = (
    "CINEMATA_WEB_WORKERS",
    "CINEMATA_CELERY_LONG_CONCURRENCY",
    "CINEMATA_CELERY_SHORT_CONCURRENCY",
    "CINEMATA_CELERY_EMAIL_CONCURRENCY",
    "CINEMATA_CELERY_WHISPER_CONCURRENCY",
)
POSITIVE_INTEGER = re.compile(r"[1-9][0-9]*")
# Installers before /opt/bento4 unpacked the Bento4 SDK into the checkout.
LEGACY_MP4HLS_COMMAND = (
    Path(__file__).resolve().parents[1] / "Bento4-SDK-1-6-0-632.x86_64-unknown-linux" / "bin" / "mp4hls"
)


def parse_env(path):
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text().splitlines():
        if line and not line.lstrip().startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


def is_positive_integer(raw):
    try:
        words = shlex.split(raw)
    except ValueError:
        return False
    return len(words) == 1 and POSITIVE_INTEGER.fullmatch(words[0]) is not None


def check_process_counts(values):
    # Gunicorn starts no worker for 0 and fails on an empty count, and Celery
    # reads 0 as one process for each CPU core.
    invalid = [key for key in PROCESS_COUNT_SETTINGS if key in values and not is_positive_integer(values[key])]
    if invalid:
        raise RuntimeError("process counts must be positive integers: " + ", ".join(invalid))


def serialize(value):
    if isinstance(value, (list, tuple)):
        items = [str(item) for item in value]
        with_comma = [item for item in items if "," in item]
        if with_comma:
            raise RuntimeError("list items cannot hold a comma, env_csv would split them: " + ", ".join(with_comma))
        value = ",".join(items)
    elif isinstance(value, bool):
        value = "true" if value else "false"
    return shlex.quote(str(value))


def serialize_setting(name, value):
    if name in NULLABLE_SETTINGS and value is None:
        return "__none__"
    return serialize(value)


def migrate_local_settings(path):
    if not path.is_file():
        return {}
    source = path.read_text()
    assigned = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                assigned.update(
                    name.id
                    for name in ast.walk(target)
                    if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store) and name.id.isupper()
                )
    supported = set(DIRECT_SETTINGS) | STRUCTURED_SETTINGS | IGNORED_LEGACY_SETTINGS
    unknown = sorted(name for name in assigned if not name.startswith("_") and name not in supported)
    if unknown:
        raise RuntimeError("unsupported legacy settings: " + ", ".join(unknown))

    settings = runpy.run_path(str(path))
    migrated = {key: serialize_setting(key, settings[key]) for key in DIRECT_SETTINGS if key in settings}
    database = settings.get("DATABASES", {}).get("default", {})
    for setting_key, env_key in (
        ("NAME", "DATABASE_NAME"),
        ("HOST", "DATABASE_HOST"),
        ("PORT", "DATABASE_PORT"),
        ("USER", "DATABASE_USER"),
        ("PASSWORD", "DATABASE_PASSWORD"),
    ):
        if setting_key in database:
            migrated[env_key] = serialize(database[setting_key])
    cache_location = settings.get("CACHES", {}).get("default", {}).get("LOCATION")
    if cache_location:
        migrated.setdefault("REDIS_LOCATION", serialize(cache_location))
    if "WHISPER_MODEL" in settings:
        migrated["WHISPER_MODEL_SIZE"] = serialize(settings["WHISPER_MODEL"])
    return migrated


def migrate_earlier_values(values):
    """Rewrite what an earlier renderer wrote and cms/env_schema.py rejects, so it reads as the earlier code read it."""
    # The application takes the release from its checkout. A value kept in this file would name older code.
    values.pop("SENTRY_RELEASE", None)
    # MAINTENANCE_MODE was not nullable yet, so a legacy None became None. While it was set, `manage.py
    # maintenance_mode on` refused to run, so the state file that unset hands control to is off.
    if values.get("MAINTENANCE_MODE") == "None":
        values["MAINTENANCE_MODE"] = "__none__"
    for key in NONE_READS_AS_DEFAULT:
        if values.get(key) == "None":
            del values[key]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--domain", required=True)
    parser.add_argument("--otel-enabled", choices=("true", "false"), required=True)
    parser.add_argument("--legacy-observability", type=Path)
    parser.add_argument("--legacy-local-settings", type=Path)
    args = parser.parse_args()

    values = parse_env(args.output)
    if args.legacy_observability:
        for key, value in parse_env(args.legacy_observability).items():
            values.setdefault(key, value)
    if args.legacy_local_settings:
        for key, value in migrate_local_settings(args.legacy_local_settings).items():
            values.setdefault(key, value)
    migrate_earlier_values(values)

    for key in DIRECT_SETTINGS:
        if key in os.environ:
            value = os.environ[key]
            if key == "FRONTEND_HOST" and "://" not in value:
                value = f"https://{value}"
            values[key] = serialize(value)
    if "CINEMATACMS_APP_PORTAL_NAME" in os.environ:
        values["PORTAL_NAME"] = serialize(os.environ["CINEMATACMS_APP_PORTAL_NAME"])
    if "CINEMATACMS_APP_FRONTEND_HOST" in os.environ:
        frontend_host = os.environ["CINEMATACMS_APP_FRONTEND_HOST"]
        if "://" not in frontend_host:
            frontend_host = f"https://{frontend_host}"
        values["FRONTEND_HOST"] = serialize(frontend_host)
    values.setdefault("SECRET_KEY", serialize(secrets.token_urlsafe(50)))
    values.setdefault("FRONTEND_HOST", serialize(f"https://{args.domain}"))
    values.setdefault("ALLOWED_HOSTS", serialize(f"127.0.0.1,localhost,{args.domain}"))
    values.setdefault("DATABASE_NAME", "mediacms")
    values.setdefault("DATABASE_HOST", "127.0.0.1")
    values.setdefault("DATABASE_PORT", "5432")
    values.setdefault("DATABASE_USER", "mediacms")
    values.setdefault("DATABASE_PASSWORD", "mediacms")
    values.setdefault("REDIS_LOCATION", "redis://127.0.0.1:6379/1")
    values.setdefault("TELEMETRY_WORKER_ID", str(uuid.uuid4()))
    values.setdefault("TELEMETRY_WORKER_HMAC_KEY", secrets.token_urlsafe(48))
    values.setdefault("EMAIL_RECIPIENT_HMAC_KEY", secrets.token_urlsafe(48))
    values.setdefault("MEDIA_ACTION_IP_HMAC_KEY", secrets.token_urlsafe(48))
    values.setdefault("OBSERVABILITY_REFERENCE_HMAC_KEY", secrets.token_urlsafe(48))
    values.setdefault("OBSERVABILITY_REFERENCE_LOOKUP_TOKEN", secrets.token_urlsafe(48))
    values.setdefault("OBSERVABILITY_REFERENCE_ALLOWED_IPS", "127.0.0.1,::1")
    values.setdefault("OBSERVABILITY_REFERENCE_RATE_LIMIT", "30")
    values.setdefault("OBSERVABILITY_REFERENCE_RATE_WINDOW_SECONDS", "60")
    values.setdefault("OBSERVABILITY_REFERENCE_MAX_BODY_BYTES", "1024")
    if LEGACY_MP4HLS_COMMAND.is_file():
        values.setdefault("MP4HLS_COMMAND", serialize(LEGACY_MP4HLS_COMMAND))
    values["OTEL_ENABLED"] = args.otel_enabled
    values.setdefault("OTEL_SERVICE_NAME", "cinematacms")
    values.setdefault("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318/v1/traces")
    values.setdefault("OTEL_EXPORTER_OTLP_HEADERS", "")
    values.setdefault("OTEL_TRACES_SAMPLER_ARG", "1.0")
    values.setdefault("OTEL_PRIORITY_TRACES_SAMPLER_ARG", "1.0")
    check_process_counts(values)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(f".{args.output.name}.{os.getpid()}")
    temporary.write_text("".join(f"{key}={value}\n" for key, value in sorted(values.items())))
    temporary.chmod(0o640)
    temporary.replace(args.output)


if __name__ == "__main__":
    main()
