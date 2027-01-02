import secrets
from datetime import date, datetime
from typing import Self
from uuid import UUID, uuid4

from pydantic import field_validator, model_validator
from sqlalchemy import ARRAY, Enum, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, Field, SQLModel

from app.utilities.registration_window import check_event_times, check_event_window

from .base import BaseModel
from .enum import (
    EventRegistrationTypeEnum,
    EventStatusEnum,
    RegistrationStateEnum,
    SignUpModeEnum,
)
from .form import validate_form_json
from .object_key import ObjectKey, ObjectKeys
from .toronto_datetime import TorontoDatetime

CHECK_IN_TOKEN_MAX_LENGTH = 64

# Most post-event photos one event can have
MAX_PHOTOS_PER_EVENT = 100


def generate_check_in_token() -> str:
    """Random URL-safe token (32 bytes of entropy, 43 characters)."""
    return secrets.token_urlsafe(32)


class EventBase(SQLModel):
    """Shared fields between table and API models"""

    name: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1)
    location: str = Field(min_length=1, max_length=255)
    max_attendees: int = Field(ge=0)
    event_status: EventStatusEnum = Field(
        sa_column=Column(
            Enum(
                EventStatusEnum,
                values_callable=lambda obj: [e.value for e in obj],
                name="eventstatusenum",
            ),
            nullable=False,
        ),
    )
    publish_at: TorontoDatetime | None = Field(default=None)
    event_type_id: UUID | None = Field(default=None, foreign_key="event_types.id")
    headline_image_key: ObjectKey = Field(min_length=1)
    start_datetime: TorontoDatetime
    end_datetime: TorontoDatetime
    post_event_photo_keys: ObjectKeys = Field(
        default_factory=list, max_length=MAX_PHOTOS_PER_EVENT, sa_column=Column(ARRAY(String))
    )
    notes: list[str] = Field(default_factory=list, sa_column=Column(ARRAY(String)))
    event_series_id: UUID | None = Field(default=None, foreign_key="event_series.id")
    waiver_template_id: UUID | None = Field(default=None, foreign_key="waiver_template.id")
    notification_body: str | None = Field(default=None, sa_type=Text)
    form_json: dict | None = Field(default=None, sa_column=Column(JSONB))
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
    registration_opens_at: TorontoDatetime | None = Field(default=None)
    registration_closes_at: TorontoDatetime | None = Field(default=None)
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


class Event(EventBase, BaseModel, table=True):
    """Event model"""

    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint(
            "event_series_id",
            "series_date",
            name="uq_events_event_series_series_date",
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    # Secret encoded in the event's check-in QR code. Kept off the API models
    # so it is only exposed deliberately.
    check_in_token: str = Field(
        default_factory=generate_check_in_token,
        unique=True,
        max_length=CHECK_IN_TOKEN_MAX_LENGTH,
    )
    lottery_drawn_at: datetime | None = Field(default=None)
    # The day its series made it for. Stays the same if staff move the event
    series_date: date | None = Field(default=None)


class EventCreate(EventBase):
    """Event creation request"""

    @field_validator("form_json")
    @classmethod
    def _validate_form_json(cls, value: dict | None) -> dict | None:
        return validate_form_json(value)

    @model_validator(mode="after")
    def _check_times(self) -> Self:
        check_event_times(self.start_datetime, self.end_datetime)
        check_event_window(
            self.registration_type,
            self.registration_opens_at,
            self.registration_closes_at,
            self.start_datetime,
        )
        return self


class EventRead(EventBase):
    """Event response model"""

    # Only for admins, to send back when saving. The photo keys are in the same order as the URLs
    headline_image_key: str | None  # type: ignore[assignment]
    post_event_photo_keys: list[str] | None  # type: ignore[assignment]
    notification_body: str | None
    headline_image_url: str
    post_event_photo_urls: list[str] = Field(default_factory=list)
    lottery_drawn_at: datetime | None
    spots_filled: int
    waitlist_count: int
    registration_state: RegistrationStateEnum
    id: UUID
    created_at: datetime | None
    updated_at: datetime | None


class EventCheckInLink(SQLModel):
    """Check-in link for an event, encoded in its check-in QR code"""

    url: str


class EventUpdate(SQLModel):
    """Event update request - all fields optional"""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, min_length=1)
    location: str | None = Field(default=None, min_length=1, max_length=255)
    max_attendees: int | None = Field(default=None, ge=0)
    event_type_id: UUID | None = Field(default=None, foreign_key="event_types.id")
    event_series_id: UUID | None = Field(default=None, foreign_key="event_series.id")
    waiver_template_id: UUID | None = Field(default=None, foreign_key="waiver_template.id")
    event_status: EventStatusEnum | None = Field(default=None)
    publish_at: TorontoDatetime | None = Field(default=None)
    headline_image_key: ObjectKey | None = Field(default=None, min_length=1)
    start_datetime: TorontoDatetime | None = Field(default=None)
    end_datetime: TorontoDatetime | None = Field(default=None)
    post_event_photo_keys: ObjectKeys | None = Field(default=None, max_length=MAX_PHOTOS_PER_EVENT)
    notes: list[str] | None = Field(default=None)
    notification_body: str | None = Field(default=None, sa_type=Text)
    form_json: dict | None = Field(default=None)
    registration_type: EventRegistrationTypeEnum | None = Field(default=None)
    max_waitlist: int | None = Field(default=None, ge=0)
    registration_opens_at: TorontoDatetime | None = Field(default=None)
    registration_closes_at: TorontoDatetime | None = Field(default=None)
    sign_up_mode: SignUpModeEnum | None = Field(default=None)
    max_children: int | None = Field(default=None, ge=1)

    @field_validator("form_json")
    @classmethod
    def _validate_form_json(cls, value: dict | None) -> dict | None:
        return validate_form_json(value)

    @field_validator(
        "name",
        "description",
        "location",
        "max_attendees",
        "event_status",
        "start_datetime",
        "end_datetime",
        "notes",
        "registration_type",
        "max_waitlist",
        "sign_up_mode",
        "headline_image_key",
        "post_event_photo_keys",
        mode="before",
    )
    @classmethod
    def reject_null_required_fields(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field cannot be null")
        return value
