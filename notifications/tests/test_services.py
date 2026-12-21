from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from email_delivery.models import DeliveryStatus, EmailDeliveryReceipt, EmailKind
from email_delivery.tasks import _preference_allows, deliver_email
from files.models import Comment
from files.tests.helpers import create_test_user
from notifications.models import Notification, NotificationPreference
from notifications.preferences import channels_by_user
from notifications.registry import EMAIL, IN_APP, NotificationSpec, Rendered
from notifications.services import Outcome, notify, notify_many
from notifications.tests.helpers import create_media


def _user(username, **kwargs):
    return create_test_user(username=username, email=f"{username}@example.com", **kwargs)


def _prefer(user, **channels_by_type):
    NotificationPreference.objects.update_or_create(user=user, defaults={"channels_by_type": channels_by_type})


def _render_test(*, recipient, actor, target, context):
    return Rendered(message=f"test for {recipient.username}", action_url=f"/target/{target}")


def _test_spec(key, **overrides):
    """A type registered only for one test, for rules no real type exercises yet."""

    fields = {"label": key, "category": "test", "default_channels": (IN_APP, EMAIL), "render": _render_test}
    return NotificationSpec(key, **{**fields, **overrides})


def _registered(*specs):
    return patch.dict("notifications.registry._specs", {spec.key: spec for spec in specs})


@patch("notifications.channels.EmailChannel.deliver")
class NotifyRulesTest(TestCase):
    def setUp(self):
        self.owner = _user("owner")
        self.actor = _user("actor")
        self.media = create_media(self.owner, title="Harvest", friendly_token="harvest1")

    def test_creates_the_in_app_notification_with_the_rendered_text(self, send_email):
        result = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")

        self.assertEqual(result.outcome, Outcome.CREATED)
        notification = Notification.objects.get()
        self.assertEqual(notification, result.notification)
        self.assertEqual(
            (notification.recipient, notification.actor, notification.notification_type, notification.source_key),
            (self.owner, self.actor, "like", "media_action:1"),
        )
        self.assertEqual(notification.message, "actor liked 'Harvest'")
        self.assertEqual(notification.action_url, "/view?m=harvest1")
        self.assertEqual(notification.metadata, {"media_id": self.media.id, "friendly_token": "harvest1"})
        send_email.assert_not_called()

    def test_no_notification_about_the_actors_own_change(self, send_email):
        result = notify("like", self.owner, actor=self.owner, target=self.media, source_key="media_action:1")

        self.assertEqual(result.outcome, Outcome.SELF)
        self.assertFalse(Notification.objects.exists())

    def test_a_confirmation_reaches_the_actor(self, send_email):
        with _registered(_test_spec("test_receipt", is_confirmation=True)):
            result = notify("test_receipt", self.owner, actor=self.owner, target=1, source_key="upload:1")

        self.assertEqual(result.outcome, Outcome.CREATED)

    def test_an_anonymous_actor_counts_as_the_system(self, send_email):
        from django.contrib.auth.models import AnonymousUser

        result = notify("like", self.owner, actor=AnonymousUser(), target=self.media, source_key="media_action:1")

        self.assertEqual(result.outcome, Outcome.CREATED)
        self.assertIsNone(result.notification.actor)

    def test_the_same_source_key_notifies_once(self, send_email):
        first = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")
        second = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")

        self.assertEqual((first.outcome, second.outcome), (Outcome.CREATED, Outcome.DUPLICATE))
        self.assertEqual(Notification.objects.count(), 1)

    def test_the_source_key_is_per_type(self, send_email):
        """A staff member uploading their own film still gets both the staff notice and the receipt."""
        with _registered(_test_spec("test_receipt", is_confirmation=True)):
            notify("media_uploaded", self.owner, actor=self.actor, target=self.media, source_key="media:1")
            result = notify("test_receipt", self.owner, actor=self.actor, target=1, source_key="media:1")

        self.assertEqual(result.outcome, Outcome.CREATED)
        self.assertEqual(Notification.objects.count(), 2)

    def test_a_type_turned_off_produces_nothing(self, send_email):
        _prefer(self.owner, like=[])

        result = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")

        self.assertEqual(result.outcome, Outcome.OFF)
        self.assertFalse(Notification.objects.exists())
        send_email.assert_not_called()

    def test_each_delivery_channel_is_delivered_only_when_the_recipient_chose_it(self, send_email):
        cases = [
            ("default without email", None, True, False),
            ("in-app only", [IN_APP], True, False),
            ("in-app and email", [IN_APP, EMAIL], True, True),
            ("email only", [EMAIL], False, True),
        ]
        for index, (name, stored, in_app, emailed) in enumerate(cases):
            with self.subTest(name):
                send_email.reset_mock()
                Notification.objects.all().delete()
                if stored is not None:
                    _prefer(self.owner, like=stored)
                result = notify(
                    "like", self.owner, actor=self.actor, target=self.media, source_key=f"media_action:{index}"
                )
                self.assertEqual(result.outcome, Outcome.CREATED)
                self.assertEqual(result.notification.in_app, in_app)
                self.assertEqual(send_email.called, emailed)
                if emailed:
                    notification, rendered = send_email.call_args.args
                    self.assertEqual(notification, result.notification)
                    self.assertEqual(rendered.message, "actor liked 'Harvest'")

    def test_a_type_that_cannot_be_disabled_ignores_the_stored_preference(self, send_email):
        """Staff and account notices go out in-app and by email whatever the user stored."""
        cases = [
            ("turned off", []),
            ("email turned off", [IN_APP]),
            ("left on", [IN_APP, EMAIL]),
        ]
        for index, (name, stored) in enumerate(cases):
            with self.subTest(name):
                send_email.reset_mock()
                Notification.objects.all().delete()  # so the throttle does not hold back the next case
                _prefer(self.owner, media_uploaded=stored)

                result = notify(
                    "media_uploaded", self.owner, actor=self.actor, target=self.media, source_key=f"media:{index}"
                )

                self.assertEqual(result.outcome, Outcome.CREATED)
                send_email.assert_called_once()

    def test_notification_on_comments_off_turns_comment_notifications_off(self, send_email):
        """The account form's switch is the starting preference for users who never saved one."""
        self.owner.notification_on_comments = False
        self.owner.save(update_fields=["notification_on_comments"])
        comment = Comment.objects.create(user=self.actor, media=self.media, text="hi")

        result = notify("comment", self.owner, actor=self.actor, target=comment, source_key=f"comment:{comment.pk}")

        self.assertEqual(result.outcome, Outcome.OFF)

    def test_an_inactive_recipient_still_gets_a_notification(self, send_email):
        self.owner.is_active = False
        self.owner.save(update_fields=["is_active"])

        result = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")

        self.assertEqual(result.outcome, Outcome.CREATED)

    def test_the_message_survives_the_actor_being_deleted(self, send_email):
        result = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")

        self.actor.delete()
        result.notification.refresh_from_db()
        self.assertIsNone(result.notification.actor)
        self.assertIn("actor", result.notification.message)


@patch("notifications.channels.EmailChannel.deliver")
class ThrottleTest(TestCase):
    """No second notification with the same Recipient, Actor, type and target inside 5 minutes, except mention."""

    def setUp(self):
        self.owner = _user("owner")
        self.actor = _user("actor")
        self.media = create_media(self.owner, friendly_token="throttle1")
        self.first = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")

    def _like(self, *, actor=None, target=None, source_key="media_action:2"):
        return notify(
            "like", self.owner, actor=actor or self.actor, target=target or self.media, source_key=source_key
        ).outcome

    def test_a_repeat_inside_the_window_is_dropped(self, _):
        self.assertEqual(self._like(), Outcome.THROTTLED)
        self.assertEqual(Notification.objects.count(), 1)

    def test_a_repeat_after_the_window_is_created(self, _):
        Notification.objects.update(created_at=timezone.now() - timedelta(minutes=5, seconds=1))

        self.assertEqual(self._like(), Outcome.CREATED)

    def test_another_actor_or_target_is_not_throttled(self, _):
        other_media = create_media(self.owner, friendly_token="throttle2")

        self.assertEqual(self._like(actor=_user("someone_else")), Outcome.CREATED)
        self.assertEqual(self._like(target=other_media, source_key="media_action:3"), Outcome.CREATED)

    def test_a_change_with_no_actor_is_not_throttled(self, _):
        first = notify("like", self.owner, actor=None, target=self.media, source_key="media_action:5")
        second = notify("like", self.owner, actor=None, target=self.media, source_key="media_action:6")

        self.assertEqual((first.outcome, second.outcome), (Outcome.CREATED, Outcome.CREATED))

    def test_mentions_are_never_throttled(self, _):
        mentioned = _user("mentioned")
        first = Comment.objects.create(user=self.actor, media=self.media, text="@mentioned one")
        second = Comment.objects.create(user=self.actor, media=self.media, text="@mentioned two")

        outcomes = [
            notify("mention", mentioned, actor=self.actor, target=comment, source_key=f"comment:{comment.pk}").outcome
            for comment in (first, second)
        ]

        self.assertEqual(outcomes, [Outcome.CREATED, Outcome.CREATED])


@patch("notifications.channels.EmailChannel.deliver")
class NotifyManyTest(TestCase):
    def setUp(self):
        self.actor = _user("uploader")
        self.media = create_media(self.actor, title="Delta", friendly_token="delta1")
        self.staff = [_user(f"staff{index}") for index in range(4)]

    def test_notifies_each_recipient_once_with_the_same_rules(self, send_email):
        _prefer(self.staff[1], media_uploaded=[])
        _prefer(self.staff[2], media_uploaded=[IN_APP])
        recipients = [*self.staff, self.staff[0], self.actor]

        created = notify_many("media_uploaded", recipients, actor=self.actor, target=self.media, source_key="media:1")

        # staff1 turned it off and staff2 turned its email off, but the type cannot be changed, so every Staff
        # member gets both; the Actor is skipped; staff0 appears once.
        self.assertCountEqual([n.recipient for n in created], self.staff)
        self.assertCountEqual([call.args[0].recipient for call in send_email.call_args_list], self.staff)
        self.assertEqual(
            {n.message for n in created},
            {"uploader uploaded 'Delta'"},
        )

    def test_a_second_run_creates_nothing(self, send_email):
        notify_many("media_uploaded", self.staff, actor=self.actor, target=self.media, source_key="media:1")
        send_email.reset_mock()

        created = notify_many("media_uploaded", self.staff, actor=self.actor, target=self.media, source_key="media:1")

        self.assertEqual(created, [])
        self.assertEqual(Notification.objects.count(), len(self.staff))
        send_email.assert_not_called()

    def test_reads_preferences_in_one_query_per_batch(self, _):
        """Preferences, the duplicate check, the throttle, the insert and the read-back: five queries per batch."""
        more = [_user(f"extra{index}") for index in range(6)]
        with self.assertNumQueries(5):
            notify_many(
                "media_uploaded", [*self.staff, *more], actor=self.actor, target=self.media, source_key="media:1"
            )

    def test_large_fan_out_runs_in_batches(self, _):
        with (
            patch("notifications.services.NOTIFY_BATCH_SIZE", 3),
            patch("notifications.services.channels_by_user", wraps=channels_by_user) as resolve,
        ):
            created = notify_many(
                "media_uploaded", self.staff, actor=self.actor, target=self.media, source_key="media:1"
            )

        self.assertEqual(len(created), 4)
        self.assertEqual([len(call.args[0]) for call in resolve.call_args_list], [3, 1])


@override_settings(PORTAL_NAME="TestCMS", SSL_FRONTEND_HOST="https://test.example.com")
class RenderedEmailTest(TestCase):
    def setUp(self):
        self.recipient = _user("impact_email_rcpt")

    def test_sentence_message_keeps_a_single_period(self):
        from notifications.catalog import rendered

        email = rendered(
            self.recipient,
            "Your impact story on Test has been approved by a moderator. It is now published.",
            "/view?m=abc&tab=impact",
        )

        self.assertEqual(
            email.email_subject,
            "[TestCMS] Your impact story on Test has been approved by a moderator. It is now published",
        )
        self.assertIn("It is now published.\n", email.email_body)
        self.assertNotIn("published..", email.email_body)

    def test_message_ending_in_an_exclamation_mark_gets_no_period(self):
        from notifications.catalog import rendered

        email = rendered(
            self.recipient,
            "Film Owner appreciated your impact story on Test. Thanks for your help!",
            "/view?m=abc&tab=impact",
        )

        self.assertEqual(
            email.email_subject, "[TestCMS] Film Owner appreciated your impact story on Test. Thanks for your help!"
        )
        self.assertIn("Thanks for your help!\n", email.email_body)
        self.assertNotIn("help!.", email.email_body)

    def test_short_message_gets_a_period(self):
        from notifications.catalog import rendered

        email = rendered(self.recipient, "actor liked 'Harvest'", "/view?m=harvest1")

        self.assertIn("actor liked 'Harvest'.\n", email.email_body)
        self.assertEqual(email.email_subject, "[TestCMS] actor liked 'Harvest'")


@override_settings(PORTAL_NAME="TestCMS", SSL_FRONTEND_HOST="https://test.example.com")
class EmailChannelTest(TestCase):
    def setUp(self):
        self.owner = _user("email_owner")
        self.actor = _user("email_actor")
        self.media = create_media(self.owner, title="Monsoon", friendly_token="monsoon1")
        _prefer(self.owner, like=[IN_APP, EMAIL])

    def _like(self):
        with patch("email_delivery.service.enqueue") as enqueue:
            result = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")
        return result.notification, enqueue

    def test_hands_the_rendered_email_to_the_outbox(self):
        notification, enqueue = self._like()

        enqueue.assert_called_once()
        envelope = enqueue.call_args.args[0]
        self.assertEqual(envelope.recipient, "email_owner@example.com")
        self.assertEqual(envelope.subject, "[TestCMS] email_actor liked 'Monsoon'")
        self.assertIn("Hi email_owner,", envelope.text_body)
        self.assertIn("https://test.example.com/view?m=monsoon1", envelope.text_body)
        self.assertIn("https://test.example.com/notifications/#preferences", envelope.text_body)
        self.assertEqual(envelope.email_kind, EmailKind.ACTIVITY_NOTIFICATION)
        self.assertEqual(envelope.preference, {"kind": "notification", "id": notification.id})

    def test_a_recipient_without_an_address_gets_the_in_app_notification_only(self):
        self.owner.email = ""
        self.owner.save(update_fields=["email"])

        notification, enqueue = self._like()

        self.assertIsNotNone(notification)
        enqueue.assert_not_called()

    def test_email_only_for_a_recipient_without_an_address_produces_nothing(self):
        """No email can go out, so a row nobody would see is not stored either."""
        self.owner.email = ""
        self.owner.save(update_fields=["email"])
        _prefer(self.owner, like=[EMAIL])

        with patch("email_delivery.service.enqueue") as enqueue:
            result = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")

        self.assertEqual(result.outcome, Outcome.OFF)
        self.assertFalse(Notification.objects.exists())
        enqueue.assert_not_called()

    def test_an_email_only_notification_is_emailed_and_kept_out_of_the_in_app_list(self):
        _prefer(self.owner, like=[EMAIL])

        notification, enqueue = self._like()

        enqueue.assert_called_once()
        self.assertFalse(notification.in_app)
        self.assertEqual(enqueue.call_args.args[0].preference, {"kind": "notification", "id": notification.id})

    def test_an_invalid_address_keeps_the_in_app_notification(self):
        self.owner.email = "not-an-address"
        self.owner.save(update_fields=["email"])

        result = notify("like", self.owner, actor=self.actor, target=self.media, source_key="media_action:1")

        self.assertEqual(result.outcome, Outcome.CREATED)
        self.assertFalse(EmailDeliveryReceipt.objects.exists())

    def test_the_email_is_skipped_when_the_recipient_turns_it_off_before_sending(self):
        notification, enqueue = self._like()
        envelope = enqueue.call_args.args[0]
        self.assertTrue(_preference_allows(envelope.preference))

        _prefer(self.owner, like=[IN_APP])

        self.assertFalse(_preference_allows(envelope.preference))
        receipt = EmailDeliveryReceipt.objects.create(recipient_ref="v1:opaque", email_kind=envelope.email_kind)
        envelope_dict = {**envelope.__dict__, "reply_to": list(envelope.reply_to)}
        self.assertEqual(
            deliver_email.apply(args=[str(receipt.delivery_id), envelope_dict]).get(), DeliveryStatus.SKIPPED
        )

    def test_the_email_is_skipped_when_the_notification_is_gone(self):
        self.assertFalse(_preference_allows({"kind": "notification", "id": 999999}))
