import logging
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.config import settings
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import (
    EventRegistrationTypeEnum,
    RegistrationStatusEnum,
    ShownStatusEnum,
    SignUpModeEnum,
    StrikeReasonEnum,
)
from app.models.event import Event
from app.models.event_type import EventType
from app.models.form_submission import FormSubmission
from app.models.registration import Registration, RegistrationCreate, RegistrationUpdate
from app.models.strike import Strike
from app.models.user import User
from app.services.implementations.check_in_service import EventNotFoundError, toronto_now
from app.services.implementations.confirmation_request_service import ConfirmationRequestService
from app.services.implementations.strike_service import StrikeService
from app.services.implementations.waitlist_service import WaitlistService
from app.services.implementations.waiver_service import WaiverService
from app.services.interfaces.registration_service import IRegistrationService
from app.utilities.shown_status import shown_status
from app.utilities.spots import get_spot_counts, lock_event, place_for


class SignUpRefusedError(ValueError):
    """The event's rules don't allow this sign-up."""


class RegistrationChangeRefusedError(ValueError):
    """The registration or its event is no longer in a state that allows this change."""


class UserNotFoundError(LookupError):
    """Someone in the sign-up does not exist."""


class RegistrationService(IRegistrationService):
    """Service for managing registrations"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger
        self.confirmation_request_service = ConfirmationRequestService(logger)
        self.strike_service = StrikeService(logger)
        self.waitlist_service = WaitlistService(logger)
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
        result = await session.execute(
            select(User)
            .where(col(User.id).in_(user_ids), col(User.deleted_at).is_(None))
            # Nobody can delete their account until this sign-up is saved. Parents first, like
            # deleting does, so the two can't deadlock
            .order_by(col(User.guardian_id).is_not(None), col(User.id))
            .with_for_update(read=True, key_share=True)
        )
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

    async def _lock_registration(
        self, session: AsyncSession, registration_id: int
    ) -> tuple[Registration, Event] | None:
        """The registration as it is once its event is locked, or None if it doesn't exist."""
        result = await session.execute(
            select(Registration.event_instance_id).where(Registration.id == registration_id)
        )
        event_id = result.scalar_one_or_none()
        event = await lock_event(session, event_id) if event_id else None
        # It may have changed, or been deleted, while waiting for the lock
        registration = await session.get(Registration, registration_id, populate_existing=True)
        if event is None or registration is None:
            self.logger.warning(f"Registration with id {registration_id} not found")
            return None
        return registration, event

    async def cancel_registration(
        self, session: AsyncSession, registration_id: int, now: datetime | None = None
    ) -> Registration | None:
        """Cancel one person's registration before the event, and give their spot away.

        The caller must already have checked that the current user may act for them.
        """
        now = now or toronto_now()
        try:
            locked = await self._lock_registration(session, registration_id)
            if locked is None:
                return None
            registration, event = locked
            if registration.status == RegistrationStatusEnum.CANCELLED:
                raise RegistrationChangeRefusedError("This registration is already cancelled")
            if event.start_datetime <= now:
                raise RegistrationChangeRefusedError("This event has already started")
            registration.cancelled_at = now
            await self._record_cancellation(session, registration, event, now)
            await self.waitlist_service.fill_spots(session, event, now)
            await session.commit()
            return registration
        except RegistrationChangeRefusedError:
            await session.rollback()
            raise
        except Exception as error:
            self.logger.error(f"Failed to cancel registration: {error!s}")
            await session.rollback()
            raise error

    async def cancel_for_deleted_people(
        self, session: AsyncSession, events: list[Event], user_ids: list[int], now: datetime
    ) -> None:
        """Cancel these people's registrations without strikes, and give their spots away.

        The caller has locked the events, and commits.
        """
        for event in events:
            result = await session.execute(
                select(Registration)
                .where(
                    Registration.event_instance_id == event.id,
                    col(Registration.user_id).in_(user_ids),
                    Registration.status != RegistrationStatusEnum.CANCELLED,
                )
                .order_by(col(Registration.id))
            )
            for registration in result.scalars():
                await self._record_cancellation(session, registration, event, now, strike=False)
            # Once, so a waiting family can get a whole family's spots
            await self.waitlist_service.fill_spots(session, event, now)

    async def update_registration(
        self,
        session: AsyncSession,
        registration_id: int,
        registration_data: RegistrationUpdate,
    ) -> Registration | None:
        """Update existing registration.

        Accepting someone from the waitlist accepts everyone waiting in their group.
        """
        now = toronto_now()
        try:
            locked = await self._lock_registration(session, registration_id)
            if locked is None:
                return None
            registration, event = locked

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

            update_data = registration_data.model_dump(exclude_unset=True)
            changes_status = registration_data.status not in (None, registration.status)
            if changes_status:
                del update_data["status"]
            for field, value in update_data.items():
                setattr(registration, field, value)
            registration.updated_at = now

            if changes_status:
                if registration_data.status == RegistrationStatusEnum.CANCELLED:
                    await self._record_cancellation(session, registration, event, now)
                    await self.waitlist_service.fill_spots(session, event, now)
                else:
                    await self._accept_group(session, registration, event, now)

            await session.commit()
            await session.refresh(registration)
            return registration
        except Exception as error:
            self.logger.error(f"Failed to update registration: {error!s}")
            await session.rollback()
            raise error

    async def _accept_group(
        self, session: AsyncSession, registration: Registration, event: Event, now: datetime
    ) -> None:
        """Accept everyone waiting in this person's group, with nothing left to confirm."""
        if event.event_status != "published" or event.start_datetime <= now:
            raise RegistrationChangeRefusedError("This event has started or isn't published")
        result = await session.execute(
            select(Registration).where(
                Registration.group_id == registration.group_id,
                Registration.status == RegistrationStatusEnum.WAITLIST,
            )
        )
        group = list(result.scalars())
        counts = (await get_spot_counts(session, [event.id]))[event.id]
        if len(group) > event.max_attendees - counts.accepted:
            raise RegistrationChangeRefusedError("There aren't enough spots for this group")
        for member in group:
            member.status = RegistrationStatusEnum.ACCEPTED
            member.updated_at = now
        await self.confirmation_request_service.add_for_group(session, group, confirmed_at=now)

    async def _record_cancellation(
        self,
        session: AsyncSession,
        registration: Registration,
        event: Event,
        now: datetime,
        *,
        strike: bool = True,
    ) -> None:
        """Cancel the registration, and stage a strike if they gave up a spot late.

        There's no strike if they were waitlisted, still had to confirm or are checked in, or
        without `strike`.
        """
        result = await session.execute(
            select(ConfirmationRequest).where(
                ConfirmationRequest.registration_id == registration.id
            )
        )
        had_a_spot = shown_status(registration, event, result.scalars().first()) in (
            ShownStatusEnum.ACCEPTED,
            ShownStatusEnum.CONFIRMED,
        )
        event_type = (
            await session.get(EventType, event.event_type_id) if event.event_type_id else None
        )
        late_cutoff = timedelta(
            hours=event_type.cancellation_cutoff_hours
            if event_type
            else settings.strike_late_cancellation_hours
        )

        registration.status = RegistrationStatusEnum.CANCELLED
        registration.cancelled_at = registration.cancelled_at or now
        registration.updated_at = now
        registration.is_late_cancellation = (
            event.event_status != "cancelled"
            and event.start_datetime - registration.cancelled_at < late_cutoff
        )
        checked_in = await session.execute(
            select(Attendance.id).where(
                Attendance.user_id == registration.user_id,
                Attendance.event_instance_id == event.id,
                col(Attendance.attended_at).is_not(None),
            )
        )
        if (
            strike
            and registration.is_late_cancellation
            and had_a_spot
            and checked_in.first() is None
        ):
            await self.strike_service.add_registration_strike(
                session, registration, event, StrikeReasonEnum.LATE_CANCELLATION, now
            )

    async def delete_registration(self, session: AsyncSession, registration_id: int) -> bool:
        """Delete registration by ID, unless it has a strike"""
        try:
            locked = await self._lock_registration(session, registration_id)
            if locked is None:
                return False
            registration, event = locked
            strike = await session.execute(
                select(Strike.id).where(Strike.registration_id == registration_id)
            )
            if strike.first() is not None:
                raise RegistrationChangeRefusedError(
                    "This registration has a strike. Cancel it instead"
                )

            await session.execute(
                delete(ConfirmationRequest).where(
                    col(ConfirmationRequest.registration_id) == registration_id
                )
            )
            await session.delete(registration)
            await self.waitlist_service.fill_spots(session, event, toronto_now())
            await session.commit()
            return True
        except Exception as error:
            self.logger.error(f"Failed to delete registration: {error!s}")
            await session.rollback()
            raise error
