from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from events.models import DomainEvent
from files.media_operations import change_visibility
from files.models import Media
from files.tests.helpers import create_test_media, create_test_user
from screenings.event_handlers import end_approvals
from screenings.models import FilmPermission, ProgrammeSegment, SegmentKind
from screenings.service import programme_schedule

from .helpers import create_screening


class ProgrammeSegmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.screening = create_screening()
        cls.film = create_test_media(create_test_user())

    def add(self, position, **fields):
        return ProgrammeSegment.objects.create(screening=self.screening, position=position, **fields)

    def add_host(self, position, **fields):
        return self.add(position, kind=SegmentKind.HOST, **({"title": "Welcome", "duration_seconds": 600} | fields))

    def assertRejected(self, add, *args, **fields):
        with self.assertRaises(IntegrityError), transaction.atomic():
            add(*args, **fields)

    def test_a_segment_is_a_complete_film_or_a_complete_host_part(self):
        self.add(1, kind=SegmentKind.FILM, media=self.film)
        self.add_host(2)
        other_film = create_test_media(self.film.user)

        for name, fields in {
            "film without media": {"kind": SegmentKind.FILM},
            "film with its own duration": {"kind": SegmentKind.FILM, "media": other_film, "duration_seconds": 600},
            "host with media": {
                "kind": SegmentKind.HOST,
                "media": other_film,
                "title": "Welcome",
                "duration_seconds": 600,
            },
            "host without a title": {"kind": SegmentKind.HOST, "duration_seconds": 600},
            "host without a duration": {"kind": SegmentKind.HOST, "title": "Welcome"},
            "host with no time": {"kind": SegmentKind.HOST, "title": "Welcome", "duration_seconds": 0},
            "unknown kind": {"kind": "break", "title": "Break", "duration_seconds": 600},
        }.items():
            with self.subTest(name):
                self.assertRejected(self.add, 3, **fields)

    def test_a_film_appears_once_in_a_programme(self):
        self.add(1, kind=SegmentKind.FILM, media=self.film)

        self.assertRejected(self.add, 2, kind=SegmentKind.FILM, media=self.film)

    def test_two_segments_cannot_keep_the_same_position(self):
        self.add_host(1)

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.add_host(1)
            connection.check_constraints()

    def test_two_segments_can_swap_positions(self):
        first, second = self.add_host(1), self.add_host(2)

        with transaction.atomic():
            ProgrammeSegment.objects.filter(pk=first.pk).update(position=2)
            ProgrammeSegment.objects.filter(pk=second.pk).update(position=1)
        connection.check_constraints()

        self.assertEqual(list(self.screening.segments.order_by("position")), [second, first])


class ProgrammeScheduleTests(SimpleTestCase):
    def host(self, minutes, **fields):
        return ProgrammeSegment(kind=SegmentKind.HOST, duration_seconds=minutes * 60, **fields)

    def film(self, seconds, **fields):
        return ProgrammeSegment(kind=SegmentKind.FILM, media=Media(duration=seconds), **fields)

    def test_segments_run_back_to_back_with_changeovers_and_shifts(self):
        manila = ZoneInfo("Asia/Manila")
        segments = [
            self.host(12, shift_minutes=5),
            self.film(28 * 60),
            self.film(35 * 60),
            self.film(20 * 60 + 1),
            self.host(30),
        ]

        schedule = programme_schedule(datetime(2027, 2, 6, 19, 0, tzinfo=manila), segments)

        self.assertEqual([item.segment for item in schedule], segments)
        self.assertEqual(
            [
                (item.start.astimezone(manila).strftime("%H:%M:%S"), item.end.astimezone(manila).strftime("%H:%M:%S"))
                for item in schedule
            ],
            [
                ("19:00:00", "19:17:00"),
                ("19:17:00", "19:47:00"),
                ("19:47:00", "20:22:00"),
                ("20:22:00", "20:47:00"),
                ("20:47:00", "21:17:00"),
            ],
        )

    def test_a_clock_change_during_the_screening_does_not_move_the_programme(self):
        starts_at = datetime(2027, 3, 28, 1, 30, tzinfo=ZoneInfo("Europe/Berlin"))

        [segment] = programme_schedule(starts_at, [self.host(60)])

        self.assertEqual(segment.end, datetime(2027, 3, 28, 1, 30, tzinfo=UTC))


class FilmPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.filmmaker = create_test_user()
        cls.screening = create_screening()

    def permission(self, state, *, approved=False, approved_by=None, **fields):
        film = create_test_media(self.filmmaker, state=state)
        if approved:
            fields |= {
                "approved_visibility": state,
                "approved_by": approved_by or self.filmmaker,
                "approved_at": timezone.now(),
            }
        return FilmPermission.objects.create(screening=self.screening, media=film, **fields)

    def test_an_approval_ends_when_the_visibility_changes(self):
        permission = self.permission("restricted", approved=True)
        self.assertTrue(permission.is_approval_current)

        change_visibility(permission.media, "private", self.filmmaker)

        self.assertFalse(FilmPermission.objects.get(pk=permission.pk).is_approval_current)

    def test_an_approval_does_not_return_with_the_visibility(self):
        permission = self.permission("restricted", approved=True)

        with self.captureOnCommitCallbacks(execute=True):
            change_visibility(permission.media, "private", self.filmmaker)
        change_visibility(permission.media, "restricted", self.filmmaker)

        permission = FilmPermission.objects.get(pk=permission.pk)
        self.assertFalse(permission.is_approval_current)
        self.assertEqual(
            (permission.approved_visibility, permission.approved_by, permission.approved_at), ("", None, None)
        )

    def test_an_approval_given_after_the_change_stays(self):
        permission = self.permission("restricted")
        with self.captureOnCommitCallbacks(execute=True):
            change_visibility(permission.media, "private", self.filmmaker)
        FilmPermission.objects.filter(pk=permission.pk).update(
            approved_visibility="private", approved_by=self.filmmaker, approved_at=timezone.now()
        )

        # A handler runs at least once, so the same change can arrive again.
        end_approvals(DomainEvent.objects.get(type="media.visibility_changed"))

        self.assertTrue(FilmPermission.objects.get(pk=permission.pk).is_approval_current)

    def test_only_protected_films_need_an_approval(self):
        for state, is_current in {"public": True, "unlisted": True, "restricted": False, "private": False}.items():
            with self.subTest(state=state):
                self.assertIs(self.permission(state).is_approval_current, is_current)

    def test_replay_needs_a_public_film_and_a_permission(self):
        self.assertTrue(self.permission("public", replay_permitted=True).is_replay_eligible)
        self.assertFalse(self.permission("public").is_replay_eligible)
        for state in ("unlisted", "restricted", "private"):
            with self.subTest(state=state):
                self.assertFalse(self.permission(state, approved=True, replay_permitted=True).is_replay_eligible)

    def test_downloads_are_off_until_they_are_allowed(self):
        self.assertTrue(self.permission("public").downloads_disabled)

    def test_an_approval_is_recorded_whole_or_not_at_all(self):
        permission = self.permission("restricted")
        for fields in (
            {"approved_visibility": "restricted"},
            {"approved_at": timezone.now()},
            {"approved_by": self.filmmaker},
            {"approved_by": self.filmmaker, "approved_at": timezone.now()},
            {"approved_visibility": "restricted", "approved_by": self.filmmaker},
        ):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                FilmPermission.objects.filter(pk=permission.pk).update(**fields)

    def test_an_approval_outlives_the_account_of_the_approver(self):
        editor = create_test_user()
        permission = self.permission("restricted", approved=True, approved_by=editor)

        editor.delete()

        permission = FilmPermission.objects.get(pk=permission.pk)
        self.assertIsNone(permission.approved_by)
        self.assertTrue(permission.is_approval_current)

    def test_a_film_has_one_permission_per_screening(self):
        permission = self.permission("public")

        FilmPermission.objects.create(screening=create_screening(), media=permission.media)
        with self.assertRaises(IntegrityError), transaction.atomic():
            FilmPermission.objects.create(screening=self.screening, media=permission.media)
