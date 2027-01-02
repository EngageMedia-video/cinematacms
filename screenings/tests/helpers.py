from datetime import UTC, datetime

from files.tests.helpers import create_test_user
from screenings.models import Participant, Screening


def create_screening(**fields):
    defaults = {
        "title": "Defenders and the Frontlines",
        "starts_at": datetime(2027, 2, 6, 11, 0, tzinfo=UTC),
        "timezone": "Asia/Manila",
        "seat_cap": 50,
    }
    return Screening.objects.create(**(defaults | fields))


def invite_account(screening, **fields):
    return Participant.objects.create(screening=screening, user=create_test_user(), **fields)


def redeem(link):
    """Stand in for the redemption that issue #1273 adds."""
    return Participant.objects.create(screening=link.batch.screening, invite_link=link)
