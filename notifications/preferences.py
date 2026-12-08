"""Resolve which Delivery channels a user chose for a notification type.

``notify()``, ``notify_many()`` and the email send-time re-check all resolve channels here.
"""

from .models import NotificationPreference
from .registry import all_categories, all_specs, get_spec


def initial_overrides(user) -> dict:
    """The overrides a user starts with before saving any preference.

    The account form's "Notify me about comments on my content" switch turns comment notifications off.
    """

    if getattr(user, "notification_on_comments", True):
        return {}
    return {"comment": []}


def get_or_create_preferences(user) -> NotificationPreference:
    preferences, _ = NotificationPreference.objects.get_or_create(
        user=user, defaults={"channels_by_type": initial_overrides(user)}
    )
    return preferences


def _resolve(user, stored_overrides, notification_type) -> tuple[str, ...]:
    overrides = initial_overrides(user) if stored_overrides is None else stored_overrides
    return get_spec(notification_type).resolve_channels(overrides.get(notification_type))


def channels_for(user, notification_type) -> tuple[str, ...]:
    """The channels ``user`` gets for ``notification_type``. An empty tuple means off."""

    stored = NotificationPreference.objects.filter(user=user).values_list("channels_by_type", flat=True).first()
    return _resolve(user, stored, notification_type)


def channels_by_user(users, notification_type) -> dict[int, tuple[str, ...]]:
    """``channels_for()`` for many users, with one query."""

    stored = dict(
        NotificationPreference.objects.filter(user__in=[user.pk for user in users]).values_list(
            "user_id", "channels_by_type"
        )
    )
    return {user.pk: _resolve(user, stored.get(user.pk), notification_type) for user in users}


def settings_categories(user) -> list:
    """The settings page groups that ``user`` sees, each with its types: ``[(category, [spec, ...]), ...]``."""

    groups = []
    for category in all_categories():
        specs = [spec for spec in all_specs() if spec.category == category.key and spec.is_shown_to(user)]
        if specs:
            groups.append((category, specs))
    return groups
