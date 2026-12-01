import secrets
from datetime import datetime
from uuid import UUID, uuid4

from pydantic import field_validator
from sqlalchemy import ARRAY, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, Field, SQLModel

from .base import BaseModel
from .form import validate_form_json
from .object_key import ObjectKey, ObjectKeys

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
    event_status: str = Field(min_length=1, max_length=255)
    event_type_id: UUID | None = Field(default=None, foreign_key="event_types.id")
    headline_image_key: ObjectKey = Field(min_length=1)
    start_datetime: datetime
    end_datetime: datetime
    post_event_photo_keys: ObjectKeys = Field(
        default_factory=list, max_length=MAX_PHOTOS_PER_EVENT, sa_column=Column(ARRAY(String))
    )
    notes: list[str] = Field(default_factory=list, sa_column=Column(ARRAY(String)))
    event_series_id: UUID | None = Field(default=None, foreign_key="event_series.id")
    waiver_template_id: UUID | None = Field(default=None, foreign_key="waiver_template.id")
    notification_body: str | None = Field(default=None, sa_type=Text)
    form_json: dict | None = Field(default=None, sa_column=Column(JSONB))


class Event(EventBase, BaseModel, table=True):
    """Event model"""

    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint(
            "event_series_id",
            "start_datetime",
            name="uq_events_event_series_start_datetime",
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


class EventCreate(EventBase):
    """Event creation request"""

    @field_validator("form_json")
    @classmethod
    def _validate_form_json(cls, value: dict | None) -> dict | None:
        return validate_form_json(value)


class EventRead(EventBase):
    """Event response model"""

    headline_image_key: str = Field(exclude=True)  # keys are internal and excluded from output
    post_event_photo_keys: list[str] = Field(default_factory=list, exclude=True)
    headline_image_url: str
    post_event_photo_urls: list[str] = Field(default_factory=list)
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
    event_status: str | None = Field(default=None, min_length=1, max_length=255)
    headline_image_key: ObjectKey | None = Field(default=None, min_length=1)
    start_datetime: datetime | None = Field(default=None)
    end_datetime: datetime | None = Field(default=None)
    post_event_photo_keys: ObjectKeys | None = Field(default=None, max_length=MAX_PHOTOS_PER_EVENT)
    notes: list[str] | None = Field(default=None)
    notification_body: str | None = Field(default=None, sa_type=Text)
    form_json: dict | None = Field(default=None)

    @field_validator("post_event_photo_keys")
    @classmethod
    def _null_photos_means_none(cls, value: list[str] | None) -> list[str] | None:
        # Only runs when the field is sent. An explicit null clears the photos; storing
        # NULL would fail the Event model's list type.
        return [] if value is None else value

    @field_validator("form_json")
    @classmethod
    def _validate_form_json(cls, value: dict | None) -> dict | None:
        return validate_form_json(value)
