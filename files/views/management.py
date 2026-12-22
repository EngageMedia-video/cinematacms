"""Staff management pages and the encoding and task admin APIs."""

import csv

from django.conf import settings
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.csrf import ensure_csrf_cookie
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.parsers import FileUploadParser, FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from cms.permissions import is_mfa_enabled_for_user, user_requires_mfa
from cms.ui_variant import resolve_template
from users.models import User

from ..helpers import produce_ffmpeg_commands
from ..methods import can_manage_film_impact, can_manage_uploads, list_tasks
from ..models import CommunityImpact, EncodeProfile, Encoding
from ..serializers import EncodeProfileSerializer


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
