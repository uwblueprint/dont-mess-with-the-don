from datetime import datetime, timedelta

import pytest

from app.models.enum import RegistrationStateEnum, RegistrationStatusEnum
from app.models.event import Event
from app.utilities.spots import SpotCounts, place_for, registration_state

START = datetime(2027, 6, 1, 10)
OPENS = START - timedelta(days=7)
CLOSES = START - timedelta(days=1)
SECOND = timedelta(seconds=1)

ACCEPTED = RegistrationStatusEnum.ACCEPTED
WAITLIST = RegistrationStatusEnum.WAITLIST


def make_event(**fields) -> Event:
    return Event(
        **{
            "name": "Cleanup",
            "description": "d",
            "location": "Toronto",
            "max_attendees": 2,
            "event_status": "published",
            "headline_image_key": "headline-images/cleanup.jpg",
            "start_datetime": START,
            "end_datetime": START + timedelta(hours=2),
            **fields,
        }
    )


@pytest.mark.parametrize(
    ("max_attendees", "max_waitlist", "counts", "size", "expected"),
    [
        (3, 0, SpotCounts(0, 0, None), 3, ACCEPTED),
        (2, 3, SpotCounts(0, 0, None), 3, WAITLIST),
        # The waiting family of 3 doesn't fit in 2 spots, so one person can go ahead
        (2, 3, SpotCounts(0, 3, 3), 1, ACCEPTED),
        # Someone waiting would fit, so they come first
        (2, 5, SpotCounts(1, 1, 1), 1, WAITLIST),
        (2, 2, SpotCounts(2, 0, None), 3, None),
        (2, 3, SpotCounts(2, 2, 1), 1, WAITLIST),
        (2, 3, SpotCounts(2, 3, 1), 1, None),
    ],
)
def test_place_for(max_attendees, max_waitlist, counts, size, expected):
    event = make_event(max_attendees=max_attendees, max_waitlist=max_waitlist)
    assert place_for(event, counts, size) == expected


def test_place_for_a_lottery():
    undrawn = make_event(registration_type="lottery", max_attendees=1)
    drawn = make_event(registration_type="lottery", max_attendees=1, lottery_drawn_at=CLOSES)

    assert place_for(undrawn, SpotCounts(0, 50, 1), 1) == WAITLIST
    assert place_for(drawn, SpotCounts(1, 0, None), 1) is None


@pytest.mark.parametrize(
    ("fields", "counts", "now", "expected"),
    [
        ({"registration_type": "dropin"}, SpotCounts(), OPENS, "drop_in"),
        ({"event_status": "draft"}, SpotCounts(), OPENS, "closed"),
        ({"event_status": "cancelled"}, SpotCounts(), OPENS, "closed"),
        ({}, SpotCounts(), START - SECOND, "open"),
        ({}, SpotCounts(), START, "closed"),
        ({"registration_opens_at": OPENS}, SpotCounts(), OPENS - SECOND, "not_open"),
        ({"registration_opens_at": OPENS}, SpotCounts(), OPENS, "open"),
        ({"registration_closes_at": CLOSES}, SpotCounts(), CLOSES - SECOND, "open"),
        ({"registration_closes_at": CLOSES}, SpotCounts(), CLOSES, "closed"),
        ({"max_waitlist": 1}, SpotCounts(2, 0, None), OPENS, "waitlist"),
        ({"max_waitlist": 1}, SpotCounts(2, 1, 1), OPENS, "full"),
        ({"registration_type": "lottery"}, SpotCounts(0, 50, 1), OPENS, "open"),
        (
            {"registration_type": "lottery", "lottery_drawn_at": OPENS},
            SpotCounts(2, 0, None),
            OPENS,
            "full",
        ),
    ],
)
def test_registration_state(fields, counts, now, expected):
    assert registration_state(make_event(**fields), counts, now) == RegistrationStateEnum(expected)
