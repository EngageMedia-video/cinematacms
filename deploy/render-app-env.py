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
    "SESSION_COOKIE_DOMAIN",
    "SESSION_COOKIE_SAMESITE",
    "SESSION_COOKIE_SECURE",
}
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
DEFAULT_CACHE_URL = "redis://127.0.0.1:6379/1"
INSTALL = "install"
UPGRADE = "upgrade"
UPDATER = "deploy/apply-release-config.sh"
ENVIRONMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Inside double quotes bash expands or unescapes these, and systemd does not.
SHELL_EXPANSION = re.compile(r'[$`\\"]')
broker_url_beside_cache = runpy.run_path(str(Path(__file__).resolve().parents[1] / "cms" / "redis_broker.py"))[
    "broker_url_beside_cache"
]


def parse_env(path):
    """Return each NAME=value line of a systemd EnvironmentFile, with the value as written.

    The units read the file through systemd and the deploy scripts `source` it in bash. Raises RuntimeError for a line
    that the two read differently or that continues on the next line, so that nothing is rewritten from a misreading.
    """
    values = {}
    if not path.is_file():
        return values
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        declaration = line.strip()
        if not declaration or declaration[0] in "#;":
            continue
        key, separator, raw = declaration.partition("=")
        named = bool(separator) and ENVIRONMENT_NAME.fullmatch(key) is not None
        if not named or raw[:1].isspace() or not is_one_shell_word(raw):
            # Text outside a well-formed name can be part of a secret, so only a name is printed.
            subject = f"{key}, line {number}" if named else f"line {number}"
            raise RuntimeError(f"{path} sets {subject} in a form that systemd and bash do not read alike")
        values[key] = raw
    return values


def is_one_shell_word(raw):
    try:
        return len(shlex.split(raw)) <= 1
    except ValueError:
        return False


def environment_file_value(path, values, name):
    """Return the value of `name` that systemd and bash both read from the file, which only a plain form guarantees."""
    raw = values[name]
    (value,) = shlex.split(raw) or ("",)
    plain_double_quoted = raw == f'"{value}"' and not SHELL_EXPANSION.search(value)
    if not value or (shlex.quote(value) != raw and not plain_double_quoted):
        raise RuntimeError(f"{path} sets {name} in a form whose systemd and bash readings can differ")
    return value


def checkout_env_settings(path, names):
    """Return the values of `names` that the application loads from the checkout's .env file, when it sets them.

    The application reads the file with python-dotenv, so this does too. Raises RuntimeError when that reading depends
    on the environment of the process, which differs between this script and the units, or cannot be made.
    """
    if not path.is_file():
        return {}
    try:
        from dotenv import dotenv_values
        from dotenv.parser import parse_stream
    except ImportError as error:
        raise RuntimeError(
            f"reading {path} needs python-dotenv; run this script with the application's Python"
        ) from error
    with path.open() as stream:
        unparsed = [binding.original.line for binding in parse_stream(stream) if binding.error]
    if unparsed:
        raise RuntimeError(f"python-dotenv skips lines {unparsed} of {path}")
    literal = dotenv_values(path, interpolate=False)
    interpolated = dotenv_values(path)
    settings = {}
    for name in names:
        if literal.get(name) is None:
            continue
        if not literal[name] or literal[name] != interpolated[name]:
            raise RuntimeError(f"{path} sets {name} to a value that is empty or depends on other variables")
        settings[name] = literal[name]
    return settings


def running_broker_url(values, app_env, app_dotenv):
    """Return the broker that the workers of an installed server read today.

    The units read app.env, and the application loads the checkout's .env under it. Before the broker had a database
    of its own, an unset CELERY_BROKER_URL meant the cache's Redis database.
    """
    unreadable = f"set CELERY_BROKER_URL in {app_env} to the broker the workers use, then run {UPDATER} again"
    names = ("CELERY_BROKER_URL", "REDIS_LOCATION")
    try:
        checkout_settings = checkout_env_settings(app_dotenv, names)
        for name in names:
            if name in values:
                return environment_file_value(app_env, values, name)
            if name in checkout_settings:
                return checkout_settings[name]
    except RuntimeError as error:
        raise RuntimeError(f"{error}; {unreadable}") from error
    return DEFAULT_CACHE_URL


def new_server_broker_url(values, app_env):
    try:
        return broker_url_beside_cache(environment_file_value(app_env, values, "REDIS_LOCATION"))
    except ValueError as error:
        raise RuntimeError(str(error)) from error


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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--domain", required=True)
    parser.add_argument("--otel-enabled", choices=("true", "false"), required=True)
    parser.add_argument("--legacy-observability", type=Path)
    parser.add_argument("--legacy-local-settings", type=Path)
    parser.add_argument(
        "--mode",
        choices=(INSTALL, UPGRADE),
        required=True,
        help="install writes the environment of a new server, upgrade updates the one of a running server",
    )
    parser.add_argument("--app-dotenv", type=Path, help="the checkout's .env file, required with --mode upgrade")
    args = parser.parse_args()
    if args.mode == UPGRADE and args.app_dotenv is None:
        parser.error("--mode upgrade requires --app-dotenv")
    if args.mode == INSTALL and args.output.exists():
        raise SystemExit(f"{args.output} exists, so this server is installed; update it with {UPDATER}")

    values = parse_env(args.output)
    if args.legacy_observability:
        for key, value in parse_env(args.legacy_observability).items():
            values.setdefault(key, value)
    if args.legacy_local_settings:
        for key, value in migrate_local_settings(args.legacy_local_settings).items():
            values.setdefault(key, value)
    # The application takes the release from its checkout. A value kept in this file would name older code.
    values.pop("SENTRY_RELEASE", None)
    if args.mode == UPGRADE:
        broker_url = running_broker_url(values, args.output, args.app_dotenv)
        exported_broker_url = os.environ.get("CELERY_BROKER_URL", broker_url)
        if exported_broker_url != broker_url:
            raise RuntimeError(
                "the exported CELERY_BROKER_URL differs from the broker the workers read; "
                "move the queues as deploy/README.md describes instead"
            )
        values["CELERY_BROKER_URL"] = serialize(broker_url)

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
    values.setdefault("REDIS_LOCATION", DEFAULT_CACHE_URL)
    # The settings read an empty broker as unset and derive one; this file names that broker for the other readers.
    if values.get("CELERY_BROKER_URL", serialize("")) == serialize(""):
        values["CELERY_BROKER_URL"] = serialize(new_server_broker_url(values, args.output))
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
