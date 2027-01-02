from datetime import datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import Enum, Index, text
from sqlmodel import Column, Field, SQLModel

from .base import BaseModel
from .enum import RegistrationStatusEnum, ShownStatusEnum


class RegistrationBase(SQLModel):
    """Shared fields between table and API models for Registration"""

    user_id: int = Field(foreign_key="users.id")
    event_instance_id: UUID = Field(foreign_key="events.id")
    # Shared by everyone in one sign-up, who are accepted or waitlisted together
    group_id: UUID = Field(default_factory=uuid4)
    status: RegistrationStatusEnum = Field(
        default=RegistrationStatusEnum.WAITLIST,
        sa_column=Column(
            Enum(
                RegistrationStatusEnum,
                values_callable=lambda obj: [e.value for e in obj],
                name="registrationstatusenum",
            ),
            nullable=False,
        ),
    )
    registered_at: datetime = Field(
        default_factory=lambda: datetime.now(ZoneInfo("America/Toronto")).replace(tzinfo=None),
    )
    cancelled_at: datetime | None = Field(default=None)
    is_late_cancellation: bool = Field(default=False)
    response_id: int | None = Field(default=None, foreign_key="form_submissions.id")


class Registration(RegistrationBase, BaseModel, table=True):
    """Registration model"""

    __tablename__ = "registrations"
    __table_args__ = (
        Index(
            "uq_registrations_user_event_active",
            "user_id",
            "event_instance_id",
            unique=True,
            postgresql_where=text("status <> 'cancelled'"),
            sqlite_where=text("status <> 'cancelled'"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    # What the last email told them. Empty if they haven't been emailed
    emailed_status: ShownStatusEnum | None = Field(
        default=None,
        sa_column=Column(
            Enum(
                ShownStatusEnum,
                values_callable=lambda obj: [e.value for e in obj],
                name="shownstatusenum",
            ),
            nullable=True,
        ),
    )
    reminder_sent_at: datetime | None = Field(default=None)


class RegistrationCreate(SQLModel):
    """Sign-up request for one person or one family. The server decides everything else."""

    event_instance_id: UUID
    user_ids: list[int] = Field(min_length=1)
    # The waiver that was shown and ticked. One tick accepts it for everyone in the sign-up
    accepted_waiver_template_id: UUID | None = None


class RegistrationRead(RegistrationBase):
    """Registration response model"""

    id: int
    updated_at: datetime | None = None
    created_at: datetime | None = None


class RegistrationUpdate(SQLModel):
    """Registration update request - all fields optional"""

    status: RegistrationStatusEnum | None = None
    cancelled_at: datetime | None = Field(default=None)
    is_late_cancellation: bool | None = Field(default=None)
    response_id: int | None = Field(default=None)
