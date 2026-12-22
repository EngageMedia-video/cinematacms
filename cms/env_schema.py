"""Every environment variable that CinemataCMS reads, with its type, its default and the code that reads it.

cms/settings.py takes its configuration from load_env(), which rejects a malformed value when the application
starts. deploy/render-app-env.py writes these variables into /etc/cinematacms/app.env, and
tests/test_env_schema.py holds its lists and seeded defaults equal to the ones declared here.

The module uses only the standard library, so the host's python3 can load it before Django is installed.
"""

from __future__ import annotations

import copy
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

# How app.env spells None for a nullable setting.
NONE_VALUE = "__none__"

# Who reads a variable: cms/settings.py, or only the deploy scripts and the systemd units.
SETTINGS = "settings"
DEPLOY = "deploy"


class EnvError(ValueError):
    """The environment holds values that their declared types reject. The message names them, never the values."""


class Expected(ValueError):
    """What a parser expected. load_env repeats only this text, so it must never hold the raw value."""


@dataclass(frozen=True)
class Kind:
    """How to read a raw value. parse raises Expected with what it expected."""

    parse: Callable[[str], Any]
    # An empty value reads as the default, as for KEY= in a .env file.
    blank_is_default: bool = False


@dataclass(frozen=True)
class SameAs:
    """A default that is the value of a variable declared earlier."""

    name: str


@dataclass(frozen=True)
class Var:
    name: str
    kind: Kind
    default: Any = None
    nullable: bool = False
    # deploy/render-app-env.py copies it from the deploy environment and from a legacy local_settings.py.
    rendered: bool = False
    reader: str = SETTINGS
    # A malformed value reads as the default instead of stopping boot. Only trace sampling ratios do this:
    # a typo in one must not take the site down (tests.test_deploy_scripts pins it).
    malformed_is_default: bool = False


_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})


def parse_bool(raw: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in _TRUE:
        return True
    if normalized in _FALSE:
        return False
    raise Expected("a boolean: true, false, 1, 0, yes, no, on or off")


def parse_int(raw: str) -> int:
    try:
        return int(raw.strip())
    except ValueError:
        raise Expected("an integer") from None


def parse_positive_int(raw: str) -> int:
    value = parse_int(raw)
    if value < 1:
        raise Expected("a positive integer")
    return value


def parse_float(raw: str) -> float:
    try:
        return float(raw.strip())
    except ValueError:
        raise Expected("a number") from None


def parse_csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _parse_text(raw: str) -> str:
    return raw


def _parse_stripped(raw: str) -> str:
    return raw.strip()


def _one_of(*options: str) -> Callable[[str], str]:
    by_lowercase = {option.lower(): option for option in options}

    def parse(raw: str) -> str:
        try:
            return by_lowercase[raw.strip().lower()]
        except KeyError:
            raise Expected("one of " + ", ".join(options)) from None

    return parse


def _url(*schemes: str, blank: bool = False, host_optional: bool = False) -> Callable[[str], str]:
    """Read a URL with one of schemes, or with any scheme when none is named.

    blank reads an empty or whitespace-only value as "". host_optional accepts a URL with nothing after the scheme.
    """
    expected = "a URL with the scheme " + " or ".join(schemes) if schemes else "a URL"

    def parse(raw: str) -> str:
        if blank and not raw.strip():
            return ""
        try:
            parts = urlsplit(raw)
        except ValueError:
            # urlsplit quotes the network location, password included, in its message.
            raise Expected(expected) from None
        has_scheme = parts.scheme in schemes if schemes else bool(parts.scheme) and "://" in raw
        if not has_scheme or not (host_optional or parts.netloc or parts.path.strip("/")):
            raise Expected(expected)
        return raw

    return parse


_web_url = _url("http", "https")


def parse_frontend_host(raw: str) -> str:
    """Read a site URL; a bare host name means https."""
    return _web_url(raw if "://" in raw else f"https://{raw}")


TEXT = Kind(_parse_text)
STRIPPED = Kind(_parse_stripped)
BOOL = Kind(parse_bool, blank_is_default=True)
INT = Kind(parse_int, blank_is_default=True)
POSITIVE_INT = Kind(parse_positive_int)
FLOAT = Kind(parse_float, blank_is_default=True)
CSV = Kind(parse_csv)
# Only the trace exporter's endpoint has this kind. Empty reads as the default, so KEY= does not stop boot.
WEB_URL = Kind(_web_url, blank_is_default=True)
OPTIONAL_WEB_URL = Kind(_url("http", "https", blank=True))
REDIS_URL = Kind(_url("redis", "rediss", "unix"))
# Celery takes any transport Kombu knows, so only the shape of the URL is checked. Kombu fills in the host of
# memory:// or amqp://.
BROKER_URL = Kind(_url(host_optional=True))
FRONTEND_HOST = Kind(parse_frontend_host)
SAMESITE = Kind(_one_of("Lax", "Strict", "None"))
EMAIL_VERIFICATION = Kind(_one_of("mandatory", "optional", "none"))

_SMTP_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
CSP_DIRECTIVES = (
    "script-src",
    "style-src",
    "img-src",
    "font-src",
    "media-src",
    "connect-src",
    "frame-src",
    "worker-src",
)


def csp_variable(directive: str) -> str:
    return f"CSP_{directive.upper().replace('-', '_')}"


VARS: tuple[Var, ...] = (
    # Site
    Var("PORTAL_NAME", TEXT, "EngageMedia Video", rendered=True),
    Var("PORTAL_LOGO_DESKTOP", TEXT, "images/placeholder-logo-desktop.svg"),
    Var("PORTAL_LOGO_MOBILE", TEXT, "images/placeholder-logo-mobile.svg"),
    Var("FRONTEND_HOST", FRONTEND_HOST, "https://cinemata.org", rendered=True),
    Var("ALLOWED_HOSTS", CSV, ["127.0.0.1", "localhost"], rendered=True),
    Var("DEBUG", BOOL, False, rendered=True),
    Var("LOCAL_INSTALL", BOOL, False, rendered=True),
    Var("SECRET_KEY", TEXT, "", rendered=True),
    Var("SITE_ID", INT, 1, rendered=True),
    Var("DJANGO_ADMIN_URL", TEXT, "admin/", rendered=True),
    Var("VITE_DEV_MODE", BOOL, False),
    Var("ENABLE_DEBUG_TOOLBAR", BOOL, False),
    Var("TRUSTED_PROXIES", CSV, ["127.0.0.1", "::1"]),
    Var("HEALTH_READY_TOKEN", TEXT, "", rendered=True),
    # Cross-origin requests and cookies
    Var("CORS_ALLOW_ALL_ORIGINS", BOOL, SameAs("DEBUG"), rendered=True),
    Var("CORS_ALLOWED_ORIGINS", CSV, [], rendered=True),
    Var("SESSION_COOKIE_AGE", INT, 28800, rendered=True),
    Var("SESSION_COOKIE_DOMAIN", TEXT, None, nullable=True, rendered=True),
    Var("SESSION_COOKIE_NAME", TEXT, "sessionid", rendered=True),
    Var("SESSION_COOKIE_SAMESITE", SAMESITE, "Lax", nullable=True, rendered=True),
    Var("SESSION_COOKIE_SECURE", BOOL, False, nullable=True, rendered=True),
    Var("CSRF_COOKIE_DOMAIN", TEXT, None, nullable=True, rendered=True),
    Var("CSRF_COOKIE_SAMESITE", SAMESITE, "Lax", nullable=True, rendered=True),
    Var("CSRF_COOKIE_SECURE", BOOL, False, nullable=True, rendered=True),
    Var("CSRF_TRUSTED_ORIGINS", CSV, [], nullable=True, rendered=True),
    # Transport security
    Var("SECURE_CONTENT_TYPE_NOSNIFF", BOOL, True, rendered=True),
    Var("SECURE_HSTS_INCLUDE_SUBDOMAINS", BOOL, False, rendered=True),
    Var("SECURE_HSTS_PRELOAD", BOOL, False, rendered=True),
    Var("SECURE_HSTS_SECONDS", INT, 0, rendered=True),
    Var("SECURE_REDIRECT_EXEMPT", CSV, [], rendered=True),
    Var("SECURE_SSL_REDIRECT", BOOL, False, rendered=True),
    Var("CSP_REPORT_ONLY", BOOL, True),
    Var("CSP_REPORT_URI", TEXT, ""),
    *(Var(csp_variable(directive), CSV, []) for directive in CSP_DIRECTIVES),
    Var("UPLOAD_HOST", TEXT, SameAs("FRONTEND_HOST")),
    # Database, cache and task queue
    Var("DATABASE_NAME", TEXT, "mediacms"),
    Var("DATABASE_HOST", TEXT, "127.0.0.1"),
    Var("DATABASE_PORT", TEXT, "5432"),
    Var("DATABASE_USER", TEXT, "mediacms"),
    Var("DATABASE_PASSWORD", TEXT, "mediacms"),
    Var("REDIS_LOCATION", REDIS_URL, "redis://127.0.0.1:6379/1", rendered=True),
    Var("CELERY_BROKER_URL", BROKER_URL, SameAs("REDIS_LOCATION"), rendered=True),
    Var("CELERY_RESULT_BACKEND", TEXT, SameAs("CELERY_BROKER_URL"), rendered=True),
    # Accounts
    Var("ACCOUNT_EMAIL_VERIFICATION", EMAIL_VERIFICATION, "mandatory", rendered=True),
    Var("MFA_REQUIRED_ROLES", CSV, ["superuser", "manager", "curator"], rendered=True),
    Var("SOCIAL_MEDIA_LINKS_MAX", INT, 5),
    Var("RECAPTCHA_PRIVATE_KEY", TEXT, "", rendered=True),
    Var("RECAPTCHA_PUBLIC_KEY", TEXT, "", rendered=True),
    # Email
    Var("DEFAULT_FROM_EMAIL", TEXT, "info@mediacms.io", rendered=True),
    Var("SERVER_EMAIL", TEXT, SameAs("DEFAULT_FROM_EMAIL"), rendered=True),
    Var("EMAIL_TRANSPORT_BACKEND", TEXT, _SMTP_BACKEND, rendered=True),
    Var("EMAIL_HOST", TEXT, "mediacms.io", rendered=True),
    Var("EMAIL_PORT", INT, 587, rendered=True),
    Var("EMAIL_HOST_USER", TEXT, "info@mediacms.io", rendered=True),
    Var("EMAIL_HOST_PASSWORD", TEXT, "", rendered=True),
    Var("EMAIL_USE_TLS", BOOL, True, rendered=True),
    Var("ADMIN_EMAIL_LIST", CSV, ["info@mediacms.io"], rendered=True),
    Var("EMAIL_RECIPIENT_HMAC_VERSION", TEXT, "v1"),
    Var("EMAIL_RECIPIENT_HMAC_KEY", TEXT, "", rendered=True),
    Var("EMAIL_RECIPIENT_HMAC_PREVIOUS_KEY", TEXT, ""),
    Var("EMAIL_RECIPIENT_HMAC_PREVIOUS_VERSION", TEXT, "previous"),
    # Media
    Var("MEDIA_ACTION_IP_HMAC_KEY", TEXT, "", rendered=True),
    Var("USE_X_ACCEL_REDIRECT", BOOL, True, rendered=True),
    Var("UPLOAD_MAX_SIZE", INT, 800 * 1024 * 1000 * 5, rendered=True),
    Var("UPLOAD_MAX_FILES_NUMBER", INT, 100, rendered=True),
    # cms/settings.py reads MP4HLS_COMMAND with os.getenv, where the installer test finds the default it installs.
    Var("MP4HLS_COMMAND", TEXT, "/opt/bento4/bin/mp4hls", rendered=True),
    Var("WHISPER_MODEL_SIZE", STRIPPED, "base"),
    # Unset, cms/settings_utils.get_whisper_cpp_paths finds them from WHISPER_MODEL_SIZE.
    Var("WHISPER_CPP_DIR", TEXT, None, rendered=True),
    Var("WHISPER_CPP_COMMAND", TEXT, None, rendered=True),
    Var("WHISPER_CPP_MODEL", TEXT, None, rendered=True),
    # Maintenance mode. Unset MAINTENANCE_MODE leaves the state to django-maintenance-mode's state file.
    Var("MAINTENANCE_MODE", BOOL, None, nullable=True, rendered=True),
    Var("MAINTENANCE_MODE_TEMPLATE", TEXT, "503.html", rendered=True),
    Var("MAINTENANCE_MODE_IGNORE_SUPERUSER", BOOL, True, rendered=True),
    Var("MAINTENANCE_MODE_IGNORE_STAFF", BOOL, True, rendered=True),
    Var("MAINTENANCE_MODE_IGNORE_ADMIN_SITE", BOOL, True, rendered=True),
    Var("MAINTENANCE_MODE_RETRY_AFTER", INT, 3600, rendered=True),
    Var(
        "MAINTENANCE_MODE_IGNORE_URLS",
        CSV,
        [
            r"^/static/.*$",
            r"^/media/.*$",
            r"^/favicon\.ico$",
            r"^/robots\.txt$",
            r"^/apple-touch-icon.*\.png$",
            r"^/manifest\.json$",
            r"^/browserconfig\.xml$",
        ],
        rendered=True,
    ),
    # Tracing, metrics and error tracking
    Var("OTEL_ENABLED", BOOL, False),
    Var("OTEL_SERVICE_NAME", TEXT, "cinematacms"),
    Var("OTEL_SERVICE_NAMESPACE", TEXT, "CinemataCMS"),
    Var("OTEL_SERVICE_ROLE", TEXT, "web"),
    Var("OTEL_ENVIRONMENT", TEXT, "development"),
    Var("OTEL_INSTANCE_ID", TEXT, "unknown"),
    Var("OTEL_EXPORTER_OTLP_ENDPOINT", WEB_URL, "http://127.0.0.1:4318/v1/traces"),
    Var("OTEL_EXPORTER_OTLP_HEADERS", TEXT, ""),
    Var("OTEL_TRACES_SAMPLER_ARG", FLOAT, 1.0, malformed_is_default=True),
    Var("OTEL_PRIORITY_TRACES_SAMPLER_ARG", FLOAT, 1.0, malformed_is_default=True),
    Var("TELEMETRY_WORKER_ID", TEXT, ""),
    Var("TELEMETRY_WORKER_HMAC_KEY", TEXT, ""),
    Var("SENTRY_DSN", OPTIONAL_WEB_URL, "", rendered=True),
    Var("SENTRY_ENVIRONMENT", TEXT, SameAs("OTEL_ENVIRONMENT"), rendered=True),
    Var("SENTRY_SAMPLE_RATE", FLOAT, 1.0, rendered=True),
    Var("ERROR_TRACKING_DIAGNOSTICS_ENABLED", BOOL, False, rendered=True),
    Var("ERROR_TRACKING_DIAGNOSTICS_TOKEN", TEXT, "", rendered=True),
    Var("ERROR_TRACKING_DIAGNOSTICS_RATE_LIMIT", INT, 50, rendered=True),
    Var("ERROR_TRACKING_DIAGNOSTICS_RATE_WINDOW_SECONDS", INT, 3600, rendered=True),
    Var("OBSERVABILITY_REFERENCE_HMAC_VERSION", TEXT, "v1"),
    Var("OBSERVABILITY_REFERENCE_HMAC_KEY", TEXT, "", rendered=True),
    Var("OBSERVABILITY_REFERENCE_LOOKUP_TOKEN", TEXT, "", rendered=True),
    Var("OBSERVABILITY_REFERENCE_ALLOWED_IPS", CSV, ["127.0.0.1", "::1"], rendered=True),
    Var("OBSERVABILITY_REFERENCE_RATE_LIMIT", INT, 30, rendered=True),
    Var("OBSERVABILITY_REFERENCE_RATE_WINDOW_SECONDS", INT, 60, rendered=True),
    Var("OBSERVABILITY_REFERENCE_MAX_BODY_BYTES", INT, 1024, rendered=True),
    Var("OBSERVABILITY_SLOW_REQUEST_SECONDS", FLOAT, 2.0),
    Var("OBSERVABILITY_SLOW_QUERY_SECONDS", FLOAT, 1.0),
    Var("OBSERVABILITY_SLOW_CACHE_SECONDS", FLOAT, 0.1),
    # Visitor analytics
    Var("ANALYTICS_ENABLED", BOOL, False),
    Var("ANALYTICS_URL", OPTIONAL_WEB_URL, ""),
    Var("ANALYTICS_WEBSITE_ID", TEXT, ""),
    Var("ANALYTICS_API_KEY", TEXT, ""),
    Var("ANALYTICS_IDENTIFY_SIGNED_IN_VISITORS", BOOL, False),
    # Process counts that deploy/gunicorn.conf.py and the Celery units read; unset keeps the unit's own count.
    Var("CINEMATA_WEB_WORKERS", POSITIVE_INT, reader=DEPLOY),
    Var("CINEMATA_CELERY_LONG_CONCURRENCY", POSITIVE_INT, reader=DEPLOY),
    Var("CINEMATA_CELERY_SHORT_CONCURRENCY", POSITIVE_INT, reader=DEPLOY),
    Var("CINEMATA_CELERY_EMAIL_CONCURRENCY", POSITIVE_INT, reader=DEPLOY),
    Var("CINEMATA_CELERY_WHISPER_CONCURRENCY", POSITIVE_INT, reader=DEPLOY),
    # The installer's names for PORTAL_NAME and FRONTEND_HOST; deploy/render-app-env.py renders them under those.
    Var("CINEMATACMS_APP_PORTAL_NAME", TEXT, reader=DEPLOY),
    Var("CINEMATACMS_APP_FRONTEND_HOST", FRONTEND_HOST, reader=DEPLOY),
)

SCHEMA: dict[str, Var] = {var.name: var for var in VARS}


class Env:
    """The parsed environment. It records the names that were read, so a test can tell which ones are consumed."""

    def __init__(self, values: dict[str, Any], present: set[str]):
        self._values = values
        self._present = present
        self.read: set[str] = set()

    def __getitem__(self, name: str) -> Any:
        self.read.add(name)
        return self._values[name]

    def get(self, name: str, fallback: Any) -> Any:
        """Return the variable's value when the environment sets it, and fallback when it does not."""
        self.read.add(name)
        return self._values[name] if name in self._present else fallback


def _default(var: Var, values: Mapping[str, Any]) -> Any:
    if isinstance(var.default, SameAs):
        return values.get(var.default.name)
    return copy.deepcopy(var.default)


def load_env(environ: Mapping[str, str] | None = None) -> Env:
    """Parse every declared variable, and raise EnvError naming each one whose value its type rejects."""
    source = os.environ if environ is None else environ
    values: dict[str, Any] = {}
    present: set[str] = set()
    errors: list[str] = []
    for var in VARS:
        raw = source.get(var.name)
        if raw is None or (var.kind.blank_is_default and not raw.strip()):
            values[var.name] = _default(var, values)
            continue
        present.add(var.name)
        if var.nullable and raw.strip().lower() == NONE_VALUE:
            values[var.name] = None
            continue
        try:
            values[var.name] = var.kind.parse(raw)
        except Exception as error:
            # Any other exception may quote the raw value, so only an Expected reaches the message.
            expected = str(error) if isinstance(error, Expected) else "a value of its declared type"
            if var.malformed_is_default:
                values[var.name] = _default(var, values)
            else:
                errors.append(f"{var.name} must be {expected}")
    if errors:
        raise EnvError("invalid environment: " + "; ".join(errors))
    return Env(values, present)
