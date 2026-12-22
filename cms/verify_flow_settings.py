"""Settings for scripts/verify_flow.py, which serves the site to a real browser.

They extend the test settings with what a browser needs. DEBUG makes runserver
serve /static/ and /media/, the built Vite manifest replaces the Vite dev server,
and media live under artifacts/verify/ so a run never writes to media_files/.
verify_flow.py sets FRONTEND_HOST, REDIS_LOCATION and DATABASE_* before Django
starts, so every setting derived from them points at the local run.
"""

import os

from .env_schema import parse_bool
from .test_settings import *  # noqa: F403
from .test_settings import BASE_DIR, INSTALLED_APPS, MIDDLEWARE

DEBUG = True
# cms/urls.py routes the debug toolbar whenever DEBUG is on, and its URLs need the
# app. Strip its middleware (added by cms/settings.py when .env sets DEBUG=true) so
# the toolbar never renders into a page, and avoid duplicating the app label.
if "debug_toolbar" not in INSTALLED_APPS:
    INSTALLED_APPS = [*INSTALLED_APPS, "debug_toolbar"]
MIDDLEWARE = [m for m in MIDDLEWARE if m != "debug_toolbar.middleware.DebugToolbarMiddleware"]
SILENCED_SYSTEM_CHECKS = ["debug_toolbar.W001"]
CELERY_TASK_ALWAYS_EAGER = parse_bool(os.getenv("VERIFY_FLOW_CELERY_EAGER") or "true")
# No nginx answers X-Accel-Redirect here, so files/secure_media_views.py sends the bytes itself.
USE_X_ACCEL_REDIRECT = False

DJANGO_VITE = {
    "default": {
        "dev_mode": False,
        "manifest_path": os.path.join(BASE_DIR, "frontend", "build", "production", "static", ".vite", "manifest.json"),
    },
}

MEDIA_ROOT = (
    os.getenv("VERIFY_FLOW_MEDIA_ROOT", os.path.join(BASE_DIR, "artifacts", "verify", "media")).rstrip("/") + "/"
)
HLS_DIR = os.path.join(MEDIA_ROOT, "hls/")
