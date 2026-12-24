"""Media pages: search and listing pages, upload, view, edit, embed and subtitles."""

import json
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

import waffle
from csp.decorators import csp_replace
from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, transaction
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import ensure_csrf_cookie

from cms.error_tracking import capture_unexpected_exception
from cms.permissions import is_trusted_uploader, max_bulk_upload_files
from cms.request_utils import get_client_ip
from cms.ui_variant import resolve_template

from ..draft_utils import apply_media_draft, apply_tags, draft_license_error, form_data_to_draft_metadata
from ..forms import EditSubtitleForm, MediaForm, SubtitleForm
from ..helpers import cleanup_temp_upload_files, get_allowed_video_extensions, get_default_state, rm_file
from ..media_operations import set_encoding_status
from ..methods import (
    can_manage_uploads,
    can_upload_media,
    get_user_or_session,
    is_media_allowed_type,
    is_mediacms_editor,
    is_mediacms_manager,
    user_can_manage_media,
)
from ..models import Category, License, Media, Subtitle
from ..secure_media_views import check_media_access_permission, get_valid_restricted_token
from ..storage_usage import schedule_refresh_media_storage_usage
from ..tasks import save_user_action

logger = logging.getLogger("files.views")


def history(request):
    from cms.analytics import allow_workflow_analytics

    allow_workflow_analytics(request, "history")
    context = {}
    return render(request, "cms/history.html", context)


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
            ensure_session_key,
            session_token_key,
            validate_token,
        )

        ip = get_client_ip(request)

        # Check session token on GET (avoid re-prompting)
        session_token = request.session.get(session_token_key(media))
        if session_token and validate_token(session_token, media, request.session.session_key):
            can_see_restricted_media = True
            media_access_token = session_token
        elif session_token:
            # Stale session token — clean up
            request.session.pop(session_token_key(media), None)

        # Handle password POST
        if not can_see_restricted_media and request.POST.get("password"):
            try:
                token, error = authenticate_restricted_media(
                    media, request.POST.get("password"), ip, lambda: ensure_session_key(request)
                )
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
                request.session[session_token_key(media)] = token
                media_access_token = token
                can_see_restricted_media = True

    context["can_see_restricted_media"] = can_see_restricted_media
    # Private media was refused above, so only a restricted film can still be locked here.
    unlocked = media.state != "restricted" or can_see_restricted_media
    context["can_see_artwork"] = unlocked
    context["wrong_password_provided"] = wrong_password_provided
    context["rate_limited"] = rate_limited
    context["media_access_token"] = media_access_token
    context["is_media_allowed_type"] = is_media_allowed_type(media)

    if unlocked:
        _record_watch(request, friendly_token)

    if media.state in {"public", "unlisted"} or can_see_restricted_media:
        from cms.analytics import allow_media_analytics

        allow_media_analytics(request, media, "page")

    response = render(request, template, context)
    if media.state in {"private", "restricted", "unlisted"}:
        response["Referrer-Policy"] = "no-referrer"
        response["Cache-Control"] = "no-store"
    return response


def _record_watch(request, friendly_token):
    user_or_session = get_user_or_session(request)
    save_user_action.delay(user_or_session, friendly_token=friendly_token, action="watch")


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

    # The film's owner may have changed its visibility since the subtitle was added.
    if not check_media_access_permission(request, subtitle.media):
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


def _embed_access_token(request, media):
    """Find or make the token that lets this embed play restricted media.

    The session's own token is reused. An embed token in the URL is spent once
    and replaced by one bound to this session.
    """
    from files.token_utils import (
        ensure_session_key,
        exchange_token,
        is_embed_token,
        session_token_key,
        validate_token,
    )

    url_token = request.GET.get("token")
    if not (url_token and is_embed_token(url_token, media)):
        return get_valid_restricted_token(request, media)

    session_token = request.session.get(session_token_key(media))
    if session_token and validate_token(session_token, media, request.session.session_key):
        return session_token
    # A HEAD request, or one that declares another destination, does not spend the
    # single use. A missing header counts as an iframe, for older browsers and plain HTTP.
    if request.method != "GET" or request.headers.get("Sec-Fetch-Dest", "iframe") != "iframe":
        return None
    try:
        token = exchange_token(url_token, media, ensure_session_key(request))
    except Exception as error:
        logger.exception("Failed to exchange an embed token for media %s", media.friendly_token)
        capture_unexpected_exception(error)
        return None
    if token:
        request.session[session_token_key(media)] = token
    return token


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

    if media.state == "restricted":
        token = _embed_access_token(request, media)
        if token:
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
