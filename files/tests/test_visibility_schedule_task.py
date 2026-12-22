from datetime import datetime, timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from events.models import DomainEvent
from files.models import Media
from files.tasks import apply_visibility_schedules
from files.tests.helpers import create_test_media, create_test_user
from notifications.models import Notification


class VisibilityScheduleTaskTest(TestCase):
    def setUp(self):
        self.user = create_test_user()

    def _media_with_schedule(self, *, state="public", start=None, expires=None, after="private", window="public"):
        media = create_test_media(self.user, state=state)
        Media.objects.filter(pk=media.pk).update(
            visibility_start_date=start,
            visibility_expires_at=expires,
            visibility_after_expiry=after,
            visibility_window_state=window,
        )
        media.refresh_from_db()
        return media

    def test_before_start_is_private_even_when_after_expiry_is_unlisted(self):
        now = timezone.now()
        media = self._media_with_schedule(
            state="public",
            start=now + timedelta(days=2),
            expires=now + timedelta(days=5),
            after="unlisted",
            window="public",
        )

        apply_visibility_schedules()

        media.refresh_from_db()
        self.assertEqual(media.state, "private")

    def test_active_window_restores_window_state(self):
        now = timezone.now()
        media = self._media_with_schedule(
            state="private",
            start=now - timedelta(days=1),
            expires=now + timedelta(days=1),
            after="private",
            window="public",
        )

        apply_visibility_schedules()

        media.refresh_from_db()
        self.assertEqual(media.state, "public")

    def test_expired_window_applies_after_expiry_state(self):
        now = timezone.now()
        media = self._media_with_schedule(
            state="public",
            start=now - timedelta(days=5),
            expires=now - timedelta(days=1),
            after="unlisted",
            window="public",
        )

        apply_visibility_schedules()

        media.refresh_from_db()
        self.assertEqual(media.state, "unlisted")

    def test_no_schedule_is_unchanged(self):
        media = create_test_media(self.user, state="public")

        apply_visibility_schedules()

        media.refresh_from_db()
        self.assertEqual(media.state, "public")

    def test_idempotent_state_does_not_save_or_notify(self):
        now = timezone.now()
        self._media_with_schedule(
            state="private",
            start=now + timedelta(days=2),
            expires=now + timedelta(days=5),
            after="unlisted",
            window="public",
        )

        with (
            patch("files.models.Media._invalidate_permission_cache") as invalidate_cache,
            patch("files.tasks.media_init.apply_async") as media_init,
        ):
            apply_visibility_schedules()

        invalidate_cache.assert_not_called()
        self.assertFalse(DomainEvent.objects.exists())
        media_init.assert_not_called()

    def test_a_transition_to_public_records_the_publish_with_no_actor(self):
        now = timezone.now()
        media = self._media_with_schedule(
            state="private",
            start=now - timedelta(days=1),
            expires=now + timedelta(days=1),
            after="private",
            window="public",
        )

        apply_visibility_schedules()

        media.refresh_from_db()
        self.assertEqual(media.state, "public")
        published = DomainEvent.objects.get(type="media.published")
        self.assertEqual((published.payload["media_id"], published.actor), (media.pk, None))

    def test_lock_returns_without_running_inner_task(self):
        with (
            patch("files.tasks.scheduled_task_lock_cache.add", return_value=False),
            patch("files.tasks.maintenance._apply_visibility_schedules_inner") as inner,
        ):
            apply_visibility_schedules()

        inner.assert_not_called()

    def test_per_row_error_isolated(self):
        now = timezone.now()
        first = self._media_with_schedule(
            state="public",
            start=now + timedelta(days=1),
            expires=now + timedelta(days=2),
            after="private",
            window="public",
        )
        second = self._media_with_schedule(
            state="public",
            start=now + timedelta(days=1),
            expires=now + timedelta(days=2),
            after="private",
            window="public",
        )

        # Key the failure on the specific instance rather than call order, so the
        # test is robust to other scheduled media in the (mirrored) test DB and to
        # queryset ordering. `first` raises; every other row computes normally.
        real_expected = Media.expected_visibility_state

        def fake_expected(self, now=None):
            if self.pk == first.pk:
                raise ValueError("bad row")
            return real_expected(self, now)

        with patch("files.tasks.maintenance.Media.expected_visibility_state", autospec=True, side_effect=fake_expected):
            apply_visibility_schedules()

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.state, "public")
        self.assertEqual(second.state, "private")


@override_settings(
    PORTAL_NAME="Cinemata",
    CURATOR_CONTACT_EMAIL="curators@example.org",
    SSL_FRONTEND_HOST="https://films.example.org",
)
@patch("notifications.channels.EmailChannel.deliver")
class ScheduleNotificationTest(TestCase):
    """The owner hears once about each change the schedule makes (#864, #1145, #1149)."""

    def _scheduled_media(self, *, username, title, state, start, expires, after, window):
        user = create_test_user(username=username, email=f"{username}@example.com")
        media = create_test_media(user, state=state)
        Media.objects.filter(pk=media.pk).update(
            title=title,
            visibility_start_date=start,
            visibility_expires_at=expires,
            visibility_after_expiry=after,
            visibility_window_state=window,
        )
        media.refresh_from_db()
        return media

    def _run_schedule(self):
        with self.captureOnCommitCallbacks(execute=True):
            apply_visibility_schedules()

    def _notifications(self):
        return list(
            Notification.objects.order_by("pk").values_list("recipient__username", "notification_type", "message")
        )

    def test_each_closed_window_notifies_its_owner_once_with_the_new_state(self, deliver):
        # The filmmaker picked 3 March 2025 as the end date. The edit form stores
        # that as local midnight at the start of the following day.
        expires = timezone.make_aware(datetime(2025, 3, 4))
        for username, title, after in [("ana", "Harbour Lights", "unlisted"), ("budi", "River Songs", "private")]:
            self._scheduled_media(
                username=username,
                title=title,
                state="public",
                start=expires - timedelta(days=10),
                expires=expires,
                after=after,
                window="public",
            )

        self._run_schedule()
        self._run_schedule()

        self.assertEqual(
            self._notifications(),
            [
                ("ana", "visibility_changed", "Your visibility schedule made 'Harbour Lights' unlisted"),
                ("budi", "visibility_changed", "Your visibility schedule made 'River Songs' private"),
            ],
        )
        emails = {call.args[0].recipient.username: call.args[1] for call in deliver.call_args_list}
        self.assertIn("This means only people with the link can see it.", emails["ana"].email_body)
        self.assertIn("If you have questions, write to us at curators@example.org.", emails["ana"].email_body)
        self.assertIn("https://films.example.org/view?m=", emails["ana"].email_body)
        self.assertIn("This means it is hidden from public view.", emails["budi"].email_body)

    def test_a_window_opening_into_unlisted_notifies_the_owner(self, _):
        now = timezone.now()
        self._scheduled_media(
            username="citra",
            title="Night Market",
            state="private",
            start=now - timedelta(hours=1),
            expires=now + timedelta(days=7),
            after="private",
            window="unlisted",
        )

        self._run_schedule()

        self.assertEqual(
            self._notifications(),
            [("citra", "visibility_changed", "Your visibility schedule made 'Night Market' unlisted")],
        )

    def test_a_window_already_in_its_after_expiry_state_is_settled_without_a_notification(self, _):
        # MediaForm.save() applies the expected state when details are saved, so the
        # owner already made this change themselves before the task runs.
        expires = timezone.make_aware(datetime(2025, 3, 4))
        media = self._scheduled_media(
            username="eko",
            title="Paper Boats",
            state="unlisted",
            start=expires - timedelta(days=10),
            expires=expires,
            after="unlisted",
            window="public",
        )

        self._run_schedule()

        media.refresh_from_db()
        self.assertEqual(media.state, "unlisted")
        self.assertIsNone(media.visibility_expires_at)
        self.assertEqual(self._notifications(), [])

    def test_a_window_opening_into_public_sends_exactly_one_published_notification(self, deliver):
        now = timezone.now()
        media = self._scheduled_media(
            username="dewi",
            title="Quiet Shore",
            state="private",
            start=now - timedelta(days=1),
            expires=now + timedelta(days=1),
            after="private",
            window="public",
        )

        self._run_schedule()
        self._run_schedule()

        media.refresh_from_db()
        self.assertEqual(media.state, "public")
        self.assertEqual(
            self._notifications(), [("dewi", "media_published", "'Quiet Shore' is now published on Cinemata")]
        )
        self.assertEqual(deliver.call_count, 1)
