import logging
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.attendance import Attendance
from app.models.event import Event
from app.models.event_type import EventType
from app.models.form import FormDefinition
from app.models.form_submission import (
    FormSubmission,
    FormSubmissionCreate,
    FormSubmissionUpdate,
)
from app.models.form_template import FormTemplate
from app.models.registration import Registration
from app.utilities.form_validation import validate_form_response


class FeedbackRefusedError(Exception):
    """This person can't give feedback for this event."""


class FormSubmissionService:
    """Service for managing form submissions"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger

    async def get_form_submissions(
        self,
        session: AsyncSession,
        user_id: int | None = None,
        event_instance_id: UUID | None = None,
        form_id: UUID | None = None,
    ) -> list[FormSubmission]:
        """Get all form submissions"""
        statement = select(FormSubmission)

        if user_id is not None:
            statement = statement.where(FormSubmission.user_id == user_id)
        if event_instance_id is not None:
            statement = statement.where(FormSubmission.event_instance_id == event_instance_id)
        if form_id is not None:
            statement = statement.where(FormSubmission.form_id == form_id)

        result = await session.execute(statement)
        return list(result.scalars().all())

    async def get_form_submission(
        self, session: AsyncSession, submission_id: int
    ) -> FormSubmission | None:
        """Get form submission by ID"""
        statement = select(FormSubmission).where(FormSubmission.id == submission_id)
        result = await session.execute(statement)
        form_submission = result.scalars().first()

        if not form_submission:
            self.logger.error(f"FormSubmission with id {submission_id} not found")
            return None

        return form_submission

    async def get_event_feedback(
        self, session: AsyncSession, event_id: UUID
    ) -> list[FormSubmission] | None:
        """Get an event's feedback: its submissions to a reusable form.

        Returns None if the event does not exist.
        """
        if await session.get(Event, event_id) is None:
            self.logger.error(f"Event with id {event_id} not found")
            return None

        statement = select(FormSubmission).where(
            FormSubmission.event_instance_id == event_id,
            FormSubmission.form_id.is_not(None),  # type: ignore[union-attr]
        )
        result = await session.execute(statement)
        return list(result.scalars().all())

    async def _get_form_template_definition(
        self, session: AsyncSession, form_id: UUID
    ) -> FormDefinition:
        """Get a form template's definition; raises ValueError if it does not exist"""
        form_template = await session.get(FormTemplate, form_id)
        if form_template is None:
            raise ValueError(f"Form {form_id} not found")
        try:
            return FormDefinition.model_validate(form_template.form_json)
        except ValueError as error:
            raise RuntimeError(f"Form {form_id} has an invalid form definition") from error

    async def _get_form_definition(
        self, session: AsyncSession, event_id: UUID
    ) -> FormDefinition | None:
        """Get the form an event's submissions answer, or None if it has no form.

        An event's own form_json overrides its event type's.
        """
        event = await session.get(Event, event_id)
        if event is None:
            return None

        form_json = event.form_json
        if not form_json and event.event_type_id is not None:
            event_type = await session.get(EventType, event.event_type_id)
            form_json = event_type.form_json if event_type else None
        if not form_json:
            return None

        try:
            return FormDefinition.model_validate(form_json)
        except ValueError as error:
            # A stored form that does not parse is bad data on our side, not a
            # problem with the response, so it must not surface as a ValueError
            raise RuntimeError(f"Event {event_id} has an invalid form definition") from error

    async def _validate_response(
        self,
        session: AsyncSession,
        event_id: UUID,
        form_id: UUID | None,
        response_json: dict | None,
    ) -> None:
        """Check a response against the form it answers; raises ValueError on mismatch.

        With a form_id the response answers that form template (e.g. feedback);
        otherwise it answers the event's own form. Nothing is checked when the
        event does not exist or has no form.
        """
        if form_id is not None:
            definition = await self._get_form_template_definition(session, form_id)
            if not response_json:
                raise ValueError("A response is required for this form")
        else:
            event_definition = await self._get_form_definition(session, event_id)
            if event_definition is None:
                return
            definition = event_definition
            if not response_json:
                raise ValueError("A response is required for this event's form")
        validate_form_response(definition, response_json)

    async def _find_submission(
        self, session: AsyncSession, user_id: int, event_id: UUID, form_id: UUID | None
    ) -> FormSubmission | None:
        """Get a user's submission to one form of an event, if they have made one.

        form_id None means the event's registration form.
        """
        statement = select(FormSubmission).where(
            FormSubmission.user_id == user_id,
            FormSubmission.event_instance_id == event_id,
        )
        if form_id is None:
            statement = statement.where(FormSubmission.form_id.is_(None))  # type: ignore[union-attr]
        else:
            statement = statement.where(FormSubmission.form_id == form_id)
        result = await session.execute(statement)
        return result.scalars().first()

    async def _link_registrations(self, session: AsyncSession, submission: FormSubmission) -> None:
        """Point the user's registration for the event at their registration form response"""
        await session.execute(
            update(Registration)
            .where(
                Registration.user_id == submission.user_id,  # type: ignore[arg-type]
                Registration.event_instance_id == submission.event_instance_id,  # type: ignore[arg-type]
            )
            .values(response_id=submission.id)
        )

    async def _check_can_give_feedback(
        self, session: AsyncSession, user_id: int, event_id: UUID
    ) -> None:
        """Raises FeedbackRefusedError unless they attended and haven't given feedback yet"""
        # The lock makes two submits at once take turns, even on different form versions
        result = await session.execute(
            select(Attendance)
            .where(Attendance.user_id == user_id, Attendance.event_instance_id == event_id)
            .with_for_update()
        )
        attendance = result.scalars().first()
        if attendance is None or attendance.attended_at is None:
            raise FeedbackRefusedError("You can only give feedback for events you attended")

        earlier = await session.execute(
            select(FormSubmission.id).where(
                FormSubmission.user_id == user_id,
                FormSubmission.event_instance_id == event_id,
                FormSubmission.form_id.is_not(None),  # type: ignore[union-attr]
            )
        )
        if earlier.first() is not None:
            raise FeedbackRefusedError("You already gave feedback for this event")

    async def create_form_submission(
        self, session: AsyncSession, form_submission_data: FormSubmissionCreate, *, by_admin: bool
    ) -> tuple[FormSubmission, bool]:
        """Save a user's response to one form of an event.

        A user has one submission per form per event, so submitting again
        replaces the response on the existing submission. A submission to the
        event's registration form is linked from the user's registration for
        that event.

        Feedback (a submission with a form_id) is stricter unless by_admin: only
        for an event they attended, and only once, whichever version of the form.

        Returns the submission and whether it was newly created. Raises
        ValueError if the response does not match the form, and
        FeedbackRefusedError if they can't give feedback.
        """
        await self._validate_response(
            session,
            form_submission_data.event_instance_id,
            form_submission_data.form_id,
            form_submission_data.response_json,
        )
        try:
            return await self._save_submission(session, form_submission_data, by_admin)
        except IntegrityError:
            # A concurrent submit inserted the row first (unique index); the
            # retry finds that row and updates it, or refuses a second feedback
            return await self._save_submission(session, form_submission_data, by_admin)

    async def _save_submission(
        self, session: AsyncSession, form_submission_data: FormSubmissionCreate, by_admin: bool
    ) -> tuple[FormSubmission, bool]:
        try:
            if form_submission_data.form_id is not None and not by_admin:
                await self._check_can_give_feedback(
                    session, form_submission_data.user_id, form_submission_data.event_instance_id
                )
            form_submission = await self._find_submission(
                session,
                form_submission_data.user_id,
                form_submission_data.event_instance_id,
                form_submission_data.form_id,
            )
            created = form_submission is None
            if form_submission is None:
                form_submission = FormSubmission(**form_submission_data.model_dump())
                session.add(form_submission)
            else:
                form_submission.response_json = form_submission_data.response_json
                form_submission.updated_at = datetime.now(ZoneInfo("America/Toronto")).replace(
                    tzinfo=None
                )
            await session.flush()

            if form_submission.form_id is None:
                await self._link_registrations(session, form_submission)

            await session.commit()
            await session.refresh(form_submission)
            return form_submission, created
        except FeedbackRefusedError:
            await session.rollback()
            raise
        except Exception as error:
            self.logger.error(f"Failed to save form submission: {error!s}")
            await session.rollback()
            raise error

    async def delete_form_submission(self, session: AsyncSession, form_submission_id: int) -> bool:
        """Delete form submission by ID"""
        try:
            statement = select(FormSubmission).where(FormSubmission.id == form_submission_id)
            result = await session.execute(statement)
            form_submission = result.scalars().first()

            if not form_submission:
                self.logger.error(f"FormSubmission with id {form_submission_id} not found")
                return False

            # unlink any registration that points at it
            await session.execute(
                update(Registration)
                .where(Registration.response_id == form_submission_id)  # type: ignore[arg-type]
                .values(response_id=None)
            )
            await session.delete(form_submission)
            await session.commit()
            return True
        except Exception as error:
            self.logger.error(f"Failed to delete entity: {error!s}")
            await session.rollback()
            raise error

    async def update_form_submission(
        self,
        session: AsyncSession,
        form_submission_id: int,
        form_submission_data: FormSubmissionUpdate,
    ) -> FormSubmission | None:
        """Update form submission by ID; raises ValueError if the new response does
        not match the event's form"""
        form_submission = await self.get_form_submission(session, form_submission_id)
        if not form_submission:
            return None

        updates = form_submission_data.model_dump(exclude_unset=True)
        if "response_json" in updates:
            await self._validate_response(
                session,
                form_submission.event_instance_id,
                form_submission.form_id,
                updates["response_json"],
            )
        try:
            for key, value in updates.items():
                setattr(form_submission, key, value)

            await session.commit()
            await session.refresh(form_submission)
            return form_submission
        except Exception as error:
            self.logger.error(f"Failed to update form submission: {error!s}")
            await session.rollback()
            raise error
