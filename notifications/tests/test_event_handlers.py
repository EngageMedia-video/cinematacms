import json
from types import SimpleNamespace
from unittest.mock import patch

from django.db import transaction
from django.test import Client, TestCase, override_settings

from events.models import DomainEvent, EventHandlerRun, HandlerRunStatus
from files.models import Comment, Media, Playlist, PlaylistMedia
from files.tests.helpers import create_test_user
from notifications.event_handlers import comment_recipients, notify_comment_posted
from notifications.models import Notification, NotificationPreference
from notifications.tests.helpers import create_media, run_on_commit

PASSWORD = "testpass1234567890"  # noqa: S105


def _user(username):
    return create_test_user(username=username, email=f"{username}@example.com")


class CommentRecipientsTest(TestCase):
    """The precedence is a pure function: mention, then reply, then comment on the owner's media."""

    def test_precedence(self):
        actor, owner, parent, mentioned, other = (SimpleNamespace(pk=pk) for pk in range(1, 6))
        cases = [
            ("top-level comment", {"parent_author": None, "mentioned": []}, [(owner, ("comment",))]),
            (
                "reply on someone else's comment",
                {"parent_author": parent, "mentioned": []},
                [(parent, ("reply",)), (owner, ("comment",))],
            ),
            ("reply to the owner", {"parent_author": owner, "mentioned": []}, [(owner, ("reply", "comment"))]),
            (
                "owner mentioned in a reply to them",
                {"parent_author": owner, "mentioned": [owner]},
                [(owner, ("mention", "reply", "comment"))],
            ),
            (
                "someone else mentioned",
                {"parent_author": None, "mentioned": [mentioned, other]},
                [(mentioned, ("mention",)), (other, ("mention",)), (owner, ("comment",))],
            ),
            ("the actor is the owner", {"parent_author": None, "mentioned": [], "owner": actor}, []),
            ("the actor mentions themselves", {"parent_author": actor, "mentioned": [actor], "owner": actor}, []),
        ]
        for name, arguments, expected in cases:
            with self.subTest(name):
                arguments = {"owner": owner, **arguments}
                self.assertEqual(comment_recipients(actor=actor, **arguments), expected)


@patch("notifications.channels.EmailChannel.deliver")
class CommentPostedTest(TestCase):
    def setUp(self):
        self.owner = _user("film_owner")
        self.author = _user("commenter")
        self.media = create_media(self.owner, title="Tide", friendly_token="tide1")
        self.url = f"/api/v1/media/{self.media.friendly_token}/comments"
        self.client = Client()
        self.client.force_login(self.author)

    def _post(self, text, parent=None):
        payload = {"text": text} if parent is None else {"text": text, "parent": parent.id}
        response = self.client.post(self.url, data=json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, 201)
        return Comment.objects.get(uid=response.json()["uid"])

    def test_the_owner_is_notified_after_the_comment_commits(self, _):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            comment = self._post("lovely")
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(DomainEvent.objects.get().payload, {"comment_id": comment.pk, "media_id": self.media.pk})

        for callback in callbacks:
            with self.captureOnCommitCallbacks(execute=True):
                callback()

        notification = Notification.objects.get()
        self.assertEqual(
            (notification.recipient, notification.notification_type, notification.source_key, notification.message),
            (self.owner, "comment", f"comment:{comment.pk}", "commenter commented on 'Tide'"),
        )
        self.assertEqual(
            EventHandlerRun.objects.get(handler="notifications.event_handlers.notify_comment_posted").status,
            HandlerRunStatus.SUCCEEDED,
        )

    def test_a_comment_in_a_transaction_that_rolls_back_produces_no_notification(self, _):
        class Rollback(Exception):
            pass

        with self.captureOnCommitCallbacks(execute=True), self.assertRaises(Rollback), transaction.atomic():
            self._post("this never happened")
            raise Rollback

        self.assertFalse(Comment.objects.exists())
        self.assertFalse(DomainEvent.objects.exists())
        self.assertFalse(Notification.objects.exists())

    def test_running_the_handler_twice_notifies_once(self, send_email):
        mentioned = _user("mentioned")
        parent = Comment.objects.create(user=_user("parent_author"), media=self.media, text="first")
        run_on_commit(self, self.client)
        self._post("@mentioned agreed", parent=parent)
        created = list(Notification.objects.order_by("pk").values_list("recipient__username", "notification_type"))
        emails = send_email.call_count

        notify_comment_posted(DomainEvent.objects.get())

        self.assertEqual(created, [("mentioned", "mention"), ("parent_author", "reply"), ("film_owner", "comment")])
        self.assertEqual(
            list(Notification.objects.order_by("pk").values_list("recipient__username", "notification_type")), created
        )
        self.assertEqual(send_email.call_count, emails)
        self.assertEqual(Notification.objects.filter(recipient=mentioned).count(), 1)

    def test_a_replay_after_the_recipient_changed_a_preference_notifies_once(self, _):
        cases = [
            ("mentions turned off", {}, {"mention": []}, "mention"),
            ("mentions turned back on", {"mention": []}, {}, "reply"),
        ]
        for name, before, after, expected in cases:
            with self.subTest(name):
                Notification.objects.all().delete()
                DomainEvent.objects.all().delete()
                NotificationPreference.objects.update_or_create(user=self.owner, defaults={"channels_by_type": before})
                own_comment = Comment.objects.create(user=self.owner, media=self.media, text="thanks for watching")
                run_on_commit(self, self.client)
                self._post(f"@{self.owner.username} replying to you", parent=own_comment)
                NotificationPreference.objects.filter(user=self.owner).update(channels_by_type=after)

                notify_comment_posted(DomainEvent.objects.get())

                self.assertEqual(
                    list(Notification.objects.filter(recipient=self.owner).values_list("notification_type", flat=True)),
                    [expected],
                )

    def test_a_user_mentioned_in_a_reply_on_their_own_media_gets_one_mention(self, _):
        own_comment = Comment.objects.create(user=self.owner, media=self.media, text="thanks for watching")
        run_on_commit(self, self.client)

        self._post(f"@{self.owner.username} replying to you", parent=own_comment)

        self.assertEqual(
            list(Notification.objects.filter(recipient=self.owner).values_list("notification_type", flat=True)),
            ["mention"],
        )

    def test_an_owner_who_turned_mentions_off_hears_about_the_reply(self, _):
        own_comment = Comment.objects.create(user=self.owner, media=self.media, text="thanks for watching")
        NotificationPreference.objects.create(user=self.owner, channels_by_type={"mention": []})
        run_on_commit(self, self.client)

        self._post(f"@{self.owner.username} replying to you", parent=own_comment)

        self.assertEqual(
            list(Notification.objects.filter(recipient=self.owner).values_list("notification_type", flat=True)),
            ["reply"],
        )

    def test_a_reply_shows_the_title_only_to_an_author_who_can_still_see_the_film(self, send_email):
        cases = [
            ("public", "film_owner replied to your comment on 'Tide'"),
            ("private", "film_owner replied to your comment"),
        ]
        for state, expected in cases:
            with self.subTest(state):
                Notification.objects.all().delete()
                parent = Comment.objects.create(user=self.author, media=self.media, text="first")
                Media.objects.filter(pk=self.media.pk).update(state=state)
                self.client.force_login(self.owner)
                run_on_commit(self, self.client)

                self._post("thanks", parent=parent)

                notification = Notification.objects.get(recipient=self.author)
                self.assertEqual((notification.notification_type, notification.message), ("reply", expected))
                rendered = send_email.call_args.args[1]
                self.assertIn(expected, rendered.email_subject)
                if state == "private":
                    self.assertNotIn("Tide", rendered.email_subject + rendered.email_body)

    def test_the_owner_commenting_on_their_own_media_gets_nothing(self, _):
        self.client.force_login(self.owner)
        run_on_commit(self, self.client)

        self._post("director's note")

        self.assertFalse(Notification.objects.exists())

    def test_a_comment_deleted_before_the_handler_runs_completes_quietly(self, _):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            comment = self._post("oops")
        comment.delete()

        for callback in callbacks:
            with self.captureOnCommitCallbacks(execute=True):
                callback()

        self.assertFalse(Notification.objects.exists())
        self.assertEqual(EventHandlerRun.objects.get().status, HandlerRunStatus.SUCCEEDED)


class MediaLikedTest(TestCase):
    def setUp(self):
        self.owner = _user("liked_owner")
        self.media = create_media(self.owner, title="Bloom", friendly_token="bloom1")
        self.url = f"/api/v1/media/{self.media.friendly_token}/actions"
        self.client = run_on_commit(self, Client())

    def _act(self, action):
        response = self.client.post(self.url, data=json.dumps({"type": action}), content_type="application/json")
        self.assertEqual(response.status_code, 201)

    def test_a_like_notifies_the_owner(self):
        self.client.force_login(_user("fan"))

        self._act("like")

        notification = Notification.objects.get()
        self.assertEqual(
            (notification.recipient, notification.notification_type, notification.message),
            (self.owner, "like", "fan liked 'Bloom'"),
        )
        self.assertEqual(DomainEvent.objects.get().type, "media.liked")

    @override_settings(ALLOW_ANONYMOUS_ACTIONS=["like", "dislike"])
    def test_an_anonymous_like_or_a_dislike_records_no_event(self):
        self._act("like")
        self.client.force_login(_user("critic"))
        self._act("dislike")

        self.assertFalse(DomainEvent.objects.exists())
        self.assertFalse(Notification.objects.exists())


class MediaAddedToPlaylistTest(TestCase):
    def setUp(self):
        self.owner = _user("playlist_owner")
        self.curator = _user("curator")
        self.media = create_media(self.owner, title="Reef", friendly_token="reef1")
        self.playlist = Playlist.objects.create(user=self.curator, title="Oceans")
        self.client = run_on_commit(self, Client())
        self.client.force_login(self.curator)

    def _add(self):
        return self.client.put(
            f"/api/v1/playlists/{self.playlist.friendly_token}",
            data=json.dumps({"type": "add", "media_friendly_token": self.media.friendly_token}),
            content_type="application/json",
        )

    def test_adding_media_to_a_playlist_notifies_the_owner(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self._add()

        self.assertEqual(response.status_code, 201)
        notification = Notification.objects.get()
        self.assertEqual(
            (notification.recipient, notification.notification_type, notification.message),
            (self.owner, "added_to_playlist", "curator added 'Reef' to playlist 'Oceans'"),
        )
        self.assertEqual(
            notification.source_key, f"playlist_media:{PlaylistMedia.objects.get(playlist=self.playlist).pk}"
        )

    def test_adding_media_already_in_the_playlist_adds_no_row_and_no_event(self):
        # The film is first, so the next position (2) is not its own. Earlier releases could store it twice.
        for rows in (1, 2):
            with self.subTest(rows=rows):
                PlaylistMedia.objects.all().delete()
                for ordering in range(1, rows + 1):
                    PlaylistMedia.objects.create(playlist=self.playlist, media=self.media, ordering=ordering)

                with self.captureOnCommitCallbacks(execute=True):
                    response = self._add()

                self.assertEqual(response.status_code, 201)
                self.assertEqual(PlaylistMedia.objects.filter(playlist=self.playlist, media=self.media).count(), rows)
                self.assertFalse(DomainEvent.objects.exists())
                self.assertFalse(Notification.objects.exists())

    def test_a_playlist_deleted_before_the_handler_runs_completes_quietly(self):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            self._add()
        self.playlist.delete()

        for callback in callbacks:
            with self.captureOnCommitCallbacks(execute=True):
                callback()

        self.assertFalse(Notification.objects.exists())
        self.assertEqual(EventHandlerRun.objects.get().status, HandlerRunStatus.SUCCEEDED)
