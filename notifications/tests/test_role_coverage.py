"""Who receives each notification type and who sees its settings row, checked for every role combination.

The expected table below comes from the requirements, not from the code under test:

- #1019, "Notification types after migration" and "Staff recipients": the Recipient of every type, and Staff as
  users with ``is_manager`` or ``is_editor``. ``follow`` and ``new_media`` stay in the registry with no producer
  until the follow API exists (#863, still open).
- #1149: ``media_uploaded``, ``media_reported`` and ``user_registered`` go to Staff.
- PR #995: ``impact_moderation`` goes to Moderators, "any active superuser, manager, editor or curator". Every other
  Community Impact type goes to the film's owner or the entry's contributor, and any signed-in user can be either.
- ``GLOSSARY.md``: Staff are users with the manager or editor role; curators and superusers without one of those
  roles are not Staff.
- Anyone may upload (``files.methods.can_upload_media`` only rate-limits) and comment, so any user can be an Owner
  or a mentioned user.
- Replying to a comment is not a feature: no screen posts a comment with a parent, so through the site nobody
  receives ``reply``.

Five role flags give 32 combinations, each checked as an active and as an inactive user.
"""

import ast
import itertools
from collections import namedtuple
from dataclasses import replace
from pathlib import Path
from unittest import expectedFailure
from unittest.mock import patch

from django.conf import settings
from django.db import transaction
from django.test import TestCase

from events.service import emit
from files.methods import can_manage_film_impact
from files.models import CommunityImpact
from files.tests.helpers import create_test_media, create_test_user
from notifications import catalog, community_impact
from notifications.event_handlers import staff_members
from notifications.models import Notification, NotificationPreference
from notifications.registry import DELIVERY_CHANNELS, EMAIL, IN_APP, Rendered, all_specs, get_spec
from notifications.services import Outcome, notify, notify_many

PREFERENCES_URL = "/api/v2/notifications/preferences/"

ROLE_FLAGS = ("advancedUser", "is_editor", "is_manager", "is_curator", "is_superuser")
Roles = namedtuple("Roles", [*ROLE_FLAGS, "is_active"])

ROLE_COMBINATIONS = [Roles(*flags, is_active=True) for flags in itertools.product((False, True), repeat=5)]
INACTIVE_COMBINATIONS = [roles._replace(is_active=False) for roles in ROLE_COMBINATIONS]


def anyone(roles):
    return roles.is_active


def staff(roles):
    """GLOSSARY.md "Staff" and #1019 "Staff recipients"."""
    return roles.is_active and (roles.is_manager or roles.is_editor)


def moderators(roles):
    """PR #995: "Any active superuser, manager, editor or curator"."""
    return roles.is_active and (roles.is_superuser or roles.is_manager or roles.is_editor or roles.is_curator)


def nobody(roles):
    return False


# Who can receive each type. Owner, contributor and "the user" types reach any active user, because any user can
# upload, comment and add community impact. What an inactive user receives through those types is not specified, so
# only the role-filtered types are checked for inactive users.
RECIPIENTS = {
    "comment": anyone,
    "reply": nobody,
    "mention": anyone,
    "like": anyone,
    "added_to_playlist": anyone,
    "follow": nobody,
    "new_media": nobody,
    "media_uploaded": staff,
    "upload_received": anyone,
    "media_published": anyone,
    "visibility_changed": anyone,
    "media_reported": staff,
    "subtitle_generated": anyone,
    "role_upgraded": anyone,
    "user_registered": staff,
    "impact_moderation": moderators,
    "impact_on_film": anyone,
    "impact_film_change": anyone,
    "impact_reviewed": anyone,
    "impact_removed": anyone,
    "impact_thanked": anyone,
}

# #1019: follow and new_media return once the follow API exists. Nothing else is without a producer.
TYPES_WITHOUT_A_PRODUCER = {"follow", "new_media"}

ROLE_FILTERED_TYPES = {key for key, rule in RECIPIENTS.items() if rule in (staff, moderators)}


def _admin_layout(roles):
    return roles.is_superuser or roles.is_manager or roles.is_editor


# Cells where the settings page and delivery disagree and the requirements contradict each other, so a lead has to
# decide. ``test_a_row_is_shown_exactly_when_the_user_can_receive_the_type`` checks every other cell, and
# ``test_the_rows_awaiting_a_decision_match_delivery`` checks these and is an expected failure until the decision.
#
# - impact_moderation: PR #995 says it "has no row. Moderators always receive it in the app." #1150 says a type that
#   cannot be disabled shows "as always on", which media_uploaded and media_reported do.
# - impact_on_film, impact_film_change, impact_removed: PR #995 hides them from the "admin layout" (superusers and
#   managers; the code adds editors), although those users can own a film or add an entry and so receive them.
AWAITING_DECISION = {
    "impact_moderation": moderators,
    "impact_on_film": _admin_layout,
    "impact_film_change": _admin_layout,
    "impact_removed": _admin_layout,
}


def _label(roles):
    flags = [flag for flag in ROLE_FLAGS if getattr(roles, flag)] or ["member"]
    return "+".join(flags) + ("" if roles.is_active else " (inactive)")


def _create_user(roles=None, prefix="user", username=None):
    """A user with these roles. The tests log in with force_login, so the password stays unusable and unhashed:
    hashing one for each of the 40-odd users in every test class adds about 15 seconds per class."""
    fields = roles._asdict() if roles else {}
    if username is None:
        name = "_".join(flag for flag in ROLE_FLAGS if getattr(roles, flag)) or "member"
        username = f"{prefix}_{name}_{'on' if roles.is_active else 'off'}"[:150]
    return create_test_user(username=username, email=f"{username}@example.com", password=None, **fields)


def _stub_render(*, recipient, actor, target, context):
    return Rendered(message="stub", action_url=f"/stub/{recipient.pk}", email_subject="stub", email_body="stub")


def _with_stub_render(spec):
    return replace(spec, render=_stub_render)


class RoleCoverageTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.users = {roles: _create_user(roles) for roles in ROLE_COMBINATIONS + INACTIVE_COMBINATIONS}
        cls.outsider = _create_user(username="outsider")
        cls.owner = _create_user(username="film_owner")

    def setUp(self):
        deliver = patch("notifications.channels.EmailChannel.deliver")
        self.deliver = deliver.start()
        self.addCleanup(deliver.stop)

    def rows(self, user):
        """The type keys on ``user``'s settings page, with the category each appears in."""
        self.client.force_login(user)
        response = self.client.get(PREFERENCES_URL)
        self.assertEqual(response.status_code, 200)
        return [
            (item["key"], category["key"]) for category in response.json()["categories"] for item in category["types"]
        ]


class SettingsRowTests(RoleCoverageTestCase):
    """I1 and I2: the settings page lists a type exactly when the user can receive it."""

    def test_every_type_is_in_the_expected_table(self):
        self.assertEqual(set(RECIPIENTS), {spec.key for spec in all_specs()})

    def test_each_row_appears_once_in_its_category(self):
        for roles in ROLE_COMBINATIONS:
            with self.subTest(_label(roles)):
                rows = self.rows(self.users[roles])

                keys = [key for key, _ in rows]
                self.assertEqual(len(keys), len(set(keys)))
                for key, category in rows:
                    self.assertEqual(category, get_spec(key).category)

    def disagreements(self, awaiting_decision):
        """``{type: {role combination, ...}}`` where the page shows a row the user cannot receive, or the reverse.

        ``awaiting_decision`` picks the cells in ``AWAITING_DECISION`` (True) or every other cell (False).
        """

        found = {}
        for roles in ROLE_COMBINATIONS:
            shown = {key for key, _ in self.rows(self.users[roles])}
            for key, receives in RECIPIENTS.items():
                pending = key in AWAITING_DECISION and AWAITING_DECISION[key](roles)
                if pending == awaiting_decision and (key in shown) != receives(roles):
                    found.setdefault(key, set()).add(_label(roles))
        return found

    def test_a_row_is_shown_exactly_when_the_user_can_receive_the_type(self):
        """I1, for every active role combination and every type."""
        self.maxDiff = None

        self.assertEqual(self.disagreements(awaiting_decision=False), {})

    @expectedFailure
    def test_the_rows_awaiting_a_decision_match_delivery(self):
        """I1 for the cells in ``AWAITING_DECISION``. Remove the marker once the lead decides and the code follows."""
        self.assertEqual(self.disagreements(awaiting_decision=True), {})

    def test_an_inactive_user_has_no_settings_page(self):
        """I1 for inactive users: they cannot sign in, so no row reaches them."""
        for roles in INACTIVE_COMBINATIONS:
            with self.subTest(_label(roles)):
                self.client.force_login(self.users[roles])

                self.assertIn(self.client.get(PREFERENCES_URL).status_code, (401, 403))

    def test_a_type_nothing_sends_has_no_row(self):
        """I2: no role sees a row for a type that no code in the repository produces."""
        produced = _produced_types()
        self.assertEqual({spec.key for spec in all_specs()} - produced, TYPES_WITHOUT_A_PRODUCER)
        for roles in ROLE_COMBINATIONS:
            with self.subTest(_label(roles)):
                shown = {key for key, _ in self.rows(self.users[roles])}

                self.assertEqual(shown & TYPES_WITHOUT_A_PRODUCER, set())

    def test_a_hidden_row_cannot_be_changed(self):
        for roles in ROLE_COMBINATIONS:
            self.client.force_login(self.users[roles])
            shown = {key for key, _ in self.rows(self.users[roles])}
            for key in sorted(RECIPIENTS.keys() - shown):
                with self.subTest(_label(roles), type=key):
                    response = self.client.patch(
                        PREFERENCES_URL, data={"channels_by_type": {key: []}}, content_type="application/json"
                    )

                    self.assertEqual(response.status_code, 400)
        self.assertFalse(NotificationPreference.objects.exclude(channels_by_type={}).exists())


class RecipientQueryTests(RoleCoverageTestCase):
    """I3: the recipient rules that run in production agree with the expected table."""

    def received(self, notification_type):
        return set(
            Notification.objects.filter(notification_type=notification_type).values_list("recipient_id", flat=True)
        )

    def expected(self, notification_type):
        rule = RECIPIENTS[notification_type]
        return {user.pk for roles, user in self.users.items() if rule(roles)}

    def run_event(self, event_type, actor, payload):
        with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
            emit(event_type, actor=actor, payload=payload)

    def test_an_upload_reaches_staff(self):
        media = create_test_media(self.owner, friendly_token="upload1")

        self.run_event("media.uploaded", self.owner, {"media_id": media.pk, "owner_id": self.owner.pk})

        self.assertEqual(self.received("media_uploaded"), self.expected("media_uploaded"))
        self.assertEqual(self.received("upload_received"), {self.owner.pk})

    def test_a_report_reaches_staff(self):
        media = create_test_media(self.owner, friendly_token="report1")

        self.run_event("media.reported", self.outsider, {"media_id": media.pk, "media_action_id": 1, "reason": "x"})

        self.assertEqual(self.received("media_reported"), self.expected("media_reported"))

    def test_a_signup_reaches_staff(self):
        self.run_event("user.registered", self.outsider, {"user_id": self.outsider.pk})

        self.assertEqual(self.received("user_registered"), self.expected("user_registered"))

    def test_an_impact_waiting_for_review_reaches_moderators(self):
        media = create_test_media(self.owner, friendly_token="impact1")
        impact = CommunityImpact.objects.create(
            media=media,
            user=self.outsider,
            category=CommunityImpact.ARTICLE,
            status=CommunityImpact.WAITING_APPROVAL,
            title="Review",
            year=2025,
            creator="Writer",
        )

        self.run_event("community_impact.submitted", self.outsider, {"impact_id": impact.pk, "resubmitted": False})

        self.assertEqual(self.received("impact_moderation"), self.expected("impact_moderation"))

    def test_the_recipient_queries_select_the_expected_roles(self):
        """The queries themselves, so a role-filtered type added later is covered by its query."""
        cases = [
            ("staff_members()", set(staff_members().values_list("pk", flat=True)), staff),
            (
                "community impact moderators",
                set(community_impact._moderators().values_list("pk", flat=True)),
                moderators,
            ),
        ]
        for name, selected, rule in cases:
            with self.subTest(name):
                expected = {user.pk for roles, user in self.users.items() if rule(roles)}
                self.assertEqual(selected & {user.pk for user in self.users.values()}, expected)

    def test_notify_has_no_role_filter_for_types_sent_to_one_person(self):
        """Owner, contributor and "the user" types reach the person whatever their roles."""
        person_types = sorted(RECIPIENTS.keys() - ROLE_FILTERED_TYPES - TYPES_WITHOUT_A_PRODUCER)
        for key in person_types:
            spec = _with_stub_render(get_spec(key))
            with patch("notifications.services.get_spec", return_value=spec):
                for roles in ROLE_COMBINATIONS:
                    with self.subTest(key, roles=_label(roles)):
                        result = notify(key, self.users[roles], actor=None, target=None, source_key=f"role:{key}")

                        self.assertEqual(result.outcome, Outcome.CREATED)


class ChannelResolutionTests(RoleCoverageTestCase):
    """I4 and I5: what any stored preference resolves to, and what an empty result sends."""

    # Stored entries for one type that are a list, a string, an object or null.
    GARBAGE = [
        None,
        [],
        [IN_APP],
        [EMAIL],
        [IN_APP, EMAIL],
        [EMAIL, IN_APP, EMAIL],
        ["push"],
        ["sms", IN_APP],
        [""],
        [None],
        [[EMAIL]],
        "",
        "off",
        EMAIL,
        "in_app,email",
        {},
        {EMAIL: True},
    ]
    # Stored entries that JSON allows but that are not a collection. Django admin edits channels_by_type as raw JSON.
    NOT_A_COLLECTION = [0, 1, True, False, 2.5]
    # Whole stored values of channels_by_type, not just one type's entry.
    OBJECT_ROWS = [{}, {"__all__": []}]
    NOT_AN_OBJECT_ROWS = [[], "off", 0]

    def locked_specs(self):
        return [spec for spec in all_specs() if not spec.user_can_disable]

    def store(self, user, channels_by_type):
        NotificationPreference.objects.update_or_create(user=user, defaults={"channels_by_type": channels_by_type})

    def notify_with_stub(self, spec, recipient, source_key):
        self.deliver.reset_mock()
        with patch("notifications.services.get_spec", return_value=_with_stub_render(spec)):
            return notify(spec.key, recipient, actor=None, target=None, source_key=source_key)

    def assert_delivers_defaults(self, stored_rows):
        recipient = self.users[ROLE_COMBINATIONS[0]]
        for index, channels_by_type in enumerate(stored_rows):
            self.store(recipient, channels_by_type)
            for spec in self.locked_specs():
                with self.subTest(spec.key, stored=channels_by_type):
                    result = self.notify_with_stub(spec, recipient, f"locked:{spec.key}:{index}")

                    self.assertEqual(result.outcome, Outcome.CREATED)
                    self.assertEqual(result.notification.in_app, IN_APP in spec.default_channels)
                    self.assertEqual(self.deliver.called, EMAIL in spec.default_channels)

    def test_a_locked_type_resolves_to_its_defaults_whatever_was_stored(self):
        """I4, at the resolver."""
        for spec in self.locked_specs():
            for override in self.GARBAGE + self.NOT_A_COLLECTION:
                with self.subTest(spec.key, override=override):
                    self.assertEqual(spec.resolve_channels(override), spec.default_channels)

    def test_a_locked_type_delivers_its_defaults_whatever_was_stored(self):
        """I4, end to end: the row and the email, for every stored entry."""
        stored_rows = [
            {spec.key: override for spec in self.locked_specs()} for override in self.GARBAGE + self.NOT_A_COLLECTION
        ]

        self.assert_delivers_defaults(stored_rows + self.OBJECT_ROWS)

    @expectedFailure
    def test_a_locked_type_delivers_its_defaults_when_the_stored_row_is_not_an_object(self):
        """I4 for a channels_by_type that is not an object: today notify() raises AttributeError."""
        self.assert_delivers_defaults(self.NOT_AN_OBJECT_ROWS)

    @expectedFailure
    def test_one_bad_stored_row_does_not_stop_staff_from_getting_an_upload_notice(self):
        """I4 across a fan-out: today one Staff member's bad row raises for the whole batch, so no Staff hear."""
        staff_users = [user for roles, user in self.users.items() if staff(roles)]
        self.store(staff_users[0], [])
        spec = get_spec("media_uploaded")

        with patch("notifications.services.get_spec", return_value=_with_stub_render(spec)):
            created = notify_many(spec.key, staff_users, actor=None, target=None, source_key="fanout")

        self.assertEqual(len(created), len(staff_users))

    def test_a_resolved_channel_is_always_a_delivery_channel(self):
        """I5, at the resolver: every type and every stored entry that is a collection or null."""
        for spec in all_specs():
            for override in self.GARBAGE:
                with self.subTest(spec.key, override=override):
                    resolved = spec.resolve_channels(override)

                    self.assertLessEqual(set(resolved), set(DELIVERY_CHANNELS))
                    self.assertEqual(len(resolved), len(set(resolved)))

    @expectedFailure
    def test_a_stored_entry_that_is_not_a_collection_still_resolves(self):
        """I5 for numbers and booleans: today resolve_channels() raises TypeError for a type the user can disable."""
        for spec in all_specs():
            for override in self.NOT_A_COLLECTION:
                with self.subTest(spec.key, override=override):
                    self.assertLessEqual(set(spec.resolve_channels(override)), set(DELIVERY_CHANNELS))

    def test_an_empty_result_sends_nothing_on_any_channel(self):
        """I5, end to end: off, or only channels that cannot reach the person, stores no row and sends no email."""
        member = self.users[ROLE_COMBINATIONS[0]]
        no_address = create_test_user(username="no_address", email="")
        cases = [
            ("turned off", member, []),
            ("only an unknown channel", member, ["push"]),
            ("email only, without an address", no_address, [EMAIL]),
        ]
        for spec in all_specs():
            if not spec.user_can_disable:
                continue
            for name, recipient, stored in cases:
                with self.subTest(spec.key, case=name):
                    self.store(recipient, {spec.key: stored})

                    result = self.notify_with_stub(spec, recipient, f"off:{spec.key}")

                    self.assertEqual(result.outcome, Outcome.OFF)
                    self.assertFalse(
                        Notification.objects.filter(recipient=recipient, notification_type=spec.key).exists()
                    )
                    self.deliver.assert_not_called()


class RoleTermTests(RoleCoverageTestCase):
    """I6: every place that means one role term selects the same users, and matches GLOSSARY.md."""

    def test_staff_is_defined_once(self):
        selected = set(staff_members().values_list("pk", flat=True))
        staff_types = [spec for spec in all_specs() if RECIPIENTS[spec.key] is staff]
        self.assertEqual({spec.category for spec in staff_types}, {catalog.STAFF})
        for roles, user in self.users.items():
            with self.subTest(_label(roles)):
                self.assertEqual(user.pk in selected, staff(roles))
                for spec in staff_types:
                    self.assertEqual(spec.is_shown_to(user), staff(roles), spec.key)

    def test_moderator_is_defined_once(self):
        """The impact review notice goes to the same people who may open the review page."""
        selected = set(community_impact._moderators().values_list("pk", flat=True))
        for roles, user in self.users.items():
            with self.subTest(_label(roles)):
                self.assertEqual(user.pk in selected, moderators(roles))
                if roles.is_active:
                    self.assertEqual(can_manage_film_impact(user), moderators(roles))

    def test_the_glossary_defines_staff_as_the_table_does(self):
        glossary = (Path(settings.BASE_DIR) / "GLOSSARY.md").read_text()

        self.assertIn(
            "**Staff**:\nUsers who hold the manager or editor role. "
            "Curators and superusers without one of those roles are not Staff.",
            glossary,
        )


# The functions that create notifications, and how the comment handler names the types it tries.
_PRODUCER_CALLS = {"notify", "notify_many", "_notify", "_notify_owner"}
_SKIPPED_DIRS = {"migrations", "tests"}


def _first_party_python():
    """Every module of the project's own Python packages, without tests and migrations."""

    root = Path(settings.BASE_DIR)
    for package in sorted(path for path in root.iterdir() if (path / "__init__.py").is_file()):
        for path in package.rglob("*.py"):
            if not _SKIPPED_DIRS & set(path.relative_to(root).parts):
                yield path


def _produced_types() -> set[str]:
    """Every registry key passed as the first argument to a function that creates notifications.

    The comment handler picks among ``mention``, ``reply`` and ``comment`` with ``types.append(...)``.
    """

    keys = {spec.key for spec in all_specs()}
    produced = set()
    for path in _first_party_python():
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            first = node.args[0]
            if not (isinstance(first, ast.Constant) and first.value in keys):
                continue
            if name in _PRODUCER_CALLS or (name == "append" and path.name == "event_handlers.py"):
                produced.add(first.value)
    return produced
