import logging
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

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
from app.services.implementations.confirmation_request_service import ConfirmationRequestService
from app.services.implementations.waitlist_service import WaitlistService
from app.utilities.publishing import UNPUBLISHED
from app.utilities.shown_status import shown_status
from app.utilities.spots import lock_event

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


class ConfirmationService:
    """Shows a group what they have to confirm, and takes their answer"""

    def __init__(self, logger: logging.Logger):
        self.confirmation_request_service = ConfirmationRequestService(logger)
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
                _cancel_unanswered(event, members, ConfirmationRequestStatusEnum.DECLINED, now)
                await self.waitlist_service.fill_spots(session, event, now)
            elif state != ConfirmationStateEnum.DECLINED:
                raise AnswerRefusedError(REFUSALS[state])
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        return _confirmation_read(event, members, now)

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


def _cancel_unanswered(
    event: Event, members: list[Member], outcome: ConfirmationRequestStatusEnum, now: datetime
) -> None:
    """Free the spots of everyone who hasn't confirmed. They get no strike for it."""
    for registration, request in _unanswered(event, members):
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
