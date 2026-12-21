import json
from datetime import date
from unittest.mock import patch

from django.db import transaction
from django.test import TestCase

from events.models import DomainEvent, EventHandlerRun, HandlerRunStatus
from files.community_impact_events import record_impact_created
from files.models import CommunityImpact, Media
from files.tests.helpers import create_test_media, create_test_user
from notifications import community_impact
from notifications.event_handlers import notify_impact_approved
from notifications.models import Notification, NotificationType
from notifications.preferences import get_or_create_preferences

SCREENING_PAYLOAD = {
    "category": CommunityImpact.SCREENING,
    "title": "Hanoi Doc Week",
    "year": 2024,
    "city": "Hanoi",
    "country": "VN",
    "organiser": "Youth Media Collective",
    "url": "",
}


def screening_fields(**overrides):
    fields = {
        "category": CommunityImpact.SCREENING,
        "title": "Hanoi Doc Week",
        "event_date": date(2026, 5, 29),
        "year": 2024,
        "city": "Hanoi",
        "country": "VN",
        "organiser": "Youth Media Collective",
    }
    fields.update(overrides)
    return fields


class CommunityImpactNotificationTestCase(TestCase):
    def setUp(self):
        # Email reaches only a user with an address.
        self.owner = create_test_user(name="Film Owner", email="owner@example.com")
        self.contributor = create_test_user(name="Dewi Lestari", email="contributor@example.com")
        self.superuser = create_test_user(is_superuser=True, email="superuser@example.com")
        self.manager = create_test_user(is_manager=True, email="manager@example.com")
        self.editor = create_test_user(is_editor=True, email="editor@example.com")
        self.curator = create_test_user(is_curator=True, email="curator@example.com")
        self.moderators = [self.superuser, self.manager, self.editor, self.curator]
        self.media = create_test_media(self.owner)
        Media.objects.filter(pk=self.media.pk).update(title="Monsoon Diary")
        self.media.refresh_from_db()
        self.film_url = f"/view?m={self.media.friendly_token}&tab=impact"
        self.deliver = self.enterContext(patch("notifications.channels.EmailChannel.deliver"))

    def create_impact(self, status=CommunityImpact.APPROVED, user=None, **overrides):
        return CommunityImpact.objects.create(
            media=self.media, user=user or self.contributor, status=status, **screening_fields(**overrides)
        )

    def review_url(self, impact):
        return f"/manage/film-impact/{impact.uid}/review"

    def request(self, user, method, url, payload=None):
        """Send a request as ``user`` and run its on-commit callbacks, as a real request does.

        The view emits its Domain event inside the request's transaction, and the notification handler runs from
        the event's on-commit dispatch, which ``TestCase`` otherwise never fires.
        """

        self.client.force_login(user)
        send = getattr(self.client, method)
        with self.captureOnCommitCallbacks(execute=True):
            if payload is None:
                return send(url)
            return send(url, data=json.dumps(payload), content_type="application/json")

    def submit(self, user, payload=None):
        return self.request(
            user, "post", f"/api/v1/media/{self.media.friendly_token}/community-impacts", payload or SCREENING_PAYLOAD
        )

    def edit(self, user, impact, payload):
        return self.request(
            user, "patch", f"/api/v1/media/{self.media.friendly_token}/community-impacts/{impact.uid}", payload
        )

    def delete(self, user, impact):
        return self.request(user, "delete", f"/api/v1/media/{self.media.friendly_token}/community-impacts/{impact.uid}")

    def review(self, user, impact, payload):
        return self.request(user, "patch", f"/api/v1/manage_film_impact/{impact.uid}", payload)

    def remove_on_review_page(self, user, impact):
        return self.request(user, "delete", f"/api/v1/manage_film_impact/{impact.uid}")

    def record_submission(self, impact):
        with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
            record_impact_created(impact.user, impact)

    def emailed(self):
        """Who was handed an email, and for which type, in the order the emails went out."""

        return [(call.args[0].recipient, call.args[0].notification_type) for call in self.deliver.call_args_list]

    def handler_status(self, handler):
        return EventHandlerRun.objects.get(handler=f"notifications.event_handlers.{handler}").status

    def notifications_for(self, user):
        return list(Notification.objects.filter(recipient=user).order_by("created_at"))

    def only_notification_for(self, user):
        notifications = self.notifications_for(user)
        self.assertEqual(len(notifications), 1, [n.message for n in notifications])
        return notifications[0]

    def assert_card(self, notification, notification_type, message, action_url, event, sender, emphasis):
        self.assertEqual(notification.notification_type, notification_type)
        self.assertEqual(notification.message, message)
        self.assertEqual(notification.action_url, action_url)
        self.assertEqual(notification.metadata["event"], event)
        self.assertEqual(notification.metadata["sender"], sender)
        self.assertEqual(notification.metadata["emphasis"], emphasis)
        self.assertEqual(notification.metadata["impact_category"], CommunityImpact.SCREENING)
        self.assertEqual(notification.metadata["friendly_token"], self.media.friendly_token)


class SubmissionNotificationTests(CommunityImpactNotificationTestCase):
    def test_waiting_submission_reaches_every_moderator(self):
        response = self.submit(self.contributor)

        self.assertEqual(response.status_code, 201, response.content)
        impact = CommunityImpact.objects.get(uid=response.json()["uid"])
        for moderator in self.moderators:
            with self.subTest(moderator=moderator.username):
                self.assert_card(
                    self.only_notification_for(moderator),
                    NotificationType.IMPACT_MODERATION,
                    "Dewi Lestari added a new impact story to Monsoon Diary. It’s ready for your review.",
                    self.review_url(impact),
                    "submitted",
                    "actor",
                    ["Dewi Lestari", "Monsoon Diary"],
                )
        self.assertEqual(self.notifications_for(self.owner), [])
        self.assertEqual(self.notifications_for(self.contributor), [])

    def test_trusted_owner_adding_to_their_own_film_tells_no_one(self):
        self.owner.advancedUser = True
        self.owner.save(update_fields=["advancedUser"])

        response = self.submit(self.owner)

        self.assertEqual(response.json()["status"], CommunityImpact.APPROVED)
        self.assertFalse(Notification.objects.exists())

    def test_moderator_entry_on_someone_elses_film_tells_the_owner_it_is_published(self):
        response = self.submit(self.curator)

        self.assertEqual(response.json()["status"], CommunityImpact.APPROVED)
        impact = CommunityImpact.objects.get(uid=response.json()["uid"])
        curator_name = self.curator.name or self.curator.username
        self.assert_card(
            self.only_notification_for(self.owner),
            NotificationType.IMPACT_ON_FILM,
            f"A new impact story from {curator_name} has been approved and is now published on Monsoon Diary.",
            self.film_url,
            "approved",
            "cinemata",
            [curator_name, "Monsoon Diary"],
        )
        self.assertEqual(impact.status, CommunityImpact.APPROVED)
        for moderator in self.moderators:
            self.assertEqual(self.notifications_for(moderator), [])

    def test_a_failed_notification_does_not_fail_the_submission(self):
        with patch.object(community_impact, "on_impact_submitted", side_effect=RuntimeError("boom")):
            response = self.submit(self.contributor)

        self.assertEqual(response.status_code, 201)
        self.assertTrue(CommunityImpact.objects.filter(uid=response.json()["uid"]).exists())
        self.assertEqual(self.handler_status("notify_impact_submitted"), HandlerRunStatus.FAILED)
        self.assertFalse(Notification.objects.exists())

    def test_the_submission_is_recorded_and_notifies_only_after_it_commits(self):
        self.client.force_login(self.contributor)
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response = self.client.post(
                f"/api/v1/media/{self.media.friendly_token}/community-impacts",
                data=json.dumps(SCREENING_PAYLOAD),
                content_type="application/json",
            )
        impact = CommunityImpact.objects.get(uid=response.json()["uid"])
        event = DomainEvent.objects.get()
        self.assertEqual(
            (event.type, event.actor, event.payload),
            ("community_impact.submitted", self.contributor, {"impact_id": impact.pk, "resubmitted": False}),
        )
        self.assertFalse(Notification.objects.exists())

        for callback in callbacks:
            with self.captureOnCommitCallbacks(execute=True):
                callback()

        self.assertEqual(Notification.objects.count(), len(self.moderators))

    def test_moderators_get_the_review_notice_by_email_even_with_email_turned_off(self):
        preferences = get_or_create_preferences(self.manager)
        preferences.set_channels(NotificationType.IMPACT_MODERATION, ["in_app"])
        preferences.save()

        self.submit(self.contributor)

        self.assertCountEqual(
            self.emailed(), [(moderator, NotificationType.IMPACT_MODERATION) for moderator in self.moderators]
        )

    def test_an_entry_reviewed_before_the_handler_runs_asks_no_one_to_review_it(self):
        self.client.force_login(self.contributor)
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response = self.client.post(
                f"/api/v1/media/{self.media.friendly_token}/community-impacts",
                data=json.dumps(SCREENING_PAYLOAD),
                content_type="application/json",
            )
        CommunityImpact.objects.filter(uid=response.json()["uid"]).update(status=CommunityImpact.APPROVED)

        for callback in callbacks:
            with self.captureOnCommitCallbacks(execute=True):
                callback()

        self.assertFalse(Notification.objects.exists())
        self.assertEqual(self.handler_status("notify_impact_submitted"), HandlerRunStatus.SUCCEEDED)


class ReviewNotificationTests(CommunityImpactNotificationTestCase):
    def setUp(self):
        super().setUp()
        self.impact = self.create_impact(status=CommunityImpact.WAITING_APPROVAL)
        self.record_submission(self.impact)
        self.deliver.reset_mock()

    def test_approval_tells_the_owner_and_the_contributor(self):
        response = self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})

        self.assertEqual(response.status_code, 200, response.content)
        self.assert_card(
            self.only_notification_for(self.owner),
            NotificationType.IMPACT_ON_FILM,
            "A new impact story from Dewi Lestari has been approved and is now published on Monsoon Diary.",
            self.film_url,
            "approved",
            "cinemata",
            ["Dewi Lestari", "Monsoon Diary"],
        )
        self.assert_card(
            self.only_notification_for(self.contributor),
            NotificationType.IMPACT_REVIEWED,
            "Your impact story on Monsoon Diary has been approved by a moderator. It is now published.",
            self.film_url,
            "approved",
            "cinemata",
            ["Monsoon Diary"],
        )

    def test_approval_is_emailed_to_the_owner_and_the_contributor(self):
        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})

        self.assertCountEqual(
            self.emailed(),
            [(self.owner, NotificationType.IMPACT_ON_FILM), (self.contributor, NotificationType.IMPACT_REVIEWED)],
        )

    def test_turning_email_off_keeps_the_card_in_the_app(self):
        preferences = get_or_create_preferences(self.contributor)
        preferences.set_channels(NotificationType.IMPACT_REVIEWED, ["in_app"])
        preferences.save()

        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})

        self.assertEqual(self.only_notification_for(self.contributor).notification_type, "impact_reviewed")
        self.assertEqual(self.emailed(), [(self.owner, NotificationType.IMPACT_ON_FILM)])

    def test_a_handler_that_runs_twice_notifies_once(self):
        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})
        Notification.objects.update(is_read=True)
        event = DomainEvent.objects.get(type="community_impact.approved")

        notify_impact_approved(event)

        self.assertEqual(len(self.notifications_for(self.owner)), 1)
        self.assertEqual(len(self.notifications_for(self.contributor)), 1)

    def test_an_entry_deleted_before_the_handler_runs_completes_quietly(self):
        self.client.force_login(self.manager)
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self.client.patch(
                f"/api/v1/manage_film_impact/{self.impact.uid}",
                data=json.dumps({"status": CommunityImpact.APPROVED}),
                content_type="application/json",
            )
        CommunityImpact.objects.filter(pk=self.impact.pk).delete()

        for callback in callbacks:
            with self.captureOnCommitCallbacks(execute=True):
                callback()

        self.assertEqual(self.notifications_for(self.owner), [])
        self.assertEqual(self.notifications_for(self.contributor), [])
        self.assertEqual(self.handler_status("notify_impact_approved"), HandlerRunStatus.SUCCEEDED)

    def test_approval_marks_every_review_card_read(self):
        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})

        review_cards = Notification.objects.filter(notification_type=NotificationType.IMPACT_MODERATION)
        self.assertEqual(review_cards.count(), len(self.moderators))
        self.assertFalse(review_cards.filter(is_read=False).exists())

    def test_approval_with_edits_in_the_same_save_says_minor_edits(self):
        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED, "title": "Hanoi Docs Week"})

        self.assertEqual(
            self.only_notification_for(self.owner).message,
            "A new impact story from Dewi Lestari has been approved with minor edits by a moderator. "
            "It is now published on Monsoon Diary.",
        )
        contributor_card = self.only_notification_for(self.contributor)
        self.assertEqual(
            contributor_card.message,
            "Your impact story on Monsoon Diary has been approved with minor edits by a moderator.",
        )
        self.assertEqual(contributor_card.metadata["event"], "approved_with_edits")

    def test_edits_saved_before_a_later_approval_count_as_minor_edits(self):
        self.review(self.curator, self.impact, {"title": "Hanoi Docs Week"})

        self.impact.refresh_from_db()
        self.assertTrue(self.impact.edited_by_moderator)
        self.assertEqual(self.notifications_for(self.owner), [])
        self.assertEqual(self.notifications_for(self.contributor), [])

        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})

        self.assertEqual(
            self.only_notification_for(self.contributor).message,
            "Your impact story on Monsoon Diary has been approved with minor edits by a moderator.",
        )
        self.impact.refresh_from_db()
        self.assertFalse(self.impact.edited_by_moderator)

    def test_saving_unchanged_values_is_not_an_edit(self):
        self.review(self.manager, self.impact, {"title": self.impact.title, "status": CommunityImpact.APPROVED})

        self.assertEqual(self.only_notification_for(self.contributor).metadata["event"], "approved")

    def test_rejection_tells_only_the_contributor(self):
        self.review(self.manager, self.impact, {"status": CommunityImpact.REJECTED})

        self.assert_card(
            self.only_notification_for(self.contributor),
            NotificationType.IMPACT_REVIEWED,
            "Your impact story on Monsoon Diary wasn’t approved. Check the helper texts for guidance. "
            "Feel free to try again.",
            self.film_url,
            "rejected",
            "cinemata",
            ["Monsoon Diary"],
        )
        self.assertEqual(self.notifications_for(self.owner), [])
        self.assertFalse(
            Notification.objects.filter(notification_type=NotificationType.IMPACT_MODERATION, is_read=False).exists()
        )

    def test_contributor_deleting_a_waiting_entry_tells_no_one_and_clears_review_cards(self):
        response = self.delete(self.contributor, self.impact)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(self.notifications_for(self.owner), [])
        self.assertEqual(self.notifications_for(self.contributor), [])
        self.assertFalse(Notification.objects.filter(is_read=False).exists())

    def test_contributor_who_owns_the_film_gets_one_card(self):
        own_entry = self.create_impact(status=CommunityImpact.WAITING_APPROVAL, user=self.owner, title="Own")

        self.review(self.manager, own_entry, {"status": CommunityImpact.APPROVED})

        card = self.only_notification_for(self.owner)
        self.assertEqual(card.notification_type, NotificationType.IMPACT_REVIEWED)

    def test_two_approvals_on_the_same_film_both_arrive(self):
        second = self.create_impact(status=CommunityImpact.WAITING_APPROVAL, title="Busan screening")

        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})
        self.review(self.manager, second, {"status": CommunityImpact.APPROVED})

        self.assertEqual(len(self.notifications_for(self.contributor)), 2)
        self.assertEqual(len(self.notifications_for(self.owner)), 2)

    def test_approval_after_a_new_review_arrives_again(self):
        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})
        Notification.objects.update(is_read=True)
        self.edit(self.contributor, self.impact, {"title": "Hanoi Docs Week"})
        self.impact.refresh_from_db()
        self.assertEqual(self.impact.status, CommunityImpact.WAITING_APPROVAL)

        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})

        approvals = Notification.objects.filter(
            recipient=self.contributor, notification_type=NotificationType.IMPACT_REVIEWED
        )
        self.assertEqual(approvals.count(), 2)

    def test_turning_the_preference_off_stops_the_card(self):
        preferences = get_or_create_preferences(self.contributor)
        preferences.set_channels(NotificationType.IMPACT_REVIEWED, [])
        preferences.save()

        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})

        self.assertEqual(self.notifications_for(self.contributor), [])
        self.assertEqual(len(self.notifications_for(self.owner)), 1)


class PublishedEntryNotificationTests(CommunityImpactNotificationTestCase):
    def setUp(self):
        super().setUp()
        self.impact = self.create_impact()

    def test_moderator_edit_tells_the_owner_and_the_contributor(self):
        response = self.edit(self.editor, self.impact, {"title": "Hanoi Docs Week"})

        self.assertEqual(response.status_code, 200, response.content)
        self.assert_card(
            self.only_notification_for(self.owner),
            NotificationType.IMPACT_FILM_CHANGE,
            "An impact story on Monsoon Diary has been edited by a moderator. "
            "It’s still published on your film’s page.",
            self.film_url,
            "edited",
            "cinemata",
            ["Monsoon Diary"],
        )
        self.assert_card(
            self.only_notification_for(self.contributor),
            NotificationType.IMPACT_REVIEWED,
            "A moderator edited your impact story on Monsoon Diary. It’s still published on the film’s page.",
            self.film_url,
            "edited",
            "cinemata",
            ["Monsoon Diary"],
        )

    def test_moderator_edit_on_the_review_page_is_announced_too(self):
        self.review(self.curator, self.impact, {"title": "Hanoi Docs Week"})

        self.assertEqual(self.only_notification_for(self.owner).metadata["event"], "edited")

    def test_trusted_owner_edit_tells_moderators_and_the_contributor_under_the_owners_name(self):
        self.owner.advancedUser = True
        self.owner.save(update_fields=["advancedUser"])

        self.edit(self.owner, self.impact, {"title": "Hanoi Docs Week"})

        self.impact.refresh_from_db()
        self.assertEqual(self.impact.status, CommunityImpact.APPROVED)
        for moderator in self.moderators:
            with self.subTest(moderator=moderator.username):
                self.assert_card(
                    self.only_notification_for(moderator),
                    NotificationType.IMPACT_MODERATION,
                    "An impact story on Monsoon Diary has been edited by the owner of the film.",
                    self.film_url,
                    "edited",
                    "actor",
                    ["Monsoon Diary"],
                )
        self.assert_card(
            self.only_notification_for(self.contributor),
            NotificationType.IMPACT_REVIEWED,
            "The owner of the film edited your impact story on Monsoon Diary. It’s still published on the film’s page.",
            self.film_url,
            "edited",
            "actor",
            ["Monsoon Diary"],
        )

    def test_a_burst_of_owner_edits_sends_one_notification_each(self):
        self.owner.advancedUser = True
        self.owner.save(update_fields=["advancedUser"])

        self.edit(self.owner, self.impact, {"title": "Hanoi Docs Week"})
        self.edit(self.owner, self.impact, {"title": "Hanoi Documentary Week"})

        for moderator in self.moderators:
            with self.subTest(moderator=moderator.username):
                self.only_notification_for(moderator)
        self.only_notification_for(self.contributor)

    def test_owner_edit_that_needs_review_asks_moderators_to_review(self):
        self.edit(self.owner, self.impact, {"title": "Hanoi Docs Week"})

        self.impact.refresh_from_db()
        self.assertEqual(self.impact.status, CommunityImpact.WAITING_APPROVAL)
        for moderator in self.moderators:
            with self.subTest(moderator=moderator.username):
                self.assert_card(
                    self.only_notification_for(moderator),
                    NotificationType.IMPACT_MODERATION,
                    "An impact story on Monsoon Diary has been edited by the owner of the film. "
                    "It’s ready for your review.",
                    self.review_url(self.impact),
                    "resubmitted",
                    "actor",
                    ["Monsoon Diary"],
                )
        self.assertEqual(self.notifications_for(self.contributor), [])

        self.review(self.manager, self.impact, {"status": CommunityImpact.APPROVED})

        self.assertEqual(self.only_notification_for(self.contributor).metadata["event"], "approved")

    def test_contributor_edit_asks_moderators_to_review_and_tells_the_owner_nothing(self):
        self.edit(self.contributor, self.impact, {"title": "Hanoi Docs Week"})

        self.assertEqual(
            self.only_notification_for(self.manager).message,
            "Dewi Lestari edited their impact story on Monsoon Diary. It’s ready for your review.",
        )
        self.assertEqual(self.notifications_for(self.owner), [])

    def test_moderator_delete_tells_the_owner_and_the_contributor(self):
        response = self.remove_on_review_page(self.manager, self.impact)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(
            self.only_notification_for(self.owner).message,
            "Dewi Lestari’s impact story on Monsoon Diary was removed by a moderator. "
            "It’s no longer visible on your film’s page. Contact support if you have questions.",
        )
        self.assert_card(
            self.only_notification_for(self.contributor),
            NotificationType.IMPACT_REMOVED,
            "Your impact story on Monsoon Diary was removed by a moderator. Contact support if you have questions.",
            self.film_url,
            "removed",
            "cinemata",
            ["Monsoon Diary"],
        )

    def test_moderator_delete_from_the_film_page_is_announced_too(self):
        self.delete(self.curator, self.impact)

        self.assertEqual(self.only_notification_for(self.contributor).metadata["event"], "removed")

    def test_owner_and_contributor_deletes_tell_no_one(self):
        second = self.create_impact(title="Busan screening")

        self.delete(self.owner, self.impact)
        self.delete(self.contributor, second)

        self.assertFalse(Notification.objects.exists())

    def test_moderator_delete_records_a_snapshot_of_the_deleted_entry(self):
        self.remove_on_review_page(self.manager, self.impact)

        event = DomainEvent.objects.get(type="community_impact.deleted")
        self.assertEqual(
            event.payload,
            {
                "impact_uid": str(self.impact.uid),
                "media_id": self.media.pk,
                "contributor_id": self.contributor.pk,
                "category": CommunityImpact.SCREENING,
                "removed_by_moderator": True,
            },
        )
        self.assertCountEqual(
            self.emailed(),
            [(self.owner, NotificationType.IMPACT_FILM_CHANGE), (self.contributor, NotificationType.IMPACT_REMOVED)],
        )

    def test_moderator_deleting_a_waiting_entry_tells_no_one(self):
        waiting = self.create_impact(status=CommunityImpact.WAITING_APPROVAL, title="Busan screening")

        self.remove_on_review_page(self.manager, waiting)

        self.assertFalse(Notification.objects.exists())


class ThanksTests(CommunityImpactNotificationTestCase):
    def setUp(self):
        super().setUp()
        self.impact = self.create_impact()

    def thank(self, user, impact=None):
        impact = impact or self.impact
        return self.request(
            user, "post", f"/api/v1/media/{self.media.friendly_token}/community-impacts/{impact.uid}/thanks"
        )

    def film_page_entry(self, user):
        self.client.force_login(user)
        response = self.client.get(f"/api/v1/media/{self.media.friendly_token}")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["community_impacts"][CommunityImpact.SCREENING][0]

    def test_owner_thanks_the_contributor_under_their_own_name(self):
        response = self.thank(self.owner)

        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["uid"], str(self.impact.uid))
        self.assertFalse(body["viewer_can_thank"])
        self.assertTrue(body["viewer_has_thanked"])
        self.impact.refresh_from_db()
        self.assertIsNotNone(self.impact.thanked_at)
        notification = self.only_notification_for(self.contributor)
        self.assert_card(
            notification,
            NotificationType.IMPACT_THANKED,
            "Film Owner appreciated your impact story on Monsoon Diary. Thanks for your help!",
            self.film_url,
            "thanked",
            "actor",
            ["Film Owner", "Monsoon Diary"],
        )
        self.assertEqual(notification.actor, self.owner)
        self.assertEqual(self.notifications_for(self.owner), [])
        # A thank-you stays in the app unless the contributor turns on email.
        self.assertEqual(self.emailed(), [])

    def test_a_contributor_who_turns_on_email_gets_the_thanks_by_email(self):
        preferences = get_or_create_preferences(self.contributor)
        preferences.set_channels(NotificationType.IMPACT_THANKED, ["in_app", "email"])
        preferences.save()

        self.thank(self.owner)

        self.assertEqual(self.emailed(), [(self.contributor, NotificationType.IMPACT_THANKED)])

    def test_an_entry_is_thanked_once(self):
        self.thank(self.owner)
        self.impact.refresh_from_db()
        first_thanked_at = self.impact.thanked_at
        Notification.objects.all().delete()

        response = self.thank(self.owner)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["viewer_has_thanked"])
        self.impact.refresh_from_db()
        self.assertEqual(self.impact.thanked_at, first_thanked_at)
        self.assertFalse(Notification.objects.exists())

    def test_only_the_films_owner_may_thank(self):
        for user in (self.contributor, self.manager, self.superuser, create_test_user()):
            with self.subTest(user=user.username):
                self.assertEqual(self.thank(user).status_code, 403)

        self.impact.refresh_from_db()
        self.assertIsNone(self.impact.thanked_at)
        self.assertFalse(Notification.objects.exists())

    def test_signed_out_visitors_cannot_thank(self):
        response = self.client.post(
            f"/api/v1/media/{self.media.friendly_token}/community-impacts/{self.impact.uid}/thanks"
        )

        self.assertIn(response.status_code, (401, 403))
        self.impact.refresh_from_db()
        self.assertIsNone(self.impact.thanked_at)

    def test_an_entry_waiting_for_review_cannot_be_thanked(self):
        waiting = self.create_impact(status=CommunityImpact.WAITING_APPROVAL, title="Busan screening")

        self.assertEqual(self.thank(self.owner, waiting).status_code, 403)
        self.assertFalse(Notification.objects.exists())

    def test_the_owner_cannot_thank_themself(self):
        own = self.create_impact(user=self.owner, title="Busan screening")

        self.assertEqual(self.thank(self.owner, own).status_code, 403)

    def test_the_thanks_address_accepts_only_post(self):
        self.client.force_login(self.owner)
        url = f"/api/v1/media/{self.media.friendly_token}/community-impacts/{self.impact.uid}/thanks"

        self.assertEqual(self.client.patch(url, data="{}", content_type="application/json").status_code, 405)
        self.assertEqual(self.client.delete(url).status_code, 405)
        self.assertTrue(CommunityImpact.objects.filter(pk=self.impact.pk).exists())

    def test_film_page_shows_only_the_owner_whether_they_thanked(self):
        before = self.film_page_entry(self.owner)
        self.assertTrue(before["viewer_can_thank"])
        self.assertFalse(before["viewer_has_thanked"])

        self.thank(self.owner)

        after = self.film_page_entry(self.owner)
        self.assertFalse(after["viewer_can_thank"])
        self.assertTrue(after["viewer_has_thanked"])
        for user in (self.contributor, self.manager):
            with self.subTest(user=user.username):
                entry = self.film_page_entry(user)
                self.assertFalse(entry["viewer_can_thank"])
                self.assertFalse(entry["viewer_has_thanked"])

    def test_turning_the_preference_off_stops_the_card(self):
        preferences = get_or_create_preferences(self.contributor)
        preferences.set_channels(NotificationType.IMPACT_THANKED, [])
        preferences.save()

        response = self.thank(self.owner)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.notifications_for(self.contributor), [])

    def test_a_failed_notification_does_not_fail_the_thanks(self):
        with patch.object(community_impact, "on_impact_thanked", side_effect=RuntimeError("boom")):
            response = self.thank(self.owner)

        self.assertEqual(response.status_code, 200, response.content)
        self.impact.refresh_from_db()
        self.assertIsNotNone(self.impact.thanked_at)
        self.assertEqual(self.handler_status("notify_impact_thanked"), HandlerRunStatus.FAILED)
