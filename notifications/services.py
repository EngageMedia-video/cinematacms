import logging
from datetime import timedelta

from django.utils import timezone

from .models import (
    Notification,
    NotificationChannel,
    NotificationPreference,
    NotificationType,
)

logger = logging.getLogger(__name__)

IMPACT_NOTIFICATION_TYPES = frozenset(
    {
        NotificationType.IMPACT_MODERATION,
        NotificationType.IMPACT_ON_FILM,
        NotificationType.IMPACT_FILM_CHANGE,
        NotificationType.IMPACT_REVIEWED,
        NotificationType.IMPACT_REMOVED,
        NotificationType.IMPACT_THANKED,
    }
)


class ImpactEvent:
    """What happened to a community impact entry, stored in each card's metadata."""

    SUBMITTED = "submitted"
    RESUBMITTED = "resubmitted"
    APPROVED = "approved"
    APPROVED_WITH_EDITS = "approved_with_edits"
    REJECTED = "rejected"
    EDITED = "edited"
    REMOVED = "removed"
    THANKED = "thanked"


class ImpactSender:
    """Who a community impact card shows as its sender.

    Moderation results come from Cinemata, so the card hides which moderator acted.
    """

    CINEMATA = "cinemata"
    ACTOR = "actor"


class NotificationService:
    """Business logic layer for creating and routing notifications.

    Every notification passes through _create_notification() which applies:
    self-notification guard → duplicate check → preference check →
    create record → route to delivery channel.
    """

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @classmethod
    def get_or_create_preferences(cls, user):
        prefs, _ = NotificationPreference.objects.get_or_create(
            user=user,
            defaults={
                "on_comment": (
                    NotificationChannel.EMAIL
                    if getattr(user, "notification_on_comments", True)
                    else NotificationChannel.NONE
                ),
            },
        )
        return prefs

    @classmethod
    def _get_channel(cls, recipient, notification_type):
        prefs = cls.get_or_create_preferences(recipient)
        return prefs.get_channel_for_type(notification_type)

    @classmethod
    def _is_duplicate(cls, recipient, actor, notification_type, action_url):
        cutoff = timezone.now() - timedelta(minutes=5)
        return Notification.objects.filter(
            recipient=recipient,
            actor=actor,
            notification_type=notification_type,
            action_url=action_url,
            created_at__gte=cutoff,
        ).exists()

    @classmethod
    def _is_duplicate_impact_event(cls, recipient, actor, notification_type, metadata):
        """Whether the same person already holds this unread card about the same impact event.

        Once read, the card no longer counts, so an event that happens again is news again.
        """
        cutoff = timezone.now() - timedelta(minutes=5)
        return Notification.objects.filter(
            recipient=recipient,
            actor=actor,
            notification_type=notification_type,
            is_read=False,
            metadata__impact_uid=metadata.get("impact_uid"),
            metadata__event=metadata.get("event"),
            created_at__gte=cutoff,
        ).exists()

    @classmethod
    def _create_notification(cls, recipient, actor, notification_type, message, action_url, metadata):
        # 1. Self-notification guard
        if actor and recipient == actor:
            return None

        # 2. Permission validation — actor must be authenticated (not anonymous)
        if actor and getattr(actor, "is_anonymous", False):
            return None

        # 3. Duplicate check (5-minute window).
        # Mentions are exempt: action_url is the same for every comment on a
        # film, so the window would swallow a second mention of the same person
        # in a different comment. on_mention() keys on the comment instead.
        # Community impact cards key on the impact and the event instead, because
        # several impacts share a film's link.
        if notification_type in IMPACT_NOTIFICATION_TYPES:
            if actor and cls._is_duplicate_impact_event(recipient, actor, notification_type, metadata):
                return None
        elif (
            actor
            and notification_type != NotificationType.MENTION
            and cls._is_duplicate(recipient, actor, notification_type, action_url)
        ):
            return None

        # 4. Channel preference check
        channel = cls._get_channel(recipient, notification_type)
        if channel == NotificationChannel.NONE:
            return None

        # 5. Create notification record
        notification = Notification.objects.create(
            recipient=recipient,
            actor=actor,
            notification_type=notification_type,
            message=message,
            action_url=action_url,
            metadata=metadata,
        )

        # 6. Route to email. The delivery module publishes only after commit.
        if channel == NotificationChannel.EMAIL:
            from django.db import transaction as db_transaction

            from .tasks import send_notification_email

            notification_id = notification.id
            db_transaction.on_commit(lambda: send_notification_email.delay(notification_id))

        return notification

    # ------------------------------------------------------------------
    # Public event handlers
    # ------------------------------------------------------------------

    @classmethod
    def on_comment(cls, actor, media, comment, mentioned_users=None):
        """Notify media owner about comment activity (top-level or reply).

        Skips if recipient was already notified (overlap prevention via
        mentioned_users — which may include reply recipients or mentioned users).
        """
        recipient = media.user
        if mentioned_users and recipient in mentioned_users:
            return None

        return cls._create_notification(
            recipient=recipient,
            actor=actor,
            notification_type=NotificationType.COMMENT,
            message=f"{actor.username} commented on '{media.title}'",
            action_url=f"/view?m={media.friendly_token}",
            metadata={
                "media_id": media.id,
                "friendly_token": media.friendly_token,
                "comment_id": comment.id,
            },
        )

    @classmethod
    def on_reply(cls, actor, media, comment, parent_comment, mentioned_users=None):
        recipient = parent_comment.user
        if mentioned_users and recipient in mentioned_users:
            return None
        return cls._create_notification(
            recipient=parent_comment.user,
            actor=actor,
            notification_type=NotificationType.REPLY,
            message=f"{actor.username} replied to your comment on '{media.title}'",
            action_url=f"/view?m={media.friendly_token}",
            metadata={
                "media_id": media.id,
                "friendly_token": media.friendly_token,
                "comment_id": comment.id,
                "parent_comment_id": parent_comment.id,
            },
        )

    @classmethod
    def on_like(cls, actor, media):
        return cls._create_notification(
            recipient=media.user,
            actor=actor,
            notification_type=NotificationType.LIKE,
            message=f"{actor.username} liked '{media.title}'",
            action_url=f"/view?m={media.friendly_token}",
            metadata={
                "media_id": media.id,
                "friendly_token": media.friendly_token,
            },
        )

    @staticmethod
    def _unique_users(users):
        """The given users without repeats, in first-seen order.

        A comment that names the same person more than once — "@naufal @naufal"
        — is one mention as far as the recipient is concerned.
        """
        seen = set()
        unique = []
        for user in users:
            if user.pk in seen:
                continue
            seen.add(user.pk)
            unique.append(user)
        return unique

    @classmethod
    def _mention_message(cls, actor, media, recipient):
        """Mention text for one recipient, without leaking a title they cannot see."""
        from files.methods import can_user_view_media

        if can_user_view_media(recipient, media):
            return f"{actor.username} mentioned you in a comment on '{media.title}'"
        return f"{actor.username} mentioned you in a comment"

    @classmethod
    def _already_mentioned_in_comment(cls, recipient, comment):
        """Whether ``recipient`` already holds a mention notification for ``comment``.

        Keyed on the comment rather than on a time window, so editing a comment
        never re-notifies someone for a mention they were already told about.
        """
        return Notification.objects.filter(
            recipient=recipient,
            notification_type=NotificationType.MENTION,
            metadata__comment_id=comment.id,
        ).exists()

    @classmethod
    def on_mention(cls, actor, media, comment, mentioned_users):
        """Creates mention notifications. Returns set of notified users
        (used by on_comment for overlap prevention)."""
        notified = set()
        for user in cls._unique_users(mentioned_users):
            # A repeat mention of the same person in the same comment — an edit
            # that keeps the handle — must not produce a second notification.
            # They still count as notified so the owner notification stays deduped.
            if cls._already_mentioned_in_comment(user, comment):
                notified.add(user)
                continue

            result = cls._create_notification(
                recipient=user,
                actor=actor,
                notification_type=NotificationType.MENTION,
                message=cls._mention_message(actor, media, user),
                action_url=f"/view?m={media.friendly_token}",
                metadata={
                    "media_id": media.id,
                    "friendly_token": media.friendly_token,
                    "comment_id": comment.id,
                },
            )
            if result:
                notified.add(user)
        return notified

    @classmethod
    def on_added_to_playlist(cls, actor, media, playlist):
        return cls._create_notification(
            recipient=media.user,
            actor=actor,
            notification_type=NotificationType.ADDED_TO_PLAYLIST,
            message=f"{actor.username} added '{media.title}' to playlist '{playlist.title}'",
            action_url=f"/view?m={media.friendly_token}",
            metadata={
                "media_id": media.id,
                "friendly_token": media.friendly_token,
                "playlist_id": playlist.id,
                "playlist_title": playlist.title,
            },
        )

    # ------------------------------------------------------------------
    # Community impact
    # ------------------------------------------------------------------

    @staticmethod
    def _impact_names(impact):
        """The contributor's display name and the film's title, as the cards show them.

        A full name may hold 250 characters; cut it so every card fits the 500-character message.
        """
        contributor = (impact.user.name or impact.user.username)[:100]
        return contributor, impact.media.title

    @staticmethod
    def _impact_film_url(impact):
        return f"/view?m={impact.media.friendly_token}&tab=impact"

    @staticmethod
    def _impact_review_url(impact):
        from django.urls import reverse

        return reverse("manage_film_impact_review", args=[impact.uid])

    @staticmethod
    def _impact_metadata(impact, event, sender, emphasis):
        return {
            "event": event,
            "impact_uid": str(impact.uid),
            "impact_category": impact.category,
            "media_id": impact.media_id,
            "friendly_token": impact.media.friendly_token,
            "sender": sender,
            # Names the card shows in bold.
            "emphasis": [name for name in emphasis if name],
        }

    @staticmethod
    def _impact_moderators(exclude):
        """Everyone who reviews community impact, except ``exclude``."""
        from django.contrib.auth import get_user_model
        from django.db.models import Q

        return (
            get_user_model()
            .objects.filter(
                Q(is_superuser=True) | Q(is_manager=True) | Q(is_editor=True) | Q(is_curator=True),
                is_active=True,
            )
            .exclude(pk=exclude.pk)
        )

    @classmethod
    def _notify_impact_moderators(cls, actor, impact, message, action_url, metadata):
        for moderator in cls._impact_moderators(actor):
            cls._create_notification(
                recipient=moderator,
                actor=actor,
                notification_type=NotificationType.IMPACT_MODERATION,
                message=message,
                action_url=action_url,
                metadata=metadata,
            )

    @classmethod
    def _notify_impact_owner(cls, actor, impact, notification_type, message, metadata):
        """Tell the film's owner, unless they added the entry; they hear about it as its contributor."""
        if impact.media.user_id == impact.user_id:
            return None
        return cls._create_notification(
            recipient=impact.media.user,
            actor=actor,
            notification_type=notification_type,
            message=message,
            action_url=cls._impact_film_url(impact),
            metadata=metadata,
        )

    @classmethod
    def _notify_impact_contributor(cls, actor, impact, notification_type, message, metadata):
        return cls._create_notification(
            recipient=impact.user,
            actor=actor,
            notification_type=notification_type,
            message=message,
            action_url=cls._impact_film_url(impact),
            metadata=metadata,
        )

    @classmethod
    def resolve_impact_review(cls, impact_uid):
        """Mark moderators' "ready for your review" cards read once the entry no longer waits."""
        Notification.objects.filter(
            notification_type=NotificationType.IMPACT_MODERATION,
            metadata__impact_uid=str(impact_uid),
            metadata__event__in=[ImpactEvent.SUBMITTED, ImpactEvent.RESUBMITTED],
            is_read=False,
        ).update(is_read=True, read_at=timezone.now())

    @classmethod
    def on_impact_submitted(cls, actor, impact):
        """A new entry waits for review: every moderator hears about it."""
        contributor, film = cls._impact_names(impact)
        cls._notify_impact_moderators(
            actor,
            impact,
            message=f"{contributor} added a new impact story to {film}. It\u2019s ready for your review.",
            action_url=cls._impact_review_url(impact),
            metadata=cls._impact_metadata(impact, ImpactEvent.SUBMITTED, ImpactSender.ACTOR, [contributor, film]),
        )

    @classmethod
    def on_impact_resubmitted(cls, actor, impact, by_owner):
        """An edit sent an approved entry back to review: every moderator hears about it."""
        contributor, film = cls._impact_names(impact)
        if by_owner:
            message = (
                f"An impact story on {film} has been edited by the owner of the film. It\u2019s ready for your review."
            )
            emphasis = [film]
        else:
            message = f"{contributor} edited their impact story on {film}. It\u2019s ready for your review."
            emphasis = [contributor, film]
        cls._notify_impact_moderators(
            actor,
            impact,
            message=message,
            action_url=cls._impact_review_url(impact),
            metadata=cls._impact_metadata(impact, ImpactEvent.RESUBMITTED, ImpactSender.ACTOR, emphasis),
        )

    @classmethod
    def on_impact_approved(cls, actor, impact, with_edits=False):
        """The entry is published: its contributor and the film's owner hear about it."""
        contributor, film = cls._impact_names(impact)
        event = ImpactEvent.APPROVED_WITH_EDITS if with_edits else ImpactEvent.APPROVED
        if with_edits:
            owner_message = (
                f"A new impact story from {contributor} has been approved with minor edits by a moderator. "
                f"It is now published on {film}."
            )
            contributor_message = f"Your impact story on {film} has been approved with minor edits by a moderator."
        else:
            owner_message = f"A new impact story from {contributor} has been approved and is now published on {film}."
            contributor_message = f"Your impact story on {film} has been approved by a moderator. It is now published."

        cls.resolve_impact_review(impact.uid)
        cls._notify_impact_owner(
            actor,
            impact,
            NotificationType.IMPACT_ON_FILM,
            owner_message,
            cls._impact_metadata(impact, event, ImpactSender.CINEMATA, [contributor, film]),
        )
        cls._notify_impact_contributor(
            actor,
            impact,
            NotificationType.IMPACT_REVIEWED,
            contributor_message,
            cls._impact_metadata(impact, event, ImpactSender.CINEMATA, [film]),
        )

    @classmethod
    def on_impact_rejected(cls, actor, impact):
        _, film = cls._impact_names(impact)
        cls.resolve_impact_review(impact.uid)
        cls._notify_impact_contributor(
            actor,
            impact,
            NotificationType.IMPACT_REVIEWED,
            f"Your impact story on {film} wasn\u2019t approved. Check the helper texts for guidance. "
            "Feel free to try again.",
            cls._impact_metadata(impact, ImpactEvent.REJECTED, ImpactSender.CINEMATA, [film]),
        )

    @classmethod
    def on_impact_edited(cls, actor, impact, by_owner):
        """A published entry was edited and stays published.

        A moderator's edit reaches the film's owner and the contributor. The film
        owner's edit reaches the moderators and the contributor, under the owner's
        name.
        """
        _, film = cls._impact_names(impact)
        if by_owner:
            cls._notify_impact_moderators(
                actor,
                impact,
                message=f"An impact story on {film} has been edited by the owner of the film.",
                action_url=cls._impact_film_url(impact),
                metadata=cls._impact_metadata(impact, ImpactEvent.EDITED, ImpactSender.ACTOR, [film]),
            )
            cls._notify_impact_contributor(
                actor,
                impact,
                NotificationType.IMPACT_REVIEWED,
                f"The owner of the film edited your impact story on {film}. "
                "It\u2019s still published on the film\u2019s page.",
                cls._impact_metadata(impact, ImpactEvent.EDITED, ImpactSender.ACTOR, [film]),
            )
            return

        metadata = cls._impact_metadata(impact, ImpactEvent.EDITED, ImpactSender.CINEMATA, [film])
        cls._notify_impact_owner(
            actor,
            impact,
            NotificationType.IMPACT_FILM_CHANGE,
            f"An impact story on {film} has been edited by a moderator. "
            "It\u2019s still published on your film\u2019s page.",
            metadata,
        )
        cls._notify_impact_contributor(
            actor,
            impact,
            NotificationType.IMPACT_REVIEWED,
            f"A moderator edited your impact story on {film}. It\u2019s still published on the film\u2019s page.",
            metadata,
        )

    @classmethod
    def on_impact_removed(cls, actor, impact):
        """A moderator deleted a published entry: its contributor and the film's owner hear about it."""
        contributor, film = cls._impact_names(impact)
        cls._notify_impact_owner(
            actor,
            impact,
            NotificationType.IMPACT_FILM_CHANGE,
            f"{contributor}\u2019s impact story on {film} was removed by a moderator. "
            "It\u2019s no longer visible on your film\u2019s page. Contact support if you have questions.",
            cls._impact_metadata(impact, ImpactEvent.REMOVED, ImpactSender.CINEMATA, [contributor, film]),
        )
        cls._notify_impact_contributor(
            actor,
            impact,
            NotificationType.IMPACT_REMOVED,
            f"Your impact story on {film} was removed by a moderator. Contact support if you have questions.",
            cls._impact_metadata(impact, ImpactEvent.REMOVED, ImpactSender.CINEMATA, [film]),
        )

    @classmethod
    def on_impact_thanked(cls, actor, impact):
        """The film's owner thanked the contributor for a published entry."""
        _, film = cls._impact_names(impact)
        owner = (actor.name or actor.username)[:100]
        cls._notify_impact_contributor(
            actor,
            impact,
            NotificationType.IMPACT_THANKED,
            f"{owner} appreciated your impact story on {film}. Thanks for your help!",
            cls._impact_metadata(impact, ImpactEvent.THANKED, ImpactSender.ACTOR, [owner, film]),
        )
