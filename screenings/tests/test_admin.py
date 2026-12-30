from django.apps import apps
from django.test import TestCase, override_settings
from django.urls import reverse

from files.tests.helpers import create_test_media, create_test_user
from screenings.models import (
    FilmPermission,
    ModerationAction,
    ModerationLogEntry,
    ParticipantRole,
    ProgrammeSegment,
    Reaction,
    Screening,
    Seat,
)
from screenings.service import create_invite_batch

from .helpers import create_screening, redeem


@override_settings(MFA_REQUIRED_ROLES=[])
class ScreeningsAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = create_test_user(is_superuser=True, is_staff=True)
        cls.screening = create_screening()
        cls.link = create_invite_batch(cls.screening, size=1, created_by=cls.superuser).links.get()
        guest = redeem(cls.link)
        film = create_test_media(cls.superuser)
        ProgrammeSegment.objects.create(screening=cls.screening, position=1, kind="film", media=film)
        FilmPermission.objects.create(screening=cls.screening, media=film)
        Seat.objects.create(participant=guest, device_digest="a" * 64)
        guest.chat_messages.create(author_role=ParticipantRole.VIEWER, body="Hello")
        Reaction.objects.create(participant=guest, emoji="👏")
        cls.entry = ModerationLogEntry.objects.create(screening=cls.screening, action=ModerationAction.MUTE)

    def setUp(self):
        self.client.force_login(self.superuser)

    def test_every_list_and_record_opens(self):
        for model in apps.get_app_config("screenings").get_models():
            with self.subTest(model=model.__name__):
                name = f"admin:screenings_{model._meta.model_name}"
                self.assertEqual(self.client.get(reverse(f"{name}_changelist")).status_code, 200)
                record = reverse(f"{name}_change", args=[model.objects.get().pk])
                self.assertEqual(self.client.get(record).status_code, 200)

    def test_the_moderation_log_is_read_only(self):
        change_url = reverse("admin:screenings_moderationlogentry_change", args=[self.entry.pk])
        delete_url = reverse("admin:screenings_moderationlogentry_delete", args=[self.entry.pk])

        self.assertEqual(self.client.get(reverse("admin:screenings_moderationlogentry_add")).status_code, 403)
        self.assertEqual(self.client.post(change_url, {"action": "hold"}).status_code, 403)
        self.assertEqual(self.client.post(delete_url, {"post": "yes"}).status_code, 403)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.action, "mute")

    def test_batches_and_links_are_not_added_by_hand(self):
        for model in ("invitebatch", "invitelink"):
            with self.subTest(model=model):
                self.assertEqual(self.client.get(reverse(f"admin:screenings_{model}_add")).status_code, 403)

    def test_the_stream_key_and_the_invite_token_are_not_shown(self):
        screening = self.client.get(reverse("admin:screenings_screening_change", args=[self.screening.pk]))
        link = self.client.get(reverse("admin:screenings_invitelink_change", args=[self.link.pk]))

        self.assertNotContains(screening, Screening.objects.get().stream_key)
        self.assertNotContains(link, self.link.token)
        self.assertContains(link, self.link.viewing_code)
