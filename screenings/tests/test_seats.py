from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from screenings.models import Participant, ParticipantRole, Seat, SeatReleaseReason
from screenings.service import create_invite_batch

from .helpers import create_screening, invite_account, redeem


def claim(participant):
    return Seat.objects.create(participant=participant, device_digest="a" * 64)


def release(seat):
    seat.released_at = timezone.now()
    seat.release_reason = SeatReleaseReason.LEFT
    seat.save()


class SeatTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.screening = create_screening()

    def test_only_held_viewer_seats_are_occupied(self):
        batch = create_invite_batch(self.screening, size=1, created_by=None)
        claim(redeem(batch.links.get()))
        claim(invite_account(self.screening))
        release(claim(invite_account(self.screening)))
        claim(invite_account(self.screening, role=ParticipantRole.MODERATOR))
        claim(invite_account(self.screening, role=ParticipantRole.HOST))
        claim(invite_account(create_screening()))

        self.assertEqual(self.screening.seats_occupied, 2)

    def test_a_deleted_account_does_not_occupy_a_seat(self):
        batch = create_invite_batch(self.screening, size=1, created_by=None)
        claim(redeem(batch.links.get()))
        viewer = invite_account(self.screening)
        claim(viewer)

        viewer.user.delete()

        self.assertEqual(self.screening.seats_occupied, 1)

    def test_a_removed_viewer_does_not_occupy_a_seat(self):
        claim(invite_account(self.screening))
        removed = invite_account(self.screening)
        claim(removed)

        Participant.objects.filter(pk=removed.pk).update(removed_at=timezone.now())

        self.assertEqual(self.screening.seats_occupied, 1)
        self.assertEqual(self.screening.places_allocated, 1)

    def test_a_person_holds_one_seat_at_a_time(self):
        viewer = invite_account(self.screening)
        seat = claim(viewer)
        with self.assertRaises(IntegrityError), transaction.atomic():
            claim(viewer)

        release(seat)
        claim(viewer)

        self.assertEqual(viewer.seats.count(), 2)

    def test_a_release_needs_both_a_time_and_a_reason(self):
        seat = claim(invite_account(self.screening))
        for fields in ({"released_at": timezone.now()}, {"release_reason": SeatReleaseReason.IDLE}):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                Seat.objects.filter(pk=seat.pk).update(**fields)


class ParticipantTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.screening = create_screening()

    def test_a_participant_is_not_both_an_account_and_a_guest(self):
        batch = create_invite_batch(self.screening, size=1, created_by=None)

        with self.assertRaises(IntegrityError), transaction.atomic():
            invite_account(self.screening, invite_link=batch.links.get())

    def test_an_account_has_one_participant_per_screening(self):
        viewer = invite_account(self.screening)

        Participant.objects.create(screening=create_screening(), user=viewer.user)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Participant.objects.create(screening=self.screening, user=viewer.user)

    def test_a_link_admits_one_guest(self):
        link = create_invite_batch(self.screening, size=1, created_by=None).links.get()
        redeem(link)

        with self.assertRaises(IntegrityError), transaction.atomic():
            redeem(link)

    def test_chat_history_outlives_the_account(self):
        viewer = invite_account(self.screening, display_name="Maria Santos")
        viewer.chat_messages.create(author_role=ParticipantRole.VIEWER, body="Salamat!")

        viewer.user.delete()

        viewer.refresh_from_db()
        self.assertEqual((viewer.user, viewer.display_name), (None, "Maria Santos"))
        self.assertEqual(viewer.chat_messages.get().body, "Salamat!")
        self.assertEqual(self.screening.places_allocated, 0)
