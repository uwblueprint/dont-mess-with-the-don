from datetime import datetime
from uuid import UUID

from sqlmodel import Field, SQLModel

from .enum import EventRegistrationTypeEnum, UserProfileType


class PastEventRead(SQLModel):
    """A past event and how many people came"""

    id: UUID
    name: str
    location: str
    event_type_id: UUID | None
    registration_type: EventRegistrationTypeEnum
    start_datetime: datetime
    end_datetime: datetime
    capacity: int
    # Everyone who had a spot when it ended, including people who never confirmed it
    registered: int
    # Includes people who came without a registration
    attended: int
    no_shows: int


class EventTotals(SQLModel):
    past_events: int
    registered: int
    attended: int
    no_shows: int
    # From 0 to 1. Leaves out drop-ins, which can't have no-shows
    attendance_rate: float | None


class PeopleCount(SQLModel):
    # None for people who didn't say
    label: str | None
    count: int


class PeopleTotals(SQLModel):
    total: int
    attended: int
    # Came to more than one event
    came_back: int
    by_age_group: list[PeopleCount]
    by_gender: list[PeopleCount]
    by_city: list[PeopleCount]


class AnalyticsSummary(SQLModel):
    events: EventTotals
    people: PeopleTotals


class PeopleFilters(SQLModel):
    """Query parameters for the list of people. Text ignores case."""

    min_age: int | None = Field(default=None, ge=0)
    max_age: int | None = Field(default=None, ge=0)
    city: str | None = None
    gender: str | None = None
    # Any part of the full name
    name: str | None = None


class PersonRead(SQLModel):
    user_id: int
    first_name: str | None
    last_name: str | None
    profile_type: UserProfileType
    guardian_name: str | None
    # The guardian's for a child, like active_strikes
    email: str | None
    phone_number: str | None
    age: int | None
    gender: str | None
    city: str | None
    events_attended: int
    no_shows: int
    active_strikes: int


class PersonPastEvent(SQLModel):
    event_id: UUID
    name: str
    start_datetime: datetime
    # False if they had a spot and didn't come
    attended: bool


class PersonDetailRead(PersonRead):
    past_events: list[PersonPastEvent]
