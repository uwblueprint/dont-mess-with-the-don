from datetime import datetime
from uuid import UUID

from sqlmodel import SQLModel

from .enum import ShownStatusEnum, UserProfileType


class RosterPersonRead(SQLModel):
    """Someone registered for an event, or a drop-in: attendance without a registration"""

    user_id: int
    first_name: str | None
    last_name: str | None
    profile_type: UserProfileType
    guardian_name: str | None
    # None for a drop-in, like group_id and status
    registration_id: int | None
    group_id: UUID | None
    status: ShownStatusEnum | None
    # The guardian's count for a child
    active_strikes: int
    # Only while the status is needs_confirmation
    confirm_by: datetime | None
    checked_in: bool
    attended_at: datetime | None
    attendance_id: int | None


class RosterTotals(SQLModel):
    """How many people have each status, how many checked in, and the event's capacity"""

    accepted: int
    needs_confirmation: int
    confirmed: int
    waitlisted: int
    pending: int
    cancelled: int
    checked_in: int
    capacity: int


class RosterRead(SQLModel):
    event_id: UUID
    totals: RosterTotals
    people: list[RosterPersonRead]
