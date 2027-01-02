"""What the Screening Room does when something changes elsewhere in Cinemata."""

from events.registry import handles

from .models import FilmPermission


@handles("media.visibility_changed")
def end_approvals(event):
    """End the approvals given before the film's Visibility changed.

    Without this an approval would count again when the film returns to the Visibility it was approved
    at. An approval given after the change stays, so a second run for the same event changes nothing more.
    """
    FilmPermission.objects.filter(media_id=event.payload["media_id"], approved_at__lte=event.occurred_at).update(
        approved_visibility="", approved_by=None, approved_at=None
    )
