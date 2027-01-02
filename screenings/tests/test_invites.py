from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.db.models import RestrictedError
from django.test import TestCase
from django.utils import timezone

from files.tests.helpers import create_test_user
from screenings.models import InviteBatch, InviteLink, Participant, ParticipantRole, Screening
from screenings.service import InvalidBatchSize, NotEnoughFreePlaces, create_invite_batch

from .helpers import create_screening, invite_account, redeem


class InviteTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organiser = create_test_user()
        cls.screening = create_screening()

    def create_batch(self, size, screening=None, **fields):
        return create_invite_batch(screening or self.screening, size=size, created_by=self.organiser, **fields)

    def links(self, batch):
        """Load the links again, as a new request does."""
        return list(InviteLink.objects.filter(batch=batch).order_by("created_at", "pk"))


class PlacesTests(InviteTestCase):
    def test_accounts_and_links_take_places(self):
        for _ in range(12):
            invite_account(self.screening)
        for size in (15, 5, 6):
            self.create_batch(size)

        self.assertEqual((self.screening.places_allocated, self.screening.free_places), (38, 12))

    def test_moderators_hosts_and_removed_accounts_take_no_place(self):
        invite_account(self.screening)
        invite_account(self.screening, removed_at=timezone.now())
        invite_account(self.screening, role=ParticipantRole.MODERATOR)
        invite_account(self.screening, role=ParticipantRole.HOST)

        self.assertEqual(self.screening.places_allocated, 1)

    def test_a_guest_made_a_moderator_takes_no_place(self):
        [guest, _] = [redeem(link) for link in self.links(self.create_batch(2))]
        guest.role = ParticipantRole.MODERATOR
        guest.save()

        self.assertEqual(self.screening.places_allocated, 1)

    def test_a_removed_guest_gives_the_place_back(self):
        [guest, _] = [redeem(link) for link in self.links(self.create_batch(2))]
        guest.removed_at = timezone.now()
        guest.save()

        self.assertEqual(self.screening.places_allocated, 1)

    def test_places_are_counted_per_screening(self):
        self.create_batch(3, screening=create_screening())

        self.assertEqual(self.screening.places_allocated, 0)


class InviteBatchCreationTests(InviteTestCase):
    def test_batch_has_one_link_per_guest_with_its_own_viewing_code(self):
        batch = self.create_batch(10, label="Partner organisations")

        codes = [link.viewing_code for link in self.links(batch)]
        self.assertEqual(len(set(codes)), 10)
        for code in codes:
            self.assertRegex(code, r"^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$")
        self.assertEqual(batch.created_by, self.organiser)

    def test_a_viewing_code_in_use_is_not_given_out_again(self):
        InviteLink.objects.create(batch=self.create_batch(1), viewing_code="AB12-CD34")

        with patch("screenings.service.generate_viewing_code", side_effect=["AB12-CD34", "EF56-GH78"]):
            batch = self.create_batch(1)

        self.assertEqual([link.viewing_code for link in self.links(batch)], ["EF56-GH78"])

    def test_a_batch_without_a_label_is_named_by_its_number(self):
        self.assertEqual(str(self.create_batch(1)), "Single-seat batch 1")
        self.assertEqual(str(self.create_batch(1, label="Press")), "Press")

    def test_the_number_of_a_deleted_batch_is_not_reused(self):
        self.assertEqual(self.create_batch(1).number, 1)
        second = self.create_batch(1)
        self.assertEqual(second.number, 2)
        second.delete()

        self.assertEqual(self.create_batch(1).number, 3)

    def test_each_screening_numbers_its_own_batches(self):
        self.create_batch(1)

        self.assertEqual(self.create_batch(1, screening=create_screening()).number, 1)

    def test_a_later_save_by_the_caller_keeps_the_numbering(self):
        self.create_batch(1)
        self.screening.title = "New title"
        self.screening.save()

        self.assertEqual(self.create_batch(1, screening=Screening.objects.get(pk=self.screening.pk)).number, 2)

    def test_a_save_of_a_screening_loaded_before_the_batch_keeps_the_numbering(self):
        loaded_earlier = Screening.objects.get(pk=self.screening.pk)
        self.assertEqual(self.create_batch(1).number, 1)

        loaded_earlier.title = "New title"
        loaded_earlier.save()

        self.assertEqual(Screening.objects.get(pk=self.screening.pk).title, "New title")
        self.assertEqual(self.create_batch(1).number, 2)

    def test_a_size_outside_1_to_5000_creates_nothing(self):
        screening = create_screening(seat_cap=6000)
        for size in (0, 5001):
            with self.subTest(size=size), self.assertRaises(InvalidBatchSize):
                self.create_batch(size, screening=screening)

        self.assertFalse(InviteBatch.objects.exists())
        self.assertEqual(self.create_batch(5000, screening=screening).links.count(), 5000)

    def test_a_size_above_the_free_places_creates_nothing(self):
        screening = create_screening(seat_cap=3)

        with self.assertRaises(NotEnoughFreePlaces) as raised:
            self.create_batch(4, screening=screening)

        self.assertEqual(raised.exception.free_places, 3)
        self.assertFalse(InviteBatch.objects.exists())
        self.assertEqual(self.create_batch(3, screening=screening).number, 1)

    def test_a_failure_while_the_links_are_written_rolls_everything_back(self):
        with (
            patch("screenings.service.InviteLink.objects.bulk_create", side_effect=IntegrityError),
            self.assertRaises(IntegrityError),
        ):
            self.create_batch(2)

        self.assertFalse(InviteBatch.objects.exists())
        self.assertEqual(Screening.objects.get(pk=self.screening.pk).last_batch_number, 0)


class InviteTokenTests(InviteTestCase):
    def test_a_token_leads_back_to_its_link(self):
        first, second = self.links(self.create_batch(2))

        self.assertEqual(InviteLink.from_token(first.token), first)
        self.assertEqual(InviteLink.from_token(second.token), second)

    def test_a_changed_token_leads_nowhere(self):
        [link] = self.links(self.create_batch(1))
        token = link.token
        changed = [
            token[:index] + ("0" if character != "0" else "1") + token[index + 1 :]
            for index, character in enumerate(token)
        ]

        for value in (*changed, token[:-1], str(link.pk), link.pk.hex, "", "é"):
            with self.subTest(value=value):
                self.assertIsNone(InviteLink.from_token(value))

    def test_the_token_of_a_deleted_link_leads_nowhere(self):
        [link] = self.links(self.create_batch(1))
        token = link.token
        link.delete()

        self.assertIsNone(InviteLink.from_token(token))


class RevocationTests(InviteTestCase):
    def test_revoking_stops_the_unused_links_and_keeps_the_redeemed_ones(self):
        batch = self.create_batch(5)
        links = self.links(batch)
        for link in links[:2]:
            redeem(link)
        self.assertEqual([link.is_usable for link in self.links(batch)], [True] * 5)
        self.assertEqual(self.screening.free_places, 45)

        batch.revoke(self.organiser)

        self.assertEqual(batch.retained_count, 2)
        self.assertEqual([link.is_usable for link in self.links(batch)], [True, True, False, False, False])
        self.assertEqual(self.screening.free_places, 48)

    def test_a_revoked_batch_holds_a_place_only_for_its_viewers_who_were_not_removed(self):
        batch = self.create_batch(4)
        viewer, removed, moderator = (redeem(link) for link in self.links(batch)[:3])
        Participant.objects.filter(pk=removed.pk).update(removed_at=timezone.now())
        Participant.objects.filter(pk=moderator.pk).update(role=ParticipantRole.MODERATOR)

        batch.revoke(self.organiser)

        self.assertEqual(batch.retained_count, 1)
        self.assertEqual(self.screening.places_allocated, 1)
        self.assertIsNone(viewer.removed_at)

    def test_a_second_revocation_changes_nothing(self):
        batch = self.create_batch(1)
        stale = InviteBatch.objects.get(pk=batch.pk)
        batch.revoke(self.organiser)
        revoked_at = batch.revoked_at
        self.assertIsNotNone(revoked_at)

        stale.revoke(create_test_user())

        self.assertEqual((stale.revoked_at, stale.revoked_by), (revoked_at, self.organiser))
        batch.refresh_from_db()
        self.assertEqual((batch.revoked_at, batch.revoked_by), (revoked_at, self.organiser))

    def test_the_link_of_a_removed_guest_stops_working(self):
        batch = self.create_batch(1)
        guest = redeem(self.links(batch)[0])
        guest.removed_at = timezone.now()
        guest.save()

        self.assertFalse(self.links(batch)[0].is_usable)


class DeletionTests(InviteTestCase):
    def test_a_screening_with_a_guest_can_be_deleted(self):
        redeem(self.links(self.create_batch(1))[0])

        self.screening.delete()

        self.assertFalse(InviteLink.objects.exists())
        self.assertFalse(Participant.objects.exists())

    def test_a_batch_with_a_guest_cannot_be_deleted(self):
        batch = self.create_batch(2)
        guest = redeem(self.links(batch)[0])

        with self.assertRaises(RestrictedError), transaction.atomic():
            batch.delete()

        self.assertEqual(Participant.objects.get(), guest)


class InviteConstraintTests(InviteTestCase):
    def test_two_batches_cannot_share_a_number(self):
        InviteBatch.objects.create(screening=self.screening, number=1)

        with self.assertRaises(IntegrityError), transaction.atomic():
            InviteBatch.objects.create(screening=self.screening, number=1)

    def test_batch_numbers_start_at_1(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            InviteBatch.objects.create(screening=self.screening, number=0)

    def test_two_links_cannot_share_a_viewing_code(self):
        batch = self.create_batch(1)

        with self.assertRaises(IntegrityError), transaction.atomic():
            InviteLink.objects.create(batch=batch, viewing_code=batch.links.get().viewing_code)
