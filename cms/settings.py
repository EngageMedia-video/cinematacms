import os
from datetime import timedelta
from urllib.parse import urlsplit, urlunsplit

from celery.schedules import crontab
from corsheaders.defaults import default_headers
from django.core.exceptions import ImproperlyConfigured

from .csp import build_policy, frame_ancestors_only
from .runtime_config import (
    env_bool,
    env_csv,
    env_float,
    env_int,
    env_optional_bool,
    env_optional_csv,
    env_optional_str,
)
from .settings_utils import get_whisper_cpp_paths

# PORTAL SETTINGS
PORTAL_NAME = os.getenv("PORTAL_NAME", "EngageMedia Video")
# The site logo, as paths under the static directories; empty shows none (docs/customization/site-branding.md).
# The topbar shows the desktop file from the sm breakpoint and the mobile one below it. Profile share cards draw the
# desktop file.
PORTAL_LOGO_DESKTOP = os.getenv("PORTAL_LOGO_DESKTOP", "images/placeholder-logo-desktop.svg")
PORTAL_LOGO_MOBILE = os.getenv("PORTAL_LOGO_MOBILE", "images/placeholder-logo-mobile.svg")
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Europe/London"
ALLOWED_HOSTS = env_csv("ALLOWED_HOSTS", ["127.0.0.1", "localhost"])
DEBUG = env_bool("DEBUG", False)
# Every origin may make cross-origin requests only in development. A server lists its origins in
# CORS_ALLOWED_ORIGINS, and cms/checks.py fails `manage.py check --deploy` while this stays on without DEBUG.
CORS_ORIGIN_ALLOW_ALL = env_bool("CORS_ALLOW_ALL_ORIGINS", DEBUG)
CORS_ALLOWED_ORIGINS = env_csv("CORS_ALLOWED_ORIGINS", [])
CORS_ALLOW_HEADERS = default_headers + (
    "x-requested-with",  # Add X-Requested-With
    "if-modified-since",  # Add If-Modified-Since
    "cache-control",  # Add Cache-Control
    "content-type",  # Add Content-Type (important for application/json etc.)
    "range",  # Add Range
    "x-upload-id",  # the browser's per-upload id, logged by nginx and the app
    "dnt",  # Generally not needed as DNT is safelisted
    "user-agent",  # Generally not needed as User-Agent is safelisted
)
# crucial for exposing response headers to frontend JavaScript
CORS_EXPOSE_HEADERS = [
    "Content-Length",
    "Content-Range",
    "Accept-Ranges",
]


INTERNAL_IPS = ["127.0.0.1", "0.0.0.0"]
FRONTEND_HOST = os.getenv("FRONTEND_HOST", "https://cinemata.org")
if "://" not in FRONTEND_HOST:
    FRONTEND_HOST = f"https://{FRONTEND_HOST}"
SSL_FRONTEND_HOST = urlunsplit(urlsplit(FRONTEND_HOST)._replace(scheme="https"))
SECRET_KEY = os.getenv("SECRET_KEY", "")
LOCAL_INSTALL = env_bool("LOCAL_INSTALL", False)
if not SECRET_KEY and os.getenv("DJANGO_SETTINGS_MODULE") != "cms.ci_settings":
    raise ImproperlyConfigured("SECRET_KEY must be set in the runtime environment")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

AUTHENTICATION_BACKENDS = (
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.mfa",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django_vite",
    "django.contrib.staticfiles",
    "django.contrib.sites",
    "django.contrib.sitemaps",
    "django.contrib.postgres",
    "django_prometheus",
    "rest_framework",
    "rest_framework.authtoken",
    "drf_spectacular",
    "imagekit",
    "files.apps.FilesConfig",
    "users.apps.UsersConfig",
    "actions.apps.ActionsConfig",
    "notifications.apps.NotificationsConfig",
    "email_delivery.apps.EmailDeliveryConfig",
    "events.apps.EventsConfig",
    "mptt",
    "crispy_forms",
    "crispy_forms_bootstrap2",
    "uploader.apps.UploaderConfig",
    "tinymce",
    "django_recaptcha",
    "corsheaders",
    "maintenance_mode",
    "waffle",
]

MIDDLEWARE = [
    "cms.authentication_telemetry.AuthenticationDependencyMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "csp.middleware.CSPMiddleware",
    "cms.csp.NonceCacheControlMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "cms.middleware.SessionRefreshMiddleware",
    "cms.observability_middleware.ObservabilityActorMiddleware",
    "cms.observability_middleware.ObservabilityMetricsMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "cms.analytics.AccountPageAnalyticsMiddleware",
    "users.middleware.AdminMFAMiddleware",
    "cms.middleware.MaintenanceTimingMiddleware",  # Track maintenance mode timing
    "maintenance_mode.middleware.MaintenanceModeMiddleware",
    "waffle.middleware.WaffleMiddleware",
]
CSRF_FAILURE_VIEW = "cms.authentication_telemetry.csrf_failure"

ROOT_URLCONF = "cms.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": ["templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.template.context_processors.media",
                "django.contrib.messages.context_processors.messages",
                "files.context_processors.stuff",
                "cms.context_processors.ui_settings",
                "maintenance_mode.context_processors.maintenance_mode",
            ],
        },
    },
]

WSGI_APPLICATION = "cms.wsgi.application"

AUTH_PASSWORD_VALIDATORS = [
    {
        # Checks the similarity between the password and a set of attributes of the user.
        "NAME": "users.password_validators.CustomUserAttributeSimilarityValidator",
        "OPTIONS": {
            "user_attributes": ("username", "email", "first_name", "last_name"),
            "max_similarity": 0.7,
        },
    },
    {
        # Checks whether the password meets a minimum length.
        "NAME": "users.password_validators.CustomMinimumLengthValidator",
        "OPTIONS": {
            "min_length": 14,
        },
    },
    {
        # Checks whether the password occurs in a list of common passwords
        "NAME": "users.password_validators.CustomCommonPasswordValidator",
    },
    {
        # Checks whether the password 'isnt entirely numeric
        "NAME": "users.password_validators.CustomNumericPasswordValidator",
    },
]


FILE_UPLOAD_HANDLERS = [
    "django.core.files.uploadhandler.TemporaryFileUploadHandler",
]

LOGS_DIR = os.path.join(BASE_DIR, "logs")

OTEL_ENABLED = env_bool("OTEL_ENABLED", False)
OTEL_SERVICE_NAME = os.getenv("OTEL_SERVICE_NAME", "cinematacms")
OTEL_SERVICE_NAMESPACE = os.getenv("OTEL_SERVICE_NAMESPACE", "CinemataCMS")
OTEL_SERVICE_ROLE = os.getenv("OTEL_SERVICE_ROLE", "web")
OTEL_ENVIRONMENT = os.getenv("OTEL_ENVIRONMENT", "development")
OTEL_INSTANCE_ID = os.getenv("OTEL_INSTANCE_ID", "unknown")
TELEMETRY_WORKER_ID = os.getenv("TELEMETRY_WORKER_ID", "")
TELEMETRY_WORKER_HMAC_KEY = os.getenv("TELEMETRY_WORKER_HMAC_KEY", "")
OTEL_EXPORTER_OTLP_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318/v1/traces")
OTEL_EXPORTER_OTLP_HEADERS = os.getenv("OTEL_EXPORTER_OTLP_HEADERS", "")
OTEL_TRACES_SAMPLER_ARG = env_float("OTEL_TRACES_SAMPLER_ARG", 1.0)
OTEL_PRIORITY_TRACES_SAMPLER_ARG = env_float("OTEL_PRIORITY_TRACES_SAMPLER_ARG", 1.0)
SENTRY_DSN = os.getenv("SENTRY_DSN", "")
ANALYTICS_ENABLED = env_bool("ANALYTICS_ENABLED", False)
ANALYTICS_URL = os.getenv("ANALYTICS_URL", "").rstrip("/")
ANALYTICS_WEBSITE_ID = os.getenv("ANALYTICS_WEBSITE_ID", "")
ANALYTICS_API_KEY = os.getenv("ANALYTICS_API_KEY", "")
ANALYTICS_IDENTIFY_SIGNED_IN_VISITORS = env_bool("ANALYTICS_IDENTIFY_SIGNED_IN_VISITORS", False)
SENTRY_ENVIRONMENT = os.getenv("SENTRY_ENVIRONMENT", OTEL_ENVIRONMENT)
SENTRY_SAMPLE_RATE = env_float("SENTRY_SAMPLE_RATE", 1.0)
ERROR_TRACKING_DIAGNOSTICS_ENABLED = env_bool("ERROR_TRACKING_DIAGNOSTICS_ENABLED", False)
ERROR_TRACKING_DIAGNOSTICS_TOKEN = os.getenv("ERROR_TRACKING_DIAGNOSTICS_TOKEN", "")
ERROR_TRACKING_DIAGNOSTICS_RATE_LIMIT = env_int("ERROR_TRACKING_DIAGNOSTICS_RATE_LIMIT", 50)
ERROR_TRACKING_DIAGNOSTICS_RATE_WINDOW_SECONDS = env_int("ERROR_TRACKING_DIAGNOSTICS_RATE_WINDOW_SECONDS", 3600)
OBSERVABILITY_CELERY_QUEUES = ["long_tasks", "short_tasks", "whisper_tasks", "email_tasks"]
EMAIL_RECIPIENT_HMAC_VERSION = os.getenv("EMAIL_RECIPIENT_HMAC_VERSION", "v1")
EMAIL_RECIPIENT_HMAC_KEY = os.getenv("EMAIL_RECIPIENT_HMAC_KEY", "")
EMAIL_RECIPIENT_HMAC_PREVIOUS_KEY = os.getenv("EMAIL_RECIPIENT_HMAC_PREVIOUS_KEY", "")
EMAIL_RECIPIENT_HMAC_PREVIOUS_VERSION = os.getenv("EMAIL_RECIPIENT_HMAC_PREVIOUS_VERSION", "previous")
OBSERVABILITY_REFERENCE_HMAC_VERSION = os.getenv("OBSERVABILITY_REFERENCE_HMAC_VERSION", "v1")
OBSERVABILITY_REFERENCE_HMAC_KEY = os.getenv("OBSERVABILITY_REFERENCE_HMAC_KEY", "")
OBSERVABILITY_REFERENCE_LOOKUP_TOKEN = os.getenv("OBSERVABILITY_REFERENCE_LOOKUP_TOKEN", "")
OBSERVABILITY_REFERENCE_ALLOWED_IPS = env_csv("OBSERVABILITY_REFERENCE_ALLOWED_IPS", ["127.0.0.1", "::1"])
OBSERVABILITY_REFERENCE_RATE_LIMIT = env_int("OBSERVABILITY_REFERENCE_RATE_LIMIT", 30)
OBSERVABILITY_REFERENCE_RATE_WINDOW_SECONDS = env_int("OBSERVABILITY_REFERENCE_RATE_WINDOW_SECONDS", 60)
OBSERVABILITY_REFERENCE_MAX_BODY_BYTES = env_int("OBSERVABILITY_REFERENCE_MAX_BODY_BYTES", 1024)
OBSERVABILITY_SLOW_REQUEST_SECONDS = env_float("OBSERVABILITY_SLOW_REQUEST_SECONDS", 2.0)
OBSERVABILITY_SLOW_QUERY_SECONDS = env_float("OBSERVABILITY_SLOW_QUERY_SECONDS", 1.0)
OBSERVABILITY_SLOW_CACHE_SECONDS = env_float("OBSERVABILITY_SLOW_CACHE_SECONDS", 0.1)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "otel_trace": {
            "()": "cms.observability.OpenTelemetryLogFilter",
        },
    },
    "formatters": {
        "json": {
            "()": "pythonjsonlogger.json.JsonFormatter",
            "format": "%(asctime)s %(name)s %(levelname)s %(message)s %(trace_id)s %(span_id)s %(actor_ref)s %(media_ref)s",
            "rename_fields": {
                "asctime": "timestamp",
                "levelname": "level",
            },
            "static_fields": {
                "service": "cinematacms",
            },
        },
        "plain": {
            "format": "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        },
    },
    "handlers": {
        "json_file": {
            "level": "INFO",
            "class": "logging.handlers.WatchedFileHandler",
            "filename": os.path.join(LOGS_DIR, "app.json.log"),
            "formatter": "json",
            "filters": ["otel_trace"],
        },
        "legacy_file": {
            "level": "INFO",
            "class": "logging.handlers.WatchedFileHandler",
            "filename": os.path.join(LOGS_DIR, "debug.log"),
            "formatter": "plain",
            "filters": ["otel_trace"],
        },
    },
    # Every logger below propagates to the root logger, which owns the sole
    # json_file handler. Naming json_file here as well would write each record
    # to app.json.log twice.
    "loggers": {
        "files": {"handlers": ["legacy_file"], "level": "INFO"},
        "users": {"handlers": ["legacy_file"], "level": "INFO"},
        "uploader": {"handlers": ["legacy_file"], "level": "INFO"},
        "actions": {"handlers": ["legacy_file"], "level": "INFO"},
        "celery": {"handlers": [], "level": "WARNING"},
        "django": {
            "handlers": ["legacy_file"],
            "level": "INFO",
            "propagate": True,
        },
    },
    "root": {
        "handlers": ["json_file"],
        "level": "INFO",
    },
}

CELERY_WORKER_HIJACK_ROOT_LOGGER = False
CELERY_WORKER_LOG_FORMAT = "%(message)s"
CELERY_WORKER_TASK_LOG_FORMAT = "%(message)s"

DATABASES = {
    "default": {
        "ENGINE": "cms.db_backend.postgresql",
        "NAME": os.getenv("DATABASE_NAME", "mediacms"),
        "HOST": os.getenv("DATABASE_HOST", "127.0.0.1"),
        "PORT": os.getenv("DATABASE_PORT", "5432"),
        "USER": os.getenv("DATABASE_USER", "mediacms"),
        "PASSWORD": os.getenv("DATABASE_PASSWORD", "mediacms"),
        "TEST": {
            "MIRROR": "default",  # mirror - default enables you to work on the database's copy
            "MIGRATE": False,
        },
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.AutoField"


REDIS_LOCATION = os.getenv("REDIS_LOCATION", "redis://127.0.0.1:6379/1")
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": REDIS_LOCATION,
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
        },
    }
}

# The WebSocket process (cms/asgi.py) shares messages between its connections
# through the Redis that already holds the cache.
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_LOCATION]},
    }
}

SESSION_ENGINE = "django.contrib.sessions.backends.cache"
SESSION_CACHE_ALIAS = "default"
USE_I18N = True
USE_TZ = True
SITE_ID = env_int("SITE_ID", 1)

# Security improvements
# Seconds without a request that end a signed-in session; 8 hours by default.
SESSION_COOKIE_AGE = env_int("SESSION_COOKIE_AGE", 28800)
CSRF_COOKIE_AGE = None  # Make CSRF token session-based
SESSION_COOKIE_DOMAIN = env_optional_str("SESSION_COOKIE_DOMAIN")
SESSION_COOKIE_NAME = os.getenv("SESSION_COOKIE_NAME", "sessionid")
SESSION_COOKIE_SAMESITE = env_optional_str("SESSION_COOKIE_SAMESITE", "Lax")
SESSION_COOKIE_SECURE = env_optional_bool("SESSION_COOKIE_SECURE", False)
CSRF_COOKIE_DOMAIN = env_optional_str("CSRF_COOKIE_DOMAIN")
CSRF_COOKIE_SAMESITE = env_optional_str("CSRF_COOKIE_SAMESITE", "Lax")
CSRF_COOKIE_SECURE = env_optional_bool("CSRF_COOKIE_SECURE", False)
CSRF_TRUSTED_ORIGINS = env_optional_csv("CSRF_TRUSTED_ORIGINS", []) or []

STATIC_URL = "/static/"  #  where js/css files are stored on the filesystem
MEDIA_ROOT = BASE_DIR + "/media_files/"  #  where uploaded + encoded media are stored
MEDIA_URL = "/media/"  #  URL where static files are served from the server

# Collection destination (where collectstatic puts final files)
STATIC_ROOT = os.path.join(BASE_DIR, "static_collected")

# Source directories (where Django finds files to collect)
STATICFILES_DIRS = [
    # Frontend build output has priority (includes css/, js/, images/, etc.)
    os.path.join(BASE_DIR, "frontend", "build", "production", "static"),
    # Additional static files directory (admin, lib, etc.)
    os.path.join(BASE_DIR, "static"),
]

# Static files storage without post-processing
# Vite handles content hashing (adds [hash] to filenames), so Django doesn't
# need ManifestStaticFilesStorage (which would double-hash Vite's output and
# break font URL rewriting in CSS files). Plain StaticFilesStorage is correct.
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

AUTH_USER_MODEL = "users.User"
LOGIN_REDIRECT_URL = "/"

# Django-Vite integration
# dev_mode uses a dedicated env var (NOT tied to DEBUG) to avoid breaking
# production if DEBUG=True reaches it. Requires explicit opt-in.
DJANGO_VITE = {
    "default": {
        "dev_mode": os.getenv("VITE_DEV_MODE", "").lower() in ("1", "true", "yes"),
        # Point directly at the build output — Django's collectstatic ignores
        # dot-directories by default ('.*' in StaticFilesConfig.ignore_patterns),
        # so .vite/manifest.json never gets copied to static_collected/.
        "manifest_path": os.path.join(BASE_DIR, "frontend", "build", "production", "static", ".vite", "manifest.json"),
    },
}


# CELERY STUFF
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", REDIS_LOCATION)
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)
CELERY_ACCEPT_CONTENT = ["application/json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_SOFT_TIME_LIMIT = 2 * 60 * 60
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
# Tasks sent without an explicit queue (send_task, `celery call`) must reach a queue a worker consumes.
CELERY_TASK_DEFAULT_QUEUE = "short_tasks"
CELERY_WORKER_SEND_TASK_EVENTS = True
CELERY_TASK_SEND_SENT_EVENT = True

CELERY_BEAT_SCHEDULE = {
    "record_beat_freshness": {
        "task": "record_beat_freshness",
        "schedule": timedelta(minutes=1),
    },
    "recover_stale_email_deliveries": {
        "task": "recover_stale_email_deliveries",
        "schedule": timedelta(minutes=1),
    },
    "cleanup_email_delivery_receipts": {
        "task": "cleanup_email_delivery_receipts",
        "schedule": crontab(hour="2", minute="30"),
    },
    "recover_domain_events": {
        "task": "recover_domain_events",
        "schedule": timedelta(minutes=1),
    },
    "cleanup_domain_events": {
        "task": "cleanup_domain_events",
        "schedule": crontab(hour="2", minute="45"),
    },
    # Re-encode profiles whose worker died mid-encode
    "check_running_states": {
        "task": "check_running_states",
        "schedule": crontab(minute="*/10"),
    },
    # clear expired sessions, every sunday 1.01am. By default Django has 2week expire date
    "clear_sessions": {
        "task": "clear_sessions",
        # every Sunday 1:01 AM
        "schedule": crontab(hour="1", minute="1", day_of_week="0"),
    },
    "update_listings_thumbnails": {
        "task": "update_listings_thumbnails",
        "schedule": crontab(minute="*/30"),
    },
    # Recompute the list behind /recommended and /popular before its cache entry expires
    "get_list_of_popular_media": {
        "task": "get_list_of_popular_media",
        "schedule": crontab(minute="0", hour="*/10"),
    },
    # Clean up orphaned upload files daily at 2:00 AM
    "cleanup_orphaned_uploads": {
        "task": "cleanup_orphaned_uploads",
        "schedule": crontab(hour="2", minute="0"),
    },
    # Clean up uploaded media rows whose metadata form was never submitted
    "cleanup_orphaned_draft_media": {
        "task": "cleanup_orphaned_draft_media",
        "schedule": crontab(hour="3", minute="0"),
    },
    "purge_playback_summaries": {
        "task": "purge_playback_summaries",
        "schedule": crontab(hour="3", minute="20"),
    },
    "cleanup_media_action_ips": {
        "task": "cleanup_media_action_ips",
        "schedule": crontab(minute="0"),
    },
    # Dispatch deferred encoding tasks when queue capacity is available
    "dispatch_deferred_encodings": {
        "task": "dispatch_deferred_encodings",
        "schedule": timedelta(seconds=60),
    },
    # Apply scheduled media visibility windows
    "apply_visibility_schedules": {
        "task": "apply_visibility_schedules",
        "schedule": timedelta(seconds=60),
    },
    # Merge chunk groups whose finaliser died
    "recover_stalled_chunk_groups": {
        "task": "recover_stalled_chunk_groups",
        "schedule": crontab(minute="*/30"),
    },
}


# protection agains anonymous users
# per ip address limit, for actions as like/dislike/report
TIME_TO_ACTION_ANONYMOUS = 10 * 60

# Anonymous user rate limiting to prevent spam while allowing NAT/proxy users
# Maximum views allowed from same IP per 5 seconds
# Allows classrooms/offices (30+ students) while blocking automated spam/bots
MAX_ANONYMOUS_VIEWS_PER_5SEC = 30

# django-allauth settings
ACCOUNT_SESSION_REMEMBER = True
# allauth gives this scheme to links it builds without a request, and forces it on every link when it is https.
ACCOUNT_DEFAULT_HTTP_PROTOCOL = urlsplit(FRONTEND_HOST).scheme
ACCOUNT_LOGIN_METHODS = {"username", "email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "username*", "password1*"]
ACCOUNT_EMAIL_VERIFICATION = os.getenv("ACCOUNT_EMAIL_VERIFICATION", "mandatory")
ACCOUNT_LOGIN_ON_EMAIL_CONFIRMATION = True
ACCOUNT_USERNAME_MIN_LENGTH = "4"
ACCOUNT_ADAPTER = "users.adapter.MyAccountAdapter"
ACCOUNT_SIGNUP_FORM_CLASS = "users.forms.SignupForm"
ACCOUNT_USERNAME_VALIDATORS = "users.validators.custom_username_validators"
ACCOUNT_LOGIN_ON_PASSWORD_RESET = True
ACCOUNT_EMAIL_CONFIRMATION_EXPIRE_DAYS = 1
ACCOUNT_LOGIN_BY_CODE_ENABLED = True

# MFA custom configurations here
MFA_FORMS = {
    "authenticate": "users.forms.CustomAuthenticateForm",
    "reauthenticate": "users.forms.CustomReauthenticateTOTPForm",
    "activate_totp": "users.forms.CustomActivateTOTPForm",
}
MFA_RECOVERY_CODE_COUNT = 10
MFA_RECOVERY_CODE_DIGITS = 12
MFA_TOTP_TOLERANCE = 120
MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]
MFA_TOTP_ISSUER = "Cinemata"

# registration won't be open, might also consider to remove links for register
USERS_CAN_SELF_REGISTER = True

RESTRICTED_DOMAINS_FOR_USER_REGISTRATION = ["xxx.com", "emaildomainwhatever.com"]

# The most social links a profile shows. 0 turns social links off.
# See docs/customization/profile-social-links.md.
SOCIAL_MEDIA_LINKS_MAX = max(env_int("SOCIAL_MEDIA_LINKS_MAX", 5), 0)

# valid options include 'all', 'email_verified', 'advancedUser'
CAN_ADD_MEDIA = "all"

# django rest settings
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "cms.authentication_telemetry.SessionAuthentication",
        "cms.authentication_telemetry.BasicAuthentication",
        "cms.authentication_telemetry.TokenAuthentication",
    ),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

# config/contracts/openapi.yaml is generated from these settings (make openapi-schema) and no URL serves it.
# tests/test_openapi_schema_contract.py is the drift gate, so `check --deploy` skips schema generation.
SPECTACULAR_SETTINGS = {
    "TITLE": "Cinemata API",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "ENABLE_DJANGO_DEPLOY_CHECK": False,
}


# cinematacms related
# Portal workflow options:
# 'public' - All uploads are public by default
# 'private' - All uploads are private by default (requires manual approval)
# 'unlisted' - All uploads are unlisted by default
# 'private_verified' - Regular users: private, Trusted users: unlisted (RECOMMENDED)
PORTAL_WORKFLOW = "private_verified"

TEMP_DIRECTORY = "/tmp"  # Don't use a temp directory inside BASE_DIR!!!

MEDIA_UPLOAD_DIR = "original/"
MEDIA_ENCODING_DIR = "encoded/"
THUMBNAIL_UPLOAD_DIR = os.path.join(MEDIA_UPLOAD_DIR, "thumbnails/")
SUBTITLES_UPLOAD_DIR = os.path.join(MEDIA_UPLOAD_DIR, "subtitles/")
HLS_DIR = os.path.join(MEDIA_ROOT, "hls/")

FFMPEG_COMMAND = "ffmpeg"  # this is the path
FFPROBE_COMMAND = "ffprobe"  # this is the path
# Threads each encoder process may open. Without a limit x264/x265/vp9 open one
# thread per core, so N concurrent long_tasks workers oversubscribe the host by
# N times. Budget this against the worker concurrency in deploy/celery_long.service:
# roughly cores / concurrency. Raising it trades headroom for the web application
# against encode latency, which matters most when the queue is nearly empty.
FFMPEG_ENCODER_THREADS = 2
IMAGEMAGICK_COMMAND = None  # optional path/name for ImageMagick; auto-detects convert or magick when unset
MP4HLS = "mp4hls"

# Sprite sheet generation (powers the "choose from video" thumbnail selector).
# SPRITE_NUM_SECS is the *minimum* spacing between tiles for short videos. For long
# videos the spacing is widened automatically so the total tile count never exceeds
# SPRITE_MAX_TILES — this bounds both the ffmpeg cost on the worker and the height of
# the generated JPEG (which the browser must decode). See files/sprites.py.
SPRITE_NUM_SECS = 10
SPRITE_MAX_TILES = 100

ALLOW_ANONYMOUS_ACTIONS = ["watch"]  # need be a list - only watching allowed for anonymous users
MASK_IPS_FOR_ACTIONS = True
MEDIA_ACTION_IP_HMAC_KEY = os.getenv("MEDIA_ACTION_IP_HMAC_KEY", "")
# how many seconds a process in running state without reporting progress is
# considered as stale...unfortunately v9 seems to not include time
# some times so raising this high
RUNNING_STATE_STALE = 60 * 60 * 2

# how many times an item need be reported
# to get to private state automatically
REPORTED_TIMES_THRESHOLD = 10
# how many seconds must pass before the same viewer reporting the same media
# again sends moderators another email. The report itself is always stored.
REPORT_NOTIFICATION_WINDOW_SECONDS = 60 * 60 * 24

MEDIA_IS_REVIEWED = True  # whether an admin needs to review a media file.
# By default consider this is not needed.
# If set to False, then each new media need be reviewed

# if set to True the url for original file is returned to the API.
SHOW_ORIGINAL_MEDIA = True
# Keep in mind that nginx will serve the file unless there's
# some authentication taking place. Check nginx file and setup a
# basic http auth user/password if you want to restrict access

# X-Accel-Redirect settings for secure media serving
# Set to True when using Nginx with X-Accel-Redirect (production)
# Set to False when using Django development server
USE_X_ACCEL_REDIRECT = env_bool("USE_X_ACCEL_REDIRECT", True)

# Permission cache settings
# Set to True to enable Redis caching for permission checks (recommended)
ENABLE_PERMISSION_CACHE = True
# Cache timeout for permission checks (in seconds)
PERMISSION_CACHE_TIMEOUT = 300  # 5 minutes
# Cache timeout for restricted media with passwords (in seconds)
RESTRICTED_PERMISSION_CACHE_TIMEOUT = 60  # 1 minute

PERMISSION_CACHE_KEY_PREFIX = "cinemata_media_permission"
PERMISSION_CACHE_VERSION = 1

# Restricted media access tokens
MEDIA_TOKEN_KEY_PREFIX = "cinemata_media_token"
RESTRICTED_MEDIA_TOKEN_TTL = 14400  # 4 hours

# Password brute-force protection
PASSWORD_BRUTE_FORCE_MAX_ATTEMPTS = 5
PASSWORD_BRUTE_FORCE_WINDOW = 900  # 15 minutes
TRUSTED_PROXIES = [proxy.strip() for proxy in os.getenv("TRUSTED_PROXIES", "127.0.0.1,::1").split(",") if proxy.strip()]

# Shared secret required to access /health/ready from anonymous callers.
# Operators on the box and authenticated staff bypass the gate.
HEALTH_READY_TOKEN = os.getenv("HEALTH_READY_TOKEN", "")

# Media password validation
MEDIA_PASSWORD_MIN_LENGTH = 8

MAX_MEDIA_PER_PLAYLIST = 70
FRIENDLY_TOKEN_LEN = 9

# for videos, after that duration get split into chunks
# and encoded independently
CHUNKIZE_VIDEO_DURATION = 60 * 5
# aparently this has to be smaller than VIDEO_CHUNKIZE_DURATION
VIDEO_CHUNKS_DURATION = 60 * 4

# always get these two, even if upscaling
MINIMUM_RESOLUTIONS_TO_ENCODE = [240, 360]

# Encoding rate limiting
MAX_ENCODING_QUEUE_DEPTH = 50  # max pending+running encodings globally
MAX_USER_CONCURRENT_ENCODES = 5  # max pending+running encodings per user
ENCODING_DRAIN_LOCK_TIMEOUT = 120  # seconds before drain lock auto-expires
MAX_QUEUE_WAIT_SECONDS = 60  # warn when a task waited longer than this in queue

CURATOR_CONTACT_EMAIL = "curators@cinemata.org"

MAX_CHARS_FOR_COMMENT = 10000  # so that it doesn't end up huge

# media uploads: the tus endpoints (uploader/tus.py)
UPLOAD_DIR = "uploads/"
CHUNKS_DIR = "chunks/"
# Hours after which orphaned upload files/chunks are considered stale and removed
ORPHANED_UPLOAD_CLEANUP_HOURS = 24
# Hours after which uploaded media rows with no saved metadata are removed
ORPHANED_DRAFT_CLEANUP_HOURS = 168
# Max orphaned draft rows a single cleanup run deletes; bounds worst-case runtime
# (each delete fires the post_delete file/HLS cascade). The next run drains the rest.
ORPHANED_DRAFT_CLEANUP_BATCH_SIZE = 2000
# bytes, size of uploaded media
UPLOAD_MAX_SIZE = env_int("UPLOAD_MAX_SIZE", 800 * 1024 * 1000 * 5)

# Default file count for the single-upload page. NOTE: this value
# is overridden per-user in files/context_processors.py (advanced users -> 10,
# everyone else -> 1), so the 100 here is only a ceiling/fallback. The dedicated
# bulk-upload flow (issue #524) uses its own per-role limits instead — see
# BULK_UPLOAD_MAX_FILES_* below and cms.permissions.max_bulk_upload_files.
UPLOAD_MAX_FILES_NUMBER = env_int("UPLOAD_MAX_FILES_NUMBER", 100)

# Per-batch file limits for the bulk-upload flow (issue #524). Trusted uploaders
# (superuser/manager/editor/advancedUser, see cms.permissions.is_trusted_uploader)
# get the higher limit; everyone else gets the regular limit. A regular limit
# below 2 makes a user "single-file-only" and they are redirected away from the
# bulk page to the single-upload page. Distinct from UPLOAD_MAX_FILES_NUMBER
# above, which governs the legacy single-upload page.
BULK_UPLOAD_MAX_FILES_REGULAR = 2
BULK_UPLOAD_MAX_FILES_TRUSTED = 10


# valid options: content, author
RELATED_MEDIA_STRATEGY = "content"

# DEPRECATED: These flags are migrated to waffle switches (managed via Django admin).
# These settings are no longer read. Remove after confirming waffle switches work in production.
LOAD_FROM_CDN = False
LOGIN_ALLOWED = True
REGISTER_ALLOWED = True
UPLOAD_MEDIA_ALLOWED = True
CAN_LIKE_MEDIA = True
CAN_DISLIKE_MEDIA = True
CAN_REPORT_MEDIA = True
CAN_SHARE_MEDIA = True
ALLOW_RATINGS = False
ALLOW_RATINGS_CONFIRMED_EMAIL_ONLY = False

# SAMEORIGIN by default; embed view uses @xframe_options_exempt decorator.
X_FRAME_OPTIONS = "SAMEORIGIN"
CSP_REPORT_ONLY = env_bool("CSP_REPORT_ONLY", True)
CSP_REPORT_URI = os.getenv("CSP_REPORT_URI", "")
CSP_EXTRA_SOURCES = {
    directive: env_csv(f"CSP_{directive.upper().replace('-', '_')}", [])
    for directive in (
        "script-src",
        "style-src",
        "img-src",
        "font-src",
        "media-src",
        "connect-src",
        "frame-src",
        "worker-src",
    )
}
_csp_policy = build_policy(
    static_url=STATIC_URL,
    media_url=MEDIA_URL,
    upload_url=os.getenv("UPLOAD_HOST", FRONTEND_HOST),
    vite=DJANGO_VITE.get("default", {}),
    analytics_url=ANALYTICS_URL if ANALYTICS_ENABLED else "",
    extra_sources=CSP_EXTRA_SOURCES,
    report_uri=CSP_REPORT_URI,
)
CONTENT_SECURITY_POLICY = frame_ancestors_only(_csp_policy) if CSP_REPORT_ONLY else _csp_policy
CONTENT_SECURITY_POLICY_REPORT_ONLY = _csp_policy if CSP_REPORT_ONLY else None

PRE_UPLOAD_MEDIA_MESSAGE = ""

POST_UPLOAD_AUTHOR_MESSAGE_UNLISTED_NO_COMMENTARY = ""
# a message to be shown on the author of a media file and only
# only in case where unlisted workflow is used and no commentary
# exists

CANNOT_ADD_MEDIA_MESSAGE = ""


# settings specific to unlisted workflow
UNLISTED_WORKFLOW_MAKE_PUBLIC_UPON_COMMENTARY_ADD = False
UNLISTED_WORKFLOW_MAKE_PRIVATE_UPON_COMMENTARY_DELETE = False

MP4HLS_COMMAND = os.getenv("MP4HLS_COMMAND", "/opt/bento4/bin/mp4hls")


DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "info@mediacms.io")
SERVER_EMAIL = os.getenv("SERVER_EMAIL", DEFAULT_FROM_EMAIL)
# "default" queues each message as a delivery receipt; the deliver_email task sends it through "transport".
_SMTP_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
_email_transport_backend = os.getenv("EMAIL_TRANSPORT_BACKEND", _SMTP_BACKEND)
MAILERS = {
    "default": {"BACKEND": "email_delivery.backend.EmailBackend"},
    "transport": {
        "BACKEND": _email_transport_backend,
        "OPTIONS": {
            "host": os.getenv("EMAIL_HOST", "mediacms.io"),
            "port": env_int("EMAIL_PORT", 587),
            "username": os.getenv("EMAIL_HOST_USER", "info@mediacms.io"),
            "password": os.getenv("EMAIL_HOST_PASSWORD", ""),
            "use_tls": env_bool("EMAIL_USE_TLS", True),
            "timeout": 30,
        }
        if _email_transport_backend == _SMTP_BACKEND
        else {},
    },
}
# Addresses that are not users, such as a shared inbox: the contact form writes to them. Staff notifications
# go to managers and editors through the notifications app instead.
ADMIN_EMAIL_LIST = env_csv("ADMIN_EMAIL_LIST", ["info@mediacms.io"])

# django-tinymce bundles TinyMCE 7.8.0, which has known XSS advisories. See docs/features/tinymce.md.
TINYMCE_JS_URL = f"{STATIC_URL}lib/tinymce/8.11.1/tinymce.min.js"
TINYMCE_DEFAULT_CONFIG = {
    "license_key": "gpl",
    "theme": "silver",
    "height": 500,
    "resize": "both",
    "menubar": "file edit view insert format tools table help",
    "menu": {
        "format": {
            "title": "Format",
            "items": "blocks | bold italic underline strikethrough superscript subscript code | "
            "fontfamily fontsize align lineheight | "
            "forecolor backcolor removeformat",
        },
    },
    "plugins": "accordion,advlist,autolink,autosave,lists,link,image,charmap,preview,anchor,"
    "searchreplace,visualblocks,code,fullscreen,insertdatetime,media,table,directionality,"
    "help,wordcount,emoticons",
    "toolbar": "undo redo | code preview | blocks | "
    "bold italic | alignleft aligncenter "
    "alignright alignjustify ltr rtl | bullist numlist outdent indent | "
    "accordion | removeformat | restoredraft help | image media",
    "branding": False,  # remove branding
    "promotion": False,  # remove promotion
    "content_css": "/static/lib/tinymce/tinymce_editor.css",  # extra css to load on the body of the editor
    "body_class": "page-main-inner custom-page-wrapper",  # class of the body element in tinymce
    "block_formats": "Paragraph=p; Heading 1=h1; Heading 2=h2; Heading 3=h3;",
    "formats": {  # customize h2 to always have emphasis-large class
        "h2": {"block": "h2", "classes": "emphasis-large"},
    },
    "font_family_formats": ("Inter='Inter',sans-serif;Barlow Semi Condensed='Barlow Semi Condensed',sans-serif;"),
    "font_css": "/static/lib/Inter/inter.css,/static/lib/BarlowSemiCondensed/barlow-semi-condensed.css",
    "font_size_formats": "16px 18px 24px 32px",
    "images_upload_url": "/tinymce/upload/",
    "images_upload_handler": "tinymce.views.upload_image",
    "automatic_uploads": True,
    "file_picker_types": "image",
    "paste_data_images": True,
    "paste_as_text": False,
    "paste_enable_default_filters": True,
    "paste_word_valid_elements": "b,strong,i,em,h1,h2,h3,h4,h5,h6,p,br,a,ul,ol,li",
    "paste_retain_style_properties": "all",
    "paste_remove_styles": False,
    "paste_merge_formats": True,
    "sandbox_iframes": False,
}

# settings that are related with UX/appearance
# DEPRECATED: Migrated to waffle switch "video_player_featured_video_on_index_page".
# This setting is no longer read. Remove after confirming waffle switch works in production.
VIDEO_PLAYER_FEATURED_VIDEO_ON_INDEX_PAGE = False

# Video UI/UX settings
USE_ROUNDED_CORNERS = True  # Default: rounded corners enabled

# django-waffle feature flag settings
WAFFLE_CREATE_MISSING_SWITCHES = True
WAFFLE_CREATE_MISSING_FLAGS = True
# Waffle stores this in a new flag's Everyone field. Any other value overrides all targeting.
WAFFLE_FLAG_DEFAULT = None
WAFFLE_SECURE = SESSION_COOKIE_SECURE

# allow option to override the default admin url
DJANGO_ADMIN_URL = os.getenv("DJANGO_ADMIN_URL", "admin/")

# additional MFA-permission configs
MFA_REQUIRED_ROLES = env_csv("MFA_REQUIRED_ROLES", ["superuser", "manager", "curator"])
MFA_ENFORCE_ON_PATHS = [f"/{DJANGO_ADMIN_URL}"]
MFA_EXCLUDE_PATHS = ["/fu/", "/api/", "/manage/", "/accounts/"]

# Whisper ASR model selection. See VALID_WHISPER_MODELS in settings_utils.py for accepted values.
# Can be set via WHISPER_MODEL_SIZE environment variable for container deployments.
_whisper_model_requested = os.getenv("WHISPER_MODEL_SIZE", "base").strip()
WHISPER_CPP_DIR, WHISPER_CPP_COMMAND, WHISPER_CPP_MODEL, WHISPER_MODEL = get_whisper_cpp_paths(_whisper_model_requested)
WHISPER_CPP_DIR = os.getenv("WHISPER_CPP_DIR", WHISPER_CPP_DIR)
WHISPER_CPP_COMMAND = os.getenv("WHISPER_CPP_COMMAND", WHISPER_CPP_COMMAND)
WHISPER_CPP_MODEL = os.getenv("WHISPER_CPP_MODEL", WHISPER_CPP_MODEL)

# Threads each whisper-cli process may open; it defaults to 4 when unset.
# deploy/celery_whisper.service runs a single worker, because a large-v3 model
# holds roughly 3 GB resident and a second worker would hold its own copy.
WHISPER_CPP_THREADS = 2

# django-maintenance-mode settings
MAINTENANCE_MODE = env_optional_bool("MAINTENANCE_MODE")
MAINTENANCE_MODE_TEMPLATE = os.getenv("MAINTENANCE_MODE_TEMPLATE", "503.html")
# if True the superuser will not see the maintenance-mode page
MAINTENANCE_MODE_IGNORE_SUPERUSER = env_bool("MAINTENANCE_MODE_IGNORE_SUPERUSER", True)
# if True the staff users will not see the maintenance-mode page
MAINTENANCE_MODE_IGNORE_STAFF = env_bool("MAINTENANCE_MODE_IGNORE_STAFF", True)
# if True admin site will not be affected by the maintenance-mode page
MAINTENANCE_MODE_IGNORE_ADMIN_SITE = env_bool("MAINTENANCE_MODE_IGNORE_ADMIN_SITE", True)
# the value in seconds of the Retry-After header during maintenance-mode
MAINTENANCE_MODE_RETRY_AFTER = env_int("MAINTENANCE_MODE_RETRY_AFTER", 3600)
# URLs that should be accessible during maintenance mode
MAINTENANCE_MODE_IGNORE_URLS = env_csv(
    "MAINTENANCE_MODE_IGNORE_URLS",
    [
        r"^/static/.*$",  # Allow static files
        r"^/media/.*$",  # Allow media files if needed
        r"^/favicon\.ico$",  # Allow favicon
        r"^/robots\.txt$",  # Allow robots.txt if present
        r"^/apple-touch-icon.*\.png$",  # Allow Apple touch icons
        r"^/manifest\.json$",  # Allow web app manifest
        r"^/browserconfig\.xml$",  # Allow Windows tile config
    ],
)


ALLOWED_HOSTS.append(FRONTEND_HOST.replace("http://", "").replace("https://", ""))


ALLOWED_MEDIA_UPLOAD_TYPES = ["video"]

RECAPTCHA_PRIVATE_KEY = os.getenv("RECAPTCHA_PRIVATE_KEY", "")
RECAPTCHA_PUBLIC_KEY = os.getenv("RECAPTCHA_PUBLIC_KEY", "")

SECURE_CONTENT_TYPE_NOSNIFF = env_bool("SECURE_CONTENT_TYPE_NOSNIFF", True)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env_bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", False)
SECURE_HSTS_PRELOAD = env_bool("SECURE_HSTS_PRELOAD", False)
SECURE_HSTS_SECONDS = env_int("SECURE_HSTS_SECONDS", 0)
# nginx forwards these from loopback over plain HTTP (deploy/nginx/cinematacms-metrics.conf,
# deploy/observability/templates/nginx-app-metrics.conf), so an https redirect would break them.
LOOPBACK_HTTP_PATHS = [
    r"^metrics$",
    r"^internal/observability/references$",
    r"^internal/observability/error-probe$",
]
SECURE_REDIRECT_EXEMPT = [*LOOPBACK_HTTP_PATHS, *env_csv("SECURE_REDIRECT_EXEMPT", [])]
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", False)

CRISPY_TEMPLATE_PACK = "bootstrap"

# WordPress Newsletter Plugin API Configuration
# Public subscribe endpoint (no API key required)
NEWSLETTER_API_URL = "https://mailer.cinemata.org/wp-json/newsletter/v1/subscribe"
# Newsletter list ID(s) to subscribe users to (Cinemata Newsletter = list 2)
NEWSLETTER_LIST_IDS = [2]

import sys

_is_testing = "test" in sys.argv or "pytest" in sys.modules

# Add debug_toolbar for local dev only — not during test runs.
# Django's test runner sets DEBUG=False at runtime, but MIDDLEWARE is already
# populated at import time, so the toolbar middleware would crash with
# KeyError: 'djdt' because the URL patterns are guarded by `if settings.DEBUG`.
if DEBUG and not _is_testing:
    if "debug_toolbar" not in INSTALLED_APPS:
        INSTALLED_APPS.append("debug_toolbar")
    if "debug_toolbar.middleware.DebugToolbarMiddleware" not in MIDDLEWARE:
        # Insert after CorsMiddleware but before other middleware
        MIDDLEWARE.insert(1, "debug_toolbar.middleware.DebugToolbarMiddleware")

    # Debug toolbar configuration for 6.0.0
    def show_toolbar(request):
        """Show the toolbar only for local development unless explicitly enabled."""
        if os.getenv("ENABLE_DEBUG_TOOLBAR", "").lower() in ("1", "true", "yes"):
            return True

        request_host = request.get_host().lower()
        host = "[::1]" if request_host.startswith("[::1]") else request_host.split(":", 1)[0]
        return host in {"localhost", "127.0.0.1", "0.0.0.0", "[::1]"}

    DEBUG_TOOLBAR_CONFIG = {
        "SHOW_TOOLBAR_CALLBACK": show_toolbar,
        "RENDER_PANELS": True,  # Ensure panels are rendered
        "EXTRA_SIGNALS": [],  # Avoid signal issues
        "IS_RUNNING_TESTS": False,
    }

    # Ensure toolbar static files are accessible
    import mimetypes

    mimetypes.add_type("application/javascript", ".js", True)
    mimetypes.add_type("text/css", ".css", True)
