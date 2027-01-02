import logging
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, exists, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlmodel import col, select

from app.models.attendance import Attendance
from app.models.confirmation import ConfirmationEventRead, ConfirmationRead
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import (
    ConfirmationRequestStatusEnum,
    ConfirmationStateEnum,
    EventStatusEnum,
    RegistrationStatusEnum,
    ShownStatusEnum,
)
from app.models.event import Event
from app.models.registration import Registration
from app.models.user import User
from app.services.implementations.check_in_service import EventNotFoundError
from app.services.implementations.confirmation_request_service import (
    ConfirmationRequestService,
    unanswered,
)
from app.services.implementations.strike_service import (
    STRIKES_REQUIRING_CONFIRMATION,
    StrikeService,
)
from app.services.implementations.waitlist_service import WaitlistService
from app.utilities.publishing import UNPUBLISHED
from app.utilities.shown_status import shown_status
from app.utilities.spots import lock_event

# How long before an event people with strikes are asked
ASK_WITHIN = timedelta(hours=72)
BETWEEN_REMINDERS = timedelta(hours=1)

# One person in a group, with their confirmation request and first name
Member = tuple[Registration, ConfirmationRequest | None, str | None]

REFUSALS = {
    ConfirmationStateEnum.CONFIRMED: "To give up your spot, cancel your registration",
    ConfirmationStateEnum.DECLINED: "You already gave up this spot",
    ConfirmationStateEnum.EXPIRED: "The time to answer has passed",
    ConfirmationStateEnum.CLOSED: "There's nothing left to answer for this event",
}


class ConfirmationNotFoundError(LookupError):
    """The link isn't for a group that was asked to confirm."""


class AnswerRefusedError(ValueError):
    """It's too late for this answer, or they already gave the other one."""


class RemindersRefusedError(ValueError):
    """The event has started or isn't published."""


class ConfirmationService:
    """Asks groups to confirm, takes their answers, and frees the spots of those who don't"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger
        self.confirmation_request_service = ConfirmationRequestService(logger)
        self.strike_service = StrikeService(logger)
        self.waitlist_service = WaitlistService(logger)

    async def get_confirmation(
        self, session: AsyncSession, group_id: UUID, now: datetime
    ) -> ConfirmationRead:
        """What the group's link shows. Changes nothing."""
        event, members = await self._get_group(session, group_id, lock=False)
        return _confirmation_read(event, members, now)

    async def confirm(
        self, session: AsyncSession, group_id: UUID, now: datetime
    ) -> ConfirmationRead:
        """Keep the spots of everyone in the group."""
        try:
            event, members = await self._get_group(session, group_id, lock=True)
            state = _state(event, members, now)
            if state == ConfirmationStateEnum.NEEDS_CONFIRMATION:
                await self.confirmation_request_service.confirm_group(session, group_id, now)
            elif state != ConfirmationStateEnum.CONFIRMED:
                raise AnswerRefusedError(REFUSALS[state])
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        return _confirmation_read(event, members, now)

    async def decline(
        self, session: AsyncSession, group_id: UUID, now: datetime
    ) -> ConfirmationRead:
        """Give up the spots of everyone in the group who hasn't confirmed, without a strike."""
        try:
            event, members = await self._get_group(session, group_id, lock=True)
            state = _state(event, members, now)
            if state == ConfirmationStateEnum.NEEDS_CONFIRMATION:
                _cancel(_unanswered(event, members), ConfirmationRequestStatusEnum.DECLINED, now)
                await self.waitlist_service.fill_spots(session, event, now)
            elif state != ConfirmationStateEnum.DECLINED:
                raise AnswerRefusedError(REFUSALS[state])
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        return _confirmation_read(event, members, now)

    async def ask_people_with_strikes(self, session: AsyncSession, now: datetime) -> None:
        """Make people with too many strikes confirm their spots at events that are coming up."""
        to_ask = await self._get_people_to_ask(session, now)
        for event_id in dict.fromkeys(registration.event_instance_id for registration in to_ask):
            try:
                await lock_event(session, event_id)
                groups: dict[UUID, list[Registration]] = {}
                for registration in await self._get_people_to_ask(session, now, event_id):
                    groups.setdefault(registration.group_id, []).append(registration)
                for group in groups.values():
                    await self.waitlist_service.ask_to_confirm(session, group, now)
                await session.commit()
            except Exception as error:
                self.logger.error(f"Couldn't ask people at event {event_id}: {error!s}")
                await session.rollback()

    async def release_unconfirmed(self, session: AsyncSession, now: datetime) -> int:
        """Free the spots of everyone who was asked and didn't answer in time. Returns how many.

        All of an event's spots are freed before any is given away, so a family can get in when
        several people are late.
        """
        released = 0
        overdue = await self._get_overdue(session, now)
        for event_id in dict.fromkeys(
            registration.event_instance_id for registration, _ in overdue
        ):
            try:
                event = await lock_event(session, event_id)
                if event is None:
                    continue
                overdue = await self._get_overdue(session, now, event_id)
                _cancel(overdue, ConfirmationRequestStatusEnum.RELEASED, now)
                await self.waitlist_service.fill_spots(session, event, now)
                await session.commit()
                released += len(overdue)
            except Exception as error:
                self.logger.error(f"Couldn't release spots at event {event_id}: {error!s}")
                await session.rollback()
        return released

    async def request_reminders(self, session: AsyncSession, event_id: UUID, now: datetime) -> int:
        """Have the next run remind everyone who was asked and hasn't answered. Returns how many."""
        try:
            event = await lock_event(session, event_id)
            if event is None:
                raise EventNotFoundError(f"Event with id {event_id} not found")
            if event.event_status != EventStatusEnum.PUBLISHED or event.start_datetime <= now:
                raise RemindersRefusedError("This event has started or isn't published")
            result = await session.execute(
                select(ConfirmationRequest)
                .join(
                    Registration, col(Registration.id) == col(ConfirmationRequest.registration_id)
                )
                .where(
                    Registration.event_instance_id == event_id,
                    Registration.status == RegistrationStatusEnum.ACCEPTED,
                    unanswered(),
                    ConfirmationRequest.email_status == ConfirmationRequestStatusEnum.SENT,
                    col(ConfirmationRequest.deadline) > now,
                    ~_someone_is_there(),
                    or_(
                        col(ConfirmationRequest.reminder_requested_at).is_(None),
                        col(ConfirmationRequest.reminder_requested_at) <= now - BETWEEN_REMINDERS,
                    ),
                )
                .execution_options(populate_existing=True)
            )
            requests = result.scalars().all()
            for request in requests:
                request.reminder_requested_at = now
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        return len(requests)

    async def _get_people_to_ask(
        self, session: AsyncSession, now: datetime, event_id: UUID | None = None
    ) -> list[Registration]:
        """Everyone with a spot at an event that is coming up and too many strikes, not yet asked"""
        statement = (
            select(Registration)
            .join(Event, col(Event.id) == col(Registration.event_instance_id))
            .outerjoin(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .where(
                Registration.status == RegistrationStatusEnum.ACCEPTED,
                col(ConfirmationRequest.id).is_(None),
                Event.event_status == EventStatusEnum.PUBLISHED,
                Event.start_datetime > now,
                Event.start_datetime <= now + ASK_WITHIN,
                ~_someone_is_there(),
            )
            .order_by(col(Registration.id))
            .execution_options(populate_existing=True)
        )
        if event_id is not None:
            statement = statement.where(Event.id == event_id)
        registrations = (await session.execute(statement)).scalars().all()
        strikes = await self.strike_service.count_active_strikes_for(
            session, [registration.user_id for registration in registrations], now
        )
        return [
            registration
            for registration in registrations
            if strikes[registration.user_id] >= STRIKES_REQUIRING_CONFIRMATION
        ]

    async def _get_overdue(
        self, session: AsyncSession, now: datetime, event_id: UUID | None = None
    ) -> list[tuple[Registration, ConfirmationRequest]]:
        """Spots at upcoming events whose deadline passed without an answer.

        Only if the email went out, so nobody loses a spot without having been asked.
        """
        statement = (
            select(Registration, ConfirmationRequest)
            .join(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .join(Event, col(Event.id) == col(Registration.event_instance_id))
            .where(
                Registration.status == RegistrationStatusEnum.ACCEPTED,
                unanswered(),
                ConfirmationRequest.email_status == ConfirmationRequestStatusEnum.SENT,
                col(ConfirmationRequest.deadline) <= now,
                Event.event_status == EventStatusEnum.PUBLISHED,
                Event.start_datetime > now,
                ~_someone_is_there(),
            )
            .order_by(col(Registration.id))
            .execution_options(populate_existing=True)
        )
        if event_id is not None:
            statement = statement.where(Event.id == event_id)
        return [
            (registration, request) for registration, request in await session.execute(statement)
        ]

    async def _get_group(
        self, session: AsyncSession, group_id: UUID, *, lock: bool
    ) -> tuple[Event, list[Member]]:
        """The event and everyone in the group. With `lock`, as they are once it's locked."""
        result = await session.execute(
            select(Registration.event_instance_id).where(Registration.group_id == group_id).limit(1)
        )
        event_id = result.scalar_one_or_none()
        event = None
        if event_id is not None:
            event = await (lock_event(session, event_id) if lock else session.get(Event, event_id))
        rows = await session.execute(
            select(Registration, ConfirmationRequest, User.first_name)
            .join(User, col(User.id) == col(Registration.user_id))
            .outerjoin(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .where(Registration.group_id == group_id)
            .order_by(col(Registration.id))
            .execution_options(populate_existing=True)
        )
        members: list[Member] = [
            (registration, request, first_name) for registration, request, first_name in rows
        ]
        if (
            event is None
            or event.event_status in UNPUBLISHED
            or not any(request for _, request, _ in members)
        ):
            raise ConfirmationNotFoundError(f"Nothing to confirm for {group_id}")
        return event, members


def _someone_is_there() -> ColumnElement[bool]:
    """Anyone in the registration's group is checked in, by QR code or by staff.

    That doesn't always confirm them: staff can do it, or they weren't asked yet.
    """
    member = aliased(Registration)
    return exists().where(
        col(member.group_id) == col(Registration.group_id),
        col(Attendance.user_id) == col(member.user_id),
        col(Attendance.event_instance_id) == col(Registration.event_instance_id),
        col(Attendance.attended_at).is_not(None),
    )


def _unanswered(
    event: Event, members: list[Member]
) -> list[tuple[Registration, ConfirmationRequest]]:
    return [
        (registration, request)
        for registration, request, _ in members
        if request is not None
        and shown_status(registration, event, request) == ShownStatusEnum.NEEDS_CONFIRMATION
    ]


def _state(event: Event, members: list[Member], now: datetime) -> ConfirmationStateEnum:
    if event.event_status != EventStatusEnum.PUBLISHED or event.start_datetime <= now:
        return ConfirmationStateEnum.CLOSED
    unanswered = [request for _, request in _unanswered(event, members)]
    if any(request.deadline is not None and request.deadline <= now for request in unanswered):
        return ConfirmationStateEnum.EXPIRED
    if unanswered:
        return ConfirmationStateEnum.NEEDS_CONFIRMATION
    if any(registration.status == RegistrationStatusEnum.ACCEPTED for registration, *_ in members):
        return ConfirmationStateEnum.CONFIRMED
    outcomes = {request.email_status for _, request, _ in members if request is not None}
    if ConfirmationRequestStatusEnum.RELEASED in outcomes:
        return ConfirmationStateEnum.EXPIRED
    if ConfirmationRequestStatusEnum.DECLINED in outcomes:
        return ConfirmationStateEnum.DECLINED
    return ConfirmationStateEnum.CLOSED


def _cancel(
    people: list[tuple[Registration, ConfirmationRequest]],
    outcome: ConfirmationRequestStatusEnum,
    now: datetime,
) -> None:
    """Free the spots of people who haven't confirmed. They get no strike for it."""
    for registration, request in people:
        registration.status = RegistrationStatusEnum.CANCELLED
        registration.cancelled_at = now
        registration.updated_at = now
        request.email_status = outcome
        request.updated_at = now


def _confirmation_read(event: Event, members: list[Member], now: datetime) -> ConfirmationRead:
    state = _state(event, members, now)
    deadlines = [request.deadline for _, request in _unanswered(event, members) if request.deadline]
    with_a_spot = [
        member for member in members if member[0].status == RegistrationStatusEnum.ACCEPTED
    ]
    return ConfirmationRead(
        state=state,
        deadline=min(deadlines, default=None)
        if state == ConfirmationStateEnum.NEEDS_CONFIRMATION
        else None,
        first_names=[first_name for *_, first_name in with_a_spot or members if first_name],
        event=ConfirmationEventRead.model_validate(event, from_attributes=True),
    )
