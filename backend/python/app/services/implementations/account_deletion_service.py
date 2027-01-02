import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.enum import RegistrationStatusEnum
from app.models.event import Event
from app.models.form_submission import FormSubmission
from app.models.registration import Registration
from app.models.strike import Strike
from app.models.user import User
from app.services.implementations.check_in_service import toronto_now
from app.services.implementations.registration_service import RegistrationService
from app.services.implementations.user_service import locked_user
from app.utilities.spots import lock_event
from app.utilities.unused_files import note_unused_files

# Every other column is cleared. The birth date keeps only its year
KEPT_COLUMNS = {
    "id",
    "role",
    "profile_type",
    "guardian_id",
    "gender",
    "city",
    "province",
    "date_of_birth",
    "created_at",
}


class AccountDeletionService:
    """Deletes people's accounts. Their row stays, without anything personal, for analytics"""

    def __init__(self, logger: logging.Logger):
        self.registration_service = RegistrationService(logger)

    async def delete_account(
        self, session: AsyncSession, user_id: int, now: datetime | None = None
    ) -> None:
        """Delete someone and their children, and give their upcoming spots away.

        Does nothing if they're already deleted.
        """
        now = now or toronto_now()
        events, people = await self._lock_events_and_people(session, user_id, now)
        user_ids = [person.id for person in people if person.id is not None]
        await self.registration_service.cancel_for_deleted_people(session, events, user_ids, now)

        answers = (
            col(FormSubmission.user_id).in_(user_ids),
            # With a form_id it's feedback, which stays
            col(FormSubmission.form_id).is_(None),
        )
        await session.execute(
            update(Registration)
            .where(col(Registration.response_id).in_(select(FormSubmission.id).where(*answers)))
            .values(response_id=None)
            .execution_options(synchronize_session=False)
        )
        await session.execute(
            delete(FormSubmission).where(*answers).execution_options(synchronize_session=False)
        )
        # Staff can write anything in these
        await session.execute(
            update(Strike)
            .where(col(Strike.user_id).in_(user_ids))
            .values(note=None, revoke_reason=None)
            .execution_options(synchronize_session=False)
        )
        note_unused_files(
            session, {person.profile_pic_key for person in people if person.profile_pic_key}
        )
        for person in people:
            for column in User.model_fields.keys() - KEPT_COLUMNS:
                setattr(person, column, None)
            if person.date_of_birth:
                person.date_of_birth = datetime(person.date_of_birth.year, 1, 1)
            person.updated_at = person.deleted_at = now
        await session.commit()

    async def _lock_events_and_people(
        self, session: AsyncSession, user_id: int, now: datetime
    ) -> tuple[list[Event], list[User]]:
        """The family, and the upcoming events they're signed up for.

        Events first, like a sign-up does, so the two can't deadlock.
        """
        while True:
            events = {}
            for event_id in await self._get_upcoming_event_ids(session, user_id, now):
                events[event_id] = await lock_event(session, event_id)
            person = (await session.execute(locked_user(user_id))).scalars().first()
            children = await session.execute(
                select(User)
                .where(User.guardian_id == user_id, col(User.deleted_at).is_(None))
                .order_by(col(User.id))
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            people = [person, *children.scalars()] if person else []
            # They may have signed up for something else before they were locked
            if events.keys() >= set(await self._get_upcoming_event_ids(session, user_id, now)):
                return [event for event in events.values() if event], people
            await session.rollback()

    async def _get_upcoming_event_ids(
        self, session: AsyncSession, user_id: int, now: datetime
    ) -> list[UUID]:
        result = await session.execute(
            select(Event.id)
            .join(Registration, col(Registration.event_instance_id) == col(Event.id))
            .join(User, col(User.id) == col(Registration.user_id))
            .where(
                or_(col(User.id) == user_id, col(User.guardian_id) == user_id),
                Registration.status != RegistrationStatusEnum.CANCELLED,
                Event.start_datetime > now,
            )
            .distinct()
            .order_by(col(Event.id))
        )
        return list(result.scalars())
