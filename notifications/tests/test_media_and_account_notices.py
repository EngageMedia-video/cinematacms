"""Owner and Staff notices that replaced the legacy emails (#1149): each domain change, end to end."""

import json
from unittest.mock import patch

from allauth.account.signals import user_signed_up
from django.contrib import admin
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.test import Client, RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from actions.models import MediaAction
from events.models import DomainEvent
from events.service import emit
from files.media_operations import change_listing, change_visibility, review, set_encoding_status
from files.models import Language, Media, Subtitle
from files.tests.helpers import create_test_media, create_test_user
from notifications.models import Notification, NotificationPreference
from users.admin import UserAdmin
from users.models import User


@override_settings(
    PORTAL_NAME="Cinemata",
    CURATOR_CONTACT_EMAIL="curators@example.org",
    SSL_FRONTEND_HOST="https://films.example.org",
)
class NoticeTestCase(TestCase):
    def setUp(self):
        deliver = patch("notifications.channels.EmailChannel.deliver")
        self.deliver = deliver.start()
        self.addCleanup(deliver.stop)
        self.owner = create_test_user(username="owner", email="owner@example.com")
        self.editor = create_test_user(username="editor", email="editor@example.com", is_editor=True)
        self.manager = create_test_user(username="manager", email="manager@example.com", is_manager=True)
        self.viewer = create_test_user(username="viewer", email="viewer@example.com")
        create_test_user(username="former_editor", is_editor=True, is_active=False)

    def media(self, **fields):
        media = create_test_media(self.owner, **{"state": "public", **fields})
        media.title = "Tide"
        type(media).objects.filter(pk=media.pk).update(title="Tide")
        return media

    def committed(self):
        """Run what commits inside the block, so each Domain event reaches its handlers."""
        return self.captureOnCommitCallbacks(execute=True)

    def notices(self):
        return list(
            Notification.objects.order_by("recipient__username", "pk").values_list(
                "recipient__username", "notification_type", "message"
            )
        )


class PublishNoticeTests(NoticeTestCase):
    def test_who_hears_about_the_first_publish(self):
        published = [("owner", "media_published", "'Tide' is now published on Cinemata")]
        cases = [
            # (case, starting fields, change, notices)
            ("the owner publishes", {"state": "private"}, lambda m: change_visibility(m, "public", self.owner), []),
            ("staff approve the review", {"is_reviewed": False}, lambda m: review(m, True, self.editor), published),
            (
                "staff set public and approve in one edit",
                {"state": "private", "is_reviewed": False},
                lambda m: change_listing(m, self.editor, visibility="public", approved=True),
                published,
            ),
            (
                "encoding finishes",
                {"encoding_status": "running"},
                lambda m: set_encoding_status(m, "success"),
                published,
            ),
        ]
        for label, fields, change, expected in cases:
            with self.subTest(label), transaction.atomic():
                media = self.media(**fields)

                with self.committed():
                    change(media)

                self.assertEqual(self.notices(), expected)
                transaction.set_rollback(True)

    def test_the_owner_choosing_public_while_encoding_runs_hears_when_encoding_finishes(self):
        media = self.media(state="private", encoding_status="running")

        with self.committed():
            change_visibility(media, "public", self.owner)
        self.assertEqual(self.notices(), [])

        with self.committed():
            set_encoding_status(media, "success")

        self.assertEqual(self.notices(), [("owner", "media_published", "'Tide' is now published on Cinemata")])
        (rendered,) = [call.args[1] for call in self.deliver.call_args_list]
        self.assertIn("Apply for Trusted User status", rendered.email_body)


class VisibilityNoticeTests(NoticeTestCase):
    def test_each_change_by_someone_else_sends_one_notice(self):
        cases = [
            # (case, change, notices)
            ("the owner makes it private", lambda m: change_visibility(m, "private", self.owner), []),
            (
                "staff make it private",
                lambda m: change_visibility(m, "private", self.editor),
                [("owner", "visibility_changed", "'Tide' is now private")],
            ),
            (
                "staff make it private and public again",
                lambda m: (change_visibility(m, "private", self.editor), change_visibility(m, "public", self.editor)),
                [
                    ("owner", "visibility_changed", "'Tide' is now private"),
                    ("owner", "visibility_changed", "'Tide' is now public"),
                ],
            ),
            (
                "reports hide it",
                lambda m: change_visibility(m, "private", None, reason="reports"),
                [("owner", "visibility_changed", "'Tide' was made private after several reports")],
            ),
            ("a review decision", lambda m: review(m, False, self.editor), []),
        ]
        for label, change, expected in cases:
            with self.subTest(label), transaction.atomic():
                media = self.media()
                type(media).objects.filter(pk=media.pk).update(published_at="2025-01-01T00:00:00Z")

                with self.committed():
                    change(media)

                self.assertEqual(self.notices(), expected)
                transaction.set_rollback(True)


@override_settings(
    REPORTED_TIMES_THRESHOLD=1, CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
class ReportNoticeTests(NoticeTestCase):
    def test_a_report_tells_staff_and_past_the_threshold_tells_the_owner(self):
        cache.clear()
        media = self.media()
        client = Client()
        client.force_login(self.viewer)

        with self.committed():
            response = client.post(
                f"/api/v1/media/{media.friendly_token}/actions",
                data=json.dumps({"type": "report", "extra_info": "Shows a private address"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            self.notices(),
            [
                ("editor", "media_reported", "'Tide' was reported"),
                ("manager", "media_reported", "'Tide' was reported"),
                ("owner", "visibility_changed", "'Tide' was made private after several reports"),
            ],
        )
        emails = {call.args[0].recipient.username: call.args[1].email_body for call in self.deliver.call_args_list}
        self.assertIn("Reason: Shows a private address\nTimes reported: 1", emails["editor"])

    def test_staff_get_the_reason_of_a_report_withdrawn_before_they_are_notified(self):
        cache.clear()
        media = self.media()
        client = Client()
        client.force_login(self.viewer)
        url = f"/api/v1/media/{media.friendly_token}/actions"

        with self.committed():
            client.post(
                url,
                data=json.dumps({"type": "report", "extra_info": "Shows a private address"}),
                content_type="application/json",
            )
            client.delete(url, data=json.dumps({"type": "retract_report"}), content_type="application/json")

        self.assertFalse(MediaAction.objects.filter(media=media, action="report").exists())
        emails = {call.args[0].recipient.username: call.args[1].email_body for call in self.deliver.call_args_list}
        self.assertIn("Reason: Shows a private address", emails["editor"])


class EmailSubjectTests(NoticeTestCase):
    def test_a_title_with_a_line_break_still_makes_a_one_line_subject(self):
        cases = [
            # (title, subject, body line)
            ("Tide", "[Cinemata] 'Tide' is now private", "'Tide' is now private."),
            ("Tide\nPart 2", "[Cinemata] 'Tide Part 2' is now private", "'Tide\nPart 2' is now private."),
            ("Tide\r\nPart 2", "[Cinemata] 'Tide Part 2' is now private", "'Tide\r\nPart 2' is now private."),
        ]
        for title, subject, body_line in cases:
            with self.subTest(title=title), transaction.atomic():
                self.deliver.reset_mock()
                media = self.media()
                type(media).objects.filter(pk=media.pk).update(title=title, published_at="2025-01-01T00:00:00Z")
                media.title = title

                with self.committed():
                    change_visibility(media, "private", self.editor)

                (rendered,) = [call.args[1] for call in self.deliver.call_args_list]
                self.assertEqual(rendered.email_subject, subject)
                self.assertIn(body_line, rendered.email_body)
                transaction.set_rollback(True)


class UploadNoticeTests(NoticeTestCase):
    def upload(self, media, uploader):
        # What uploader.views.create_media_from_upload records once the Media is stored.
        with self.committed(), transaction.atomic():
            emit("media.uploaded", actor=uploader, payload={"media_id": media.pk, "owner_id": media.user_id})

    def test_staff_hear_about_an_upload_and_the_owner_gets_a_confirmation(self):
        # media_uploaded cannot be changed, so the editor who turned it off still hears.
        NotificationPreference.objects.create(user=self.editor, channels_by_type={"media_uploaded": []})
        media = self.media(state="private")

        self.upload(media, self.owner)
        self.upload(media, self.owner)

        self.assertEqual(
            self.notices(),
            [
                ("editor", "media_uploaded", "owner uploaded 'Tide'"),
                ("manager", "media_uploaded", "owner uploaded 'Tide'"),
                ("owner", "upload_received", "Your upload 'Tide' was received and is being processed"),
            ],
        )

    def test_staff_uploading_their_own_media_get_only_the_confirmation(self):
        media = create_test_media(self.editor, state="private")

        self.upload(media, self.editor)

        self.assertEqual(
            [(username, kind) for username, kind, _ in self.notices()],
            [("editor", "upload_received"), ("manager", "media_uploaded")],
        )

    def test_an_upload_through_the_api_notifies_like_a_resumable_upload(self):
        client = Client()
        client.force_login(self.owner)
        upload = SimpleUploadedFile("clip.mp4", b"fake video bytes", content_type="video/mp4")

        with self.committed(), patch.object(Media, "media_init", return_value=None):
            response = client.post("/api/v1/media", {"media_file": upload})

        self.assertEqual(response.status_code, 201)
        self.assertEqual(DomainEvent.objects.filter(type="media.uploaded").count(), 1)
        self.assertEqual(
            [(username, kind) for username, kind, _ in self.notices()],
            [("editor", "media_uploaded"), ("manager", "media_uploaded"), ("owner", "upload_received")],
        )

    def test_media_created_without_an_upload_sends_no_notice(self):
        # A management command or the admin stores the Media directly.
        with self.committed():
            self.media(state="private")

        self.assertFalse(DomainEvent.objects.filter(type="media.uploaded").exists())
        self.assertEqual(self.notices(), [])


class SubtitleNoticeTests(NoticeTestCase):
    def test_the_owner_hears_when_automatic_subtitles_are_ready(self):
        cases = [
            (False, "The automatic transcription of 'Tide' is ready"),
            (True, "The automatic English translation of 'Tide' is ready"),
        ]
        language, _ = Language.objects.get_or_create(code="en", defaults={"title": "English"})
        for translated, message in cases:
            with self.subTest(translated=translated), transaction.atomic():
                media = self.media()
                subtitle = Subtitle.objects.create(media=media, user=self.owner, language=language)

                # What the transcription task records once the subtitle file is stored.
                with self.committed(), transaction.atomic():
                    emit(
                        "subtitle.generated",
                        actor=None,
                        payload={"subtitle_id": subtitle.pk, "media_id": media.pk, "translated": translated},
                    )

                self.assertEqual(self.notices(), [("owner", "subtitle_generated", message)])
                transaction.set_rollback(True)


class AccountNoticeTests(NoticeTestCase):
    def save_in_admin(self, user, **roles):
        superuser = create_test_user(is_superuser=True, is_staff=True)
        request = RequestFactory().post("/admin/users/user/")
        request.user = superuser
        for role, value in roles.items():
            setattr(user, role, value)
        with self.committed():
            UserAdmin(User, admin.site).save_model(request, user, form=None, change=True)

    def test_a_role_upgrade_reaches_the_user_and_a_removal_does_not(self):
        # role_upgraded cannot be changed, so it arrives in-app and by email although the user turned it off.
        NotificationPreference.objects.create(user=self.viewer, channels_by_type={"role_upgraded": []})

        self.save_in_admin(self.viewer, is_editor=True, advancedUser=True)
        self.save_in_admin(self.viewer, is_editor=False)

        self.assertEqual(self.notices(), [("viewer", "role_upgraded", "You now have the Trusted User, Editor role")])
        self.assertEqual(
            list(
                DomainEvent.objects.filter(type="user.role_changed")
                .order_by("occurred_at")
                .values_list("payload", flat=True)
            ),
            [
                {"user_id": self.viewer.pk, "added_roles": ["advancedUser", "is_editor"], "removed_roles": []},
                {"user_id": self.viewer.pk, "added_roles": [], "removed_roles": ["is_editor"]},
            ],
        )
        self.assertEqual([call.args[0].recipient for call in self.deliver.call_args_list], [self.viewer])

    def test_the_stored_roles_are_read_under_a_row_lock(self):
        # Two admins saving one role change at once must not both compare against the old roles.
        with CaptureQueriesContext(connection) as queries:
            self.save_in_admin(self.viewer, is_editor=True)

        (role_read,) = [
            query["sql"] for query in queries if query["sql"].startswith('SELECT "users_user"."advancedUser"')
        ]
        self.assertIn("FOR UPDATE", role_read)

    def test_saving_a_user_without_a_role_change_records_nothing(self):
        self.save_in_admin(self.viewer, name="Renamed")

        self.assertFalse(DomainEvent.objects.filter(type="user.role_changed").exists())

    def test_staff_who_kept_the_notice_on_hear_about_a_signup(self):
        NotificationPreference.objects.create(user=self.manager, channels_by_type={"user_registered": []})
        new_user = create_test_user(username="newcomer")

        with self.committed():
            user_signed_up.send(sender=User, request=RequestFactory().get("/"), user=new_user)

        self.assertEqual(self.notices(), [("editor", "user_registered", "newcomer created an account")])

    def test_an_account_created_without_signup_sends_no_notice(self):
        with self.committed():
            create_test_user(username="made_by_a_command")

        self.assertFalse(DomainEvent.objects.filter(type="user.registered").exists())
        self.assertEqual(self.notices(), [])
