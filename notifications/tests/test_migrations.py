from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from files.tests.helpers import create_test_user
from notifications.models import Notification, NotificationPreference

BEFORE = ("notifications", "0002_remove_dead_types_and_content_filters")
AFTER = ("notifications", "0003_notification_registry_and_channel_preferences")
OLD_COLUMNS = (
    "on_comment",
    "on_reply",
    "on_like",
    "on_follow",
    "on_mention",
    "on_new_media_from_following",
    "on_added_to_playlist",
)
FILTER_COLUMNS = ("filter_topics", "filter_categories")


def _columns():
    with connection.cursor() as cursor:
        return {
            column.name
            for column in connection.introspection.get_table_description(cursor, "notifications_notificationpreference")
        }


def _old_model():
    return (
        MigrationExecutor(connection)
        .loader.project_state(BEFORE)
        .apps.get_model("notifications", "NotificationPreference")
    )


class ChannelPreferenceMigrationTest(TransactionTestCase):
    """Issue #1148: the per-type columns become channels_by_type, and every user keeps their choice."""

    def setUp(self):
        call_command("migrate", "notifications", BEFORE[1], verbosity=0)
        self.addCleanup(call_command, "migrate", "notifications", verbosity=0)

    def test_forward_keeps_each_choice(self):
        OldPreference = _old_model()
        defaults = create_test_user()
        changed = create_test_user()
        everything_off = create_test_user()
        OldPreference.objects.create(user_id=defaults.pk)
        OldPreference.objects.create(
            user_id=changed.pk,
            on_comment="in_app",
            on_like="email",
            on_mention="none",
            on_new_media_from_following="email",
        )
        OldPreference.objects.create(user_id=everything_off.pk, **dict.fromkeys(OLD_COLUMNS, "none"))

        call_command("migrate", "notifications", AFTER[1], verbosity=0)

        stored = dict(NotificationPreference.objects.values_list("user_id", "channels_by_type"))
        self.assertEqual(stored[defaults.pk], {})
        self.assertEqual(
            stored[changed.pk],
            {"comment": ["in_app"], "like": ["in_app", "email"], "mention": [], "new_media": ["in_app", "email"]},
        )
        self.assertEqual(
            stored[everything_off.pk],
            {
                "comment": [],
                "reply": [],
                "like": [],
                "follow": [],
                "mention": [],
                "new_media": [],
                "added_to_playlist": [],
            },
        )
        # What each user saw in the old columns is what the v1 API and notify() now resolve.
        changed_preferences = NotificationPreference.objects.get(user=changed)
        self.assertEqual(changed_preferences.channels_for("comment"), ("in_app",))
        self.assertEqual(changed_preferences.channels_for("reply"), ("in_app", "email"))
        self.assertEqual(changed_preferences.channels_for("like"), ("in_app", "email"))
        self.assertEqual(changed_preferences.channels_for("mention"), ())

    def test_forward_keeps_the_old_columns_for_the_previous_release(self):
        """The previous release keeps running between migrate and restart, and after a rollback of the code."""

        OldPreference = _old_model()
        existing = create_test_user()
        OldPreference.objects.create(user_id=existing.pk, on_like="none")

        call_command("migrate", "notifications", AFTER[1], verbosity=0)

        self.assertTrue(set(OLD_COLUMNS) <= _columns())
        self.assertFalse(set(FILTER_COLUMNS) & _columns())
        OldPreference = _old_model()
        self.assertEqual(OldPreference.objects.get(user_id=existing.pk).on_like, "none")
        # This release inserts rows without the old columns, which take their old defaults.
        current = create_test_user()
        NotificationPreference.objects.create(user=current, channels_by_type={"like": []})
        self.assertEqual(
            [getattr(OldPreference.objects.get(user_id=current.pk), column) for column in OLD_COLUMNS],
            ["email", "email", "in_app", "email", "email", "in_app", "in_app"],
        )
        self.assertEqual(NotificationPreference.objects.get(user=current).channels_by_type, {"like": []})

    def test_a_choice_saved_by_the_previous_release_reaches_the_channels(self):
        call_command("migrate", "notifications", AFTER[1], verbosity=0)
        OldPreference = _old_model()

        def channels(user):
            return NotificationPreference.objects.get(user=user).channels_by_type

        inserted = create_test_user()
        OldPreference.objects.create(user_id=inserted.pk, on_comment="none", on_like="email")
        self.assertEqual(channels(inserted), {"comment": [], "like": ["in_app", "email"]})

        updated = create_test_user()
        NotificationPreference.objects.create(
            user=updated, channels_by_type={"comment": [], "role_upgraded": ["in_app"]}
        )
        # The old columns still hold their defaults, so comment=[] saved by this release is stale in them.
        cases = [
            (
                "a changed column",
                {"on_reply": "in_app"},
                {"comment": [], "reply": ["in_app"], "role_upgraded": ["in_app"]},
            ),
            (
                "a save that rewrites the unchanged columns",
                {"on_comment": "email", "on_reply": "in_app", "on_follow": "none"},
                {"comment": [], "reply": ["in_app"], "follow": [], "role_upgraded": ["in_app"]},
            ),
            (
                "a column back to its default",
                {"on_reply": "email"},
                {"comment": [], "follow": [], "role_upgraded": ["in_app"]},
            ),
        ]
        for name, values, expected in cases:
            with self.subTest(name):
                OldPreference.objects.filter(user_id=updated.pk).update(**values)
                self.assertEqual(channels(updated), expected)

        # This release's own writes never touch the old columns, so the trigger leaves them alone.
        preference = NotificationPreference.objects.get(user=updated)
        preference.set_channels("like", [])
        preference.save()
        self.assertEqual(channels(updated), {"comment": [], "follow": [], "like": [], "role_upgraded": ["in_app"]})

    def test_reverse_restores_the_columns_from_the_channels(self):
        call_command("migrate", "notifications", AFTER[1], verbosity=0)
        user = create_test_user()
        untouched = create_test_user()
        NotificationPreference.objects.create(
            user=user, channels_by_type={"comment": [], "like": ["in_app", "email"], "reply": ["in_app"]}
        )
        NotificationPreference.objects.create(user=untouched)

        call_command("migrate", "notifications", BEFORE[1], verbosity=0)

        self.assertTrue(set(OLD_COLUMNS + FILTER_COLUMNS) <= _columns())
        rows = {row.user_id: row for row in _old_model().objects.all()}
        self.assertEqual(
            [getattr(rows[user.pk], column) for column in OLD_COLUMNS],
            ["none", "in_app", "email", "email", "email", "in_app", "in_app"],
        )
        self.assertEqual(
            [getattr(rows[untouched.pk], column) for column in OLD_COLUMNS],
            ["email", "email", "in_app", "email", "email", "in_app", "in_app"],
        )


BEFORE_INDEPENDENT = ("notifications", "0004_add_legacy_email_types")
AFTER_INDEPENDENT = ("notifications", "0005_independent_delivery_channels")


def _model_at(migration, name):
    return MigrationExecutor(connection).loader.project_state(migration).apps.get_model("notifications", name)


class IndependentDeliveryChannelsMigrationTest(TransactionTestCase):
    """Issue #1150 follow-up: each Delivery channel is chosen on its own, and every user keeps what they got."""

    def setUp(self):
        call_command("migrate", "notifications", BEFORE_INDEPENDENT[1], verbosity=0)
        self.addCleanup(call_command, "migrate", "notifications", verbosity=0)

    def test_forward_keeps_the_in_app_notification_a_stored_choice_delivered(self):
        OldPreference = _model_at(BEFORE_INDEPENDENT, "NotificationPreference")
        user = create_test_user()
        untouched = create_test_user()
        cases = {
            "comment": (["email"], ["in_app", "email"]),
            "reply": (["email", "push"], ["in_app", "email"]),
            "like": ([], []),
            "follow": (["in_app"], ["in_app"]),
            "mention": (["in_app", "email"], ["in_app", "email"]),
            "new_media": (["push"], ["push"]),
        }
        OldPreference.objects.create(
            user_id=user.pk, channels_by_type={key: before for key, (before, _) in cases.items()}
        )
        OldPreference.objects.create(user_id=untouched.pk, channels_by_type={})

        call_command("migrate", "notifications", AFTER_INDEPENDENT[1], verbosity=0)

        stored = dict(NotificationPreference.objects.values_list("user_id", "channels_by_type"))
        for key, (before, after) in cases.items():
            with self.subTest(key, before=before):
                self.assertEqual(stored[user.pk][key], after)
        self.assertEqual(stored[untouched.pk], {})

    def test_the_previous_release_can_still_insert_notifications(self):
        call_command("migrate", "notifications", AFTER_INDEPENDENT[1], verbosity=0)
        OldNotification = _model_at(BEFORE_INDEPENDENT, "Notification")
        user = create_test_user()

        old = OldNotification.objects.create(recipient_id=user.pk, notification_type="like", message="hi")

        self.assertTrue(Notification.objects.get(pk=old.pk).in_app)
