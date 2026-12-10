"""The notification type registry: one ``NotificationSpec`` per type.

Add a type with one ``define()`` call in ``notifications/catalog.py``, its ``render`` function and its line in
``notifications/event_handlers.py``. ``NotificationType`` choices and the preference defaults come from here,
so a new type needs no migration of the preference table.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta

from django.core.exceptions import ImproperlyConfigured

IN_APP = "in_app"
EMAIL = "email"
# Push is the third Delivery channel and ships in a follow-up issue (#1151).
DELIVERY_CHANNELS = (IN_APP, EMAIL)
# The settings page names each Delivery channel with these labels, in DELIVERY_CHANNELS order.
DELIVERY_CHANNEL_LABELS = {IN_APP: "App", EMAIL: "Email"}

THROTTLE_WINDOW = timedelta(minutes=5)
TYPE_KEY_MAX_LENGTH = 20  # Notification.notification_type


@dataclass(frozen=True)
class Rendered:
    """What one Recipient sees for one notification, in every Delivery channel."""

    message: str
    action_url: str = ""
    metadata: dict = field(default_factory=dict)
    email_subject: str = ""
    email_body: str = ""


@dataclass(frozen=True)
class NotificationCategory:
    """A settings page group. Categories appear in the order they are defined."""

    key: str
    label: str


@dataclass(frozen=True)
class NotificationSpec:
    key: str
    label: str
    category: str
    default_channels: tuple[str, ...]
    # render(*, recipient, actor, target, context) -> Rendered
    render: Callable[..., Rendered]
    # False sends every default channel whatever the stored preference says, so the user cannot change the type.
    user_can_disable: bool = True
    # No second notification with the same Recipient, Actor, type and target inside this window. None turns it off.
    throttle_window: timedelta | None = THROTTLE_WINDOW
    # A Confirmation is the one notification an Actor gets about their own change.
    is_confirmation: bool = False
    # The settings page shows the description under the label, and a group as a subheading inside the category.
    description: str = ""
    group: str = ""
    # shown_to(user) -> bool: whether the settings page lists the type for this user. None lists it for everyone.
    # Hiding the row changes nothing else: the user still gets the type, with their stored choice or the default.
    shown_to: Callable[..., bool] | None = None

    def is_shown_to(self, user) -> bool:
        return self.shown_to is None or self.shown_to(user)

    def resolve_channels(self, override) -> tuple[str, ...]:
        """The Delivery channels for this type, given the user's stored override or ``None``.

        An empty result means off. Each channel is chosen on its own, so email can go out without in-app.
        A type the user cannot disable ignores the override and keeps its default channels.
        """

        if not self.user_can_disable:
            override = None
        chosen = self.default_channels if override is None else override
        return tuple(channel for channel in DELIVERY_CHANNELS if channel in chosen)


_categories: dict[str, NotificationCategory] = {}
_specs: dict[str, NotificationSpec] = {}


def define_category(category: NotificationCategory) -> NotificationCategory:
    if category.key in _categories:
        raise ImproperlyConfigured(f"Notification category {category.key!r} is already defined")
    _categories[category.key] = category
    return category


def define(spec: NotificationSpec) -> NotificationSpec:
    if spec.key in _specs:
        raise ImproperlyConfigured(f"Notification type {spec.key!r} is already defined")
    if len(spec.key) > TYPE_KEY_MAX_LENGTH:
        raise ImproperlyConfigured(f"Notification type {spec.key!r} is longer than {TYPE_KEY_MAX_LENGTH} characters")
    if spec.category not in _categories:
        raise ImproperlyConfigured(f"Notification type {spec.key!r} names unknown category {spec.category!r}")
    unknown = set(spec.default_channels) - set(DELIVERY_CHANNELS)
    if unknown:
        raise ImproperlyConfigured(f"Notification type {spec.key!r} names unknown channels {sorted(unknown)}")
    if not spec.user_can_disable and not spec.default_channels:
        raise ImproperlyConfigured(f"Notification type {spec.key!r} cannot be disabled, so it needs a default")
    _specs[spec.key] = spec
    return spec


def get_spec(key: str) -> NotificationSpec:
    try:
        return _specs[key]
    except KeyError:
        raise LookupError(f"Unknown notification type {key!r}") from None


def all_specs() -> list[NotificationSpec]:
    return list(_specs.values())


def all_categories() -> list[NotificationCategory]:
    return list(_categories.values())
