from datetime import datetime
from uuid import UUID

from sqlmodel import SQLModel

from .enum import ConfirmationStateEnum, EventStatusEnum


class ConfirmationEventRead(SQLModel):
    id: UUID
    name: str
    location: str
    start_datetime: datetime
    end_datetime: datetime
    event_status: EventStatusEnum


class ConfirmationRead(SQLModel):
    """What a confirmation link shows. It's public, so keep private details out"""

    state: ConfirmationStateEnum
    # Only while the state is needs_confirmation, and empty until the email is sent
    deadline: datetime | None
    # Everyone who still has a spot, or the whole group if nobody does
    first_names: list[str]
    event: ConfirmationEventRead


class ConfirmationRemindersRead(SQLModel):
    """How many people will be reminded"""

    people: int
