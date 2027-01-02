"""Rules for when events start and end, and when registration opens and closes."""

from datetime import datetime

from app.models.enum import EventRegistrationTypeEnum


class RegistrationWindowError(ValueError):
    """The registration opening and closing times don't work together."""


class EventTimesError(ValueError):
    """The event would end before it starts."""


def check_event_times(start: datetime, end: datetime) -> None:
    if end <= start:
        raise EventTimesError("An event must end after it starts")


def check_event_window(
    registration_type: EventRegistrationTypeEnum,
    opens_at: datetime | None,
    closes_at: datetime | None,
    start: datetime,
) -> None:
    """Check an event's window. With no closing time, registration closes at the start."""
    if closes_at is not None and closes_at > start:
        raise RegistrationWindowError("Registration can't close after the event starts")
    if opens_at is not None and opens_at >= (closes_at or start):
        raise RegistrationWindowError("Registration must open before it closes")
    if registration_type == EventRegistrationTypeEnum.LOTTERY and (
        closes_at is None or closes_at == start
    ):
        raise RegistrationWindowError(
            "Registration for a lottery must close before the event starts"
        )


def check_default_window(
    registration_type: EventRegistrationTypeEnum,
    opens_hours_before: int | None,
    closes_hours_before: int | None,
) -> None:
    """The same rules for event types and series, in hours before the event starts."""
    if opens_hours_before is not None and opens_hours_before <= (closes_hours_before or 0):
        raise RegistrationWindowError("Registration must open before it closes")
    if registration_type == EventRegistrationTypeEnum.LOTTERY and not closes_hours_before:
        raise RegistrationWindowError(
            "Registration for a lottery must close at least 1 hour before the event starts"
        )
