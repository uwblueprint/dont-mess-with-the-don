from datetime import datetime, timedelta

import pytest

from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import ShownStatusEnum
from app.models.event import Event
from app.models.registration import Registration
from app.utilities.shown_status import shown_status

START = datetime(2027, 6, 1, 10)

AUTO_APPROVE = {"registration_type": "auto_approve"}
UNDRAWN_LOTTERY = {"registration_type": "lottery"}
DRAWN_LOTTERY = {"registration_type": "lottery", "lottery_drawn_at": START - timedelta(days=5)}

UNANSWERED = {"email_status": "sent"}
CONFIRMED_BY_TIME = {"email_status": "sent", "confirmation_time": START - timedelta(days=4)}
CONFIRMED_BY_STATUS = {"email_status": "confirmed"}


@pytest.mark.parametrize(
    ("status", "event_fields", "request_fields", "expected"),
    [
        ("cancelled", AUTO_APPROVE, UNANSWERED, "cancelled"),
        ("cancelled", UNDRAWN_LOTTERY, None, "cancelled"),
        ("waitlist", UNDRAWN_LOTTERY, None, "pending"),
        ("waitlist", DRAWN_LOTTERY, None, "waitlisted"),
        ("waitlist", AUTO_APPROVE, UNANSWERED, "waitlisted"),
        ("accepted", AUTO_APPROVE, None, "accepted"),
        ("accepted", DRAWN_LOTTERY, UNANSWERED, "needs_confirmation"),
        ("accepted", AUTO_APPROVE, {"email_status": "pending"}, "needs_confirmation"),
        ("accepted", AUTO_APPROVE, {"email_status": "failed"}, "needs_confirmation"),
        ("accepted", AUTO_APPROVE, CONFIRMED_BY_TIME, "confirmed"),
        ("accepted", AUTO_APPROVE, CONFIRMED_BY_STATUS, "confirmed"),
    ],
)
def test_shown_status(status, event_fields, request_fields, expected):
    event = Event(
        name="Cleanup",
        description="d",
        location="Toronto",
        max_attendees=2,
        event_status="published",
        headline_image_key="headline-images/cleanup.jpg",
        start_datetime=START,
        end_datetime=START + timedelta(hours=2),
        **event_fields,
    )
    registration = Registration(id=1, user_id=1, event_instance_id=event.id, status=status)
    request = (
        ConfirmationRequest(registration_id=1, deadline=START, **request_fields)
        if request_fields
        else None
    )

    assert shown_status(registration, event, request) == ShownStatusEnum(expected)
