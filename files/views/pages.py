"""Site pages: home, static pages, contact and notifications, plus the home page's featured APIs."""

import logging
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.mail import EmailMessage
from django.db import models
from django.db.models import Case, Exists, F, OuterRef, Value, When
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from cms.error_tracking import capture_unexpected_exception
from cms.ui_variant import resolve_template

from ..forms import ContactForm
from ..methods import get_current_featured_media
from ..models import FeaturedVideo, HomepagePopup, IndexPageFeatured, Media, Page, Playlist, TopMessage
from ..query_cache import (
    MEDIA_LIST_TIMEOUT,
    get_cached_result,
    get_media_list_cache_key,
    get_request_cache_origin,
    set_cached_result,
)
from ..serializers import (
    HeroPlaybackSerializer,
    HomepagePopupSerializer,
    IndexPageFeaturedSerializer,
    MediaSerializer,
    TopMessageSerializer,
)

logger = logging.getLogger("files.views")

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


@ensure_csrf_cookie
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


def members(request):
    context = {}
    return render(request, "cms/members.html", context)


@login_required
def notifications_page(request):
    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "notifications")
    context = {}
    return render(request, "cms/notifications.html", context)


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
