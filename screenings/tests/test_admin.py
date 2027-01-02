from datetime import UTC, datetime

from django.apps import apps
from django.test import TestCase, override_settings
from django.urls import reverse

from files.tests.helpers import create_test_media, create_test_user
from screenings.models import (
    FilmPermission,
    InviteLink,
    ModerationAction,
    ModerationLogEntry,
    Participant,
    ParticipantRole,
    ProgrammeSegment,
    Reaction,
    Screening,
    Seat,
)
from screenings.service import create_invite_batch

from .helpers import create_screening, invite_account, redeem


@override_settings(MFA_REQUIRED_ROLES=[])
class ScreeningsAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = create_test_user(is_superuser=True, is_staff=True)
        cls.screening = create_screening()
        cls.link = create_invite_batch(cls.screening, size=1, created_by=cls.superuser).links.get()
        guest = cls.guest = redeem(cls.link)
        cls.film = create_test_media(cls.superuser)
        ProgrammeSegment.objects.create(screening=cls.screening, position=1, kind="film", media=cls.film)
        cls.permission = FilmPermission.objects.create(
            screening=cls.screening,
            media=cls.film,
            approved_visibility="restricted",
            approved_by=cls.superuser,
            approved_at=datetime(2027, 1, 10, 9, 0, tzinfo=UTC),
        )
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

    def test_an_approval_stays_with_the_film_and_screening_it_was_given_for(self):
        other_film = create_test_media(self.superuser)
        other_screening = create_screening()
        form = {
            "screening": other_screening.pk,
            "media": other_film.pk,
            "approved_visibility": "restricted",
            "approved_by": self.superuser.pk,
            "approved_at_0": "2027-01-10",
            "approved_at_1": "09:00:00",
            "downloads_disabled": "on",
        }

        response = self.client.post(reverse("admin:screenings_filmpermission_change", args=[self.permission.pk]), form)

        self.assertEqual(response.status_code, 302)
        self.permission.refresh_from_db()
        self.assertEqual(self.permission.media, self.film)
        self.assertEqual(self.permission.screening, self.screening)
        self.assertEqual(self.permission.approved_visibility, "restricted")

    def test_a_new_film_permission_names_its_film_and_screening(self):
        other_film = create_test_media(self.superuser)
        form = {"screening": self.screening.pk, "media": other_film.pk, "downloads_disabled": "on"}

        response = self.client.post(reverse("admin:screenings_filmpermission_add"), form)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(FilmPermission.objects.filter(screening=self.screening, media=other_film).exists())

    def test_a_participant_is_not_deleted_by_hand(self):
        delete_url = reverse("admin:screenings_participant_delete", args=[self.guest.pk])

        self.assertEqual(self.client.post(delete_url, {"post": "yes"}).status_code, 403)
        self.assertTrue(Participant.objects.filter(pk=self.guest.pk).exists())

    def test_a_removed_guest_keeps_the_invite_link_spent(self):
        form = {
            "screening": self.screening.pk,
            "invite_link": "",
            "role": "viewer",
            "removed_at_0": "2027-02-06",
            "removed_at_1": "11:30:00",
        }

        response = self.client.post(reverse("admin:screenings_participant_change", args=[self.guest.pk]), form)

        self.assertEqual(response.status_code, 302)
        self.guest.refresh_from_db()
        self.assertEqual(self.guest.removed_at, datetime(2027, 2, 6, 11, 30, tzinfo=UTC))
        self.assertEqual(self.guest.invite_link, self.link)
        self.assertFalse(InviteLink.objects.get(pk=self.link.pk).is_usable)

    def test_the_seat_cap_is_not_lowered_below_the_places_already_taken(self):
        screening = create_screening(seat_cap=2)
        create_invite_batch(screening, size=2, created_by=self.superuser)
        form = {
            "title": "Defenders and the Frontlines",
            "starts_at_0": "2027-02-06",
            "starts_at_1": "11:00:00",
            "timezone": "Asia/Manila",
            "doors_open_minutes": 15,
            "seat_cap": 1,
            "cover_crop": "left",
            "post_event_chat": "read_only",
            "status": "draft",
        }

        response = self.client.post(reverse("admin:screenings_screening_change", args=[screening.pk]), form)

        self.assertContains(response, "2 places are already taken")
        self.assertEqual(list(response.context["adminform"].form.errors), ["seat_cap"])
        screening.refresh_from_db()
        self.assertEqual(screening.seat_cap, 2)

    def test_a_participant_stays_in_its_screening(self):
        other_screening = create_screening()
        form = {"screening": other_screening.pk, "invite_link": "", "role": "moderator"}

        response = self.client.post(reverse("admin:screenings_participant_change", args=[self.guest.pk]), form)

        self.assertEqual(response.status_code, 302)
        self.guest.refresh_from_db()
        self.assertEqual(self.guest.role, "moderator")
        self.assertEqual(self.guest.screening, self.screening)

    def test_a_chat_message_keeps_its_author(self):
        message = self.guest.chat_messages.get()
        outsider = invite_account(create_screening())
        form = {"author": outsider.pk, "author_role": "viewer", "body": "Hello, everyone"}

        response = self.client.post(reverse("admin:screenings_chatmessage_change", args=[message.pk]), form)

        self.assertEqual(response.status_code, 302)
        message.refresh_from_db()
        self.assertEqual(message.body, "Hello, everyone")
        self.assertEqual(message.author, self.guest)
        self.assertEqual(message.screening, self.screening)

    def test_a_batch_is_revoked_by_hand(self):
        batch = self.link.batch
        form = {
            "created_by": self.superuser.pk,
            "revoked_at_0": "2027-02-01",
            "revoked_at_1": "08:00:00",
            "revoked_by": self.superuser.pk,
        }

        response = self.client.post(reverse("admin:screenings_invitebatch_change", args=[batch.pk]), form)

        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertEqual(batch.revoked_at, datetime(2027, 2, 1, 8, 0, tzinfo=UTC))
        self.assertEqual(batch.revoked_by, self.superuser)

    def test_a_revocation_is_not_undone_by_hand(self):
        revoked = create_invite_batch(self.screening, size=1, created_by=self.superuser)
        revoked.revoke(by=self.superuser)
        form = {
            "label": "Partner group",
            "created_by": self.superuser.pk,
            "revoked_at_0": "",
            "revoked_at_1": "",
            "revoked_by": "",
        }

        response = self.client.post(reverse("admin:screenings_invitebatch_change", args=[revoked.pk]), form)

        self.assertEqual(response.status_code, 302)
        revoked.refresh_from_db()
        self.assertEqual(revoked.label, "Partner group")
        self.assertIsNotNone(revoked.revoked_at)
        self.assertEqual(revoked.revoked_by, self.superuser)
        self.assertFalse(revoked.links.get().is_usable)

    def test_a_batch_stays_in_its_screening(self):
        batch = self.link.batch
        other_screening = create_screening()
        form = {"screening": other_screening.pk, "label": "Partner group", "created_by": self.superuser.pk}

        response = self.client.post(reverse("admin:screenings_invitebatch_change", args=[batch.pk]), form)

        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertEqual(batch.label, "Partner group")
        self.assertEqual(batch.screening, self.screening)
        self.assertEqual(create_invite_batch(other_screening, size=1, created_by=self.superuser).number, 1)

    def test_a_revoked_link_is_not_moved_to_a_batch_that_still_works(self):
        revoked = create_invite_batch(self.screening, size=1, created_by=self.superuser)
        revoked.revoke(by=self.superuser)
        link = revoked.links.get()

        response = self.client.post(
            reverse("admin:screenings_invitelink_change", args=[link.pk]), {"batch": self.link.batch.pk}
        )

        self.assertEqual(response.status_code, 302)
        link = InviteLink.objects.get(pk=link.pk)
        self.assertEqual(link.batch, revoked)
        self.assertFalse(link.is_usable)

    def test_the_stream_key_and_the_invite_token_are_not_shown(self):
        screening = self.client.get(reverse("admin:screenings_screening_change", args=[self.screening.pk]))
        link = self.client.get(reverse("admin:screenings_invitelink_change", args=[self.link.pk]))

        self.assertNotContains(screening, Screening.objects.get().stream_key)
        self.assertNotContains(link, self.link.token)
        self.assertContains(link, self.link.viewing_code)
