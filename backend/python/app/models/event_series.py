import re
from datetime import date, datetime, time
from typing import Self
from uuid import UUID, uuid4

from dateutil.rrule import rrulestr
from pydantic import field_validator, model_validator
from sqlalchemy import ARRAY, Enum, String
from sqlmodel import Column, Field, SQLModel

from app.utilities.registration_window import check_default_window

from .base import BaseModel
from .enum import EventRegistrationTypeEnum, EventSeriesStatusEnum, SignUpModeEnum
from .object_key import ObjectKey

# Rules the recurring-event job can expand safely (see validate_recurrence)
ALLOWED_FREQUENCIES = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
TIME_OF_DAY_PARTS = {"BYHOUR", "BYMINUTE", "BYSECOND"}
BAD_UNTIL = re.compile(r"UNTIL=(?!\d{8}T\d{6}(;|$))", re.IGNORECASE)


class EventSeriesBase(SQLModel):
    """Shared fields between table and API models"""

    recurrence: str = Field(
        min_length=1,
        max_length=255,
        description="An RFC 5545 RRULE, for example FREQ=WEEKLY;BYDAY=SA",
    )
    is_active: bool = Field(default=True)
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1)
    location: str = Field(min_length=1, max_length=255)
    max_attendees: int = Field(ge=0)
    max_waitlist: int = Field(ge=0)
    event_type_id: UUID | None = Field(default=None, foreign_key="event_types.id")
    event_status: EventSeriesStatusEnum = Field(
        sa_column=Column(
            Enum(
                EventSeriesStatusEnum,
                values_callable=lambda obj: [e.value for e in obj],
                name="eventseriesstatusenum",
            ),
            nullable=False,
        ),
    )
    headline_image_key: ObjectKey = Field(min_length=1)
    waiver_template_id: UUID | None = Field(default=None, foreign_key="waiver_template.id")
    starts_on: date | None = Field(default=None)
    start_time: time
    end_time: time
    notes: list[str] = Field(default_factory=list, sa_column=Column(ARRAY(String)))
    registration_type: EventRegistrationTypeEnum = Field(
        sa_column=Column(
            Enum(
                EventRegistrationTypeEnum,
                values_callable=lambda obj: [e.value for e in obj],
                name="eventregistrationtypeenum",
            ),
            nullable=False,
        ),
    )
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

    @field_validator("recurrence")
    @classmethod
    def validate_recurrence(cls, value: str) -> str:
        """Require one RFC 5545 RRULE that the event job can expand safely.

        Only DAILY, WEEKLY, MONTHLY or YEARLY with INTERVAL >= 1: shorter frequencies
        create thousands of events, and INTERVAL=0 never finishes expanding. DTSTART
        and BYHOUR/BYMINUTE/BYSECOND aren't allowed because the job anchors each
        series at its starts_on (or created_at) date and start_time. UNTIL needs a
        time because a bare date means midnight, which drops that day's event.
        """
        if BAD_UNTIL.search(value.strip()):
            raise ValueError(
                "UNTIL needs a date and a time in Toronto time, for example 20270601T235959"
            )
        try:
            rrulestr(value, dtstart=datetime(2000, 1, 1))
        # IndexError: dateutil raises it for a DTSTART line with no RRULE
        except (TypeError, ValueError, IndexError) as error:
            raise ValueError("must be a valid RFC 5545 RRULE") from error

        rule = value.strip().upper().removeprefix("RRULE:")
        if any(char.isspace() for char in rule):
            raise ValueError("must be a single RRULE line, without DTSTART")
        parts = dict(part.split("=", 1) for part in rule.split(";") if "=" in part)
        if parts.get("FREQ") not in ALLOWED_FREQUENCIES:
            raise ValueError("FREQ must be DAILY, WEEKLY, MONTHLY or YEARLY")
        if int(parts.get("INTERVAL", "1")) < 1:
            raise ValueError("INTERVAL must be at least 1")
        if TIME_OF_DAY_PARTS & parts.keys():
            raise ValueError(
                "BYHOUR, BYMINUTE and BYSECOND aren't allowed; start_time sets the time"
            )
        return value


class EventSeries(EventSeriesBase, BaseModel, table=True):
    """EventSeries model"""

    __tablename__ = "event_series"

    id: UUID = Field(default_factory=uuid4, primary_key=True)


class EventSeriesCreate(EventSeriesBase):
    """EventSeries creation request"""

    @model_validator(mode="after")
    def _check_registration_window(self) -> Self:
        check_default_window(
            self.registration_type,
            self.registration_opens_hours_before,
            self.registration_closes_hours_before,
        )
        return self


class EventSeriesRead(EventSeriesBase):
    """EventSeries response model"""

    headline_image_key: str  # not an ObjectKey, because old rows can still have a URL
    headline_image_url: str
    id: UUID
    created_at: datetime | None
    updated_at: datetime | None


class EventSeriesUpdate(SQLModel):
    """EventSeries update request - all fields optional"""

    recurrence: str | None = Field(default=None, min_length=1, max_length=255)
    is_active: bool | None = Field(default=None)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, min_length=1)
    location: str | None = Field(default=None, min_length=1, max_length=255)
    max_attendees: int | None = Field(default=None, ge=0)
    max_waitlist: int | None = Field(default=None, ge=0)
    event_type_id: UUID | None = Field(default=None, foreign_key="event_types.id")
    event_status: EventSeriesStatusEnum | None = Field(default=None)
    headline_image_key: ObjectKey | None = Field(default=None, min_length=1)
    waiver_template_id: UUID | None = Field(default=None, foreign_key="waiver_template.id")
    starts_on: date | None = Field(default=None)
    start_time: time | None = Field(default=None)
    end_time: time | None = Field(default=None)
    notes: list[str] | None = Field(default=None)
    registration_type: EventRegistrationTypeEnum | None = Field(default=None)
    sign_up_mode: SignUpModeEnum | None = Field(default=None)
    max_children: int | None = Field(default=None, ge=1)
    registration_opens_hours_before: int | None = Field(default=None, ge=0)
    registration_closes_hours_before: int | None = Field(default=None, ge=0)

    @field_validator("recurrence")
    @classmethod
    def validate_recurrence(cls, value: str) -> str:
        return EventSeriesBase.validate_recurrence(value)

    @field_validator(
        "recurrence",
        "is_active",
        "name",
        "description",
        "location",
        "max_attendees",
        "max_waitlist",
        "event_status",
        "headline_image_key",
        "start_time",
        "end_time",
        "notes",
        "registration_type",
        "sign_up_mode",
        mode="before",
    )
    @classmethod
    def reject_null_required_fields(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field cannot be null")
        return value
