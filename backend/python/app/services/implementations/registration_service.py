import logging
from datetime import datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.config import settings
from app.models.enum import (
    EventRegistrationTypeEnum,
    RegistrationStatusEnum,
    SignUpModeEnum,
    StrikeReasonEnum,
)
from app.models.event import Event
from app.models.form_submission import FormSubmission
from app.models.registration import Registration, RegistrationCreate, RegistrationUpdate
from app.models.user import User
from app.services.implementations.check_in_service import EventNotFoundError, toronto_now
from app.services.implementations.confirmation_request_service import ConfirmationRequestService
from app.services.implementations.strike_service import StrikeService
from app.services.implementations.waiver_service import WaiverService
from app.services.interfaces.registration_service import IRegistrationService
from app.utilities.spots import get_spot_counts, lock_event, place_for


class SignUpRefusedError(ValueError):
    """The event's rules don't allow this sign-up."""


class UserNotFoundError(LookupError):
    """Someone in the sign-up does not exist."""


class RegistrationService(IRegistrationService):
    """Service for managing registrations"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger
        self.confirmation_request_service = ConfirmationRequestService(logger)
        self.strike_service = StrikeService(logger)
        self.waiver_service = WaiverService()

    async def get_registrations(
        self,
        session: AsyncSession,
        user_id: int | None = None,
        event_instance_id: UUID | None = None,
        status: RegistrationStatusEnum | None = None,
    ) -> list[Registration]:
        """Get all registrations, optionally filtered"""
        statement = select(Registration)
        if user_id is not None:
            statement = statement.where(Registration.user_id == user_id)
        if event_instance_id is not None:
            statement = statement.where(Registration.event_instance_id == event_instance_id)
        if status is not None:
            statement = statement.where(Registration.status == status)

        result = await session.execute(statement)
        return list(result.scalars().all())

    async def get_registration(
        self, session: AsyncSession, registration_id: int
    ) -> Registration | None:
        """Get registration by ID"""
        statement = select(Registration).where(Registration.id == registration_id)
        result = await session.execute(statement)
        registration = result.scalars().first()

        if not registration:
            self.logger.warning(f"Registration with id {registration_id} not found")
            return None

        return registration

    async def create_registrations(
        self,
        session: AsyncSession,
        data: RegistrationCreate,
        *,
        by_admin: bool,
        signed_by: int,
        now: datetime | None = None,
    ) -> list[Registration]:
        """Sign up one person or one family: all accepted, all waitlisted, or all refused.

        The caller must already have checked that the current user may act for everyone.
        Admins skip the registration window, the sign-up mode and the waiver. `signed_by` is
        who accepted it.
        """
        now = now or toronto_now()
        user_ids = list(dict.fromkeys(data.user_ids))
        try:
            event = await lock_event(session, data.event_instance_id)
            if event is None:
                raise EventNotFoundError(f"Event with id {data.event_instance_id} not found")
            self._check_event_takes_sign_ups(event, by_admin, now)
            people = await self._get_people(session, user_ids)
            await self._check_people_can_sign_up(session, event, people, by_admin)

            counts = (await get_spot_counts(session, [event.id]))[event.id]
            status = place_for(event, counts, len(people))
            if status is None:
                raise SignUpRefusedError("This event is full")
            accepted_waiver_id = data.accepted_waiver_template_id
            if accepted_waiver_id and event.waiver_template_id not in (None, accepted_waiver_id):
                raise SignUpRefusedError(
                    "This event's waiver has changed. Please read the new one and accept it"
                )
            if accepted_waiver_id:
                await self.waiver_service.add_acceptances(session, event, user_ids, signed_by, now)
            elif not by_admin and await self.waiver_service.people_not_covered(
                session, event, user_ids
            ):
                raise SignUpRefusedError("You need to accept the waiver for this event")

            response_ids = await self._get_response_ids(session, event.id, user_ids)
            group_id = uuid4()
            registrations = [
                Registration(
                    user_id=user_id,
                    event_instance_id=event.id,
                    group_id=group_id,
                    status=status,
                    registered_at=now,
                    response_id=response_ids.get(user_id),
                )
                for user_id in user_ids
            ]
            session.add_all(registrations)
            await session.flush()
            for registration in registrations:
                await self.confirmation_request_service.add_for_registration_if_required(
                    session, registration
                )
            await session.commit()
            return registrations
        except (EventNotFoundError, UserNotFoundError, SignUpRefusedError):
            await session.rollback()
            raise
        except Exception as error:
            self.logger.error(f"Failed to create registrations: {error!s}")
            await session.rollback()
            raise error

    def _check_event_takes_sign_ups(self, event: Event, by_admin: bool, now: datetime) -> None:
        if event.registration_type == EventRegistrationTypeEnum.DROPIN:
            raise SignUpRefusedError("This is a drop-in event, so there is no need to register")
        if event.event_status != "published":
            raise SignUpRefusedError("This event isn't open for registration")
        if event.start_datetime <= now:
            raise SignUpRefusedError("This event has already started")
        if by_admin:
            return
        if event.registration_opens_at is not None and now < event.registration_opens_at:
            raise SignUpRefusedError("Registration hasn't opened yet")
        if event.registration_closes_at is not None and now >= event.registration_closes_at:
            raise SignUpRefusedError("Registration has closed")

    async def _get_people(self, session: AsyncSession, user_ids: list[int]) -> list[User]:
        result = await session.execute(select(User).where(col(User.id).in_(user_ids)))
        users = {user.id: user for user in result.scalars()}
        for user_id in user_ids:
            if user_id not in users:
                raise UserNotFoundError(f"User with id {user_id} not found")
        return [users[user_id] for user_id in user_ids]

    async def _check_people_can_sign_up(
        self, session: AsyncSession, event: Event, people: list[User], by_admin: bool
    ) -> None:
        guardian_ids = {person.guardian_id or person.id for person in people}
        if len(guardian_ids) > 1:
            raise SignUpRefusedError("You can only sign up one family at a time")
        [guardian_id] = guardian_ids

        children = {person.id for person in people if person.guardian_id is not None}
        if not by_admin:
            if event.sign_up_mode == SignUpModeEnum.INDIVIDUAL and children:
                raise SignUpRefusedError("Children can't be registered for this event")
            if event.sign_up_mode == SignUpModeEnum.CHILD_ONLY and len(children) < len(people):
                raise SignUpRefusedError("Only children can be registered for this event")

        result = await session.execute(
            select(User)
            .join(Registration, col(Registration.user_id) == col(User.id))
            .where(
                Registration.event_instance_id == event.id,
                Registration.status != RegistrationStatusEnum.CANCELLED,
                or_(col(User.id) == guardian_id, col(User.guardian_id) == guardian_id),
            )
        )
        registered = {user.id: user for user in result.scalars()}
        if event.max_children is not None and children:
            registered_children = {
                user.id for user in registered.values() if user.guardian_id is not None
            }
            if len(children | registered_children) > event.max_children:
                raise SignUpRefusedError(
                    f"The most children one family can register for this event is "
                    f"{event.max_children}"
                )
        duplicates = [
            person.first_name or f"User {person.id}" for person in people if person.id in registered
        ]
        if duplicates:
            raise SignUpRefusedError(f"Already registered for this event: {', '.join(duplicates)}")
        if len(people) > event.max_attendees:
            raise SignUpRefusedError(
                f"This group is bigger than the event's capacity of {event.max_attendees}"
            )

    async def _get_response_ids(
        self, session: AsyncSession, event_id: UUID, user_ids: list[int]
    ) -> dict[int, int | None]:
        """Each person's answers to the event's registration form, if they've answered it."""
        result = await session.execute(
            select(FormSubmission).where(
                col(FormSubmission.user_id).in_(user_ids),
                FormSubmission.event_instance_id == event_id,
                col(FormSubmission.form_id).is_(None),
            )
        )
        return {submission.user_id: submission.id for submission in result.scalars()}

    async def update_registration(
        self,
        session: AsyncSession,
        registration_id: int,
        registration_data: RegistrationUpdate,
    ) -> Registration | None:
        """Update existing registration"""
        try:
            statement = select(Registration).where(Registration.id == registration_id)
            result = await session.execute(statement)
            registration = result.scalars().first()

            if not registration:
                self.logger.warning(f"Registration with id {registration_id} not found")
                return None

            # Enforce status transitions: waitlist -> accepted -> cancelled
            if (
                registration_data.status is not None
                and registration_data.status != registration.status
            ):
                allowed_transitions = {
                    RegistrationStatusEnum.WAITLIST: {RegistrationStatusEnum.ACCEPTED},
                    RegistrationStatusEnum.ACCEPTED: {RegistrationStatusEnum.CANCELLED},
                    RegistrationStatusEnum.CANCELLED: set(),
                }
                allowed = allowed_transitions.get(registration.status, set())
                if registration_data.status not in allowed:
                    raise ValueError(
                        f"Cannot transition status from {registration.status.value} "
                        f"to {registration_data.status.value}"
                    )

            is_cancelling = (
                registration_data.status == RegistrationStatusEnum.CANCELLED
                and registration.status != RegistrationStatusEnum.CANCELLED
            )

            update_data = registration_data.model_dump(exclude_unset=True)
            for field, value in update_data.items():
                setattr(registration, field, value)

            if is_cancelling:
                await self._record_cancellation(session, registration)

            registration.updated_at = datetime.now(ZoneInfo("America/Toronto")).replace(tzinfo=None)

            await session.commit()
            await session.refresh(registration)
            return registration
        except Exception as error:
            self.logger.error(f"Failed to update registration: {error!s}")
            await session.rollback()
            raise error

    async def _record_cancellation(self, session: AsyncSession, registration: Registration) -> None:
        """Set cancelled_at and is_late_cancellation, and stage a strike if it was late."""
        now = toronto_now()
        cancelled_at = registration.cancelled_at or now
        registration.cancelled_at = cancelled_at

        event = await session.get(Event, registration.event_instance_id)
        late_cutoff = timedelta(hours=settings.strike_late_cancellation_hours)
        registration.is_late_cancellation = (
            event is not None and event.start_datetime - cancelled_at < late_cutoff
        )
        if event is not None and registration.is_late_cancellation:
            await self.strike_service.add_registration_strike(
                session, registration, event, StrikeReasonEnum.LATE_CANCELLATION, now
            )

    async def delete_registration(self, session: AsyncSession, registration_id: int) -> bool:
        """Delete registration by ID"""
        try:
            statement = select(Registration).where(Registration.id == registration_id)
            result = await session.execute(statement)
            registration = result.scalars().first()

            if not registration:
                self.logger.warning(f"Registration with id {registration_id} not found")
                return False

            await session.delete(registration)
            await session.commit()
            return True
        except Exception as error:
            self.logger.error(f"Failed to delete registration: {error!s}")
            await session.rollback()
            raise error
