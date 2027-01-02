from typing import Self
from uuid import UUID, uuid4

from pydantic import field_validator, model_validator
from sqlalchemy import Enum, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, Field, SQLModel

from app.utilities.registration_window import check_default_window

from .base import BaseModel
from .enum import EventRegistrationTypeEnum, SignUpModeEnum
from .form import validate_form_json
from .object_key import ObjectKey


class EventTypeBase(SQLModel):
    """Shared fields between table and API models"""

    name: str = Field(min_length=1, max_length=255)
    headline_image_key: ObjectKey = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1)
    location: str = Field(min_length=1, max_length=255)
    max_attendees: int = Field(ge=0)
    cancellation_cutoff_hours: int = Field(default=48, ge=0)
    waiver_template_id: UUID | None = Field(default=None, foreign_key="waiver_template.id")
    notification_body: str | None = Field(default=None, sa_type=Text)
    form_json: dict = Field(default_factory=dict, sa_column=Column(JSONB))
    registration_type: EventRegistrationTypeEnum = Field(
        default=EventRegistrationTypeEnum.AUTO_APPROVE,
        sa_column=Column(
            Enum(
                EventRegistrationTypeEnum,
                values_callable=lambda obj: [e.value for e in obj],
                name="eventregistrationtypeenum",
            ),
            nullable=False,
        ),
    )
    max_waitlist: int = Field(default=0, ge=0)
    sign_up_mode: SignUpModeEnum = Field(
        default=SignUpModeEnum.GROUP,
        sa_column=Column(
            Enum(
                SignUpModeEnum,
                values_callable=lambda obj: [e.value for e in obj],
                name="signupmodeenum",
            ),
            nullable=False,
        ),
    )
    max_children: int | None = Field(default=None, ge=1)
    registration_opens_hours_before: int | None = Field(default=None, ge=0)
    registration_closes_hours_before: int | None = Field(default=None, ge=0)


class EventType(EventTypeBase, BaseModel, table=True):
    """EventType model"""

    __tablename__ = "event_types"
    __table_args__ = (UniqueConstraint("name", name="uq_event_types_name"),)

    id: UUID = Field(default_factory=uuid4, primary_key=True)


class EventTypeCreate(EventTypeBase):
    """EventType creation request"""

    @field_validator("form_json")
    @classmethod
    def _validate_form_json(cls, value: dict) -> dict:
        return validate_form_json(value) or {}

    @model_validator(mode="after")
    def _check_registration_window(self) -> Self:
        check_default_window(
            self.registration_type,
            self.registration_opens_hours_before,
            self.registration_closes_hours_before,
        )
        return self


class EventTypeRead(EventTypeBase):
    """EventType response model"""

    headline_image_key: str | None  # type: ignore[assignment]  # only for admins
    notification_body: str | None  # only for admins
    headline_image_url: str
    id: UUID


class EventTypeUpdate(SQLModel):
    """EventType update request - all fields optional"""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    headline_image_key: ObjectKey | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, min_length=1)
    location: str | None = Field(default=None, min_length=1, max_length=255)
    max_attendees: int | None = Field(default=None, ge=0)
    cancellation_cutoff_hours: int | None = Field(default=None, ge=0)
    waiver_template_id: UUID | None = Field(default=None, foreign_key="waiver_template.id")
    notification_body: str | None = Field(default=None, sa_type=Text)
    form_json: dict | None = Field(default=None)
    registration_type: EventRegistrationTypeEnum | None = Field(default=None)
    max_waitlist: int | None = Field(default=None, ge=0)
    sign_up_mode: SignUpModeEnum | None = Field(default=None)
    max_children: int | None = Field(default=None, ge=1)
    registration_opens_hours_before: int | None = Field(default=None, ge=0)
    registration_closes_hours_before: int | None = Field(default=None, ge=0)

    @field_validator("form_json")
    @classmethod
    def _validate_form_json(cls, value: dict | None) -> dict | None:
        return validate_form_json(value)

    @field_validator(
        "registration_type", "max_waitlist", "sign_up_mode", "headline_image_key", mode="before"
    )
    @classmethod
    def reject_null_required_fields(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field cannot be null")
        return value
