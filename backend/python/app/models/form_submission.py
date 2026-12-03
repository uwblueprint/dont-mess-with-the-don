from uuid import UUID

from pydantic import field_validator
from sqlalchemy import Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, Field, SQLModel

from .base import BaseModel
from .form import validate_response_json


class FormSubmissionBase(SQLModel):
    """Shared fields between table and API models for FormSubmission"""

    user_id: int = Field(foreign_key="users.id")
    event_instance_id: UUID = Field(foreign_key="events.id")
    # Set for submissions to a reusable form (e.g. feedback); None means the
    # submission answers the event's own registration form
    form_id: UUID | None = Field(default=None, foreign_key="forms.id")
    response_json: dict | None = Field(default=None, sa_column=Column(JSONB))


class FormSubmission(FormSubmissionBase, BaseModel, table=True):
    """FormSubmission table model"""

    __tablename__ = "form_submissions"
    __table_args__ = (
        Index(
            "uq_form_submissions_user_event_form",
            "user_id",
            "event_instance_id",
            "form_id",
            unique=True,
            postgresql_where=text("form_id IS NOT NULL"),
            sqlite_where=text("form_id IS NOT NULL"),
        ),
        Index(
            "uq_form_submissions_user_event_registration",
            "user_id",
            "event_instance_id",
            unique=True,
            postgresql_where=text("form_id IS NULL"),
            sqlite_where=text("form_id IS NULL"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)


class FormSubmissionCreate(FormSubmissionBase):
    """FormSubmission creation request"""

    @field_validator("response_json")
    @classmethod
    def _validate_response_json(cls, value: dict | None) -> dict | None:
        return validate_response_json(value)


class FormSubmissionRead(FormSubmissionBase):
    """FormSubmission response model"""

    id: int


class FormSubmissionUpdate(SQLModel):
    """FormSubmission update request - all fields optional"""

    response_json: dict | None = Field(default=None)

    @field_validator("response_json")
    @classmethod
    def _validate_response_json(cls, value: dict | None) -> dict | None:
        return validate_response_json(value)
