from django.test import TestCase

from notifications.models import (
    Notification,
    NotificationPreference,
    NotificationType,
)


def _create_user(username, email=None):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    return User.objects.create_user(
        username=username,
        email=email or f"{username}@example.com",
        password="testpass123",
    )


def _create_notification(
    recipient,
    actor=None,
    notification_type=NotificationType.COMMENT,
    message="test notification",
    action_url="/view/abc",
    is_read=False,
    metadata=None,
):
    return Notification.objects.create(
        recipient=recipient,
        actor=actor,
        notification_type=notification_type,
        message=message,
        action_url=action_url,
        is_read=is_read,
        metadata=metadata or {},
    )


class NotificationListTest(TestCase):
    """AC #1, #2, #3, #10, #12: List endpoint with pagination, filtering, JSON format."""

    def setUp(self):
        self.user = _create_user("viewer")
        self.actor = _create_user("filmmaker")
        self.client.login(username="viewer", password="testpass123")

    def test_list_returns_paginated_notifications(self):
        """AC #1: Returns paginated list with nested actor data."""
        _create_notification(self.user, self.actor)
        resp = self.client.get("/api/v1/notifications/")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("results", data)
        self.assertIn("count", data)
        self.assertEqual(data["count"], 1)
        item = data["results"][0]
        self.assertIn("actor", item)
        self.assertEqual(item["actor"]["username"], "filmmaker")

    def test_list_filter_by_type(self):
        """AC #2: ?type=comment filters correctly."""
        _create_notification(self.user, self.actor, NotificationType.COMMENT)
        _create_notification(self.user, self.actor, NotificationType.LIKE, message="liked")
        resp = self.client.get("/api/v1/notifications/?type=comment")
        data = resp.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["notification_type"], "comment")

    def test_list_filter_by_is_read(self):
        """AC #3: ?is_read=false filters correctly."""
        _create_notification(self.user, self.actor, is_read=False)
        _create_notification(self.user, self.actor, NotificationType.LIKE, message="liked", is_read=True)
        resp = self.client.get("/api/v1/notifications/?is_read=false")
        data = resp.json()
        self.assertEqual(data["count"], 1)
        self.assertFalse(data["results"][0]["is_read"])

    def test_pagination_params(self):
        """AC #10: page and page_size params work, max 100."""
        for i in range(150):
            _create_notification(self.user, self.actor, message=f"notif {i}")
        # Default page_size=20
        resp = self.client.get("/api/v1/notifications/")
        data = resp.json()
        self.assertEqual(len(data["results"]), 20)
        self.assertEqual(data["count"], 150)
        self.assertIsNotNone(data["next"])
        # Custom page_size
        resp = self.client.get("/api/v1/notifications/?page_size=5&page=2")
        data = resp.json()
        self.assertEqual(len(data["results"]), 5)
        # page_size capped at 100
        resp = self.client.get("/api/v1/notifications/?page_size=200")
        data = resp.json()
        self.assertEqual(len(data["results"]), 100)

    def test_serializer_json_format(self):
        """AC #12: Response JSON has correct structure."""
        _create_notification(
            self.user,
            self.actor,
            message="filmmaker commented on 'Doc'",
            action_url="/view/abc-def",
            metadata={"media_id": 42, "comment_id": 1},
        )
        resp = self.client.get("/api/v1/notifications/")
        item = resp.json()["results"][0]
        expected_keys = {
            "id",
            "notification_type",
            "message",
            "action_url",
            "is_read",
            "actor",
            "metadata",
            "created_at",
            "read_at",
        }
        self.assertEqual(set(item.keys()), expected_keys)
        actor_keys = {"username", "name", "thumbnail_url", "url"}
        self.assertEqual(set(item["actor"].keys()), actor_keys)
        self.assertEqual(item["metadata"]["media_id"], 42)
        self.assertIsNone(item["read_at"])

    def test_list_actor_null_without_actor(self):
        """AC #13: A notification without an actor has actor: null."""
        _create_notification(
            self.user,
            actor=None,
            notification_type=NotificationType.LIKE,
            message="Someone liked your media",
        )
        resp = self.client.get("/api/v1/notifications/")
        item = resp.json()["results"][0]
        self.assertIsNone(item["actor"])

    def test_list_hides_the_moderator_behind_a_cinemata_card(self):
        _create_notification(
            self.user,
            self.actor,
            NotificationType.IMPACT_REVIEWED,
            message="Your impact story on Test has been approved by a moderator. It is now published.",
            metadata={"sender": "cinemata"},
        )
        resp = self.client.get("/api/v1/notifications/")
        item = resp.json()["results"][0]
        self.assertIsNone(item["actor"])
        self.assertEqual(item["metadata"]["sender"], "cinemata")

    def test_list_filter_invalid_type_returns_400(self):
        """Invalid type param returns 400 with error detail."""
        resp = self.client.get("/api/v1/notifications/?type=nonexistent")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Invalid type", resp.json()["detail"])

    def test_list_filter_invalid_is_read_returns_400(self):
        """Invalid is_read param returns 400 with error detail."""
        resp = self.client.get("/api/v1/notifications/?is_read=banana")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("is_read", resp.json()["detail"])

    def test_empty_notification_list_returns_correct_format(self):
        """Edge case: empty list returns proper paginated envelope."""
        resp = self.client.get("/api/v1/notifications/")
        data = resp.json()
        self.assertEqual(data["count"], 0)
        self.assertIsNone(data["next"])
        self.assertIsNone(data["previous"])
        self.assertEqual(data["results"], [])

    def test_list_ordered_newest_first(self):
        """Notifications returned newest first."""
        n1 = _create_notification(self.user, self.actor, message="first")
        n2 = _create_notification(
            self.user,
            self.actor,
            message="second",
            notification_type=NotificationType.LIKE,
        )
        resp = self.client.get("/api/v1/notifications/")
        results = resp.json()["results"]
        self.assertEqual(results[0]["id"], n2.id)
        self.assertEqual(results[1]["id"], n1.id)

    def test_combined_type_and_is_read_filter(self):
        """Both ?type= and ?is_read= filters apply simultaneously."""
        _create_notification(
            self.user,
            self.actor,
            NotificationType.COMMENT,
            is_read=False,
            message="unread comment",
        )
        _create_notification(
            self.user,
            self.actor,
            NotificationType.COMMENT,
            is_read=True,
            message="read comment",
        )
        _create_notification(
            self.user,
            self.actor,
            NotificationType.LIKE,
            is_read=False,
            message="unread like",
        )
        resp = self.client.get("/api/v1/notifications/?type=comment&is_read=false")
        data = resp.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["results"][0]["message"], "unread comment")


class UnreadCountTest(TestCase):
    """AC #4: Unread count endpoint."""

    def setUp(self):
        self.user = _create_user("viewer")
        self.actor = _create_user("filmmaker")
        self.client.login(username="viewer", password="testpass123")

    def test_unread_count_returns_correct_count(self):
        _create_notification(self.user, self.actor, is_read=False)
        _create_notification(self.user, self.actor, NotificationType.LIKE, message="liked", is_read=False)
        _create_notification(self.user, self.actor, NotificationType.FOLLOW, message="followed", is_read=True)
        resp = self.client.get("/api/v1/notifications/unread-count/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["unread_count"], 2)


class MarkAsReadTest(TestCase):
    """AC #5, #6, #9: Mark single notification as read."""

    def setUp(self):
        self.user = _create_user("viewer")
        self.other = _create_user("other")
        self.actor = _create_user("filmmaker")
        self.client.login(username="viewer", password="testpass123")

    def test_mark_as_read_marks_notification(self):
        """AC #5: Marks as read, returns updated state."""
        n = _create_notification(self.user, self.actor)
        resp = self.client.patch(
            f"/api/v1/notifications/{n.id}/read/",
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["id"], n.id)
        self.assertTrue(data["is_read"])
        self.assertIsNotNone(data["read_at"])

    def test_mark_as_read_returns_404_for_other_user(self):
        """AC #6: 404 for other user's notification."""
        n = _create_notification(self.other, self.actor)
        resp = self.client.patch(
            f"/api/v1/notifications/{n.id}/read/",
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 404)

    def test_mark_as_read_returns_404_for_nonexistent(self):
        """AC #9: 404 for nonexistent notification."""
        resp = self.client.patch(
            "/api/v1/notifications/99999/read/",
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 404)

    def test_mark_as_read_idempotent(self):
        """Calling on already-read notification returns 200."""
        n = _create_notification(self.user, self.actor, is_read=True)
        resp = self.client.patch(
            f"/api/v1/notifications/{n.id}/read/",
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["is_read"])
        self.assertIsNone(resp.json()["read_at"])

    def test_mark_as_read_already_read_preserves_original_read_at(self):
        """Marking already-read notification doesn't overwrite original read_at."""
        n = _create_notification(self.user, self.actor)
        # First mark
        self.client.patch(
            f"/api/v1/notifications/{n.id}/read/",
            content_type="application/json",
        )
        n.refresh_from_db()
        original_read_at = n.read_at
        self.assertIsNotNone(original_read_at)
        # Second mark (idempotent)
        self.client.patch(
            f"/api/v1/notifications/{n.id}/read/",
            content_type="application/json",
        )
        n.refresh_from_db()
        self.assertEqual(n.read_at, original_read_at)


class MarkAllAsReadTest(TestCase):
    """AC #7: Bulk mark all as read."""

    def setUp(self):
        self.user = _create_user("viewer")
        self.actor = _create_user("filmmaker")
        self.client.login(username="viewer", password="testpass123")

    def test_mark_all_read_bulk_marks(self):
        for i in range(3):
            _create_notification(self.user, self.actor, message=f"n{i}")
        _create_notification(self.user, self.actor, message="already read", is_read=True)
        resp = self.client.patch(
            "/api/v1/notifications/mark-all-read/",
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["marked_count"], 3)
        self.assertEqual(Notification.objects.filter(recipient=self.user, is_read=False).count(), 0)


class EmailOnlyNotificationTest(TestCase):
    """A notification the Recipient gets by email only stays out of every in-app endpoint."""

    def setUp(self):
        self.user = _create_user("viewer")
        self.actor = _create_user("filmmaker")
        self.client.login(username="viewer", password="testpass123")
        self.shown = _create_notification(self.user, self.actor, message="shown")
        self.email_only = _create_notification(self.user, self.actor, message="email only")
        Notification.objects.filter(pk=self.email_only.pk).update(in_app=False)

    def test_in_app_endpoints_leave_it_out(self):
        cases = [
            (
                "the list",
                "get",
                "/api/v1/notifications/",
                lambda body: [n["id"] for n in body["results"]],
                [self.shown.id],
            ),
            ("the unread count", "get", "/api/v1/notifications/unread-count/", lambda body: body["unread_count"], 1),
            ("mark all read", "patch", "/api/v1/notifications/mark-all-read/", lambda body: body["marked_count"], 1),
        ]
        for name, method, url, read, expected in cases:
            with self.subTest(name):
                Notification.objects.update(is_read=False, read_at=None)
                resp = getattr(self.client, method)(url, content_type="application/json")

                self.assertEqual(resp.status_code, 200)
                self.assertEqual(read(resp.json()), expected)
        self.email_only.refresh_from_db()
        self.assertFalse(self.email_only.is_read)

    def test_it_cannot_be_marked_read(self):
        resp = self.client.patch(f"/api/v1/notifications/{self.email_only.id}/read/", content_type="application/json")

        self.assertEqual(resp.status_code, 404)


class AuthenticationTest(TestCase):
    """AC #8: All endpoints require authentication."""

    def test_unauthenticated_returns_403(self):
        endpoints = [
            ("get", "/api/v1/notifications/"),
            ("get", "/api/v1/notifications/unread-count/"),
            ("get", "/api/v2/notifications/preferences/"),
            ("patch", "/api/v2/notifications/preferences/"),
            ("patch", "/api/v1/notifications/1/read/"),
            ("patch", "/api/v1/notifications/mark-all-read/"),
        ]
        for method, url in endpoints:
            resp = getattr(self.client, method)(url, content_type="application/json")
            self.assertEqual(
                resp.status_code,
                403,
                f"{method.upper()} {url} should return 403 for unauthenticated user",
            )


PREFERENCES_URL = "/api/v2/notifications/preferences/"

# The page for a member with no stored choice and no staff role: every type the settings page shows them, by
# category, at its default. The review notice for moderators has no row.
DEFAULT_PAGE = {
    "delivery_channels": [{"key": "in_app", "label": "App"}, {"key": "email", "label": "Email"}],
    "categories": [
        {
            "key": "comments",
            "label": "Comments",
            "types": [
                {
                    "key": "comment",
                    "label": "New comment on your media",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "reply",
                    "label": "Reply to your comment",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "mention",
                    "label": "You were mentioned in a comment",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
            ],
        },
        {
            "key": "activity",
            "label": "Activity",
            "types": [
                {
                    "key": "like",
                    "label": "Someone liked your media",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app"],
                },
                {
                    "key": "added_to_playlist",
                    "label": "Your media was added to a playlist",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app"],
                },
            ],
        },
        {
            "key": "following",
            "label": "Following",
            "types": [
                {
                    "key": "follow",
                    "label": "Someone followed you",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "new_media",
                    "label": "New upload from someone you follow",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app"],
                },
            ],
        },
        {
            "key": "staff",
            "label": "Staff",
            "types": [
                {
                    "key": "media_uploaded",
                    "label": "New media uploaded",
                    "description": "",
                    "group": "",
                    "user_can_disable": False,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "media_reported",
                    "label": "Media was reported",
                    "description": "",
                    "group": "",
                    "user_can_disable": False,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "user_registered",
                    "label": "New user registered",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
            ],
        },
        {
            "key": "account",
            "label": "Account",
            "types": [
                {
                    "key": "role_upgraded",
                    "label": "Your account role changed",
                    "description": "",
                    "group": "",
                    "user_can_disable": False,
                    "channels": ["in_app", "email"],
                }
            ],
        },
        {
            "key": "my_media",
            "label": "My media",
            "types": [
                {
                    "key": "upload_received",
                    "label": "Your upload was received",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "media_published",
                    "label": "Your media was published",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "visibility_changed",
                    "label": "Your media's visibility changed",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "subtitle_generated",
                    "label": "Automatic subtitles are ready",
                    "description": "",
                    "group": "",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
            ],
        },
        {
            "key": "community_impact",
            "label": "Community Impact",
            "types": [
                {
                    "key": "impact_on_film",
                    "label": "Impact added to your film",
                    "description": "Live or waiting for review, and when someone else\u2019s entry is approved.",
                    "group": "Your film",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "impact_film_change",
                    "label": "Changes to impact on your film",
                    "description": "When a Moderator or Curator edits an entry on your film.",
                    "group": "Your film",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "impact_reviewed",
                    "label": "Impact you added was reviewed",
                    "description": "Approved or not approved, with the reviewer\u2019s note if there is one.",
                    "group": "Impact story you added",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "impact_removed",
                    "label": "Impact you added was deleted",
                    "description": "When a moderator deleted an impact that was previously approved.",
                    "group": "Impact story you added",
                    "user_can_disable": True,
                    "channels": ["in_app", "email"],
                },
                {
                    "key": "impact_thanked",
                    "label": "Thanks for impact you added",
                    "description": "When a filmmaker thanks you for adding impact.",
                    "group": "Impact story you added",
                    "user_can_disable": True,
                    "channels": ["in_app"],
                },
            ],
        },
    ],
}


def _page_types(data):
    return {item["key"]: item for category in data["categories"] for item in category["types"]}


class NotificationPreferenceDetailTest(TestCase):
    """The registry-driven preferences API behind the notification settings page (#1150)."""

    def setUp(self):
        self.user = _create_user("viewer")
        self.other = _create_user("other")
        self.client.login(username="viewer", password="testpass123")

    def _patch(self, channels_by_type):
        return self.client.patch(
            PREFERENCES_URL, data={"channels_by_type": channels_by_type}, content_type="application/json"
        )

    def test_get_shows_every_type_by_category_at_its_default(self):
        resp = self.client.get(PREFERENCES_URL)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), DEFAULT_PAGE)

    def test_every_registry_type_appears_once(self):
        data = self.client.get(PREFERENCES_URL).json()

        keys = [item["key"] for category in data["categories"] for item in category["types"]]
        # Moderators get the review notice whatever they choose, so nobody has a row for it.
        self.assertEqual(sorted(keys), sorted(set(NotificationType.values) - {"impact_moderation"}))

    def test_get_reads_stored_channels(self):
        NotificationPreference.objects.create(
            user=self.user,
            channels_by_type={
                "comment": [],
                "like": ["in_app", "email"],
                "mention": ["in_app"],
                "impact_reviewed": [],
                "impact_thanked": ["in_app", "email"],
            },
        )

        types = _page_types(self.client.get(PREFERENCES_URL).json())

        self.assertEqual(types["comment"]["channels"], [])
        self.assertEqual(types["like"]["channels"], ["in_app", "email"])
        self.assertEqual(types["mention"]["channels"], ["in_app"])
        self.assertEqual(types["reply"]["channels"], ["in_app", "email"])
        self.assertEqual(types["impact_reviewed"]["channels"], [])
        self.assertEqual(types["impact_thanked"]["channels"], ["in_app", "email"])

    def test_get_lazily_creates_the_preference_row(self):
        self.assertFalse(NotificationPreference.objects.filter(user=self.user).exists())

        self.client.get(PREFERENCES_URL)

        self.assertTrue(NotificationPreference.objects.filter(user=self.user).exists())

    def test_comments_switched_off_on_the_account_form_reads_as_off(self):
        self.user.notification_on_comments = False
        self.user.save(update_fields=["notification_on_comments"])

        types = _page_types(self.client.get(PREFERENCES_URL).json())

        self.assertEqual(types["comment"]["channels"], [])
        self.assertEqual(NotificationPreference.objects.get(user=self.user).channels_by_type, {"comment": []})

    def test_saved_choice_is_shown_after_a_reload(self):
        resp = self._patch({"comment": ["in_app"], "like": [], "added_to_playlist": ["in_app", "email"]})

        self.assertEqual(resp.status_code, 200)
        types = _page_types(self.client.get(PREFERENCES_URL).json())
        self.assertEqual(types["comment"]["channels"], ["in_app"])
        self.assertEqual(types["like"]["channels"], [])
        self.assertEqual(types["added_to_playlist"]["channels"], ["in_app", "email"])
        self.assertEqual(types["reply"]["channels"], ["in_app", "email"])
        self.assertEqual(
            NotificationPreference.objects.get(user=self.user).channels_by_type,
            {"comment": ["in_app"], "like": [], "added_to_playlist": ["in_app", "email"]},
        )

    def test_patch_returns_the_page_with_the_change(self):
        resp = self._patch({"like": []})

        self.assertEqual(resp.status_code, 200)
        expected_types = _page_types(DEFAULT_PAGE)
        expected_types["like"] = {**expected_types["like"], "channels": []}
        self.assertEqual(_page_types(resp.json()), expected_types)

    def test_each_delivery_channel_is_saved_on_its_own(self):
        cases = [
            ("email only", ["email"]),
            ("in-app only", ["in_app"]),
            ("both", ["in_app", "email"]),
            ("off", []),
        ]
        for name, channels in cases:
            with self.subTest(name):
                resp = self._patch({"comment": channels})

                self.assertEqual(resp.status_code, 200)
                self.assertEqual(_page_types(resp.json())["comment"]["channels"], channels)
                self.assertEqual(
                    NotificationPreference.objects.get(user=self.user).channels_by_type, {"comment": channels}
                )

    def test_patch_stores_channels_in_delivery_channel_order(self):
        self._patch({"follow": ["email", "in_app"]})

        self.assertEqual(
            NotificationPreference.objects.get(user=self.user).channels_by_type, {"follow": ["in_app", "email"]}
        )

    def test_a_type_that_cannot_be_disabled_cannot_be_changed(self):
        self.client.get(PREFERENCES_URL)
        cases = [
            ("turned off", []),
            ("email turned off", ["in_app"]),
            ("set to its default", ["in_app", "email"]),
        ]
        for name, channels in cases:
            with self.subTest(name):
                resp = self._patch({"role_upgraded": channels})

                self.assertEqual(resp.status_code, 400)
                self.assertEqual(
                    resp.json()["channels_by_type"]["role_upgraded"], "This notification cannot be changed."
                )
                self.assertEqual(NotificationPreference.objects.get(user=self.user).channels_by_type, {})

    def test_a_stored_choice_for_a_type_that_cannot_be_disabled_is_ignored(self):
        """Choices saved before these types were locked no longer count."""
        NotificationPreference.objects.create(
            user=self.user, channels_by_type={"media_reported": [], "role_upgraded": ["in_app"]}
        )

        types = _page_types(self.client.get(PREFERENCES_URL).json())

        self.assertEqual(types["media_reported"]["channels"], ["in_app", "email"])
        self.assertEqual(types["role_upgraded"]["channels"], ["in_app", "email"])

    def test_rejects_an_invalid_change_and_saves_none_of_the_request(self):
        self.client.get(PREFERENCES_URL)
        cases = [
            ("an unknown type", {"system_announcement": []}),
            ("an unknown channel", {"comment": ["in_app", "push"]}),
            ("a repeated channel", {"comment": ["in_app", "in_app"]}),
            ("channels that are not a list", {"comment": "email"}),
        ]
        for name, change in cases:
            with self.subTest(name):
                resp = self._patch({"like": [], **change})

                self.assertEqual(resp.status_code, 400)
                self.assertEqual(NotificationPreference.objects.get(user=self.user).channels_by_type, {})

    def test_rejects_a_body_without_channels_by_type(self):
        cases = [
            ("the v1 shape", {"on_like": "none"}),
            ("an empty body", {}),
            ("channels_by_type that is not an object", {"channels_by_type": ["like"]}),
        ]
        for name, body in cases:
            with self.subTest(name):
                resp = self.client.patch(PREFERENCES_URL, data=body, content_type="application/json")

                self.assertEqual(resp.status_code, 400)

    def test_patch_does_not_touch_other_users_preferences(self):
        NotificationPreference.objects.create(user=self.other, channels_by_type={"like": ["in_app", "email"]})

        self._patch({"like": []})

        self.assertEqual(
            NotificationPreference.objects.get(user=self.other).channels_by_type, {"like": ["in_app", "email"]}
        )

    def test_get_does_not_leak_owner_or_timestamp_fields(self):
        data = self.client.get(PREFERENCES_URL).json()

        self.assertEqual(set(data), {"delivery_channels", "categories"})

    def test_requires_a_signed_in_user(self):
        self.client.logout()

        self.assertIn(self.client.get(PREFERENCES_URL).status_code, (401, 403))
        self.assertIn(self._patch({"like": []}).status_code, (401, 403))

    def test_the_v1_preferences_api_is_removed(self):
        for method in ("get", "patch"):
            with self.subTest(method):
                resp = getattr(self.client, method)("/api/v1/notifications/preferences/")

                self.assertEqual(resp.status_code, 404)


class CommunityImpactPreferenceRowsTest(TestCase):
    """The Community Impact rows follow the user's role: admins and editors see only the impact they added."""

    FILM_OWNER_ROWS = ["impact_on_film", "impact_film_change", "impact_reviewed", "impact_removed", "impact_thanked"]
    ADMIN_ROWS = ["impact_reviewed", "impact_thanked"]

    def impact_rows(self, user):
        self.client.force_login(user)
        categories = {category["key"]: category for category in self.client.get(PREFERENCES_URL).json()["categories"]}
        return [(item["key"], item["group"]) for item in categories["community_impact"]["types"]]

    def test_each_role_sees_its_rows_under_their_groups(self):
        own, added = "Your film", "Impact story you added"
        film_owner_rows = list(zip(self.FILM_OWNER_ROWS, [own, own, added, added, added], strict=True))
        admin_rows = [(key, added) for key in self.ADMIN_ROWS]
        cases = [
            ("member", {}, film_owner_rows),
            ("trusted user", {"advancedUser": True}, film_owner_rows),
            ("curator", {"is_curator": True}, film_owner_rows),
            ("editor", {"is_editor": True}, admin_rows),
            ("manager", {"is_manager": True}, admin_rows),
            ("superuser", {"is_superuser": True}, admin_rows),
        ]
        for name, roles, expected in cases:
            with self.subTest(name):
                user = _create_user(name.replace(" ", "_"))
                for field, value in roles.items():
                    setattr(user, field, value)
                user.save()

                self.assertEqual(self.impact_rows(user), expected)

    def test_an_admin_cannot_change_a_row_their_page_leaves_out(self):
        editor = _create_user("editor")
        editor.is_editor = True
        editor.save(update_fields=["is_editor"])
        self.client.force_login(editor)

        for notification_type in ("impact_on_film", "impact_film_change", "impact_removed", "impact_moderation"):
            with self.subTest(notification_type):
                resp = self.client.patch(
                    PREFERENCES_URL,
                    data={"channels_by_type": {notification_type: []}},
                    content_type="application/json",
                )

                self.assertEqual(resp.status_code, 400)
                self.assertEqual(
                    resp.json()["channels_by_type"][notification_type],
                    "This notification is not on your settings page.",
                )
        self.assertFalse(NotificationPreference.objects.filter(user=editor).exists())

    def test_a_hidden_row_keeps_the_choice_saved_before_the_role_changed(self):
        member = _create_user("member")
        NotificationPreference.objects.create(user=member, channels_by_type={"impact_on_film": []})
        member.is_editor = True
        member.save(update_fields=["is_editor"])

        self.assertNotIn("impact_on_film", dict(self.impact_rows(member)))
        self.assertEqual(NotificationPreference.objects.get(user=member).channels_for("impact_on_film"), ())
