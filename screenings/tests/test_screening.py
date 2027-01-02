from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.utils import DataError
from django.test import TestCase
from django.utils import timezone

from screenings.models import ParticipantRole, Reaction, Screening
from screenings.service import create_invite_batch

from .helpers import create_screening, invite_account


class ScreeningTests(TestCase):
    def test_the_database_rejects_values_outside_the_rules(self):
        for fields in ({"seat_cap": 0}, {"doors_open_minutes": 20}):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                create_screening(**fields)

        create_screening(seat_cap=1, doors_open_minutes=0)
        create_screening(doors_open_minutes=30)

    def test_the_time_zone_is_an_iana_name(self):
        create_screening(timezone="Asia/Jakarta").full_clean()

        for name in ("Asia/Atlantis", "+08:00", "../etc/passwd", ""):
            with self.subTest(name=name), self.assertRaises(ValidationError) as raised:
                create_screening(timezone=name).full_clean()
            self.assertEqual(list(raised.exception.message_dict), ["timezone"])

    def test_the_seat_cap_does_not_drop_below_the_places_already_taken(self):
        screening = create_screening(seat_cap=3)
        create_invite_batch(screening, size=2, created_by=None)

        screening.seat_cap = 2
        screening.full_clean()

        screening.seat_cap = 1
        with self.assertRaises(ValidationError) as raised:
            screening.full_clean()
        self.assertEqual(list(raised.exception.message_dict), ["seat_cap"])

    def test_a_publication_time_belongs_to_a_published_screening(self):
        now = timezone.now()
        create_screening(status="published", published_at=now)

        for fields in ({"status": "published"}, {"status": "draft", "published_at": now}):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                create_screening(**fields)

    def test_each_screening_gets_its_own_stream_key(self):
        first, second = create_screening(), create_screening()

        self.assertGreaterEqual(len(first.stream_key), 32)
        self.assertNotEqual(first.stream_key, second.stream_key)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Screening.objects.filter(pk=second.pk).update(stream_key=first.stream_key)


class ChatAndReactionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.viewer = invite_account(create_screening())

    def test_a_message_has_at_most_500_characters(self):
        self.viewer.chat_messages.create(author_role=ParticipantRole.VIEWER, body="é" * 500)

        with self.assertRaises(DataError), transaction.atomic():
            self.viewer.chat_messages.create(author_role=ParticipantRole.VIEWER, body="é" * 501)

    def test_a_room_reads_only_its_own_chat_in_the_order_it_was_sent(self):
        elsewhere = invite_account(create_screening())
        first = self.viewer.chat_messages.create(author_role=ParticipantRole.VIEWER, body="First")
        elsewhere.chat_messages.create(author_role=ParticipantRole.VIEWER, body="In another room")
        second = self.viewer.chat_messages.create(author_role=ParticipantRole.VIEWER, body="Second")

        self.assertEqual(list(self.viewer.screening.chat_messages.order_by("created_at")), [first, second])

    def test_only_the_nine_emoji_are_stored(self):
        for emoji in ("❤️", "👏", "😢", "🔥", "😮", "✊", "😂", "🙏", "💯"):
            Reaction.objects.create(participant=self.viewer, emoji=emoji)

        for emoji in ("👍", "love", ""):
            with self.subTest(emoji=emoji), self.assertRaises(IntegrityError), transaction.atomic():
                Reaction.objects.create(participant=self.viewer, emoji=emoji)
