import contextlib
import csv
import json
import logging
import os
import re
import shutil
import uuid
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import waffle
from csp.decorators import csp_replace
from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.postgres.search import SearchQuery, SearchRank
from django.core.mail import EmailMessage
from django.db import DatabaseError, models, transaction
from django.db.models import Case, Exists, F, OuterRef, Q, Value, When
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import ensure_csrf_cookie
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import (
    FileUploadParser,
    FormParser,
    JSONParser,
    MultiPartParser,
)
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from actions.models import USER_MEDIA_ACTIONS, MediaAction, recount_reported_times
from cms.custom_pagination import FastPaginationWithoutCount, SmallPreviewPagination
from cms.error_tracking import capture_unexpected_exception
from cms.openapi import paginated
from cms.permissions import (
    IsAuthorizedToAdd,
    IsUserOrEditor,
    is_mfa_enabled_for_user,
    is_trusted_uploader,
    max_bulk_upload_files,
    user_requires_mfa,
)
from cms.request_utils import get_client_ip, get_remote_ip
from cms.ui_variant import resolve_template
from events.service import emit
from users.models import User

from . import lists
from .community_impact_events import (
    impact_content,
    record_impact_created,
    record_impact_deleted,
    record_impact_thanked,
    record_impact_updated,
)
from .draft_utils import apply_media_draft, apply_tags, draft_license_error, form_data_to_draft_metadata
from .forms import ContactForm, EditSubtitleForm, MediaForm, SubtitleForm
from .helpers import (
    clean_friendly_token,
    clean_query,
    cleanup_temp_upload_files,
    get_allowed_video_extensions,
    get_default_state,
    produce_ffmpeg_commands,
    rm_file,
)
from .media_operations import review, set_encoding_status
from .methods import (
    can_manage_film_impact,
    can_manage_uploads,
    can_upload_media,
    community_impact_auto_approves,
    community_impact_search_filter,
    community_impact_viewer_flags,
    get_current_featured_media,
    get_user_or_session,
    is_curator,
    is_media_allowed_type,
    is_mediacms_editor,
    is_mediacms_manager,
    list_tasks,
    pre_save_action,
    show_recommended_media,
    show_related_media,
    user_can_delete_comment,
    user_can_manage_media,
)
from .models import (
    Category,
    Comment,
    CommunityImpact,
    ContentSensitivity,
    EncodeProfile,
    Encoding,
    FeaturedVideo,
    HomepagePopup,
    IndexPageFeatured,
    Language,
    License,
    Media,
    MediaCountry,
    MediaLanguage,
    Page,
    Playlist,
    PlaylistMedia,
    PrivateJournalNote,
    Subtitle,
    Tag,
    Topic,
    TopMessage,
    listed_q,
)
from .query_cache import (
    MEDIA_DETAIL_TIMEOUT,
    MEDIA_LIST_TIMEOUT,
    PLAYLIST_DETAIL_TIMEOUT,
    get_cached_result,
    get_media_detail_cache_key,
    get_media_list_cache_key,
    get_playlist_detail_cache_key,
    get_request_cache_origin,
    invalidate_media_cache,
    set_cached_result,
)
from .secure_media_views import check_media_access_permission
from .serializers import (
    CategorySerializer,
    CommentSerializer,
    CommunityImpactEditSerializer,
    CommunityImpactSerializer,
    ContentSensitivitySerializer,
    EncodeProfileSerializer,
    HeroPlaybackSerializer,
    HomepagePopupSerializer,
    IndexPageFeaturedSerializer,
    MediaLanguageSerializer,
    MediaSearchSerializer,
    MediaSerializer,
    PlaylistDetailSerializer,
    PlaylistEntrySerializer,
    PlaylistSerializer,
    PrivateJournalNoteSerializer,
    SingleMediaSerializer,
    TagSerializer,
    TopicSerializer,
    TopMessageSerializer,
)
from .stop_words import STOP_WORDS
from .storage_usage import schedule_refresh_media_storage_usage
from .tasks import save_user_action

VALID_USER_ACTIONS = [action for action, name in USER_MEDIA_ACTIONS]

logger = logging.getLogger(__name__)

HOME_INITIAL_LIMIT = 20
FEATURED_PLAYLIST_API_PATH = re.compile(r"/api/v1/playlists/([\w-]+)/?")
HOME_INITIAL_MEDIA_FIELDS = (
    "friendly_token",
    "url",
    "api_url",
    "title",
    "description",
    "summary",
    "views",
    "duration",
    "thumbnail_url",
    "author_name",
    "author_profile",
    "media_country_info",
    "media_country",
    "categories_info",
)


def _build_featured_queryset(limit=None):
    scheduled_featured = get_current_featured_media()
    now = timezone.now()
    has_future_schedule = FeaturedVideo.objects.filter(media=OuterRef("pk"), is_active=True, start_date__gt=now)

    if scheduled_featured:
        other_featured = (
            Media.objects.listed()
            .filter(featured=True)
            .exclude(pk=scheduled_featured.pk)
            .exclude(Exists(has_future_schedule))
            .order_by(F("featured_date").desc(nulls_last=True), "-add_date")
        )
        other_featured_ids = other_featured.values_list("pk", flat=True)
        if limit is not None:
            other_featured_ids = other_featured_ids[: max(limit - 1, 0)]
        other_featured_ids = list(other_featured_ids)
        all_ids = [scheduled_featured.pk] + other_featured_ids
        preserved_order = Case(
            *[When(pk=pk, then=Value(pos)) for pos, pk in enumerate(all_ids)],
            output_field=models.IntegerField(),
        )
        return Media.objects.filter(pk__in=all_ids).order_by(preserved_order)

    media = (
        Media.objects.listed()
        .filter(featured=True)
        .exclude(Exists(has_future_schedule))
        .order_by(F("featured_date").desc(nulls_last=True), "-add_date")
    )
    if limit is not None:
        return media[:limit]
    return media


def _home_featured_envelope(results, source_envelope=None):
    envelope = {
        "count": len(results),
        "next": None,
        "previous": None,
        "results": results,
    }
    if isinstance(source_envelope, dict):
        envelope.update(
            {
                "count": source_envelope.get("count", envelope["count"]),
                "next": source_envelope.get("next"),
                "previous": source_envelope.get("previous"),
                "results": results,
            }
        )
    return envelope


def _slim_home_media_item(item):
    if not isinstance(item, dict):
        return item

    slim_item = {field: item[field] for field in HOME_INITIAL_MEDIA_FIELDS if field in item}
    if "hero_playback" in item:
        slim_item["hero_playback"] = item["hero_playback"]
    return slim_item


def _slim_home_media_results(items):
    return [_slim_home_media_item(item) for item in items]


def _featured_api_path(row):
    try:
        return urlsplit(row.api_url).path
    except ValueError:
        logger.warning("Omitting featured row %s: unparsable api_url", row.pk)
        return None


def _get_index_featured_payload(request):
    # api_url is free text, so a deleted playlist or a malformed URL leaves a row the home page cannot load.
    rows = list(IndexPageFeatured.objects.filter(active=True).order_by("ordering"))
    paths = {row.pk: path for row in rows if (path := _featured_api_path(row)) is not None}
    playlist_tokens = {
        pk: match.group(1) for pk, path in paths.items() if (match := FEATURED_PLAYLIST_API_PATH.fullmatch(path))
    }
    existing = set(
        Playlist.objects.filter(friendly_token__in=playlist_tokens.values()).values_list("friendly_token", flat=True)
    )
    shown = [
        row
        for row in rows
        if row.pk in paths and (row.pk not in playlist_tokens or playlist_tokens[row.pk] in existing)
    ]
    return list(IndexPageFeaturedSerializer(shown, many=True, context={"request": request}).data)


def _attach_hero_playback_to_first_featured_item(items, request=None):
    """
    Add detail-only playback fields to the first featured item.

    The home hero is the only list item that needs player sources. Keeping this
    nested avoids turning every media list response into a detail payload.
    """
    item_list = list(items)
    if not item_list:
        return item_list

    first = item_list[0]
    if not isinstance(first, dict) or first.get("hero_playback"):
        return item_list

    friendly_token = first.get("friendly_token")
    if not friendly_token:
        return item_list

    try:
        media = (
            Media.objects.listed()
            .filter(friendly_token=friendly_token)
            .prefetch_related("encodings__profile", "subtitles__language")
            .first()
        )
        if not media:
            return item_list

        serializer_context = {"request": request} if request else {}
        hero_playback = dict(HeroPlaybackSerializer(media, context=serializer_context).data)
        if settings.ANALYTICS_ENABLED:
            from cms.playback_analytics import measurement_token

            hero_playback["analytics_revision"] = str(media.analytics_revision)
            hero_playback["measurement_token"] = measurement_token(media, "hero")
        return [
            {
                **first,
                "hero_playback": hero_playback,
            },
            *item_list[1:],
        ]
    except Exception as error:
        logger.exception("Failed to attach hero playback to featured media %s", friendly_token)
        capture_unexpected_exception(error)
        return item_list


def _get_home_initial_data(request):
    """
    Fetch featured media and homepage playlist payloads for SSR hydration.

    Uses home-specific cache keys so SSR can cache the hero-enriched payload
    without changing the generic media-list API cache contract.
    Returns paginated envelopes ready for json_script.
    """
    try:
        user_id = request.user.id if request.user.is_authenticated else None
        request_origin = get_request_cache_origin(request)

        # --- Featured ---
        home_featured_cache_key = get_media_list_cache_key(
            show="featured_home", page=1, user_id=user_id, origin=request_origin
        )
        cached_home_featured = get_cached_result(home_featured_cache_key)
        if cached_home_featured is not None:
            home_initial_featured = cached_home_featured
        else:
            featured_cache_key = get_media_list_cache_key(
                show="featured", page=1, user_id=user_id, origin=request_origin
            )
            cached_featured = get_cached_result(featured_cache_key)
            if cached_featured is not None:
                featured_results = list((cached_featured.get("results") or [])[:HOME_INITIAL_LIMIT])
                source_envelope = cached_featured
            else:
                qs = (
                    _build_featured_queryset(limit=HOME_INITIAL_LIMIT)
                    .select_related("user")
                    .prefetch_related("category", "topics")
                )
                featured_results = list(MediaSerializer(qs, many=True, context={"request": request}).data)
                source_envelope = None
            featured_results = _attach_hero_playback_to_first_featured_item(featured_results, request=request)
            featured_results = _slim_home_media_results(featured_results)
            home_initial_featured = _home_featured_envelope(featured_results, source_envelope=source_envelope)
            set_cached_result(home_featured_cache_key, home_initial_featured, MEDIA_LIST_TIMEOUT)

        # A playlist failure must not discard the media payloads above. None leaves
        # the rows unseeded, so the client falls back to /api/v1/indexfeatured.
        try:
            home_initial_index_featured = _get_index_featured_payload(request)
        except Exception as error:
            logger.exception("Failed to build home index featured data")
            capture_unexpected_exception(error)
            home_initial_index_featured = None

        return home_initial_featured, home_initial_index_featured
    except Exception as error:
        logger.exception("Failed to build home initial data")
        capture_unexpected_exception(error)
        return _home_featured_envelope([]), []


def index(request):
    template = resolve_template(request, "home")
    context = {}
    featured, index_featured = _get_home_initial_data(request)
    context["home_initial_featured"] = featured
    context["home_initial_index_featured"] = index_featured
    first_featured = (featured.get("results") or [None])[0] if isinstance(featured, dict) else None
    if isinstance(first_featured, dict):
        hero_playback = first_featured.get("hero_playback") or {}
        context["home_hero_preload_image"] = hero_playback.get("poster_url") or first_featured.get("thumbnail_url")
    return render(request, template, context)


def tos(request):
    context = {}
    return render(request, "cms/tos.html", context)


def creative_commons(request):
    context = {}
    return render(request, "cms/creative_commons.html", context)


def countries(request):
    context = {}
    countries = [country[1] for country in lists.video_countries]
    context["countries"] = countries
    return render(request, "cms/countries.html", context)


def languages(request):
    context = {}
    languages = MediaLanguage.objects.order_by("title")
    context["languages"] = languages
    return render(request, "cms/languages.html", context)


def view_page(request, slug):
    context = {}
    page = Page.objects.filter(slug=slug).first()
    if page:
        context["page"] = page
        request.analytics_text_page = page.pk
    else:
        return render(request, "404.html", context)
        # return HttpResponseRedirect('/')
    return render(request, "cms/page.html", context)


def modern_demo_page(request):
    if not settings.DEBUG:
        raise Http404
    return render(request, "cms/modern_demo.html")


def manage_users(request):
    if request.user.is_anonymous:
        return HttpResponseRedirect("/")
    # MFA check
    if user_requires_mfa(request.user) and not is_mfa_enabled_for_user(request.user):
        return HttpResponseRedirect("/accounts/2fa/totp/activate")

    # Hard config -> ensure superuser / manager only have access
    if not (request.user.is_superuser or request.user.is_manager):
        return HttpResponseRedirect("/")

    context = {}
    return render(request, "cms/manage_users.html", context)


def manage_media(request):
    if request.user.is_anonymous:
        return HttpResponseRedirect("/")

    # MFA check
    if user_requires_mfa(request.user) and not is_mfa_enabled_for_user(request.user):
        return HttpResponseRedirect("/accounts/2fa/totp/activate")

    # Hard config -> ensure superuser / manager / editor only have access
    if not (request.user.is_superuser or request.user.is_manager or request.user.is_editor):
        return HttpResponseRedirect("/")

    context = {}
    return render(request, "cms/manage_media.html", context)


def manage_comments(request):
    if request.user.is_anonymous:
        return HttpResponseRedirect("/")

    if user_requires_mfa(request.user) and not is_mfa_enabled_for_user(request.user):
        return HttpResponseRedirect("/accounts/2fa/totp/activate")

    if not (request.user.is_superuser or request.user.is_manager or request.user.is_editor):
        return HttpResponseRedirect("/")

    context = {}
    return render(request, "cms/manage_comments.html", context)


def _manage_film_impact_context(open_uid=None):
    """What the v2 Film Impact page needs; an old edit link opens the list with that entry's drawer."""
    config = {
        "apiUrl": "/api/v1/manage_film_impact",
        "pageUrl": reverse("manage_film_impact"),
        "openUid": str(open_uid) if open_uid else None,
        "pageSize": api_settings.PAGE_SIZE,
        "categories": [{"value": value, "label": label} for value, label in CommunityImpact.CATEGORY_CHOICES],
        "statuses": [{"value": value, "label": label} for value, label in CommunityImpact.STATUS_CHOICES],
        "limits": {
            "titleMaxLength": CommunityImpact._meta.get_field("title").max_length,
            "detailsMaxWords": CommunityImpact.DETAILS_MAX_WORDS,
        },
    }
    return {"manage_film_impact_page_config": config}


@ensure_csrf_cookie
def manage_film_impact(request):
    if request.user.is_anonymous:
        return HttpResponseRedirect("/")

    if user_requires_mfa(request.user) and not is_mfa_enabled_for_user(request.user):
        return HttpResponseRedirect("/accounts/2fa/totp/activate")

    if not can_manage_film_impact(request.user):
        return HttpResponseRedirect("/")

    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "film_impact")
    return render(request, resolve_template(request, "manage_film_impact"), _manage_film_impact_context())


@ensure_csrf_cookie
def manage_film_impact_edit(request, uid):
    if request.user.is_anonymous:
        return HttpResponseRedirect("/")

    if user_requires_mfa(request.user) and not is_mfa_enabled_for_user(request.user):
        return HttpResponseRedirect("/accounts/2fa/totp/activate")

    if not can_manage_film_impact(request.user):
        return HttpResponseRedirect("/")

    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "film_impact_edit")
    return render(request, resolve_template(request, "manage_film_impact"), _manage_film_impact_context(uid))


@ensure_csrf_cookie
def manage_film_impact_review(request, uid):
    if request.user.is_anonymous:
        return HttpResponseRedirect("/")

    if user_requires_mfa(request.user) and not is_mfa_enabled_for_user(request.user):
        return HttpResponseRedirect("/accounts/2fa/totp/activate")

    if not can_manage_film_impact(request.user):
        return HttpResponseRedirect("/")

    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "film_impact_edit")
    context = {
        "impact_uid": str(uid),
        # The moderation API the page reads the entry from and approves it through.
        "impact_api_url": f"/api/v1/manage_film_impact/{uid}",
    }
    return render(request, "cms/manage_film_impact_review.html", context)


def manage_uploads(request):
    if request.user.is_anonymous:
        return HttpResponseRedirect("/")

    if user_requires_mfa(request.user) and not is_mfa_enabled_for_user(request.user):
        return HttpResponseRedirect("/accounts/2fa/totp/activate")

    if not can_manage_uploads(request.user):
        return HttpResponseRedirect("/")

    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "uploads")
    context = {}
    return render(request, "cms/manage_uploads.html", context)


def export_users(request):
    if request.user.is_anonymous:
        return HttpResponseRedirect("/")

    if not (request.user.is_superuser or request.user.is_manager or request.user.is_editor):
        return HttpResponseRedirect("/")

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="users.csv"'
    writer = csv.writer(response)
    writer.writerow(
        [
            "Username",
            "Email",
            "Name",
            "Trusted User",
            "Date Added",
            "MediaCMS Editor",
            "MediaCMS Manager",
            "MediaCMS Administrator",
        ]
    )
    for user in User.objects.filter().order_by("date_added"):
        writer.writerow(
            [
                user.username,
                user.email,
                user.name,
                user.advancedUser,
                user.date_added.strftime("%Y-%m-%d"),
                user.is_editor,
                user.is_manager,
                user.is_superuser,
            ]
        )
    return response


def _contact_page_config(request):
    """What the v2 Contact page needs: who the message comes from, and the reCAPTCHA key when it is set up."""
    user = request.user
    recaptcha = getattr(settings, "RECAPTCHA_PUBLIC_KEY", "") and getattr(settings, "RECAPTCHA_PRIVATE_KEY", "")
    return {
        "action": reverse("contact"),
        "sender": {"name": user.name, "email": user.email} if user.is_authenticated else None,
        "recaptchaSiteKey": settings.RECAPTCHA_PUBLIC_KEY if recaptcha else None,
    }


# The v2 page posts with fetch and sends the token from the cookie, so a visitor needs the cookie.
@ensure_csrf_cookie
def contact(request):
    context = {"contact_page_config": _contact_page_config(request)}
    # The v2 page sends in the background and shows the result itself.
    in_background = request.headers.get("x-requested-with") == "XMLHttpRequest"
    if request.method == "GET":
        form = ContactForm(request.user)
        context["form"] = form

    else:
        form = ContactForm(request.user, request.POST)
        # The v1 template shows the submitted values and the errors from the bound form.
        context["form"] = form

        if form.is_valid():
            if request.user.is_authenticated:
                from_email = request.user.email
                name = request.user.name
            else:
                from_email = request.POST.get("from_email")
                name = request.POST.get("name")
            message = request.POST.get("message")

            title = f"[{settings.PORTAL_NAME}] - Contact form message received"

            msg = """
You have received a message through the contact form\n
Sender name: %s
Sender email: %s\n
\n %s
""" % (
                name,
                from_email,
                message,
            )
            email = EmailMessage(
                title,
                msg,
                settings.DEFAULT_FROM_EMAIL,
                settings.ADMIN_EMAIL_LIST,
                reply_to=[from_email],
                headers={"X-Cinemata-Email-Kind": "contact_form"},
            )
            email.send()
            from cms.analytics import action_events, queue_action

            if in_background:
                return JsonResponse(
                    {
                        "success": True,
                        "replyTo": from_email,
                        "analytics_events": action_events(request, "contact_form_accepted"),
                    }
                )
            queue_action(request, "contact_form_accepted")
            success_msg = "Message was queued. Thanks for contacting us."
            context["success_msg"] = success_msg

        else:
            if in_background:
                return JsonResponse({"success": False, "errors": form.errors}, status=400)
            if "captcha" in form.errors:
                messages.error(request, "CAPTCHA validation failed. Please try again.")
                return HttpResponseRedirect("/contact")

    # Only the v1 template shows a form post's result; the v2 page posts with fetch.
    template = "cms/contact.html" if request.method == "POST" else resolve_template(request, "contact")
    return render(request, template, context)


def categories(request):
    context = {}
    return render(request, "cms/categories.html", context)


def members(request):
    context = {}
    return render(request, "cms/members.html", context)


def tags(request):
    context = {}
    return render(request, "cms/tags.html", context)


def topics(request):
    context = {}
    return render(request, "cms/topics.html", context)


def history(request):
    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "history")
    context = {}
    return render(request, "cms/history.html", context)


@login_required
def notifications_page(request):
    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "notifications")
    context = {}
    return render(request, "cms/notifications.html", context)


def liked_media(request):
    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "liked")
    context = {}
    return render(request, "cms/liked_media.html", context)


def latest_media(request):
    context = {}
    return render(request, "cms/latest-media.html", context)


def recommended_media(request):
    context = {}
    return render(request, "cms/recommended-media.html", context)


def featured_media(request):
    context = {}
    return render(request, "cms/featured-media.html", context)


def _category_page(request):
    """Return the category when the search URL selects only that category, else None."""
    if len(request.GET) != 1:
        return None
    parameter, values = next(iter(request.GET.lists()))
    if parameter not in ("c", "category") or len(values) != 1:
        return None
    return Category.objects.filter(title=values[0]).first()


def search(request):
    try:
        RSS_URL = f"/rss{request.environ['REQUEST_URI']}"
    except:
        RSS_URL = "/rss"
    context = {}
    context["RSS_URL"] = RSS_URL
    context["category"] = _category_page(request)
    context["robots_noindex"] = context["category"] is None
    return render(request, "cms/search.html", context)


@ensure_csrf_cookie
def upload_media(request):
    from allauth.account.forms import LoginForm

    # Anonymous users get the redesigned allauth sign-in page (with a next= back to
    # the upload page) instead of the legacy inline login form.
    if not request.user.is_authenticated:
        return redirect(f"{reverse('account_login')}?{urlencode({'next': request.path})}")

    template = resolve_template(request, "upload")
    form = LoginForm()
    context = {}
    context["form"] = form
    if apps.is_installed("waffle"):
        try:
            upload_allowed = waffle.switch_is_active("upload_media_allowed")
        except DatabaseError:
            upload_allowed = getattr(settings, "UPLOAD_MEDIA_ALLOWED", True)
    else:
        upload_allowed = getattr(settings, "UPLOAD_MEDIA_ALLOWED", True)
    context["can_add"] = upload_allowed and can_upload_media(request.user)
    if context["can_add"]:
        from cms.analytics import allow_workflow_analytics

        allow_workflow_analytics(request, "upload")
    # Trusted users (advancedUser/editor/manager/superuser) publish without admin
    # review; regular users get the "Submit For Review?" confirmation instead.
    context["can_publish_directly"] = can_manage_uploads(request.user)
    can_upload_exp = settings.CANNOT_ADD_MEDIA_MESSAGE
    context["can_upload_exp"] = can_upload_exp

    # Bulk-upload config consumed by the Bulk Upload tab (sibling of single):
    # per-role batch limit and trusted-user gating.
    context["max_bulk_files"] = max_bulk_upload_files(request.user)
    context["is_trusted_user"] = is_trusted_uploader(request.user)
    context["default_media_status"] = get_default_state(request.user)

    # Get allowed video extensions from helper function
    video_extensions = get_allowed_video_extensions()
    context["allowed_extensions"] = video_extensions

    # The single-upload form options (languages, countries, categories, topics,
    # content sensitivities, licenses) are loaded client-side from the shared
    # upload_options endpoint (useTaxonomies), so they are no longer injected here.

    return render(request, template, context)


def _json_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return value
    if isinstance(value, datetime):
        return _local_or_naive_datetime(value).strftime("%Y-%m-%d")
    if hasattr(value, "isoformat") and not isinstance(value, str):
        return value.isoformat()
    if isinstance(value, (list, tuple, set)):
        return [_json_value(item) for item in value]
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def _local_or_naive_datetime(value):
    if timezone.is_naive(value):
        return value
    return timezone.localtime(value)


def _choice_value(value):
    if hasattr(value, "value"):
        value = value.value
    return "" if value is None else str(value)


def _field_options(form, field_name):
    field = form.fields.get(field_name)
    if not field or not hasattr(field, "choices"):
        return []

    options = []
    for value, label in field.choices:
        if value in ("", None):
            continue
        options.append({"value": _choice_value(value), "label": str(label)})
    return options


def _field_value(form, field_name):
    if field_name not in form.fields:
        return "" if field_name not in {"enable_comments", "allow_download", "featured", "is_reviewed"} else False

    return _json_value(form[field_name].value())


def _datetime_field_value(form, field_name):
    if field_name not in form.fields:
        return ""

    value = form[field_name].value()
    if isinstance(value, datetime):
        return _local_or_naive_datetime(value).strftime("%Y-%m-%d %H:%M:%S")
    return _json_value(value)


def _file_info(file_field):
    if not file_field:
        return {"name": "", "url": ""}

    name = getattr(file_field, "name", "") or ""
    try:
        url = file_field.url
    except Exception:
        url = ""
    return {"name": os.path.basename(name), "url": url}


def _form_errors_for_json(form):
    return {field: [str(error) for error in errors] for field, errors in form.errors.items()}


def _license_options_for_json(licenses_dict):
    return [
        {
            "id": str(data["id"]),
            "title": data["title"],
            "allowCommercial": data["allow_commercial"],
            "allowModifications": data["allow_modifications"],
        }
        for data in licenses_dict.values()
    ]


def _edit_media_page_config(request, form, media, licenses_dict, video_extensions):
    form_fields = set(form.fields.keys())
    media_file = _file_info(media.media_file)
    uploaded_poster = _file_info(media.uploaded_poster)

    sprites_url = getattr(media, "sprites_url", "") or ""

    selected_license = _field_value(form, "custom_license")
    no_license = bool(_field_value(form, "no_license")) or selected_license in ("", "None", "none")
    update_url = reverse("uploader:tus_update", kwargs={"friendly_token": media.friendly_token})

    return {
        "csrfToken": get_token(request),
        "editUrl": request.get_full_path(),
        "uploadEndpoint": update_url,
        "uploadCancelEndpoint": reverse("uploader:cancel", kwargs={"friendly_token": media.friendly_token}),
        "uploadMaxSize": settings.UPLOAD_MAX_SIZE,
        "allowedExtensions": video_extensions,
        "permissions": {
            "canReplaceMedia": "media_file" in form_fields,
            "canUseAdminSettings": bool({"featured", "is_reviewed", "add_date"} & form_fields),
            "canUseEncryption": "is_encrypted" in form_fields,
            "canUseWhisperTranslate": "allow_whisper_transcribe_and_translate" in form_fields,
        },
        "fields": sorted(form_fields),
        "options": {
            "mediaLanguages": _field_options(form, "media_language"),
            "mediaCountries": _field_options(form, "media_country"),
            "categories": _field_options(form, "category"),
            "contentSensitivities": _field_options(form, "content_sensitivity"),
            "topics": _field_options(form, "topics"),
            "states": _field_options(form, "state"),
            "licenses": _license_options_for_json(licenses_dict),
        },
        "media": {
            "friendlyToken": media.friendly_token,
            "title": _field_value(form, "title"),
            "summary": _field_value(form, "summary"),
            "description": _field_value(form, "description"),
            "yearProduced": _field_value(form, "year_produced_custom") or _field_value(form, "year_produced"),
            "company": _field_value(form, "company"),
            "website": _field_value(form, "website"),
            "mediaLanguage": _field_value(form, "media_language"),
            "mediaCountry": _field_value(form, "media_country"),
            "category": _field_value(form, "category"),
            "contentSensitivity": _field_value(form, "content_sensitivity"),
            "topics": _field_value(form, "topics"),
            "tags": _field_value(form, "new_tags"),
            "selectedLicenseId": "" if no_license else selected_license,
            "noLicense": no_license,
            "enableComments": bool(_field_value(form, "enable_comments")),
            "allowDownload": bool(_field_value(form, "allow_download")),
            "isEncrypted": bool(_field_value(form, "is_encrypted")),
            "mediaStatus": _field_value(form, "state"),
            "hasPassword": bool(media.password),
            "featured": bool(_field_value(form, "featured")),
            "isReviewed": bool(_field_value(form, "is_reviewed")),
            "reportedTimes": media.reported_times,
            "addDate": _datetime_field_value(form, "add_date"),
            "allowWhisperTranslate": bool(_field_value(form, "allow_whisper_transcribe_and_translate")),
            "visibilityStart": _field_value(form, "visibility_start"),
            "visibilityEnd": _field_value(form, "visibility_end"),
            "currentMediaFile": media_file,
            "currentPosterFile": uploaded_poster,
            "posterUrl": getattr(media, "poster_url", "") or uploaded_poster["url"],
            "spritesUrl": sprites_url,
            "spriteNumSecs": getattr(media, "sprite_num_secs", "") or "",
            "thumbnailTime": _field_value(form, "thumbnail_time"),
            "duration": getattr(media, "duration", "") or "",
            "views": getattr(media, "views", 0) or 0,
            "errors": _form_errors_for_json(form),
        },
    }


def view_media(request):
    template = resolve_template(request, "media")
    friendly_token = request.GET.get("m", "").strip()
    context = {}
    #    if not friendly_token:
    #        return HttpResponseRedirect('/')
    media = Media.objects.filter(friendly_token=friendly_token).first()
    if not media:
        # TODO: 404 selida
        context["media"] = None
        return render(request, template, context)
        # return HttpResponseRedirect('/')
    if media.state == "private" and not (
        request.user.is_authenticated
        and (media.user_id == request.user.id or is_mediacms_editor(request.user) or is_mediacms_manager(request.user))
    ):
        return HttpResponse("Unauthorized", status=401)
    user_or_session = get_user_or_session(request)
    save_user_action.delay(user_or_session, friendly_token=friendly_token, action="watch")
    context = {}
    context["media"] = friendly_token
    context["media_object"] = media

    context["CAN_DELETE_MEDIA"] = False
    context["CAN_EDIT_MEDIA"] = False
    context["CAN_DELETE_COMMENTS"] = False

    can_see_restricted_media = False
    wrong_password_provided = False
    rate_limited = False
    media_access_token = None

    # Owner/editor bypass FIRST — unaffected by Redis outages
    if request.user.is_authenticated:
        if user_can_manage_media(request.user, media):
            context["CAN_DELETE_MEDIA"] = True
            context["CAN_EDIT_MEDIA"] = True
            context["CAN_DELETE_COMMENTS"] = True
            can_see_restricted_media = True

    if media.state == "restricted" and not can_see_restricted_media:
        from files.token_utils import (
            authenticate_restricted_media,
            validate_token,
        )

        media_uid = media.uid_hex
        ip = get_client_ip(request)

        # Check session token on GET (avoid re-prompting)
        session_token = request.session.get(f"media_token_{media.friendly_token}")
        if session_token and validate_token(session_token, media_uid):
            can_see_restricted_media = True
            media_access_token = session_token
        elif session_token:
            # Stale session token — clean up
            request.session.pop(f"media_token_{media.friendly_token}", None)

        # Handle password POST
        if not can_see_restricted_media and request.POST.get("password"):
            try:
                token, error = authenticate_restricted_media(media, request.POST.get("password"), ip)
            except Exception as capture_error:
                logger.exception("Failed to generate token for media %s", media.friendly_token)
                capture_unexpected_exception(capture_error)
                wrong_password_provided = True
                error = None
                token = None

            if error:
                if error["status_code"] == 429:
                    rate_limited = True
                else:
                    wrong_password_provided = True
            elif token:
                request.session[f"media_token_{media.friendly_token}"] = token
                media_access_token = token
                can_see_restricted_media = True

    context["can_see_restricted_media"] = can_see_restricted_media
    context["wrong_password_provided"] = wrong_password_provided
    context["rate_limited"] = rate_limited
    context["media_access_token"] = media_access_token
    context["is_media_allowed_type"] = is_media_allowed_type(media)

    if media.state in {"public", "unlisted"} or can_see_restricted_media:
        from cms.analytics import allow_media_analytics

        allow_media_analytics(request, media, "page")

    response = render(request, template, context)
    if media.state in {"private", "restricted", "unlisted"}:
        response["Referrer-Policy"] = "no-referrer"
        response["Cache-Control"] = "no-store"
    return response


#########################
# Old URLs related


def view_old_media(request, user, video):
    url = f"/Members/{user}/videos/{video}"
    media = Media.objects.filter(existing_urls__url__in=[url]).first()
    if not media:
        return HttpResponseRedirect("/")
    request.GET = request.GET.copy()
    request.GET["m"] = media.friendly_token
    return view_media(request)


@xframe_options_exempt
@csp_replace({"frame-ancestors": None})
@csp_replace({"frame-ancestors": None}, REPORT_ONLY=True)
def embed_old_media(request, user, video):
    url = f"/Members/{user}/videos/{video}"
    media = Media.objects.filter(existing_urls__url__in=[url]).first()
    if not media:
        return HttpResponseRedirect("/")
    request.GET = request.GET.copy()
    request.GET["m"] = media.friendly_token
    return embed_media(request)


#########################


def cleanup_hls_directory_for_media(media):
    """Remove all on-disk HLS output for `media`, versioned and legacy alike.

    Targets HLS_DIR/<uid> directly rather than deriving the directory from
    hls_file's parent: create_hls nests output one level deeper as
    HLS_DIR/<uid>/<version>/, and hls_file's parent under that layout is
    HLS_DIR/<uid>/<version> (not a direct child of HLS_DIR), which used to
    make an older direct-child check silently skip cleanup. Targeting the
    uid directory itself removes both the versioned tree and any legacy
    flat-layout output in one pass, and works even if hls_file is empty.

    Failure policy: best-effort, non-blocking, matching the sibling cleanup
    blocks (original file, encodings, preview file) in the calling
    media-replace flow. A failed rmtree is logged, not raised, so it never
    aborts the replace; the next create_hls run writes a new versioned
    subdirectory regardless, so any leftover directory is orphaned disk
    usage rather than a correctness or cache-busting problem.
    """
    hls_dir_setting = getattr(settings, "HLS_DIR", None)
    if not hls_dir_setting:
        logger.warning(f"HLS_DIR setting not configured, skipping HLS cleanup for media {media.friendly_token}")
        return

    try:
        hls_base_dir = Path(hls_dir_setting).resolve()
        hls_uid_dir = (hls_base_dir / media.uid.hex).resolve()

        # Security checks:
        # 1. Ensure the uid directory is within HLS_DIR
        # 2. Ensure it's a direct child of HLS_DIR (not deeply nested)
        # 3. Prevent directory traversal outside HLS_DIR
        try:
            is_within_hls_dir = hls_uid_dir.is_relative_to(hls_base_dir)
        except AttributeError:
            # Fallback for Python < 3.9
            try:
                is_within_hls_dir = hls_base_dir in hls_uid_dir.parents or hls_base_dir == hls_uid_dir
            except ValueError:
                is_within_hls_dir = False

        is_direct_child = hls_uid_dir.parent == hls_base_dir

        if is_within_hls_dir and is_direct_child:
            if hls_uid_dir.exists():
                shutil.rmtree(hls_uid_dir)
        else:
            logger.warning(
                f"Attempted directory traversal or invalid HLS path: {hls_uid_dir} "
                f"(expected direct child of {hls_base_dir}) "
                f"for media {media.friendly_token}"
            )
    except Exception as e:
        logger.error(
            f"Failed to remove HLS directory for media {media.friendly_token} (hls_file={media.hls_file}): {e}",
            exc_info=True,
        )
        capture_unexpected_exception(e)


@login_required
def edit_media(request):
    friendly_token = request.GET.get("m", "").strip()
    if not friendly_token:
        return HttpResponseRedirect("/")
    media = Media.objects.filter(friendly_token=friendly_token).first()
    if not media:
        return HttpResponseRedirect("/")

    if not (request.user == media.user or is_mediacms_editor(request.user) or is_mediacms_manager(request.user)):
        return HttpResponseRedirect("/")
    # redirect to media page if invalid type
    if not is_media_allowed_type(media):
        return HttpResponseRedirect(media.get_absolute_url())

    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "media_edit")
    if request.method == "POST":
        action = request.POST.get("action", "submit").strip().lower()
        if action == "draft":
            metadata = form_data_to_draft_metadata(request.POST)
            license_error = draft_license_error(metadata)
            if license_error:
                return JsonResponse(
                    {"success": False, "errors": {"custom_license": [license_error]}},
                    status=400,
                )
            apply_media_draft(media, metadata, request.user)
            messages.add_message(request, messages.INFO, "Media draft was saved!")
            draft_url = reverse("get_user_media", kwargs={"username": request.user.username})
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                from cms.analytics import action_events

                return JsonResponse(
                    {
                        "success": True,
                        "url": draft_url,
                        "analytics_events": action_events(request, "media_draft_save", media=media),
                    }
                )
            from cms.analytics import queue_action

            queue_action(request, "media_draft_save", media=media)
            return HttpResponseRedirect(draft_url)

        form = MediaForm(request.user, request.POST, request.FILES, instance=media)
        if form.is_valid():
            # Set current user for FeaturedVideo signal tracking
            is_first_submission = media.is_draft or media.metadata_saved_at is None
            media._current_user = request.user
            media = form.save()
            apply_tags(media, form.cleaned_data.get("new_tags"), request.user)

            # Check if a new media file was uploaded through the tus endpoints
            session_key = f"media_file_updated_{media.friendly_token}"
            media_update_info = request.session.get(session_key, {})

            if media_update_info.get("updated"):
                from django.core.files import File

                # Get the temporary file path from session
                temp_file_path = media_update_info.get("temp_file_path")
                upload_file_path = media_update_info.get("upload_file_path")

                if not temp_file_path or not os.path.exists(temp_file_path):
                    logger.error(
                        f"Temporary uploaded file not found at {temp_file_path} for media {media.friendly_token}"
                    )
                    messages.add_message(
                        request,
                        messages.ERROR,
                        "Uploaded file not found. Please try uploading again.",
                    )
                    # Clean up pending upload directory before returning
                    try:
                        cleanup_temp_upload_files(temp_file_path, upload_file_path, media.friendly_token, logger)
                    except Exception as cleanup_error:
                        # Log cleanup errors but don't raise - we're already in error handling
                        logger.warning(
                            f"Failed to clean up pending upload for media {media.friendly_token}: {cleanup_error}"
                        )
                    # Clear the session flag
                    request.session.pop(session_key, None)
                    return HttpResponseRedirect(media.get_absolute_url())

                # Assign the new media file from temporary path
                # Note: We need to keep the file open during the save operation
                temp_file_handle = None
                try:
                    try:
                        temp_file_handle = open(temp_file_path, "rb")
                        myfile = File(temp_file_handle, name=os.path.basename(temp_file_path))
                        media.media_file = myfile
                        # File will be saved in the transaction below
                    except Exception as e:
                        logger.error(
                            f"Failed to assign new media file from {temp_file_path} for media {media.friendly_token}: {e}",
                            exc_info=True,
                        )
                        capture_unexpected_exception(e)
                        messages.add_message(request, messages.ERROR, "Failed to assign new media file")
                        return HttpResponseRedirect(media.get_absolute_url())

                    # Clean up old files and encodings
                    # Use original_file_path which is the media file when the upload session started
                    original_file_path = media_update_info.get("original_file_path")
                    if original_file_path and os.path.exists(original_file_path):
                        try:
                            # Resolve MEDIA_ROOT and original_file_path for directory traversal protection
                            media_root = Path(settings.MEDIA_ROOT).resolve()
                            original_file_resolved = Path(original_file_path).resolve()

                            # Verify original_file_path is within MEDIA_ROOT
                            try:
                                is_safe = original_file_resolved.is_relative_to(media_root)
                            except AttributeError:
                                # Fallback for Python < 3.9
                                try:
                                    is_safe = os.path.commonpath([media_root, original_file_resolved]) == str(
                                        media_root
                                    )
                                except ValueError:
                                    is_safe = False

                            if is_safe:
                                rm_file(original_file_path)
                            else:
                                logger.error(
                                    f"Attempted directory traversal: original_file_path {original_file_resolved} is outside MEDIA_ROOT "
                                    f"for media {media.friendly_token}"
                                )
                        except Exception as e:
                            logger.error(
                                f"Failed to remove original media file {original_file_path} for media {media.friendly_token}: {e}",
                                exc_info=True,
                            )
                            capture_unexpected_exception(e)

                    # Delete old encodings and HLS files
                    from files.models import Encoding

                    old_encodings = Encoding.objects.filter(media=media)
                    for encoding in old_encodings:
                        try:
                            if encoding.media_file and os.path.exists(encoding.media_file.path):
                                rm_file(encoding.media_file.path)
                        except Exception as e:
                            logger.error(
                                f"Failed to remove encoding file {encoding.media_file.path if encoding.media_file else 'unknown'} "
                                f"for encoding {encoding.id} of media {media.friendly_token}: {e}",
                                exc_info=True,
                            )
                            capture_unexpected_exception(e)
                    old_encodings.delete()

                    # Delete old HLS files if they exist (with directory traversal protection).
                    cleanup_hls_directory_for_media(media)

                    # Delete preview_file_path if it exists (with directory traversal protection)
                    if media.preview_file_path:
                        try:
                            # Resolve MEDIA_ROOT and preview file path
                            media_root = Path(settings.MEDIA_ROOT).resolve()

                            # Handle both absolute and relative preview paths
                            preview_path_input = Path(media.preview_file_path)
                            if preview_path_input.is_absolute():
                                preview_path = preview_path_input.resolve()
                            else:
                                preview_path = (media_root / preview_path_input).resolve()

                            # Ensure the resolved preview path is within MEDIA_ROOT
                            # Use try-except for is_relative_to compatibility (Python 3.9+)
                            try:
                                is_safe = preview_path.is_relative_to(media_root)
                            except AttributeError:
                                # Fallback for Python < 3.9: use commonpath check
                                try:
                                    is_safe = os.path.commonpath([media_root, preview_path]) == str(media_root)
                                except ValueError:
                                    # Different drives on Windows
                                    is_safe = False

                            if is_safe:
                                if preview_path.exists():
                                    preview_path.unlink()
                            else:
                                logger.warning(
                                    f"Attempted directory traversal: Preview file {preview_path} is outside MEDIA_ROOT "
                                    f"for media {media.friendly_token}"
                                )
                        except Exception as e:
                            logger.error(
                                f"Failed to remove preview file {media.preview_file_path} for media {media.friendly_token}: {e}",
                                exc_info=True,
                            )
                            capture_unexpected_exception(e)

                    # Wrap DB updates in transaction.atomic() for consistency
                    try:
                        with transaction.atomic():
                            # Reset encoding-related fields and save the new media_file
                            media.hls_file = ""
                            media.preview_file_path = ""
                            # Bump edit_date to invalidate caches/CDNs
                            media.edit_date = timezone.now()
                            media.save(
                                update_fields=[
                                    "media_file",  # Save the new media file
                                    "hls_file",
                                    "preview_file_path",
                                    "edit_date",
                                ]
                            )
                            set_encoding_status(media, "pending")

                            # Now trigger re-encoding
                            from files import tasks

                            tasks.media_init.apply_async(args=[media.friendly_token], countdown=5)
                    except Exception as e:
                        logger.error(
                            f"Failed to update media {media.friendly_token} during re-encode preparation: {e}",
                            exc_info=True,
                        )
                        capture_unexpected_exception(e)
                        messages.add_message(
                            request,
                            messages.ERROR,
                            "Failed to prepare media for re-encoding",
                        )
                        return HttpResponseRedirect(media.get_absolute_url())
                finally:
                    # Always close the temporary file handle on all paths (including early returns)
                    if temp_file_handle:
                        try:
                            temp_file_handle.close()
                        except Exception as close_error:
                            logger.warning(
                                f"Failed to close temporary file handle for media {media.friendly_token}: {close_error}"
                            )

                    # Always clean up temporary upload files (on success AND error paths)
                    cleanup_temp_upload_files(temp_file_path, upload_file_path, media.friendly_token, logger)

                    # Always clear the session flag to prevent stale session state
                    request.session.pop(session_key, None)

                messages.add_message(request, messages.INFO, "Media was edited and will be re-encoded!")
            else:
                messages.add_message(request, messages.INFO, "Media was edited!")

            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                from cms.analytics import action_events

                events = action_events(request, "media_submit" if is_first_submission else "media_update", media=media)
                if media_update_info.get("updated"):
                    events += action_events(request, "media_file_replace", media=media)
                return JsonResponse({"success": True, "url": media.get_absolute_url(), "analytics_events": events})

            from cms.analytics import queue_action

            queue_action(request, "media_submit" if is_first_submission else "media_update", media=media)
            if media_update_info.get("updated"):
                queue_action(request, "media_file_replace", media=media)

            return HttpResponseRedirect(media.get_absolute_url())
        elif request.headers.get("x-requested-with") == "XMLHttpRequest":
            # Surface validation errors to the async add-media form instead of
            # re-rendering the legacy edit page.
            return JsonResponse({"success": False, "errors": form.errors}, status=400)
    else:
        form = MediaForm(request.user, instance=media)
    licenses = License.objects.filter()
    licenses_dict = {}
    for license in licenses:
        licenses_dict[license.id] = {
            "id": license.id,
            "title": license.title,
            "allow_commercial": license.allow_commercial,
            "allow_modifications": license.allow_modifications,
        }
    # Get allowed video extensions from helper function
    video_extensions = get_allowed_video_extensions()

    template = resolve_template(request, "edit_media")
    context = {
        "form": form,
        "licenses": json.dumps(licenses_dict),
        "add_subtitle_url": media.add_subtitle_url,
        "allowed_extensions": json.dumps(video_extensions),
        "edit_media_page_config": _edit_media_page_config(request, form, media, licenses_dict, video_extensions),
    }
    return render(request, template, context)


@login_required
def add_subtitle(request):
    friendly_token = request.GET.get("m", "").strip()
    if not friendly_token:
        return HttpResponseRedirect("/")
    media = Media.objects.filter(friendly_token=friendly_token).first()
    if not media:
        return HttpResponseRedirect("/")

    if not (request.user == media.user or is_mediacms_editor(request.user) or is_mediacms_manager(request.user)):
        return HttpResponseRedirect("/")

    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "subtitles")
    if request.method == "POST":
        form = SubtitleForm(media, request.POST, request.FILES)
        if form.is_valid():
            subtitle = form.save()
            new_subtitle = Subtitle.objects.filter(id=subtitle.id).first()
            try:
                new_subtitle.convert_to_vtt()

                # UPDATE MEDIA VERSION WHEN SUBTITLE ADDED
                media.edit_date = timezone.now()
                media.save(update_fields=["edit_date"])

                messages.add_message(request, messages.INFO, "Subtitle was added!")
                from cms.analytics import queue_action

                queue_action(request, "subtitle_add", media=media)
                return HttpResponseRedirect(subtitle.media.get_absolute_url())
            except Exception:
                new_subtitle.delete()
                error_msg = "Invalid subtitle format. Use SubRip (.srt) and WebVTT (.vtt) files."
                form.add_error("subtitle_file", error_msg)
    else:
        form = SubtitleForm(media_item=media)
    subtitles = media.subtitles.all()
    context = {"media": media, "form": form, "subtitles": subtitles}
    return render(request, "cms/add_subtitle.html", context)


@login_required
def edit_subtitle(request):
    subtitle_id = request.GET.get("id", "").strip()
    action = request.GET.get("action", "").strip()
    if not subtitle_id:
        return HttpResponseRedirect("/")
    subtitle = Subtitle.objects.filter(id=subtitle_id).first()

    if not subtitle:
        return HttpResponseRedirect("/")

    if not (request.user == subtitle.user or is_mediacms_editor(request.user) or is_mediacms_manager(request.user)):
        return HttpResponseRedirect("/")

    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "subtitles")
    context = {"subtitle": subtitle, "action": action}

    if action == "download":
        response = HttpResponse(subtitle.subtitle_file.read(), content_type="text/vtt")
        filename = subtitle.subtitle_file.name.split("/")[-1]

        if not filename.endswith(".vtt"):
            filename = f"{filename}.vtt"

        print(filename)
        response["Content-Disposition"] = f"attachment; filename={filename}"

        return response

    if request.method == "GET":
        form = EditSubtitleForm(subtitle)
        context["form"] = form
    elif request.method == "POST":
        confirm = request.GET.get("confirm", "").strip()
        if confirm == "true":
            messages.add_message(request, messages.INFO, "Subtitle was deleted")
            redirect_url = subtitle.media.get_absolute_url()

            # Update the edit_date as the associated URL for this media file is affected by the edit_date of subtitles
            subtitle.media.edit_date = timezone.now()
            subtitle.media.save(update_fields=["edit_date"])
            subtitle.delete()
            from cms.analytics import queue_action

            queue_action(request, "subtitle_delete", media=subtitle.media)

            return HttpResponseRedirect(redirect_url)
        form = EditSubtitleForm(subtitle, request.POST)

        if form.is_valid():
            subtitle_text = form.cleaned_data["subtitle"]
            try:
                with open(subtitle.subtitle_file.path, "w", encoding="utf-8") as ff:
                    ff.write(subtitle_text)

                # CRITICAL FIX: Update media edit_date to bust cache
                subtitle.media.edit_date = timezone.now()
                subtitle.media.save(update_fields=["edit_date"])
                schedule_refresh_media_storage_usage(subtitle.media_id)

                messages.add_message(request, messages.INFO, "Subtitle was edited")
                from cms.analytics import queue_action

                queue_action(request, "subtitle_update", media=subtitle.media)
                return HttpResponseRedirect(subtitle.media.get_absolute_url())
            except Exception as e:
                logger.error(f"Failed to save subtitle edit for {subtitle.subtitle_file.path}: {str(e)}")
                form.add_error(None, f"Could not save subtitle: {str(e)}")
        else:
            if not form.data.get("subtitle"):
                form.add_error(None, "No subtitle content provided.")
    return render(request, "cms/edit_subtitle.html", context)


@xframe_options_exempt
@csp_replace({"frame-ancestors": None})
@csp_replace({"frame-ancestors": None}, REPORT_ONLY=True)
def embed_media(request):
    friendly_token = request.GET.get("m", "").strip()
    if not friendly_token:
        return HttpResponseRedirect("/")
    media = Media.objects.filter(friendly_token=friendly_token).first()
    if not media:
        return HttpResponseRedirect("/")
    get_user_or_session(request)

    context = {}
    context["media"] = friendly_token
    context["media_access_token"] = None

    if media.state == "private" and not (
        request.user.is_authenticated
        and (media.user_id == request.user.id or is_mediacms_editor(request.user) or is_mediacms_manager(request.user))
    ):
        return HttpResponse("Unauthorized", status=401)

    # Validate token for restricted media
    if media.state == "restricted":
        from files.token_utils import validate_token

        token = request.GET.get("token")
        media_uid = media.uid_hex
        if token and validate_token(token, media_uid):
            context["media_access_token"] = token
        else:
            response = HttpResponse("Unauthorized", status=401)
            response["Cache-Control"] = "no-store"
            return response

    from cms.analytics import allow_media_analytics

    allow_media_analytics(request, media, "embed")
    response = render(request, "cms/embed.html", context)
    if media.state in {"private", "restricted", "unlisted"}:
        response["Referrer-Policy"] = "no-referrer"
        response["Cache-Control"] = "no-store"
    return response


def view_playlist(request, friendly_token):
    try:
        playlist = Playlist.objects.get(friendly_token=friendly_token)
    except:
        playlist = None

    context = {}
    context["playlist"] = playlist
    if playlist:
        from cms.analytics import allow_playlist_analytics

        allow_playlist_analytics(request, playlist)
    return render(request, "cms/playlist.html", context)


class MediaList(APIView):
    # media listing views
    # this includes anonymous sessions GET
    permission_classes = (IsAuthorizedToAdd,)
    parser_classes = (JSONParser, MultiPartParser, FormParser, FileUploadParser)

    @extend_schema(responses=paginated(MediaSerializer))
    def get(self, request, format=None):
        # Show media
        params = self.request.query_params
        show_param = params.get("show", "")
        offset_param = params.get("offset", "")

        # Try cache for standard queries (no author, no offset, no recommended)
        author_param = params.get("author", "").strip()
        page_param = params.get("page", "1")
        cache_key = None
        page_num = None

        if not author_param and not offset_param and show_param != "recommended":
            try:
                page_num = int(page_param or "1")
                user_id = request.user.id if request.user.is_authenticated else None
                cache_key = get_media_list_cache_key(
                    show=show_param or "latest",
                    page=page_num,
                    user_id=user_id,
                    origin=get_request_cache_origin(request),
                )
                cached_result = get_cached_result(cache_key)
                if cached_result is not None:
                    if show_param == "featured" and page_num == 1:
                        cached_result = {
                            **cached_result,
                            "results": _attach_hero_playback_to_first_featured_item(
                                cached_result.get("results") or [], request=request
                            ),
                        }
                    return Response(cached_result)
            except ValueError, TypeError:
                pass  # Invalid page number, skip cache

        if author_param:
            user_queryset = User.objects.all()
            user = get_object_or_404(user_queryset, username=author_param)
        if show_param == "recommended":
            pagination_class = FastPaginationWithoutCount
            media = show_recommended_media(request, limit=50)
        else:
            pagination_class = api_settings.DEFAULT_PAGINATION_CLASS
            if author_param:
                from .helpers import can_view_all_user_media

                if can_view_all_user_media(self.request.user, user):
                    # Owners, managers, curators, and superusers see ALL videos (including private, unlisted, restricted)
                    basic_query = Q(user=user)
                else:
                    # Everyone else sees only the user's Listed media
                    basic_query = Q(listed_q(), user=user)
            else:
                basic_query = listed_q()

            if show_param == "latest":
                media = Media.objects.filter(basic_query).order_by("-add_date")
            elif show_param == "featured":
                media = _build_featured_queryset()
            else:
                media = Media.objects.filter(basic_query).order_by("-add_date")
        paginator = pagination_class()
        if offset_param:
            media = media[int(offset_param) :]
        if show_param != "recommended":
            media = media.select_related("user").prefetch_related(
                "category",
                "topics",
            )
        page = paginator.paginate_queryset(media, request)

        serializer = MediaSerializer(page, many=True, context={"request": request})
        response_data = paginator.get_paginated_response(serializer.data)

        # Cache the response for standard queries
        if cache_key and not author_param and not offset_param and show_param != "recommended":
            set_cached_result(cache_key, deepcopy(response_data.data), MEDIA_LIST_TIMEOUT)

        if show_param == "featured" and page_num == 1:
            response_data.data["results"] = _attach_hero_playback_to_first_featured_item(
                response_data.data.get("results") or [], request=request
            )

        return response_data

    @extend_schema(request=MediaSerializer, responses={201: MediaSerializer})
    def post(self, request, format=None):
        # Add new media
        serializer = MediaSerializer(data=request.data, context={"request": request})
        if serializer.is_valid():
            media_file = request.data["media_file"]
            media = serializer.save(user=request.user, media_file=media_file, metadata_saved_at=timezone.now())
            from uploader.views import record_upload

            record_upload(request, media)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class MediaDetail(APIView):
    """
    Retrieve, update or delete a snippet instance.
    """

    permission_classes = (permissions.IsAuthenticatedOrReadOnly, IsUserOrEditor)
    parser_classes = (JSONParser, MultiPartParser, FormParser, FileUploadParser)

    def get_object(self, friendly_token, token=None):
        friendly_token = clean_friendly_token(friendly_token)
        try:
            media = (
                Media.objects.select_related("user", "license")
                .prefetch_related(
                    "category",
                    "topics",
                    "tags",
                    "content_sensitivity",
                    "subtitles__language",
                    "encodings__profile",
                    "community_impacts__user",
                )
                .get(friendly_token=friendly_token)
            )
            # this need be explicitly called, and will call
            # has_object_permission() after has_permission has succeeded
            self.check_object_permissions(self.request, media)
            # Handle PRIVATE media first (only owner/editor can access)
            if media.state == "private" and not (
                self.request.user == media.user
                or is_mediacms_editor(self.request.user)
                or is_curator(self.request.user)
            ):
                return Response(
                    {"detail": "media is private"},
                    status=status.HTTP_401_UNAUTHORIZED,
                )

            # Handle RESTRICTED media — owner/editor/manager bypass FIRST
            elif media.state == "restricted" and not (
                self.request.user == media.user
                or is_mediacms_editor(self.request.user)
                or is_mediacms_manager(self.request.user)
            ):
                from files.token_utils import validate_token

                media_uid = media.uid_hex
                if not token or not validate_token(token, media_uid):
                    return Response(
                        {"detail": "media is restricted"},
                        status=status.HTTP_401_UNAUTHORIZED,
                    )
            return media
        except PermissionDenied:
            return Response({"detail": "bad permissions"}, status=status.HTTP_401_UNAUTHORIZED)
        except Media.DoesNotExist:
            return Response(
                {"detail": "media file does not exist"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception as e:
            import logging

            logger = logging.getLogger(__name__)
            logger.error(f"Error retrieving media {friendly_token}: {str(e)}", exc_info=True)
            capture_unexpected_exception(e)
            return Response(
                {"detail": "error retrieving media"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @extend_schema(responses=SingleMediaSerializer)
    def get(self, request, friendly_token, format=None):
        # Get media details
        token = request.GET.get("token")

        # Try cache for public media only (not private/restricted)
        user_id = request.user.id if request.user.is_authenticated else None
        cache_key = get_media_detail_cache_key(friendly_token, user_id, origin=get_request_cache_origin(request))

        # Skip cache for token-protected requests
        if not token:
            cached_result = get_cached_result(cache_key)
            if cached_result is not None:
                return Response(cached_result)

        media = self.get_object(friendly_token, token=token)
        if isinstance(media, Response):
            return media

        serializer = SingleMediaSerializer(media, context={"request": request})
        if media.state in ["restricted", "private"]:
            related_media = []
        else:
            related_media = show_related_media(media, request=request, limit=100)
            related_media_serializer = MediaSerializer(related_media, many=True, context={"request": request})
            related_media = related_media_serializer.data
        ret = serializer.data
        ret["related_media"] = related_media

        # Cache public/unlisted media only
        if media.state in ["public", "unlisted"] and not token:
            set_cached_result(cache_key, ret, MEDIA_DETAIL_TIMEOUT)

        return Response(ret)

    def post(self, request, friendly_token, format=None):
        # superuser actions

        media = self.get_object(friendly_token)
        if isinstance(media, Response):  # eg permissionerror, check get_object()
            return media

        if not (is_mediacms_editor(request.user) or is_mediacms_manager(request.user)):
            return Response({"detail": "not allowed"}, status=status.HTTP_400_BAD_REQUEST)

        action = request.data.get("type")
        profiles_list = request.data.get("encoding_profiles")
        result = request.data.get("result", True)

        if action == "encode":
            valid_profiles = []
            if profiles_list:
                if isinstance(profiles_list, list):
                    for p in profiles_list:
                        p = EncodeProfile.objects.filter(id=p).first()
                        if p:
                            valid_profiles.append(p)
                elif isinstance(profiles_list, str):
                    try:
                        p = EncodeProfile.objects.filter(id=int(profiles_list)).first()
                        valid_profiles.append(p)
                    except ValueError:
                        return Response(
                            {"detail": "encoding_profiles must be int or list of ints of valid encode profiles"},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
            media.encode(profiles=valid_profiles)
            return Response({"detail": "media will be encoded"}, status=status.HTTP_201_CREATED)
        elif action == "review":
            review(media, bool(result), request.user)
            return Response({"detail": "media reviewed set"}, status=status.HTTP_201_CREATED)
        return Response(
            {"detail": "not valid action or no action specified"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    @extend_schema(request=MediaSerializer, responses={201: MediaSerializer})
    def put(self, request, friendly_token, format=None):
        # Update a media object
        media = self.get_object(friendly_token)
        if isinstance(media, Response):
            return media

        serializer = MediaSerializer(media, data=request.data, context={"request": request})
        if serializer.is_valid():
            serializer.save(user=request.user)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, friendly_token, format=None):
        # Delete a media object
        media = self.get_object(friendly_token)
        if isinstance(media, Response):
            return media
        media.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MediaActions(APIView):
    """
    Retrieve, update or delete a snippet instance.
    """

    permission_classes = (permissions.AllowAny,)
    parser_classes = (JSONParser,)

    def get_object(self, friendly_token):
        try:
            media = (
                Media.objects.select_related("user")
                .prefetch_related("encodings__profile")
                .get(friendly_token=friendly_token)
            )
            if media.state == "private" and self.request.user != media.user:
                return Response({"detail": "media is private"}, status=status.HTTP_400_BAD_REQUEST)
            return media
        except PermissionDenied:
            return Response({"detail": "bad permissions"}, status=status.HTTP_400_BAD_REQUEST)
        except Media.DoesNotExist:
            return Response(
                {"detail": "media file does not exist"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception as e:
            # Log the actual error for debugging
            import logging

            logger = logging.getLogger(__name__)
            logger.error(f"Error retrieving media {friendly_token}: {str(e)}", exc_info=True)
            capture_unexpected_exception(e)
            return Response(
                {"detail": "error retrieving media"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def get(self, request, friendly_token, format=None):
        # GET: only show reported messages
        media = self.get_object(friendly_token)

        if isinstance(media, Response):
            return media

        if not (request.user == media.user or is_mediacms_editor(request.user) or is_mediacms_manager(request.user)):
            return Response({"detail": "not allowed"}, status=status.HTTP_400_BAD_REQUEST)

        ret = {}
        reported = MediaAction.objects.filter(media=media, action="report")
        ret["reported"] = []
        for rep in reported:
            item = {"reported_date": rep.action_date, "reason": rep.extra_info}
            ret["reported"].append(item)

        return Response(ret, status=status.HTTP_200_OK)

    def post(self, request, friendly_token, format=None):
        # POST actions, as like/dislike/report
        media = self.get_object(friendly_token)
        if isinstance(media, Response):
            return media

        action = request.data.get("type")
        extra = request.data.get("extra_info")
        if request.user.is_anonymous:
            if action not in settings.ALLOW_ANONYMOUS_ACTIONS:
                return Response(
                    {"detail": "action allowed on logged in users only"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        if action:
            if action in ("like", "dislike"):
                # Handle like/dislike synchronously so the response reflects
                # the actual outcome and the cache is invalidated immediately.
                return self._handle_like_dislike(request, media, action)

            user_or_session = get_user_or_session(request)
            if action == "report":
                # Stored before the response so a retraction that follows cannot
                # overtake a queued report.
                saved = save_user_action(
                    user_or_session,
                    friendly_token=media.friendly_token,
                    action=action,
                    extra_info=extra,
                )
                if not saved:
                    return Response({"detail": "action already performed"}, status=status.HTTP_200_OK)
                return Response({"detail": "action received"}, status=status.HTTP_201_CREATED)

            save_user_action.delay(
                user_or_session,
                friendly_token=media.friendly_token,
                action=action,
                extra_info=extra,
            )

            return Response({"detail": "action received"}, status=status.HTTP_201_CREATED)
        else:
            return Response({"detail": "no action specified"}, status=status.HTTP_400_BAD_REQUEST)

    def _handle_like_dislike(self, request, media, action):
        """Process like/dislike inline and return the updated count."""
        from actions.models import MediaAction

        user = request.user if request.user.is_authenticated else None
        session_key = None
        if not user:
            if not request.session.session_key:
                request.session.save()
            session_key = request.session.session_key

        if not user and not session_key:
            return Response({"detail": "action not allowed"}, status=status.HTTP_400_BAD_REQUEST)

        remote_ip = get_remote_ip(request)
        if not pre_save_action(media=media, user=user, session_key=session_key, action=action, remote_ip=remote_ip):
            # Already performed this action — return current count without error
            media.refresh_from_db()
            return Response(
                {"detail": "action already performed", "likes": media.likes, "dislikes": media.dislikes},
                status=status.HTTP_200_OK,
            )

        with transaction.atomic():
            media_action = MediaAction.objects.create(
                user=user,
                session_key=session_key,
                media=media,
                action=action,
                remote_ip=remote_ip,
            )

            if action == "like":
                Media.objects.filter(pk=media.pk).update(likes=F("likes") + 1)
                if user:
                    emit(
                        "media.liked",
                        actor=user,
                        payload={"media_id": media.pk, "media_action_id": media_action.pk},
                    )
            else:
                Media.objects.filter(pk=media.pk).update(dislikes=F("dislikes") + 1)

        invalidate_media_cache(media.friendly_token)

        media.refresh_from_db()
        return Response(
            {"detail": "action received", "likes": media.likes, "dislikes": media.dislikes},
            status=status.HTTP_201_CREATED,
        )

    def _handle_like_dislike_removal(self, request, media, action):
        """Remove a user's like/dislike and return the updated count."""
        from actions.models import MediaAction

        user = request.user if request.user.is_authenticated else None
        session_key = None
        if not user:
            if not request.session.session_key:
                request.session.save()
            session_key = request.session.session_key

        if not user and not session_key:
            return Response({"detail": "action not allowed"}, status=status.HTTP_400_BAD_REQUEST)

        action_query = MediaAction.objects.filter(media=media, action=action)
        action_query = action_query.filter(user=user) if user else action_query.filter(session_key=session_key)

        deleted_count, _ = action_query.delete()
        if deleted_count:
            if action == "like":
                Media.objects.filter(pk=media.pk).update(likes=Case(When(likes__gt=0, then=F("likes") - 1), default=0))
            else:
                Media.objects.filter(pk=media.pk).update(
                    dislikes=Case(When(dislikes__gt=0, then=F("dislikes") - 1), default=0)
                )
            invalidate_media_cache(media.friendly_token)

        media.refresh_from_db()
        return Response(
            {"detail": "action removed", "likes": media.likes, "dislikes": media.dislikes},
            status=status.HTTP_200_OK,
        )

    def _handle_report_retraction(self, request, media):
        """Remove the signed-in viewer's own report and its count."""
        if not request.user.is_authenticated:
            return Response(
                {"detail": "action allowed on logged in users only"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        deleted_count, _ = MediaAction.objects.filter(media=media, action="report", user=request.user).delete()
        if not deleted_count:
            return Response({"detail": "no report to retract"}, status=status.HTTP_200_OK)

        recount_reported_times([media.pk])
        invalidate_media_cache(media.friendly_token)
        return Response({"detail": "report retracted"}, status=status.HTTP_200_OK)

    def delete(self, request, friendly_token, format=None):
        action = request.data.get("type")
        if action == "retract_report":
            # Reports can make the media private. The viewer must still be able
            # to withdraw theirs, so this lookup skips the private-media guard.
            # The retraction only touches rows owned by the signed-in viewer.
            media = Media.objects.filter(friendly_token=friendly_token).first()
            if not media:
                return Response({"detail": "media file does not exist"}, status=status.HTTP_404_NOT_FOUND)
            return self._handle_report_retraction(request, media)

        media = self.get_object(friendly_token)
        if isinstance(media, Response):
            return media

        if action in ("like", "dislike"):
            return self._handle_like_dislike_removal(request, media, action)

        if not request.user.is_superuser:
            return Response({"detail": "not allowed"}, status=status.HTTP_400_BAD_REQUEST)

        if action:
            if action == "report":  # delete reported actions
                MediaAction.objects.filter(media=media, action="report").delete()
                recount_reported_times([media.pk])
                invalidate_media_cache(media.friendly_token)
                return Response(
                    {"detail": "reset reported times counter"},
                    status=status.HTTP_201_CREATED,
                )
        else:
            return Response({"detail": "no action specified"}, status=status.HTTP_400_BAD_REQUEST)

    def put(self, request, friendly_token, format=None):
        # Admin actions
        media = self.get_object(friendly_token)
        if isinstance(media, Response):
            return media

        if not request.user.is_superuser:
            return Response({"detail": "not allowed"}, status=status.HTTP_400_BAD_REQUEST)

        action = request.data.get("type")
        if action == "feature":
            media._current_user = request.user
            media.featured = True
            media.save(update_fields=["featured"])
            return Response({"detail": "media featured"}, status=status.HTTP_201_CREATED)
        elif action == "unfeature":
            media.featured = False
            media.save(update_fields=["featured"])
            return Response({"detail": "media unfeatured"}, status=status.HTTP_201_CREATED)
        return Response(
            {"detail": "not valid action or no action specified"},
            status=status.HTTP_400_BAD_REQUEST,
        )


class MediaPasswordView(APIView):
    """Validate password for restricted media and issue an access token."""

    permission_classes = (permissions.AllowAny,)
    parser_classes = (JSONParser,)

    def post(self, request, friendly_token):
        from files.token_utils import (
            authenticate_restricted_media,
            generate_token,
        )

        friendly_token = clean_friendly_token(friendly_token)
        try:
            media = Media.objects.get(friendly_token=friendly_token)
        except Media.DoesNotExist:
            return Response({"detail": "media not found"}, status=status.HTTP_404_NOT_FOUND)

        if media.state != "restricted":
            return Response({"detail": "media is not restricted"}, status=status.HTTP_400_BAD_REQUEST)

        # Owner/editor/manager bypass — no password needed
        if request.user.is_authenticated:
            if request.user == media.user or is_mediacms_editor(request.user) or is_mediacms_manager(request.user):
                try:
                    token = generate_token(media.uid_hex)
                    request.session[f"media_token_{media.friendly_token}"] = token
                    return Response({"token": token}, status=status.HTTP_200_OK)
                except Exception as error:
                    logger.exception("Failed to generate token for media %s", media.friendly_token)
                    capture_unexpected_exception(error)
                    return Response(
                        {"detail": "Server error generating token."},
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    )

        # Authenticated non-owners share IP-keyed rate limit bucket with anonymous users
        ip = get_client_ip(request)
        password = request.data.get("password", "")

        try:
            token, error = authenticate_restricted_media(media, password, ip)
        except Exception as error:
            logger.exception("Failed to generate token for media %s", media.friendly_token)
            capture_unexpected_exception(error)
            return Response(
                {"detail": "Server error generating token."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        if error:
            return Response({"detail": error["detail"]}, status=error["status_code"])

        request.session[f"media_token_{media.friendly_token}"] = token
        return Response({"token": token}, status=status.HTTP_200_OK)


class MediaSearch(APIView):
    parser_classes = (JSONParser,)

    def _getlist(self, params, *keys):
        values = []
        for key in keys:
            values.extend(value.strip() for value in params.getlist(key) if value.strip())
        return values

    def _resolve_language_codes(self, values):
        if not values:
            return []

        languages = Language.objects.exclude(code__in=["automatic", "automatic-translation"]).values_list(
            "code", "title"
        )
        valid_codes = set()
        code_by_title = {}
        for code, title in languages:
            valid_codes.add(code)
            code_by_title[title] = code

        return [
            value if value in valid_codes else code_by_title[value]
            for value in values
            if value in valid_codes or value in code_by_title
        ]

    def _resolve_country_codes(self, values):
        country_by_title = {title: code for code, title in lists.video_countries}
        return [country_by_title[value] for value in values if value in country_by_title]

    @extend_schema(responses=paginated(MediaSearchSerializer))
    def get(self, request, format=None):
        params = self.request.query_params
        params.get("show", "")
        query = params.get("q", "").strip().lower()
        category = self._getlist(params, "category", "c")
        tag = self._getlist(params, "tag", "t")
        language = self._getlist(params, "language")
        country = self._getlist(params, "country")
        topic = self._getlist(params, "topic")

        ordering = params.get("ordering", "").strip()
        sort_by = params.get("sort_by", "").strip()
        media_type = params.get("media_type", "").strip()
        params.get("add_date", "").strip()
        params.get("edit_date", "").strip()

        author = params.get("author", "").strip()

        license_values = self._getlist(params, "license")
        upload_date = params.get("upload_date", "").strip()

        subtitle_language = self._getlist(params, "subtitle_language")
        length = params.get("length", "").strip()
        award = params.get("award", "").strip()
        community_impact = self._getlist(params, "community_impact")

        sort_by_options = ["title", "add_date", "edit_date", "views", "likes", "comment_count", "featured_date"]
        sort_by_requested = sort_by in sort_by_options
        if not sort_by_requested:
            sort_by = "add_date"
        ordering = "" if ordering == "asc" else "-"

        if media_type not in ["video", "image", "audio", "pdf"]:
            media_type = None

        if not (
            query
            or category
            or tag
            or language
            or country
            or topic
            or subtitle_language
            or length
            or award
            or community_impact
            or media_type
            or license_values
            or upload_date
        ):
            ret = {}
            return Response(ret, status=status.HTTP_200_OK)

        media = Media.objects.listed()

        exact_query = None
        if query:
            query = clean_query(query)
            q_parts = [q_part.rstrip("y") for q_part in query.split() if q_part not in STOP_WORDS]
            if q_parts:
                query = SearchQuery(q_parts[0] + ":*", search_type="raw")
                # The same terms without the prefix wildcard. "train:*" also
                # matches "training", "trainer" and "trained", so a whole-word
                # hit needs to be separable from a prefix-only hit when ranking.
                exact_query = SearchQuery(q_parts[0], search_type="raw")
                for part in q_parts[1:]:
                    query &= SearchQuery(part + ":*", search_type="raw")
                    exact_query &= SearchQuery(part, search_type="raw")
            else:
                query = None
        if query:
            media = media.filter(search=query)

        if tag:
            media = media.filter(tags__title__in=tag).distinct()

        if category:
            media = media.filter(category__title__in=category).distinct()

        if topic:
            media = media.filter(topics__title__in=topic).distinct()

        if language:
            media = media.filter(media_language__in=self._resolve_language_codes(language))

        if country:
            media = media.filter(media_country__in=self._resolve_country_codes(country))

        if subtitle_language:
            media = media.filter(subtitles__language__code__in=subtitle_language).distinct()

        if length:
            if length == "less_than_10":
                media = media.filter(duration__lt=600)
            elif length == "more_than_10":
                media = media.filter(duration__gte=600)

        if award:
            if award == "yes":
                media = media.filter(
                    community_impacts__status=CommunityImpact.APPROVED,
                    community_impacts__category__in=[
                        CommunityImpact.SCREENING,
                        CommunityImpact.FEATURED,
                        CommunityImpact.AWARD,
                    ],
                ).distinct()

        if community_impact:
            media = media.filter(community_impact_search_filter(community_impact))

        if media_type:
            media = media.filter(media_type=media_type)

        if author:
            media = media.filter(user__username=author)

        if license_values:
            license_ids = [int(value) for value in license_values if value.isdecimal()]
            license_query = Q(license_id__in=license_ids)
            if "no_license" in license_values:
                license_query |= Q(license=None)
            media = media.filter(license_query)

        if upload_date:
            gte = lte = None
            if upload_date == "today":
                gte = datetime.now().date()
            if upload_date == "this_week":
                gte = datetime.now() - timedelta(days=7)
            if upload_date == "this_month":
                year = datetime.now().date().year
                month = datetime.now().date().month
                gte = datetime(year, month, 1)
            if upload_date == "this_year":
                year = datetime.now().date().year
                gte = datetime(year, 1, 1)
            if lte:
                media = media.filter(add_date__lte=lte)
            if gte:
                media = media.filter(add_date__gte=gte)

        if sort_by == "featured_date":
            if ordering == "":
                media = media.order_by(F("featured_date").asc(nulls_last=True))
            else:
                media = media.order_by(F("featured_date").desc(nulls_last=True))
        elif query and not sort_by_requested:
            # A text query without an explicit sort order is a relevance
            # question: the visitor has the title and wants that film, not the
            # newest film that happens to mention the word. Whole-word hits
            # come first, then weighted relevance, then recency as the
            # tie-breaker so equally relevant results keep a stable order.
            media = media.annotate(
                exact_rank=SearchRank(F("search"), exact_query),
                search_rank=SearchRank(F("search"), query),
            ).order_by("-exact_rank", "-search_rank", "-add_date")
        else:
            media = media.order_by(f"{ordering}{sort_by}")

        if self.request.query_params.get("show", "").strip() == "titles":
            media = media.values("title")[:40]
            return Response(media, status=status.HTTP_200_OK)
        else:
            media = media.select_related("user").prefetch_related(
                "category",
                "topics",
            )
            # SmallPreviewPagination (else branch) is a strict superset of
            # the default PageNumberPagination: identical default page_size
            # (50) but additionally honours ?page_size= up to 10 so preview
            # callers (e.g. the global-search dropdown) can avoid pulling
            # the full default page and discarding most of it client-side.
            pagination_class = api_settings.DEFAULT_PAGINATION_CLASS if category or tag else SmallPreviewPagination
            paginator = pagination_class()
            page = paginator.paginate_queryset(media, request)
            serializer = MediaSearchSerializer(page, many=True, context={"request": request})
            return paginator.get_paginated_response(serializer.data)


class EncodeProfileList(APIView):
    @extend_schema(responses=EncodeProfileSerializer(many=True))
    def get(self, request, format=None):
        profiles = EncodeProfile.objects.all()
        serializer = EncodeProfileSerializer(profiles, many=True, context={"request": request})
        return Response(serializer.data)


class TasksList(APIView):
    # task listing view. Shows running tasks, plus
    permission_classes = (permissions.IsAdminUser,)

    def get(self, request, format=None):
        ret = list_tasks()
        return Response(ret)


class TaskDetail(APIView):
    """
    Cancel a task
    """

    permission_classes = (permissions.IsAdminUser,)

    def delete(self, request, uid, format=None):
        # revoke(uid, terminate=True)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PlaylistList(APIView):
    permission_classes = (permissions.IsAuthenticatedOrReadOnly, IsAuthorizedToAdd)
    parser_classes = (JSONParser, MultiPartParser, FormParser, FileUploadParser)

    @extend_schema(responses=paginated(PlaylistSerializer))
    def get(self, request, format=None):
        # SmallPreviewPagination: default page_size remains 50; ?page_size=
        # up to 10 is honoured for preview callers (e.g. global-search).
        paginator = SmallPreviewPagination()
        playlists = Playlist.objects.filter().prefetch_related("user")

        if "author" in self.request.query_params:
            author = self.request.query_params["author"].strip()
            playlists = playlists.filter(user__username=author)

        search = self.request.query_params.get("search", "").strip()
        if search:
            playlists = playlists.filter(title__icontains=search)

        # add_date is the natural ordering field and is db_index'd. Without an
        # explicit order_by, paginate_queryset can hand back different rows
        # for the same query depending on planner choice; that breaks the
        # global-search preview (page_size=4) where the cursor is stable per
        # keystroke and breaks plain ?page=2 too.
        playlists = playlists.order_by("-add_date")

        page = paginator.paginate_queryset(playlists, request)

        serializer = PlaylistSerializer(page, many=True, context={"request": request})
        return paginator.get_paginated_response(serializer.data)

    @extend_schema(request=PlaylistSerializer, responses={201: PlaylistSerializer})
    def post(self, request, format=None):
        serializer = PlaylistSerializer(data=request.data, context={"request": request})
        if serializer.is_valid():
            serializer.save(user=request.user)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class PlaylistDetail(APIView):
    """ """

    permission_classes = (permissions.IsAuthenticatedOrReadOnly, IsUserOrEditor)
    parser_classes = (JSONParser, MultiPartParser, FormParser, FileUploadParser)

    def get_playlist(self, friendly_token):
        try:
            playlist = Playlist.objects.get(friendly_token=friendly_token)
            self.check_object_permissions(self.request, playlist)
            return playlist
        except PermissionDenied:
            return Response({"detail": "not enough permissions"}, status=status.HTTP_400_BAD_REQUEST)
        except:
            return Response(
                {"detail": "Playlist does not exist"},
                status=status.HTTP_400_BAD_REQUEST,
            )

    def get_entries(self, request, playlist, media):
        """Return the rows of `media` on `playlist` that a remove or ordering request acts on.

        `playlist_media_id` names one copy of a film listed more than once.
        Without it every copy is returned: the film page's toggle means the
        film is not on the playlist at all.
        """
        entries = PlaylistMedia.objects.filter(playlist=playlist, media=media)
        if "playlist_media_id" not in request.data:
            return entries
        # A sent but null or blank id is rejected, never read as "every copy".
        entry = PlaylistEntrySerializer(data=request.data)
        entry.is_valid(raise_exception=True)
        entries = entries.filter(pk=entry.validated_data["playlist_media_id"])
        if not entries.exists():
            raise ValidationError({"playlist_media_id": ["Not an entry of this media on this playlist."]})
        return entries

    @extend_schema(responses=PlaylistDetailSerializer)
    def get(self, request, friendly_token, format=None):
        # Try cache first
        user_id = request.user.id if request.user.is_authenticated else None
        cache_key = get_playlist_detail_cache_key(friendly_token, user_id, origin=get_request_cache_origin(request))
        cached_result = get_cached_result(cache_key)
        if cached_result is not None:
            return Response(cached_result)

        playlist = self.get_playlist(friendly_token)
        if isinstance(playlist, Response):
            return playlist

        serializer = PlaylistDetailSerializer(playlist, context={"request": request})

        # The same visibility rule drives the serializer's count and cover,
        # so the list, count, and cover always agree for this viewer.
        playlist_media_queryset = (
            playlist.visible_playlist_media(request.user)
            .select_related("media__user", "media__license")
            .prefetch_related(
                "media__category",
                "media__topics",
                "media__tags",
            )
        )
        entries = list(playlist_media_queryset)
        playlist_media = MediaSerializer(
            [entry.media for entry in entries], many=True, context={"request": request}
        ).data
        # A film can be listed twice, so the row id is what tells its copies apart.
        for item, entry in zip(playlist_media, entries, strict=True):
            item["playlist_media_id"] = entry.pk

        ret = serializer.data
        ret["playlist_media"] = playlist_media
        # needed for index page featured
        ret["results"] = playlist_media[:8]

        # Cache the result
        set_cached_result(cache_key, ret, PLAYLIST_DETAIL_TIMEOUT)

        return Response(ret)

    @extend_schema(request=PlaylistDetailSerializer, responses={201: PlaylistDetailSerializer})
    def post(self, request, friendly_token, format=None):
        playlist = self.get_playlist(friendly_token)
        if isinstance(playlist, Response):
            return playlist
        # Partial update that keeps the existing owner: IsUserOrEditor also
        # allows editors/managers to write, and reassigning user on save would
        # silently transfer ownership to them.
        serializer = PlaylistDetailSerializer(playlist, data=request.data, partial=True, context={"request": request})
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def put(self, request, friendly_token, format=None):
        playlist = self.get_playlist(friendly_token)
        if isinstance(playlist, Response):
            return playlist
        action = request.data.get("type")
        media_friendly_token = request.data.get("media_friendly_token")
        ordering = 0
        if request.data.get("ordering"):
            with contextlib.suppress(ValueError):
                ordering = int(request.data.get("ordering"))

        if action in ["add", "remove", "ordering"]:
            # Import helper functions
            from .helpers import can_user_see_video_in_playlist, is_advanced_user

            # Determine media query based on user permissions
            if is_advanced_user(request.user) and playlist.user == request.user:
                # Advanced users can add public, unlisted, and restricted videos
                media = (
                    Media.objects.filter(friendly_token=media_friendly_token, media_type="video")
                    .exclude(state="private")
                    .first()
                )
            else:
                # Regular users can only add public videos (existing behavior)
                media = Media.objects.filter(
                    friendly_token=media_friendly_token,
                    media_type="video",
                    state="public",
                ).first()

            if media:
                # Additional access check - ensure user can see this video in playlist
                if not can_user_see_video_in_playlist(request.user, media):
                    return Response(
                        {"detail": "insufficient permissions to access this video"},
                        status=status.HTTP_403_FORBIDDEN,
                    )

                if action == "add":
                    media_in_playlist = PlaylistMedia.objects.filter(playlist=playlist).count()
                    if media_in_playlist >= settings.MAX_MEDIA_PER_PLAYLIST:
                        return Response(
                            {"detail": "max number of media for a Playlist reached"},
                            status=status.HTTP_400_BAD_REQUEST,
                        )
                    else:
                        with transaction.atomic():
                            # Earlier releases could add a film twice, so reuse its first row and leave any others.
                            obj = PlaylistMedia.objects.filter(playlist=playlist, media=media).first()
                            created = obj is None
                            if created:
                                obj = PlaylistMedia(playlist=playlist, media=media, ordering=media_in_playlist + 1)
                            obj.save()
                            if created:
                                emit(
                                    "media.added_to_playlist",
                                    actor=request.user,
                                    payload={
                                        "media_id": media.pk,
                                        "playlist_id": playlist.pk,
                                        "playlist_media_id": obj.pk,
                                    },
                                )

                        return Response(
                            {"detail": "media added to Playlist"},
                            status=status.HTTP_201_CREATED,
                        )
                elif action == "remove":
                    self.get_entries(request, playlist, media).delete()
                    return Response(
                        {"detail": "media removed from Playlist"},
                        status=status.HTTP_201_CREATED,
                    )
                elif action == "ordering":
                    if ordering:
                        entry = self.get_entries(request, playlist, media).first()
                        if entry and ordering > 0:
                            entry.ordering = ordering
                            entry.save()
                        return Response(
                            {"detail": "new ordering set"},
                            status=status.HTTP_201_CREATED,
                        )
            else:
                return Response(
                    {"detail": "media is not valid or accessible"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        return Response(
            {"detail": "invalid or not specified action"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    def delete(self, request, friendly_token, format=None):
        playlist = self.get_playlist(friendly_token)
        if isinstance(playlist, Response):
            return playlist

        playlist.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class EncodingDetail(APIView):
    permission_classes = (permissions.IsAdminUser,)
    parser_classes = (JSONParser, MultiPartParser, FormParser, FileUploadParser)

    def post(self, request, encoding_id):
        ret = {}
        force = request.data.get("force", False)
        task_id = request.data.get("task_id", False)
        action = request.data.get("action", "")
        chunk = request.data.get("chunk", False)
        chunk_file_path = request.data.get("chunk_file_path", "")

        encoding_status = request.data.get("status", "")
        progress = request.data.get("progress", "")
        commands = request.data.get("commands", "")
        logs = request.data.get("logs", "")
        retries = request.data.get("retries", "")
        worker = request.data.get("worker", "")
        temp_file = request.data.get("temp_file", "")
        total_run_time = request.data.get("total_run_time", "")
        if action == "start":
            try:
                encoding = Encoding.objects.get(id=encoding_id)
                media = encoding.media
                profile = encoding.profile
            except:
                Encoding.objects.filter(id=encoding_id).delete()
                return Response({"status": "fail"}, status=status.HTTP_400_BAD_REQUEST)
            # TODO: break chunk True/False logic here
            if (
                Encoding.objects.filter(
                    media=media,
                    profile=profile,
                    chunk=chunk,
                    chunk_file_path=chunk_file_path,
                ).count()
                > 1
                and not force
            ):
                Encoding.objects.filter(id=encoding_id).delete()
                return Response({"status": "fail"}, status=status.HTTP_400_BAD_REQUEST)
            else:
                Encoding.objects.filter(
                    media=media,
                    profile=profile,
                    chunk=chunk,
                    chunk_file_path=chunk_file_path,
                ).exclude(id=encoding.id).delete()

            encoding.status = "running"
            if task_id:
                encoding.task_id = task_id

            encoding.save()
            if chunk:
                original_media_path = chunk_file_path
                original_media_md5sum = encoding.md5sum
                original_media_url = settings.SSL_FRONTEND_HOST + encoding.media_chunk_url
            else:
                original_media_path = media.media_file.path
                original_media_md5sum = media.md5sum
                original_media_url = settings.SSL_FRONTEND_HOST + media.original_media_url

            ret["original_media_url"] = original_media_url
            ret["original_media_path"] = original_media_path
            ret["original_media_md5sum"] = original_media_md5sum

            # generating the commands here, and will replace these with temporary
            # files created on the remote server
            tf = "TEMP_FILE_REPLACE"
            tfpass = "TEMP_FPASS_FILE_REPLACE"
            ffmpeg_commands = produce_ffmpeg_commands(
                original_media_path,
                media.media_info,
                resolution=profile.resolution,
                codec=profile.codec,
                output_filename=tf,
                pass_file=tfpass,
                chunk=chunk,
            )
            if not ffmpeg_commands:
                encoding.delete()
                return Response({"status": "fail"}, status=status.HTTP_400_BAD_REQUEST)

            ret["duration"] = media.duration
            ret["ffmpeg_commands"] = ffmpeg_commands
            ret["profile_extension"] = profile.extension
            return Response(ret, status=status.HTTP_201_CREATED)
        elif action == "update_fields":
            try:
                encoding = Encoding.objects.get(id=encoding_id)
            except:
                return Response({"status": "fail"}, status=status.HTTP_400_BAD_REQUEST)
            to_update = ["size", "update_date"]
            if encoding_status:
                encoding.status = encoding_status
                to_update.append("status")
            if progress:
                encoding.progress = progress
                to_update.append("progress")
            if logs:
                encoding.logs = logs
                to_update.append("logs")
            if commands:
                encoding.commands = commands
                to_update.append("commands")
            if task_id:
                encoding.task_id = task_id
                to_update.append("task_id")
            if total_run_time:
                encoding.total_run_time = total_run_time
                to_update.append("total_run_time")
            if worker:
                encoding.worker = worker
                to_update.append("worker")
            if temp_file:
                encoding.temp_file = temp_file
                to_update.append("temp_file")

            if retries:
                encoding.retries = retries
                to_update.append("retries")

            try:
                encoding.save(update_fields=to_update)
            except:
                return Response({"status": "fail"}, status=status.HTTP_400_BAD_REQUEST)
            return Response({"status": "success"}, status=status.HTTP_201_CREATED)

    def put(self, request, encoding_id, format=None):
        encoding_file = request.data["file"]
        encoding = Encoding.objects.filter(id=encoding_id).first()
        if not encoding:
            return Response(
                {"detail": "encoding does not exist"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        encoding.media_file = encoding_file
        encoding.save()
        return Response({"detail": "ok"}, status=status.HTTP_201_CREATED)


class CommentList(APIView):
    permission_classes = (permissions.IsAuthenticated, IsAuthorizedToAdd)
    parser_classes = (JSONParser, MultiPartParser, FormParser, FileUploadParser)

    @extend_schema(responses=paginated(CommentSerializer))
    def get(self, request, format=None):
        pagination_class = api_settings.DEFAULT_PAGINATION_CLASS
        paginator = pagination_class()
        comments = Comment.objects.filter(media__state="public").order_by("-add_date")
        comments = comments.prefetch_related("user")
        comments = comments.prefetch_related("media")
        params = self.request.query_params
        if "author" in params:
            author_param = params["author"].strip()
            user_queryset = User.objects.all()
            user = get_object_or_404(user_queryset, username=author_param)
            comments = comments.filter(user=user)

        page = paginator.paginate_queryset(comments, request)

        serializer = CommentSerializer(page, many=True, context={"request": request})
        return paginator.get_paginated_response(serializer.data)


class CommentDetail(APIView):
    # These views refer to both listing comments for a media (get)
    # and also creating/deleting speficic comments (delete/post)
    permission_classes = (IsAuthorizedToAdd,)
    parser_classes = (JSONParser, MultiPartParser, FormParser, FileUploadParser)

    def get_object(self, friendly_token):
        try:
            media = Media.objects.select_related("user").get(friendly_token=friendly_token)
            self.check_object_permissions(self.request, media)
            # Comment access follows view access, through the same helper every
            # other media endpoint uses. Checking only for "private" left
            # restricted media open to anyone holding the URL, with none of the
            # token check that gates the film itself. Unlisted stays readable and
            # commentable: the link is its only gate, so a recipient who can watch
            # the film can also talk about it.
            if not check_media_access_permission(self.request, media):
                return Response({"detail": "bad permissions"}, status=status.HTTP_403_FORBIDDEN)
            return media
        except PermissionDenied:
            return Response({"detail": "bad permissions"}, status=status.HTTP_403_FORBIDDEN)
        except Media.DoesNotExist:
            return Response(
                {"detail": "media file does not exist"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Exception as e:
            # Log the actual error for debugging
            import logging

            logger = logging.getLogger(__name__)
            logger.error(f"Error retrieving media {friendly_token}: {str(e)}", exc_info=True)
            capture_unexpected_exception(e)
            return Response(
                {"detail": "error retrieving media"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @extend_schema(responses=paginated(CommentSerializer))
    def get(self, request, friendly_token):
        # list comments for a media
        media = self.get_object(friendly_token)
        if isinstance(media, Response):
            return media
        # media is select_related so the can_delete check on each comment does
        # not fetch the same media row once per comment.
        comments = media.comments.select_related("user", "media").all()
        pagination_class = api_settings.DEFAULT_PAGINATION_CLASS
        paginator = pagination_class()
        page = paginator.paginate_queryset(comments, request)
        serializer = CommentSerializer(page, many=True, context={"request": request})
        return paginator.get_paginated_response(serializer.data)

    def delete(self, request, friendly_token, uid=None):
        # the following can delete a comment:
        # administrators
        # media author
        # comment author
        if uid:
            try:
                comment = Comment.objects.get(uid=uid)
            except:
                return Response(
                    {"detail": "comment does not exist"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if user_can_delete_comment(request.user, comment):
                comment.delete()
            else:
                return Response({"detail": "bad permissions"}, status=status.HTTP_400_BAD_REQUEST)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(request=CommentSerializer, responses={201: CommentSerializer})
    def post(self, request, friendly_token):
        media = self.get_object(friendly_token)
        if isinstance(media, Response):
            return media

        if not media.enable_comments:
            return Response(
                {"detail": "comments not allowed here"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = CommentSerializer(data=request.data, context={"request": request})
        if serializer.is_valid():
            with transaction.atomic():
                comment = serializer.save(user=request.user, media=media)
                emit("comment.posted", actor=request.user, payload={"comment_id": comment.pk, "media_id": media.pk})

            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class PrivateJournalNoteDetail(APIView):
    permission_classes = (permissions.IsAuthenticated,)
    parser_classes = (JSONParser, FormParser)

    def get_media(self, request, friendly_token):
        media = get_object_or_404(
            Media.objects.select_related("user"),
            friendly_token=clean_friendly_token(friendly_token),
        )
        if not check_media_access_permission(request, media):
            return Response({"detail": "bad permissions"}, status=status.HTTP_403_FORBIDDEN)
        return media

    def get_note(self, media, uid):
        return get_object_or_404(
            PrivateJournalNote.objects.filter(media=media, user=self.request.user),
            uid=uid,
        )

    @extend_schema(responses=paginated(PrivateJournalNoteSerializer))
    def get(self, request, friendly_token, uid=None):
        media = self.get_media(request, friendly_token)
        if isinstance(media, Response):
            return media
        if uid is not None:
            note = self.get_note(media, uid)
            serializer = PrivateJournalNoteSerializer(note, context={"request": request})
            return Response(serializer.data)

        notes = media.private_journal_notes.filter(user=request.user).order_by("-add_date")
        pagination_class = api_settings.DEFAULT_PAGINATION_CLASS
        paginator = pagination_class()
        page = paginator.paginate_queryset(notes, request)
        serializer = PrivateJournalNoteSerializer(page, many=True, context={"request": request})
        return paginator.get_paginated_response(serializer.data)

    @extend_schema(request=PrivateJournalNoteSerializer, responses={201: PrivateJournalNoteSerializer})
    def post(self, request, friendly_token, uid=None):
        if uid is not None:
            return Response({"detail": "method not allowed"}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

        media = self.get_media(request, friendly_token)
        if isinstance(media, Response):
            return media

        serializer = PrivateJournalNoteSerializer(data=request.data, context={"request": request})
        if serializer.is_valid():
            serializer.save(user=request.user, media=media)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @extend_schema(request=PrivateJournalNoteSerializer, responses=PrivateJournalNoteSerializer)
    def patch(self, request, friendly_token, uid=None):
        media = self.get_media(request, friendly_token)
        if isinstance(media, Response):
            return media
        if uid is None:
            return Response({"detail": "note does not exist"}, status=status.HTTP_404_NOT_FOUND)

        note = self.get_note(media, uid)
        serializer = PrivateJournalNoteSerializer(note, data=request.data, partial=True, context={"request": request})
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, friendly_token, uid=None):
        media = self.get_media(request, friendly_token)
        if isinstance(media, Response):
            return media
        if uid is None:
            return Response({"detail": "note does not exist"}, status=status.HTTP_404_NOT_FOUND)

        note = self.get_note(media, uid)
        note.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class CommunityImpactList(APIView):
    permission_classes = (permissions.IsAuthenticatedOrReadOnly,)
    parser_classes = (JSONParser, MultiPartParser, FormParser, FileUploadParser)

    def get_object(self, friendly_token):
        media = get_object_or_404(
            Media.objects.select_related("user").prefetch_related("community_impacts__user"),
            friendly_token=clean_friendly_token(friendly_token),
        )
        if not check_media_access_permission(self.request, media):
            return Response({"detail": "bad permissions"}, status=status.HTTP_403_FORBIDDEN)
        return media

    @extend_schema(responses=CommunityImpactSerializer(many=True))
    def get(self, request, friendly_token):
        media = self.get_object(friendly_token)
        if isinstance(media, Response):
            return media
        entries = media.community_impacts.select_related("user").filter(status=CommunityImpact.APPROVED)
        serializer = CommunityImpactSerializer(entries, many=True, context={"request": request})
        return Response(serializer.data)

    @extend_schema(request=CommunityImpactSerializer, responses={201: CommunityImpactSerializer})
    def post(self, request, friendly_token):
        media = self.get_object(friendly_token)
        if isinstance(media, Response):
            return media

        serializer = CommunityImpactSerializer(data=request.data, context={"request": request})
        if serializer.is_valid():
            new_status = (
                CommunityImpact.APPROVED
                if community_impact_auto_approves(request.user, media)
                else CommunityImpact.WAITING_APPROVAL
            )
            with transaction.atomic():
                impact = serializer.save(user=request.user, media=media, status=new_status)
                record_impact_created(request.user, impact)
            invalidate_media_cache(media.friendly_token)
            data = dict(serializer.data)
            data.update(community_impact_viewer_flags(request.user, impact, media.user_id))
            return Response(data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class CommunityImpactDetail(APIView):
    """Edit or delete one community-impact entry from the film page.

    The entry's author, the film's owner, and film impact managers may act on it;
    ``community_impact_viewer_flags`` decides which of them may edit or delete.
    """

    permission_classes = (permissions.IsAuthenticated,)
    parser_classes = (JSONParser,)

    def get_object(self, friendly_token, uid):
        media = get_object_or_404(
            Media.objects.select_related("user"), friendly_token=clean_friendly_token(friendly_token)
        )
        if not check_media_access_permission(self.request, media):
            return Response({"detail": "bad permissions"}, status=status.HTTP_403_FORBIDDEN)
        try:
            impact_uid = uuid.UUID(str(uid))
        except ValueError:
            raise Http404
        impact = get_object_or_404(CommunityImpact.objects.select_related("user"), uid=impact_uid, media=media)
        return media, impact

    @extend_schema(request=CommunityImpactEditSerializer, responses=CommunityImpactSerializer)
    def patch(self, request, friendly_token, uid):
        found = self.get_object(friendly_token, uid)
        if isinstance(found, Response):
            return found
        media, impact = found
        if not community_impact_viewer_flags(request.user, impact, media.user_id)["viewer_can_edit"]:
            return Response({"detail": "bad permissions"}, status=status.HTTP_403_FORBIDDEN)

        serializer = CommunityImpactEditSerializer(
            impact, data=request.data, partial=True, context={"request": request}
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        # An edit by someone whose own entries would wait for review sends the entry back to review.
        keeps_status = can_manage_film_impact(request.user) or community_impact_auto_approves(request.user, media)
        previous_status = impact.status
        previous_content = impact_content(impact)
        new_status = impact.status if keeps_status else CommunityImpact.WAITING_APPROVAL
        with transaction.atomic():
            impact = serializer.save(status=new_status)
            record_impact_updated(request.user, impact, previous_status, previous_content)
        data = dict(CommunityImpactSerializer(impact, context={"request": request}).data)
        data.update(community_impact_viewer_flags(request.user, impact, media.user_id))
        return Response(data)

    def delete(self, request, friendly_token, uid):
        found = self.get_object(friendly_token, uid)
        if isinstance(found, Response):
            return found
        media, impact = found
        if not community_impact_viewer_flags(request.user, impact, media.user_id)["viewer_can_delete"]:
            return Response({"detail": "bad permissions"}, status=status.HTTP_403_FORBIDDEN)
        with transaction.atomic():
            impact.delete()
            record_impact_deleted(request.user, impact)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CommunityImpactThanks(CommunityImpactDetail):
    """The film's owner thanks the author of an approved entry, once.

    Thanking again returns the entry and sends nothing, so a repeated request
    from a second tab still shows the owner that the thanks went out.
    """

    http_method_names = ["post", "options"]

    def post(self, request, friendly_token, uid):
        found = self.get_object(friendly_token, uid)
        if isinstance(found, Response):
            return found
        media, impact = found
        flags = community_impact_viewer_flags(request.user, impact, media.user_id)
        if not (flags["viewer_can_thank"] or flags["viewer_has_thanked"]):
            return Response({"detail": "bad permissions"}, status=status.HTTP_403_FORBIDDEN)

        thanked_at = timezone.now()
        with transaction.atomic():
            thanked = CommunityImpact.objects.filter(pk=impact.pk, thanked_at__isnull=True).update(
                thanked_at=thanked_at
            )
            if thanked:
                record_impact_thanked(request.user, impact)
        if thanked:
            impact.thanked_at = thanked_at
            # update() skips save(), which is what clears the cached media detail.
            invalidate_media_cache(media.friendly_token)
        else:
            impact.refresh_from_db(fields=["thanked_at"])

        data = dict(CommunityImpactSerializer(impact, context={"request": request}).data)
        data.update(community_impact_viewer_flags(request.user, impact, media.user_id))
        return Response(data)


class UserActions(APIView):
    parser_classes = (JSONParser,)

    @extend_schema(responses=paginated(MediaSerializer))
    def get(self, request, action):
        media = []
        if action in VALID_USER_ACTIONS:
            if request.user.is_authenticated:
                media = (
                    Media.objects.select_related("user")
                    .filter(mediaactions__user=request.user, mediaactions__action=action)
                    .order_by("-mediaactions__action_date")
                )
            elif request.session.session_key:
                media = (
                    Media.objects.select_related("user")
                    .filter(
                        mediaactions__session_key=request.session.session_key,
                        mediaactions__action=action,
                    )
                    .order_by("-mediaactions__action_date")
                )

        pagination_class = api_settings.DEFAULT_PAGINATION_CLASS
        paginator = pagination_class()
        page = paginator.paginate_queryset(media, request)
        serializer = MediaSerializer(page, many=True, context={"request": request})
        return paginator.get_paginated_response(serializer.data)


class CategoryList(APIView):
    @extend_schema(responses=CategorySerializer(many=True))
    def get(self, request, format=None):
        categories = Category.objects.filter().order_by("title")
        serializer = CategorySerializer(categories, many=True, context={"request": request})
        ret = serializer.data
        return Response(ret)


class TopicList(APIView):
    @extend_schema(responses=TopicSerializer(many=True))
    def get(self, request, format=None):
        topics = Topic.objects.filter().order_by("title")
        serializer = TopicSerializer(topics, many=True, context={"request": request})
        ret = serializer.data
        return Response(ret)


class ContentSensitivityList(APIView):
    @extend_schema(responses=ContentSensitivitySerializer(many=True))
    def get(self, request, format=None):
        sensitivities = ContentSensitivity.objects.all().order_by("title")
        serializer = ContentSensitivitySerializer(sensitivities, many=True, context={"request": request})
        return Response(serializer.data)


class MediaLanguageList(APIView):
    """
    Enhanced API view that serves languages from database into the 'languages' page.
    This view retrieves languages that have a non-empty listings_thumbnail and a media_count greater than zero.
    """

    @extend_schema(responses=MediaLanguageSerializer(many=True))
    def get(self, request, format=None):
        languages = MediaLanguage.objects.filter(media_count__gt=0).order_by("title")
        serializer = MediaLanguageSerializer(languages, many=True, context={"request": request})
        ret = serializer.data
        return Response(ret)


class MediaCountryList(APIView):
    def get(self, request, format=None):
        country_counts = dict(
            Media.objects.listed()
            .exclude(media_country__isnull=True)
            .exclude(media_country="")
            .values("media_country")
            .annotate(media_count=models.Count("id"))
            .values_list("media_country", "media_count")
        )
        stored_countries = {country.title: country for country in MediaCountry.objects.filter()}
        ret = []

        for code, title in lists.video_countries:
            stored_country = stored_countries.pop(title, None)
            ret.append(
                {
                    "title": title,
                    "thumbnail_url": stored_country.thumbnail_url if stored_country else None,
                    "media_count": country_counts.get(code, stored_country.media_count if stored_country else 0),
                }
            )

        for stored_country in stored_countries.values():
            ret.append(
                {
                    "title": stored_country.title,
                    "thumbnail_url": stored_country.thumbnail_url,
                    "media_count": stored_country.media_count,
                }
            )

        ret.sort(key=lambda country: country["title"])
        return Response(ret)


class TagList(APIView):
    @extend_schema(responses=paginated(TagSerializer))
    def get(self, request, format=None):
        tags = (
            Tag.objects.exclude(listings_thumbnail=None)
            .exclude(listings_thumbnail="")
            .filter()
            .order_by("-media_count")
        )
        pagination_class = api_settings.DEFAULT_PAGINATION_CLASS
        paginator = pagination_class()
        page = paginator.paginate_queryset(tags, request)
        serializer = TagSerializer(page, many=True, context={"request": request})
        return paginator.get_paginated_response(serializer.data)


class SubtitleLanguageList(APIView):
    def get(self, request, format=None):
        languages = (
            Language.objects.exclude(code__in=["automatic", "automatic-translation"])
            .order_by("title")
            .values("code", "title")
        )
        return Response(list(languages))


class TopMessageList(APIView):
    @extend_schema(responses=TopMessageSerializer)
    def get(self, request, format=None):
        top_message = TopMessage.objects.filter(active=True).order_by("-add_date").first()
        serializer = TopMessageSerializer(top_message, context={"request": request})
        return Response(serializer.data)


class HomepagePopupList(APIView):
    @extend_schema(responses=HomepagePopupSerializer)
    def get(self, request, format=None):
        # return results only on the index page
        # referer = request.META.get('HTTP_REFERER', '')
        # if not referer.endswith(('cinemata.org/', 'cinemata.org')):
        #     return Response([])
        popup = HomepagePopup.objects.filter(active=True).order_by("-add_date").first()
        serializer = HomepagePopupSerializer(popup, context={"request": request})
        return Response(serializer.data)


class IndexPageFeaturedList(APIView):
    @extend_schema(responses=IndexPageFeaturedSerializer(many=True))
    def get(self, request, format=None):
        return Response(_get_index_featured_payload(request))


class MediaKeyView(APIView):
    """Serve AES-128 decryption key for encrypted HLS streams."""

    def get(self, request, friendly_token):
        try:
            media = Media.objects.select_related("user").get(friendly_token=friendly_token)
        except Media.DoesNotExist:
            raise Http404

        if not media.is_encrypted or not media.encryption_key:
            raise Http404

        if not check_media_access_permission(request, media):
            return HttpResponse(status=403)

        try:
            key_bytes = bytes.fromhex(media.encryption_key)
        except ValueError:
            raise Http404

        if len(key_bytes) != 16:
            raise Http404

        response = HttpResponse(key_bytes, content_type="application/octet-stream")
        response["Content-Length"] = len(key_bytes)
        response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response["Pragma"] = "no-cache"
        return response
