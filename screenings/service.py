from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from django.db import transaction

from .models import InviteBatch, InviteLink, ProgrammeSegment, Screening, SegmentKind, generate_viewing_code

MAX_BATCH_SIZE = 5000
CHANGEOVER_SECONDS = 5 * 60


class InvalidBatchSize(ValueError):
    """The size is outside 1 to MAX_BATCH_SIZE."""


class NotEnoughFreePlaces(Exception):
    def __init__(self, free_places):
        super().__init__(f"The screening has {free_places} free places.")
        self.free_places = free_places


def _unused_viewing_codes(count):
    codes = set()
    while len(codes) < count:
        codes |= {generate_viewing_code() for _ in range(count - len(codes))}
        codes -= set(InviteLink.objects.filter(viewing_code__in=codes).values_list("viewing_code", flat=True))
    return codes


def create_invite_batch(screening, *, size, label="", created_by):
    """Create a batch of single-seat links that fits in the free places of the screening."""
    if not 1 <= size <= MAX_BATCH_SIZE:
        raise InvalidBatchSize(f"A batch holds 1 to {MAX_BATCH_SIZE} links, not {size}.")
    with transaction.atomic():
        # Locks the row and reads the counter and the seat cap as they are now. Screening.save() keeps
        # an instance that was loaded earlier from writing an old counter back.
        screening.refresh_from_db(
            fields=["seat_cap", "last_batch_number"], from_queryset=Screening.objects.select_for_update()
        )
        free_places = screening.free_places
        if size > free_places:
            raise NotEnoughFreePlaces(free_places)
        screening.last_batch_number += 1
        screening.save(update_fields=["last_batch_number"])
        batch = InviteBatch.objects.create(
            screening=screening, number=screening.last_batch_number, label=label, created_by=created_by
        )
        InviteLink.objects.bulk_create(
            InviteLink(batch=batch, viewing_code=code) for code in _unused_viewing_codes(size)
        )
    return batch


class ScheduledSegment(NamedTuple):
    segment: ProgrammeSegment
    start: datetime
    end: datetime


def programme_schedule(starts_at, segments):
    """Return the start and end of each segment. Segments run back to back in the given order."""
    schedule = []
    # In UTC, because adding a timedelta in a local time zone ignores a clock change.
    start = starts_at.astimezone(UTC)
    for segment in segments:
        if segment.kind == SegmentKind.FILM:
            # Rounding the length up leaves time for the changeover.
            seconds = -(-segment.media.duration // CHANGEOVER_SECONDS) * CHANGEOVER_SECONDS
        else:
            seconds = segment.duration_seconds
        end = start + timedelta(seconds=seconds, minutes=segment.shift_minutes)
        schedule.append(ScheduledSegment(segment, start, end))
        start = end
    return schedule
