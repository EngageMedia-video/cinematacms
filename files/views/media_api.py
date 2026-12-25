"""Media REST API: listing, detail, actions, password, search, user actions and media keys."""

import logging
from copy import deepcopy
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.postgres.search import SearchQuery, SearchRank
from django.db import transaction
from django.db.models import Case, F, Q, When
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FileUploadParser, FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from actions.models import USER_MEDIA_ACTIONS, MediaAction, recount_reported_times
from cms.custom_pagination import FastPaginationWithoutCount, SmallPreviewPagination
from cms.error_tracking import capture_unexpected_exception
from cms.openapi import paginated
from cms.permissions import IsAuthorizedToAdd, IsUserOrEditor
from cms.request_utils import get_client_ip, get_remote_ip
from events.service import emit
from users.models import User

from .. import lists
from ..helpers import clean_friendly_token, clean_query
from ..media_operations import review
from ..methods import (
    community_impact_search_filter,
    get_user_or_session,
    is_curator,
    is_mediacms_editor,
    is_mediacms_manager,
    pre_save_action,
    show_recommended_media,
    show_related_media,
)
from ..models import CommunityImpact, EncodeProfile, Language, Media, listed_q
from ..query_cache import (
    MEDIA_DETAIL_TIMEOUT,
    MEDIA_LIST_TIMEOUT,
    get_cached_result,
    get_media_detail_cache_key,
    get_media_list_cache_key,
    get_request_cache_origin,
    invalidate_media_cache,
    set_cached_result,
)
from ..secure_media_views import (
    LIMITED_FILE_CACHE_CONTROL,
    check_media_access_permission,
    comes_from_another_site,
    get_valid_restricted_token,
)
from ..serializers import (
    MediaSearchSerializer,
    MediaSerializer,
    SingleMediaSerializer,
    ViewingPassResponseSerializer,
)
from ..stop_words import STOP_WORDS
from ..tasks import save_user_action
from .pages import _attach_hero_playback_to_first_featured_item, _build_featured_queryset

VALID_USER_ACTIONS = [action for action, name in USER_MEDIA_ACTIONS]

logger = logging.getLogger("files.views")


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
                from ..helpers import can_view_all_user_media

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

    def get_object(self, friendly_token):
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
                if not get_valid_restricted_token(self.request, media):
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

            logger = logging.getLogger("files.views")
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

        media = self.get_object(friendly_token)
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

            logger = logging.getLogger("files.views")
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
            ensure_session_key,
            generate_token,
            session_token_key,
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
                    token = generate_token(media, ensure_session_key(request))
                    request.session[session_token_key(media)] = token
                    return Response(self._token_payload(request, media, token), status=status.HTTP_200_OK)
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
            token, error = authenticate_restricted_media(media, password, ip, lambda: ensure_session_key(request))
        except Exception as error:
            logger.exception("Failed to generate token for media %s", media.friendly_token)
            capture_unexpected_exception(error)
            return Response(
                {"detail": "Server error generating token."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        if error:
            return Response({"detail": error["detail"]}, status=error["status_code"])

        request.session[session_token_key(media)] = token
        try:
            payload = self._token_payload(request, media, token)
        except Exception as error:
            logger.exception("Failed to generate an embed token for media %s", media.friendly_token)
            capture_unexpected_exception(error)
            return Response(
                {"detail": "Server error generating token."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        return Response(payload, status=status.HTTP_200_OK)

    @staticmethod
    def _token_payload(request, media, token):
        """The page token, plus a single-use embed token when the caller asks for one."""
        from files.token_utils import generate_embed_token

        payload = {"token": token}
        if request.data.get("embed") is True:
            payload["embed_token"] = generate_embed_token(media)
        return payload


class MediaViewingPassView(APIView):
    """Issue a short-lived viewing pass, bound to the viewer's session, for any accessible media."""

    permission_classes = (permissions.AllowAny,)
    parser_classes = (JSONParser,)

    @extend_schema(request=None, responses=ViewingPassResponseSerializer)
    def post(self, request, friendly_token):
        from files.token_utils import ensure_session_key, generate_viewing_pass, session_token_key, validate_token

        if comes_from_another_site(request):
            return Response(
                {"detail": "Access denied."},
                status=status.HTTP_403_FORBIDDEN,
                headers={"Cache-Control": LIMITED_FILE_CACHE_CONTROL},
            )

        friendly_token = clean_friendly_token(friendly_token)
        media = Media.objects.select_related("user").filter(friendly_token=friendly_token).first()
        if media is None:
            return Response(
                {"detail": "media not found"},
                status=status.HTTP_404_NOT_FOUND,
                headers={"Cache-Control": LIMITED_FILE_CACHE_CONTROL},
            )

        if not check_media_access_permission(request, media):
            return Response(
                {"detail": "Access denied."},
                status=status.HTTP_403_FORBIDDEN,
                headers={"Cache-Control": LIMITED_FILE_CACHE_CONTROL},
            )

        session_key = ensure_session_key(request)
        if media.state == "restricted":
            query_token = request.GET.get("token")
            if query_token and validate_token(query_token, media, session_key):
                token_key = session_token_key(media)
                if request.session.get(token_key) != query_token:
                    request.session[token_key] = query_token
        viewing_pass = generate_viewing_pass(media, session_key)
        return Response(
            {
                "pass": viewing_pass.token,
                "viewing_code": viewing_pass.viewing_code,
                "expires_in": viewing_pass.expires_in,
            },
            status=status.HTTP_200_OK,
            headers={"Cache-Control": LIMITED_FILE_CACHE_CONTROL},
        )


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


class MediaKeyView(APIView):
    """Serve AES-128 decryption key for encrypted HLS streams."""

    def get(self, request, friendly_token):
        try:
            media = Media.objects.select_related("user").get(friendly_token=friendly_token)
        except Media.DoesNotExist:
            raise Http404

        if not media.is_encrypted or not media.encryption_key:
            raise Http404

        if comes_from_another_site(request) or not check_media_access_permission(request, media):
            return HttpResponse(status=403, headers={"Cache-Control": "private, no-store"})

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
