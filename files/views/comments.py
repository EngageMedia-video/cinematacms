"""Comment, private journal note and community impact REST APIs."""

import logging
import uuid

from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FileUploadParser, FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from cms.error_tracking import capture_unexpected_exception
from cms.openapi import paginated
from cms.permissions import IsAuthorizedToAdd
from events.service import emit
from users.models import User

from ..community_impact_events import (
    impact_content,
    record_impact_created,
    record_impact_deleted,
    record_impact_thanked,
    record_impact_updated,
)
from ..helpers import clean_friendly_token
from ..methods import (
    can_manage_film_impact,
    community_impact_auto_approves,
    community_impact_viewer_flags,
    user_can_delete_comment,
)
from ..models import Comment, CommunityImpact, Media, PrivateJournalNote, listed_q
from ..query_cache import invalidate_media_cache
from ..secure_media_views import check_media_access_permission
from ..serializers import (
    CommentSerializer,
    CommunityImpactEditSerializer,
    CommunityImpactSerializer,
    PrivateJournalNoteSerializer,
)

logger = logging.getLogger("files.views")


class CommentList(APIView):
    permission_classes = (permissions.IsAuthenticated, IsAuthorizedToAdd)
    parser_classes = (JSONParser, MultiPartParser, FormParser, FileUploadParser)

    @extend_schema(responses=paginated(CommentSerializer))
    def get(self, request, format=None):
        pagination_class = api_settings.DEFAULT_PAGINATION_CLASS
        paginator = pagination_class()
        comments = Comment.objects.filter(listed_q("media")).order_by("-add_date")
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

            logger = logging.getLogger("files.views")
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
