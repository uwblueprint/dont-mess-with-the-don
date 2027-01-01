from datetime import datetime
from uuid import UUID

from sqlmodel import SQLModel

from .enum import ShownStatusEnum


class MyEventSummary(SQLModel):
    id: UUID
    name: str
    location: str
    start_datetime: datetime
    end_datetime: datetime
    event_status: str
    headline_image_url: str


class MyEventPersonRead(SQLModel):
    """One person at one event: the caller or one of their children"""

    user_id: int
    first_name: str | None
    last_name: str | None
    is_self: bool
    event: MyEventSummary


class MyUpcomingEventRead(MyEventPersonRead):
    """An event that hasn't ended, from the person's newest registration"""

    registration_id: int
    group_id: UUID
    status: ShownStatusEnum
    # Only while the status is needs_confirmation
    confirm_by: datetime | None


class MyAttendedEventRead(MyEventPersonRead):
    attended_at: datetime
    feedback_given: bool


class MyEventsRead(SQLModel):
    upcoming: list[MyUpcomingEventRead]
    attended: list[MyAttendedEventRead]
