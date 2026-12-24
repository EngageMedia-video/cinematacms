"""Playlist page and REST API."""

import contextlib

from django.conf import settings
from django.db import transaction
from django.shortcuts import render
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FileUploadParser, FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from cms.custom_pagination import SmallPreviewPagination
from cms.openapi import paginated
from cms.permissions import IsAuthorizedToAdd, IsUserOrEditor
from events.service import emit

from ..methods import is_mediacms_editor
from ..models import Media, Playlist, PlaylistMedia
from ..query_cache import (
    PLAYLIST_DETAIL_TIMEOUT,
    get_cached_result,
    get_playlist_detail_cache_key,
    get_request_cache_origin,
    set_cached_result,
)
from ..serializers import MediaSerializer, PlaylistDetailSerializer, PlaylistEntrySerializer, PlaylistSerializer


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
        cache_key = get_playlist_detail_cache_key(
            friendly_token,
            user_id,
            origin=get_request_cache_origin(request),
            sees_every_entry=is_mediacms_editor(request.user),
        )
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
            from ..helpers import can_user_see_video_in_playlist, is_advanced_user

            media = Media.objects.filter(friendly_token=media_friendly_token, media_type="video")
            if action == "add" and not (is_advanced_user(request.user) and playlist.user == request.user):
                # Regular users add only Listed videos. Advanced users adding to
                # their own playlist may also add unlisted and restricted ones.
                media = media.listed()
            else:
                # Removing or reordering also reaches an entry whose media has
                # left the listings since it was added.
                media = media.exclude(state="private")
            media = media.first()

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
