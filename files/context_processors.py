import json

import waffle
from django.apps import apps
from django.conf import settings
from django.db import DatabaseError
from django.templatetags.static import static

from cms.analytics import analytics_context, umami_report_url

from .lists import UNUSUAL_COUNTRIES
from .methods import (
    can_manage_film_impact,
    can_manage_uploads,
    can_upload_media,
    is_curator,
    is_mediacms_editor,
    is_mediacms_manager,
)
from .models import HomepagePopup, TopMessage
from .storage_usage import get_storage_usage_for_request

# NOTE: context_processors.py can be considered as a dumping ground of sorts for
# multiple variables that, as declared, are then instantiated to be referenced
# as one of multiple contexts in the settings.py's context_processors attribute.
# for frontend developers, think of this is a way to globally declare variables
# that can be used in the templates


def _switch(name, fallback_setting):
    if not apps.is_installed("waffle"):
        return getattr(settings, fallback_setting, False)

    try:
        return waffle.switch_is_active(name)
    except DatabaseError:
        return getattr(settings, fallback_setting, False)


def _logo_urls(frontend_host, path):
    """The logo's address in the field site.html has for its type: svg for an SVG file, img for another image."""
    if not path:
        return {"img": "", "svg": ""}
    url = f"{frontend_host}{static(path)}"
    return {"img": "", "svg": url} if path.lower().endswith(".svg") else {"img": url, "svg": ""}


def stuff(request):
    ret = {}
    ret.update(analytics_context(request))
    if request.user.is_superuser:
        ret["PLATFORM_ANALYTICS_URL"] = umami_report_url()
    if request.is_secure():
        ret["FRONTEND_HOST"] = settings.SSL_FRONTEND_HOST
    else:
        ret["FRONTEND_HOST"] = settings.FRONTEND_HOST
    ret["PORTAL_NAME"] = settings.PORTAL_NAME
    ret["PORTAL_LOGO"] = {
        "desktop": _logo_urls(ret["FRONTEND_HOST"], settings.PORTAL_LOGO_DESKTOP),
        "mobile": _logo_urls(ret["FRONTEND_HOST"], settings.PORTAL_LOGO_MOBILE),
    }
    ret["LOAD_FROM_CDN"] = _switch("load_from_cdn", "LOAD_FROM_CDN")
    ret["CAN_LOGIN"] = _switch("login_allowed", "LOGIN_ALLOWED")
    ret["CAN_REGISTER"] = _switch("register_allowed", "REGISTER_ALLOWED")
    ret["CAN_UPLOAD_MEDIA"] = _switch("upload_media_allowed", "UPLOAD_MEDIA_ALLOWED") and can_upload_media(request.user)
    ret["CAN_LIKE_MEDIA"] = _switch("can_like_media", "CAN_LIKE_MEDIA")
    ret["CAN_DISLIKE_MEDIA"] = _switch("can_dislike_media", "CAN_DISLIKE_MEDIA")
    ret["CAN_REPORT_MEDIA"] = _switch("can_report_media", "CAN_REPORT_MEDIA")
    ret["CAN_SHARE_MEDIA"] = _switch("can_share_media", "CAN_SHARE_MEDIA")
    ret["UPLOAD_MAX_SIZE"] = settings.UPLOAD_MAX_SIZE
    try:
        storage_scope, storage_used_bytes = get_storage_usage_for_request(request)
    except DatabaseError:
        storage_scope = "site"
        storage_used_bytes = None
    ret["STORAGE_SCOPE"] = storage_scope
    ret["STORAGE_USED_BYTES"] = storage_used_bytes

    # Per-user file cap for the single-upload page. This is the
    # legacy multi-file config and is intentionally separate from the dedicated
    # bulk-upload flow (issue #524), which uses BULK_UPLOAD_MAX_FILES_* via
    # cms.permissions.max_bulk_upload_files. Advanced users may queue several
    # files on the single-upload page; everyone else uploads one at a time.
    if request.user.is_authenticated and request.user.advancedUser:
        ret["UPLOAD_MAX_FILES_NUMBER"] = 10
    else:
        ret["UPLOAD_MAX_FILES_NUMBER"] = 1

    ret["PRE_UPLOAD_MEDIA_MESSAGE"] = settings.PRE_UPLOAD_MEDIA_MESSAGE
    ret["POST_UPLOAD_AUTHOR_MESSAGE_UNLISTED_NO_COMMENTARY"] = (
        settings.POST_UPLOAD_AUTHOR_MESSAGE_UNLISTED_NO_COMMENTARY
    )
    ret["IS_MEDIACMS_ADMIN"] = request.user.is_superuser
    ret["IS_MEDIACMS_EDITOR"] = is_mediacms_editor(request.user)
    ret["IS_MEDIACMS_MANAGER"] = is_mediacms_manager(request.user)
    ret["IS_CURATOR"] = is_curator(request.user)
    ret["CAN_MANAGE_UPLOADS"] = can_manage_uploads(request.user)
    ret["CAN_MANAGE_FILM_IMPACT"] = can_manage_film_impact(request.user)
    ret["ALLOW_RATINGS"] = _switch("allow_ratings", "ALLOW_RATINGS")
    ret["ALLOW_RATINGS_CONFIRMED_EMAIL_ONLY"] = _switch(
        "allow_ratings_confirmed_email_only", "ALLOW_RATINGS_CONFIRMED_EMAIL_ONLY"
    )
    ret["VIDEO_PLAYER_FEATURED_VIDEO_ON_INDEX_PAGE"] = _switch(
        "video_player_featured_video_on_index_page", "VIDEO_PLAYER_FEATURED_VIDEO_ON_INDEX_PAGE"
    )
    ret["RSS_URL"] = "/rss"

    top_message = TopMessage.objects.filter(active=True).order_by("-add_date").first()
    top_message = top_message.text if top_message else ""
    ret["TOP_MESSAGE"] = top_message

    popup = HomepagePopup.objects.filter().order_by("-id").first()
    popup_img_path = ""
    popup_url = ""
    if popup:
        popup_url = popup.popup_image_url
        popup_img_path = popup.popup.name
    ret["POPUP_IMG_PATH"] = popup_img_path
    ret["POPUP_URL"] = popup_url
    if request.user.is_superuser:
        ret["DJANGO_ADMIN_URL"] = settings.DJANGO_ADMIN_URL
    ret["MFA_REQ_DATE"] = "April 21, 2025"
    ret["UNUSUAL_COUNTRIES_JSON"] = json.dumps(UNUSUAL_COUNTRIES)
    return ret
