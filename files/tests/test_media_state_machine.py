"""Media Visibility, Listed, Published and the Domain event outbox under any order of changes (#1347).

A Hypothesis state machine drives ``files/media_operations.py``, the visibility scheduler and the
``events/`` outbox in arbitrary orders, next to a pure model of the documented rules. After every step
it checks that:

1. ``Media.objects.listed()`` holds exactly the Media the model calls Listed;
2. the stored Visibility, review, encoding status, Published record and visibility window match the
   model, so Listed never drifts from those columns and the window;
3. delivering, redelivering, losing, recovering and replaying outbox messages never notifies or
   emails the owner twice for one change.

``docs/technical/statecharts/media-visibility.md`` draws the same rules.

``HYPOTHESIS_PROFILE`` picks ``ci`` (the default: small and seeded, so every run is the same) or
``thorough``. ``HYPOTHESIS_SEED`` replaces the seed; a failure prints the seed that reproduces it.
"""

import dataclasses
import os
import random
import re
import sys
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import Any, NamedTuple, cast
from unittest.mock import patch

from django.core.management import call_command
from django.db import transaction
from django.db.models import FilteredRelation, Q
from django.test import TestCase
from django.utils import timezone
from hypothesis import HealthCheck, seed, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)

from email_delivery.models import EmailDeliveryReceipt, EmailKind
from events.models import DomainEvent, HandlerRunStatus
from events.tasks import dispatch_domain_event, recover_domain_events, run_domain_event_handler
from files import media_operations
from files.media_operations import REPORTS, SCHEDULE
from files.models import Media
from files.tasks import apply_visibility_schedules
from files.tests.helpers import create_test_media, create_test_user
from notifications import event_handlers
from notifications.models import Notification


def _profile(examples: int, steps: int) -> settings:
    # Kept local: settings.register_profile() is global, so another module could replace a profile of the same name.
    return settings(
        max_examples=examples,
        stateful_step_count=steps,
        deadline=None,
        database=None,
        print_blob=True,
        suppress_health_check=[HealthCheck.too_slow],
    )


PROFILES = {"ci": _profile(10, 20), "thorough": _profile(400, 60)}
PROFILE = os.environ.get("HYPOTHESIS_PROFILE", "ci")
CI_SEED = 7

VISIBILITIES = ("private", "public", "restricted", "unlisted")
ENCODING_STATUSES = ("pending", "running", "fail", "success")
AFTER_EXPIRY = (None, "private", "unlisted")
# The Actors of a change. None is the system.
ACTORS = ("owner", "staff", None)
MEDIA_COUNT = 2
EVENT_TYPES = ("media.published", "media.visibility_changed")
NOTIFICATION_TYPES = ("media_published", "visibility_changed")


def objects(model: Any) -> Any:
    """The model's default manager. Without django-stubs the type checker cannot see ``objects``."""
    return model.objects


def hours(count: int) -> timedelta:
    return timedelta(hours=count)


# ── The model: the documented rules, written without the code under test ──


class PublishedEvent(NamedTuple):
    media: int
    actor: str | None


class VisibilityEvent(NamedTuple):
    media: int
    old: str
    new: str
    reason: str
    published: bool
    actor: str | None


class StoredEvent(NamedTuple):
    event: PublishedEvent | VisibilityEvent
    dispatched: bool
    run: str | None


@dataclasses.dataclass
class Window:
    """A visibility window: private before ``start``, the chosen Visibility inside, ``after_expiry`` after."""

    start: datetime | None
    expires: datetime | None
    after_expiry: str | None
    chosen: str | None

    def visibility_at(self, now: datetime, current: str) -> str:
        if self.start is not None and now < self.start:
            return "private"
        if self.expires is not None and now >= self.expires:
            return self.after_expiry or "private"
        return self.chosen or current

    def ended(self, now: datetime) -> bool:
        return self.expires is not None and now >= self.expires


@dataclasses.dataclass
class MediaModel:
    state: str
    is_reviewed: bool
    encoding_status: str
    published: bool = False
    published_by: str | None = None
    window: Window | None = None

    @property
    def listed(self) -> bool:
        return self.state == "public" and self.is_reviewed and self.encoding_status == "success"


@dataclasses.dataclass
class EditModel:
    # Per Media, the Actor of the latest change that left it Listed.
    became_listed: dict[int, str | None] = dataclasses.field(default_factory=dict)
    # Per Media, (Visibility before the edit, latest Visibility, its Actor, its reason).
    visibility: dict[int, tuple[str, str, str | None, str]] = dataclasses.field(default_factory=dict)


class ListingModel:
    """ADR 0002: a change records Published the first time the Media becomes Listed, and one
    ``media.visibility_changed`` per Visibility change. Inside one edit both wait for the end."""

    def __init__(self):
        self.media: list[MediaModel] = []
        self.events: list[PublishedEvent | VisibilityEvent] = []
        self.edit: EditModel | None = None

    def change(self, index: int, field: str, value, actor: str | None, reason: str = "") -> bool:
        media = self.media[index]
        previous = getattr(media, field)
        if previous == value:
            return False
        setattr(media, field, value)
        if self.edit is None:
            published = self._publish_if_first(index, actor)
            if field == "state":
                self.events.append(VisibilityEvent(index, previous, value, reason, published, actor))
            return True
        if media.listed:
            self.edit.became_listed[index] = actor
        else:
            self.edit.became_listed.pop(index, None)
        if field == "state":
            started = self.edit.visibility.get(index)
            self.edit.visibility[index] = (started[0] if started else previous, value, actor, reason)
        return True

    @contextmanager
    def one_edit(self):
        if self.edit is not None:
            yield
            return
        self.edit = EditModel()
        try:
            yield
        finally:
            edit, self.edit = self.edit, None
        published = {index for index, actor in edit.became_listed.items() if self._publish_if_first(index, actor)}
        for index, (old, new, actor, reason) in edit.visibility.items():
            if old != new:
                self.events.append(VisibilityEvent(index, old, new, reason, index in published, actor))

    def change_listing(self, index, actor, *, visibility, approved, encoding_status):
        # Changes that take the Media out of the listings come first, so the edit never passes through Listed.
        changes = []
        if visibility is not None:
            changes.append((visibility != "public", "state", visibility, actor))
        if approved is not None:
            changes.append((approved is not True, "is_reviewed", approved, actor))
        if encoding_status is not None:
            # Encoding is a system change whoever edits.
            changes.append((encoding_status != "success", "encoding_status", encoding_status, None))
        with self.one_edit():
            for _, field, value, who in sorted(changes, key=lambda change: not change[0]):
                self.change(index, field, value, who)

    def tick(self, now: datetime) -> tuple[int, int]:
        """The scheduler: put each windowed Media at its window's Visibility, and forget an ended window.

        Return how many Visibilities it changed and how many windows ended."""
        changed = ended = 0
        for index, media in enumerate(self.media):
            window = media.window
            if window is None:
                continue
            changed += self.change(index, "state", window.visibility_at(now, media.state), None, SCHEDULE)
            if window.ended(now):
                media.window = None
                ended += 1
        return changed, ended

    def _publish_if_first(self, index: int, actor: str | None) -> bool:
        media = self.media[index]
        if not media.listed or media.published:
            return False
        media.published, media.published_by = True, actor
        self.events.append(PublishedEvent(index, actor))
        return True


# ── The machine ──


class InjectedHandlerFault(Exception):
    """A handler that fails after its writes, as a worker crash or a broken channel would."""


class _AbortedEdit(Exception):
    pass


STEP_OPERATIONS = {
    "state": lambda media, value, actor: media_operations.change_visibility(media, value, actor),
    "is_reviewed": lambda media, value, actor: media_operations.review(media, value, actor),
    "encoding_status": lambda media, value, actor: media_operations.set_encoding_status(media, value),
}

media_indexes = st.integers(0, MEDIA_COUNT - 1)
actors = st.sampled_from(ACTORS)
edit_steps = st.lists(
    st.one_of(
        st.tuples(media_indexes, st.just("state"), st.sampled_from(VISIBILITIES), actors),
        st.tuples(media_indexes, st.just("is_reviewed"), st.booleans(), actors),
        st.tuples(media_indexes, st.just("encoding_status"), st.sampled_from(ENCODING_STATUSES), st.none()),
    ),
    min_size=1,
    max_size=3,
)
unlisted_starts = st.tuples(st.sampled_from(VISIBILITIES), st.booleans(), st.sampled_from(ENCODING_STATUSES)).filter(
    # Uploads start unlisted: a Media is never Listed before its first change.
    lambda start: not MediaModel(*start).listed
)


def _is_window(offsets: tuple[int | None, int | None]) -> bool:
    # The form needs a start or an end, and an end after the start.
    start, end = offsets
    if start is None or end is None:
        return start is not None or end is not None
    return end > start


# Hours from the virtual now to the window's start and end.
window_offsets = st.tuples(st.none() | st.integers(-72, 72), st.none() | st.integers(-72, 96)).filter(_is_window)


@contextmanager
def committed():
    """Run the change as if its transaction committed, so its ``on_commit`` callbacks publish to the broker."""
    with TestCase.captureOnCommitCallbacks(execute=True):
        yield


class MediaVisibilityMachine(RuleBasedStateMachine):
    checks = 0
    examples = 0
    # How often the run reached each path that the invariants need exercised, for the summary line.
    reached: Counter = Counter()
    users: dict[str, Any] = {}

    def __init__(self):
        super().__init__()
        type(self).examples += 1
        self.cleanup = ExitStack()
        # Each example runs in a savepoint that teardown() rolls back.
        self.cleanup.enter_context(cast(Any, transaction.atomic()))
        try:
            self._start()
        except BaseException:
            self.teardown()
            raise

    def _start(self):
        self.model = ListingModel()
        self.pks: list[int] = []
        # The broker: messages wait here until a rule delivers, redelivers or loses them.
        self.queue: list[tuple[str, Any]] = []
        self.handler_faults = False
        # Whether a message was lost, or a handler may have failed, since the outbox last settled.
        self.lost_messages = False
        self.runs_may_fail = False
        self.clock = timezone.now()
        self.recovery_clock = self.clock
        # The test creates the users once: hashing their passwords for every example would dominate the run.
        owner, staff = self.users["owner"], self.users["staff"]
        self.actor_names = {owner.pk: "owner", staff.pk: "staff", None: None}
        self.receipts_before = self._receipts()
        self.cleanup.enter_context(patch.object(dispatch_domain_event, "apply_async", new=self._broker("dispatch")))
        self.cleanup.enter_context(patch.object(run_domain_event_handler, "apply_async", new=self._broker("run")))
        real_notify = event_handlers.notify

        def notify(*args, **kwargs):
            result = real_notify(*args, **kwargs)
            if self.handler_faults:
                self.reached["handler faults"] += 1
                raise InjectedHandlerFault
            return result

        self.cleanup.enter_context(patch.object(event_handlers, "notify", new=notify))

    def teardown(self):
        if hasattr(self, "model"):
            self.reached["publishes by another Actor"] += sum(
                isinstance(event, PublishedEvent) and event.actor != "owner" for event in self.model.events
            )
        transaction.set_rollback(True)
        self.cleanup.close()

    def _broker(self, kind: str):
        def publish(args, **options):
            self.queue.append((kind, args[0]))

        return publish

    def _actor(self, name: str | None):
        return None if name is None else self.users[name]

    def _fresh(self, index: int) -> Any:
        # Each request loads its own Media, so no step sees another step's stale instance.
        return objects(Media).get(pk=self.pks[index])

    def _receipts(self) -> int:
        return objects(EmailDeliveryReceipt).filter(email_kind=EmailKind.ACTIVITY_NOTIFICATION).count()

    @initialize(starts=st.lists(unlisted_starts, min_size=MEDIA_COUNT, max_size=MEDIA_COUNT))
    def create_media(self, starts):
        for state, is_reviewed, encoding_status in starts:
            media = create_test_media(
                self.users["owner"], state=state, is_reviewed=is_reviewed, encoding_status=encoding_status
            )
            self.pks.append(media.pk)
            self.model.media.append(MediaModel(state, is_reviewed, encoding_status))

    # ── Listing changes ──

    @rule(
        index=media_indexes,
        visibility=st.sampled_from(VISIBILITIES),
        actor=actors,
        reason=st.sampled_from(["", REPORTS]),
    )
    def change_visibility(self, index, visibility, actor, reason):
        with committed():
            changed = media_operations.change_visibility(
                self._fresh(index), visibility, self._actor(actor), reason=reason
            )
        assert changed == self.model.change(index, "state", visibility, actor, reason)

    @rule(index=media_indexes, approved=st.booleans(), actor=actors)
    def review(self, index, approved, actor):
        with committed():
            changed = media_operations.review(self._fresh(index), approved, self._actor(actor))
        assert changed == self.model.change(index, "is_reviewed", approved, actor)

    @rule(index=media_indexes, status=st.sampled_from(ENCODING_STATUSES))
    def set_encoding_status(self, index, status):
        with committed():
            changed = media_operations.set_encoding_status(self._fresh(index), status)
        assert changed == self.model.change(index, "encoding_status", status, None)

    @rule(
        index=media_indexes,
        actor=actors,
        visibility=st.none() | st.sampled_from(VISIBILITIES),
        approved=st.none() | st.booleans(),
        encoding_status=st.none() | st.sampled_from(ENCODING_STATUSES),
    )
    def change_listing(self, index, actor, visibility, approved, encoding_status):
        fields = {"visibility": visibility, "approved": approved, "encoding_status": encoding_status}
        with committed():
            media_operations.change_listing(self._fresh(index), self._actor(actor), **fields)
        self.model.change_listing(index, actor, **fields)

    @rule(steps=edit_steps)
    def one_edit(self, steps):
        with committed(), media_operations.one_edit():
            self._apply_steps(steps)
        with self.model.one_edit():
            for index, field, value, actor in steps:
                self.model.change(index, field, value, actor)

    @rule(steps=edit_steps)
    def failed_edit(self, steps):
        """An edit that fails part way leaves nothing behind: no change, no Published, no event."""
        with committed():
            try:
                with media_operations.one_edit():
                    self._apply_steps(steps)
                    raise _AbortedEdit
            except _AbortedEdit:
                pass

    def _apply_steps(self, steps):
        loaded = {}
        for index, field, value, actor in steps:
            media = loaded.setdefault(index, self._fresh(index))
            STEP_OPERATIONS[field](media, value, self._actor(actor))

    # ── Visibility windows and the virtual clock ──

    @rule(
        index=media_indexes,
        offsets=window_offsets,
        after_expiry=st.sampled_from(AFTER_EXPIRY),
        chosen=st.none() | st.sampled_from(VISIBILITIES),
        actor=actors,
    )
    def schedule_window(self, index, offsets, after_expiry, chosen, actor):
        """The edit form: store the window, then apply the Visibility it gives now."""
        start_offset, end_offset = offsets
        window = Window(
            start=None if start_offset is None else self.clock + hours(start_offset),
            expires=None if end_offset is None else self.clock + hours(end_offset),
            after_expiry=after_expiry,
            chosen=chosen,
        )
        objects(Media).filter(pk=self.pks[index]).update(
            visibility_start_date=window.start,
            visibility_expires_at=window.expires,
            visibility_after_expiry=window.after_expiry,
            visibility_window_state=window.chosen,
        )
        media = self._fresh(index)
        with committed():
            media_operations.change_visibility(media, media.expected_visibility_state(self.clock), self._actor(actor))
        model = self.model.media[index]
        model.window = window
        self.model.change(index, "state", window.visibility_at(self.clock, model.state), actor)

    @rule(index=media_indexes)
    def clear_window(self, index):
        objects(Media).filter(pk=self.pks[index]).update(
            visibility_start_date=None,
            visibility_expires_at=None,
            visibility_after_expiry=None,
            visibility_window_state=None,
        )
        self.model.media[index].window = None

    @rule(elapsed=st.integers(0, 96))
    def advance_clock(self, elapsed):
        """Let ``elapsed`` hours pass, then run the scheduler as its periodic task does."""
        self.clock += hours(elapsed)
        with committed(), patch("django.utils.timezone.now", return_value=self.clock):
            result = apply_visibility_schedules()
        assert result["failed"] == 0, result
        changed, ended = self.model.tick(self.clock)
        self.reached["scheduled changes"] += changed
        self.reached["windows ended"] += ended

    # ── The outbox: at-least-once delivery ──

    @precondition(lambda self: self.queue)
    @rule(positions=st.lists(st.integers(0, 50), min_size=1, max_size=4), twice=st.booleans())
    def deliver(self, positions, twice):
        """The broker hands messages to a worker in any order, and with ``twice`` hands each to another worker too."""
        for position in positions:
            if not self.queue:
                return
            kind, argument = self.queue.pop(position % len(self.queue))
            for _ in range(2 if twice else 1):
                self._execute(kind, argument)

    @precondition(lambda self: self.queue)
    @rule(twice=st.booleans())
    def deliver_all(self, twice):
        """Deliver until the broker is empty. With faults on, every run fails each attempt until it is failed."""
        self._deliver_all(twice=twice)

    @precondition(lambda self: self.queue)
    @rule()
    def exhaust_retries_then_replay(self):
        """Every handler attempt fails until its runs are failed, then an operator replays them twice."""
        faults, self.handler_faults = self.handler_faults, True
        self._deliver_all(twice=False)
        self.handler_faults = faults
        self._replay_failed()
        self._replay_failed()

    @precondition(lambda self: self.queue)
    @rule(position=st.integers(0, 50))
    def lose_message(self, position):
        self.queue.pop(position % len(self.queue))
        self.lost_messages = True

    @rule(on=st.booleans())
    def set_handler_faults(self, on):
        self.handler_faults = on
        self.runs_may_fail = self.runs_may_fail or on

    @precondition(lambda self: self.lost_messages)
    @rule()
    def recover(self):
        self._recover()

    @precondition(lambda self: self.runs_may_fail)
    @rule()
    def replay_failed_runs_twice(self):
        self._replay_failed()
        self._replay_failed()

    @precondition(lambda self: self.queue)
    @rule()
    def drain(self):
        """Recover, replay and deliver every message twice until the outbox settles, then compare to the model."""
        self.handler_faults = False
        self.reached["drains"] += 1
        self._recover()
        self._replay_failed()
        self._deliver_all(twice=True)
        stored = self._stored_events()
        assert all(event.dispatched and event.run == HandlerRunStatus.SUCCEEDED for event in stored), stored
        self.runs_may_fail = False
        expected = Counter()
        for event in self.model.events:
            if event.actor == "owner":
                continue
            if isinstance(event, PublishedEvent):
                expected[(event.media, "media_published")] += 1
            elif not event.published:
                expected[(event.media, "visibility_changed")] += 1
        notifications = self._notifications()
        assert notifications == expected, (notifications, expected)

    def _deliver_all(self, *, twice: bool):
        # A failing run comes back at most MAX_ATTEMPTS times, so the broker empties.
        while self.queue:
            kind, argument = self.queue.pop(0)
            for _ in range(2 if twice else 1):
                self._execute(kind, argument)

    def _execute(self, kind: str, argument):
        if kind == "dispatch":
            dispatch_domain_event(argument)
        elif run_domain_event_handler(argument) == "not_claimed":
            self.reached["redeliveries not claimed"] += 1

    def _recover(self):
        # Each recovery runs an hour after the last, so every lost message is stale by then.
        self.recovery_clock = max(self.recovery_clock, datetime.now(UTC)) + hours(1)
        queued = len(self.queue)
        with patch("django.utils.timezone.now", return_value=self.recovery_clock):
            recover_domain_events()
        self.reached["messages recovered"] += len(self.queue) - queued
        self.lost_messages = False

    def _replay_failed(self):
        output = StringIO()
        with committed():
            call_command("replay_domain_event_runs", "--since", "2000-01-01", stdout=output)
        replayed = re.search(r"Replaying (\d+) failed", output.getvalue())
        self.reached["failed runs replayed"] += int(replayed.group(1)) if replayed else 0

    # ── Reading the stored state back ──

    def _stored_events(self) -> list[StoredEvent]:
        """The stored Domain events of these Media, read as model events, with the run of their notification handler."""
        # Other apps handle these events too, and every handler has a run of its own.
        notification_run = FilteredRelation(
            "handler_runs", condition=Q(handler_runs__handler__startswith=f"{event_handlers.__name__}.")
        )
        rows = (
            objects(DomainEvent)
            .filter(type__in=EVENT_TYPES, payload__media_id__in=self.pks)
            .annotate(notification_run=notification_run)
            .values_list("type", "payload", "actor_id", "dispatched_at", "notification_run__status")
        )
        stored = []
        for event_type, payload, actor_id, dispatched_at, run in rows:
            media, actor = self.pks.index(payload["media_id"]), self.actor_names[actor_id]
            if event_type == "media.published":
                event = PublishedEvent(media, actor)
            else:
                fields = (payload["old_state"], payload["new_state"], payload["reason"], payload["published"])
                event = VisibilityEvent(media, *fields, actor)
            stored.append(StoredEvent(event, dispatched_at is not None, run))
        return stored

    def _notifications(self) -> Counter:
        """Notifications per (Media index, type). Every one must go to the owner."""
        owner = self.users["owner"].pk
        counts = Counter()
        rows = (
            objects(Notification)
            .filter(notification_type__in=NOTIFICATION_TYPES)
            .values_list("recipient_id", "notification_type", "source_key")
        )
        for recipient, notification_type, source_key in rows:
            assert recipient == owner, (recipient, notification_type, source_key)
            counts[(self.pks.index(int(source_key.split(":")[1])), notification_type)] += 1
        return counts

    # ── Invariants ──

    @invariant()
    def count_check(self):
        type(self).checks += 1

    @invariant()
    def listed_is_exactly_the_model(self):
        listed = set(objects(Media).listed().filter(pk__in=self.pks).values_list("pk", flat=True))
        expected = {pk for pk, media in zip(self.pks, self.model.media, strict=True) if media.listed}
        assert listed == expected, (listed, expected)

    @invariant()
    def stored_listing_columns_and_window_match_the_model(self):
        stored = {media.pk: media for media in objects(Media).filter(pk__in=self.pks)}
        names = self.actor_names
        for pk, model in zip(self.pks, self.model.media, strict=True):
            media = stored[pk]
            window = model.window or Window(None, None, None, None)
            actual = {
                "state": media.state,
                "is_reviewed": media.is_reviewed,
                "encoding_status": media.encoding_status,
                "is_listed": media.is_listed,
                "published": media.published_at is not None,
                "published_by": names[media.published_by_id],
                "window": (
                    media.visibility_start_date,
                    media.visibility_expires_at,
                    media.visibility_after_expiry,
                    media.visibility_window_state,
                ),
            }
            expected = {
                "state": model.state,
                "is_reviewed": model.is_reviewed,
                "encoding_status": model.encoding_status,
                "is_listed": model.listed,
                "published": model.published,
                "published_by": model.published_by,
                "window": (window.start, window.expires, window.after_expiry, window.chosen),
            }
            assert actual == expected, (self.pks.index(pk), actual, expected)

    @invariant()
    def each_change_notifies_once(self):
        stored = self._stored_events()
        should_notify = Counter()
        for event, _, run in stored:
            if isinstance(event, PublishedEvent):
                notification_type = "media_published"
            else:
                notification_type = None if event.published else "visibility_changed"
            # The owner hears about another Actor's change once its handler has run, and never about their own.
            if notification_type and event.actor != "owner" and run == HandlerRunStatus.SUCCEEDED:
                should_notify[(event.media, notification_type)] += 1
        stored_events = [event for event, _, _ in stored]
        assert Counter(stored_events) == Counter(self.model.events), (stored_events, self.model.events)
        notifications = self._notifications()
        assert notifications == should_notify, (notifications, should_notify)
        # The owner has an address, so each notification is emailed exactly once.
        emails = self._receipts() - self.receipts_before
        assert emails == notifications.total(), (emails, notifications)


class MediaVisibilityStateMachineTests(TestCase):
    def test_listing_published_and_outbox_hold_in_any_order(self):
        chosen_seed = int(os.environ.get("HYPOTHESIS_SEED") or (CI_SEED if PROFILE == "ci" else random.getrandbits(32)))
        machine = seed(chosen_seed)(MediaVisibilityMachine)
        machine.checks = machine.examples = 0
        machine.reached = Counter()
        machine.users = {
            "owner": create_test_user(email="owner@example.com"),
            "staff": create_test_user(email="staff@example.com", is_editor=True),
        }
        how_to_rerun = f"HYPOTHESIS_PROFILE={PROFILE} HYPOTHESIS_SEED={chosen_seed}"
        try:
            run_state_machine_as_test(machine, settings=PROFILES[PROFILE])
        except BaseException as error:
            error.add_note(f"Reproduce with {how_to_rerun}")
            raise
        finally:
            reached = ", ".join(f"{path} {count}" for path, count in sorted(machine.reached.items()))
            sys.stderr.write(
                f"\n{how_to_rerun}: {machine.examples} examples, {machine.checks} invariant checks; reached: {reached}\n"
            )
