from django.test import TestCase

from notifications.models import (
    Notification,
    NotificationPreference,
    NotificationType,
)


def _create_user(username, email=None):
    """Helper to create a test user."""
    from django.contrib.auth import get_user_model

    User = get_user_model()
    return User.objects.create_user(
        username=username,
        email=email or f"{username}@example.com",
        password="testpass123",
    )


class NotificationTypeEnumTest(TestCase):
    """NotificationType choices come from the registry."""

    def test_enum_has_every_registered_type(self):
        expected = {
            "comment",
            "reply",
            "like",
            "follow",
            "mention",
            "new_media",
            "added_to_playlist",
            "media_uploaded",
            "media_reported",
            "role_upgraded",
            "user_registered",
            "upload_received",
            "media_published",
            "visibility_changed",
            "subtitle_generated",
            "impact_moderation",
            "impact_on_film",
            "impact_film_change",
            "impact_reviewed",
            "impact_removed",
            "impact_thanked",
        }
        actual = {choice.value for choice in NotificationType}
        self.assertEqual(actual, expected)
        self.assertEqual(len(NotificationType.choices), len(expected))

    def test_members_keep_their_names_and_labels(self):
        self.assertEqual(NotificationType.MENTION, "mention")
        self.assertEqual(NotificationType.ADDED_TO_PLAYLIST.label, "Your media was added to a playlist")

    def test_every_type_fits_the_column(self):
        max_length = Notification._meta.get_field("notification_type").max_length
        for value in NotificationType.values:
            with self.subTest(value=value):
                self.assertLessEqual(len(value), max_length)


class NotificationModelTest(TestCase):
    """Test Notification model creation, defaults, and methods."""

    def setUp(self):
        self.recipient = _create_user("recipient_user")
        self.actor = _create_user("actor_user")

    def test_create_notification_with_all_fields(self):
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.COMMENT,
            message="actor_user commented on 'Test Media'",
            action_url="/view/abc-def",
            metadata={"media_id": 42, "comment_id": 1},
        )
        self.assertEqual(notification.recipient, self.recipient)
        self.assertEqual(notification.actor, self.actor)
        self.assertEqual(notification.notification_type, "comment")
        self.assertEqual(notification.message, "actor_user commented on 'Test Media'")
        self.assertEqual(notification.action_url, "/view/abc-def")
        self.assertEqual(notification.metadata, {"media_id": 42, "comment_id": 1})

    def test_default_is_read_false(self):
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.LIKE,
            message="actor_user liked your media",
        )
        self.assertFalse(notification.is_read)

    def test_default_read_at_none(self):
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.LIKE,
            message="actor_user liked your media",
        )
        self.assertIsNone(notification.read_at)

    def test_mark_as_read(self):
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.COMMENT,
            message="test",
        )
        self.assertFalse(notification.is_read)
        self.assertIsNone(notification.read_at)

        notification.mark_as_read()

        notification.refresh_from_db()
        self.assertTrue(notification.is_read)
        self.assertIsNotNone(notification.read_at)

    def test_mark_as_read_idempotent(self):
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.COMMENT,
            message="test",
        )
        notification.mark_as_read()
        first_read_at = notification.read_at

        # Call again — should not error or change read_at
        notification.mark_as_read()
        self.assertEqual(notification.read_at, first_read_at)

    def test_create_without_actor(self):
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=None,
            notification_type=NotificationType.LIKE,
            message="Someone liked your media",
        )
        self.assertIsNone(notification.actor)

    def test_str_format(self):
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.LIKE,
            message="actor_user liked your media",
        )
        expected = "[like] actor_user liked your media → recipient_user"
        self.assertEqual(str(notification), expected)

    def test_ordering_newest_first(self):
        n1 = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.LIKE,
            message="first",
        )
        n2 = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.COMMENT,
            message="second",
        )
        notifications = list(Notification.objects.filter(recipient=self.recipient))
        self.assertEqual(notifications[0].id, n2.id)
        self.assertEqual(notifications[1].id, n1.id)

    def test_default_metadata_empty_dict(self):
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.FOLLOW,
            message="test",
        )
        self.assertEqual(notification.metadata, {})

    def test_default_action_url_empty(self):
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.FOLLOW,
            message="test",
        )
        self.assertEqual(notification.action_url, "")

    def test_actor_deletion_preserves_notification(self):
        """Deleting actor sets actor to NULL but keeps the notification."""
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.LIKE,
            message="actor_user liked your media",
        )
        self.actor.delete()
        notification.refresh_from_db()
        self.assertIsNone(notification.actor)
        self.assertEqual(notification.message, "actor_user liked your media")


class NotificationPreferenceModelTest(TestCase):
    """The stored overrides, per type, over the registry defaults."""

    def setUp(self):
        self.user = _create_user("pref_user")

    def test_channels_for_each_type(self):
        # Defaults from the type table in #1019; an empty list means off.
        cases = [
            ("comment", {}, ("in_app", "email")),
            ("reply", {}, ("in_app", "email")),
            ("mention", {}, ("in_app", "email")),
            ("like", {}, ("in_app",)),
            ("added_to_playlist", {}, ("in_app",)),
            ("follow", {}, ("in_app", "email")),
            ("new_media", {}, ("in_app",)),
            ("media_uploaded", {}, ("in_app", "email")),
            ("like", {"like": ["in_app", "email"]}, ("in_app", "email")),
            ("comment", {"comment": []}, ()),
            ("comment", {"comment": ["email"]}, ("email",)),
            ("comment", {"comment": ["push", "in_app"]}, ("in_app",)),
            ("comment", {"like": []}, ("in_app", "email")),
            ("media_uploaded", {"media_uploaded": []}, ("in_app", "email")),
            ("role_upgraded", {"role_upgraded": ["in_app"]}, ("in_app", "email")),
            ("media_reported", {"media_reported": ["in_app", "email"]}, ("in_app", "email")),
        ]
        for notification_type, stored, expected in cases:
            with self.subTest(notification_type=notification_type, stored=stored):
                pref = NotificationPreference(user=self.user, channels_by_type=stored)
                self.assertEqual(pref.channels_for(notification_type), expected)

    def test_set_channels_keeps_the_other_types(self):
        pref = NotificationPreference.objects.create(user=self.user, channels_by_type={"like": []})
        pref.set_channels("comment", ["in_app"])
        pref.save()
        pref.refresh_from_db()
        self.assertEqual(pref.channels_by_type, {"like": [], "comment": ["in_app"]})

    def test_set_channels_rejects_an_unknown_type(self):
        pref = NotificationPreference(user=self.user)
        with self.assertRaises(LookupError):
            pref.set_channels("broadcast", [])

    def test_str_format(self):
        pref = NotificationPreference.objects.create(user=self.user)
        self.assertEqual(str(pref), "NotificationPreference for pref_user")


class NotificationEdgeCaseTest(TestCase):
    """Edge cases from Issue 6 (#462) scope."""

    def setUp(self):
        self.recipient = _create_user("edge_recipient")
        self.actor = _create_user("edge_actor")

    def test_notification_cascade_on_recipient_deletion(self):
        """Deleting recipient cascades and removes their notifications."""
        n = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.COMMENT,
            message="test",
        )
        self.assertTrue(Notification.objects.filter(id=n.id).exists())
        self.recipient.delete()
        self.assertFalse(Notification.objects.filter(id=n.id).exists())

    def test_mark_as_read_sets_timezone_aware_read_at(self):
        """read_at should be timezone-aware datetime."""
        notification = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            notification_type=NotificationType.LIKE,
            message="test",
        )
        notification.mark_as_read()
        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at.tzinfo)
