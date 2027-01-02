import logging
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.confirmation_requests import (
    ConfirmationRequest,
    ConfirmationRequestCreate,
    ConfirmationRequestUpdate,
)
from app.models.enum import ConfirmationRequestStatusEnum, RegistrationStatusEnum
from app.models.registration import Registration
from app.services.interfaces.confirmation_request_service import IConfirmationRequestService
from app.utilities.spots import lock_event

TIME_TO_REPLY = timedelta(hours=48)
REPLY_BEFORE_EVENT = timedelta(hours=24)


def calculate_confirmation_deadline(event_start: datetime, sent_at: datetime) -> datetime:
    """When people have to reply by.

    They get 48h, but not past 24h before the event. In the last 48h before the event they
    get half the time that's left instead.
    """
    time_left = event_start - sent_at
    return sent_at + min(TIME_TO_REPLY, max(time_left - REPLY_BEFORE_EVENT, time_left / 2))


def unanswered() -> ColumnElement[bool]:
    """Requests that still need an answer, if their registration is accepted.

    The same rule as `shown_status`.
    """
    return and_(
        col(ConfirmationRequest.confirmation_time).is_(None),
        col(ConfirmationRequest.email_status) != ConfirmationRequestStatusEnum.CONFIRMED,
    )


class RegistrationNotFoundError(ValueError):
    """The registration referenced by a confirmation request does not exist."""


class ConfirmationRequestAlreadyExistsError(ValueError):
    """A registration already has a confirmation request."""


class ConfirmationRequestService(IConfirmationRequestService):
    """Service for managing confirmation requests"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger

    async def get_confirmation_requests(
        self, session: AsyncSession, event_id: UUID | None = None
    ) -> list[ConfirmationRequest]:
        """Get confirmation requests, optionally filtered by event."""
        try:
            statement = select(ConfirmationRequest)
            if event_id is not None:
                registration_ids = select(Registration.id).where(
                    Registration.event_instance_id == event_id
                )
                statement = statement.where(
                    col(ConfirmationRequest.registration_id).in_(registration_ids)
                )
            result = await session.execute(statement)
            return list(result.scalars().all())
        except Exception as error:
            self.logger.error(f"Failed to get confirmation requests: {error!s}")
            raise error

    async def get_confirmation_request(
        self, session: AsyncSession, request_id: UUID
    ) -> ConfirmationRequest | None:
        """Get a confirmation request by ID"""
        try:
            statement = select(ConfirmationRequest).where(ConfirmationRequest.id == request_id)
            result = await session.execute(statement)
            confirmation_request = result.scalars().first()

            if not confirmation_request:
                self.logger.warning(f"Confirmation request with id {request_id} not found")
                return None

            return confirmation_request
        except Exception as error:
            self.logger.error(f"Failed to get confirmation request {request_id}: {error!s}")
            raise error

    async def add_for_group(
        self,
        session: AsyncSession,
        registrations: list[Registration],
        *,
        confirmed_at: datetime | None,
    ) -> None:
        """Stage a request for everyone in a group who doesn't have one; the caller commits.

        With `confirmed_at` they count as having confirmed then, so nobody is asked.
        """
        registration_ids = [r.id for r in registrations if r.id is not None]
        result = await session.execute(
            select(ConfirmationRequest.registration_id).where(
                col(ConfirmationRequest.registration_id).in_(registration_ids)
            )
        )
        already_added = set(result.scalars())
        status = (
            ConfirmationRequestStatusEnum.CONFIRMED
            if confirmed_at
            else ConfirmationRequestStatusEnum.PENDING
        )
        session.add_all(
            ConfirmationRequest(
                registration_id=registration_id,
                email_status=status,
                confirmation_time=confirmed_at,
            )
            for registration_id in registration_ids
            if registration_id not in already_added
        )

    async def confirm_group(self, session: AsyncSession, group_id: UUID, now: datetime) -> None:
        """Confirm everyone in a group who still has to. The caller locks the event, and commits."""
        result = await session.execute(
            select(ConfirmationRequest)
            .join(Registration, col(Registration.id) == col(ConfirmationRequest.registration_id))
            .where(
                Registration.group_id == group_id,
                Registration.status == RegistrationStatusEnum.ACCEPTED,
                unanswered(),
            )
            .execution_options(populate_existing=True)
        )
        # Loaded rows are saved in id order. One UPDATE could lock them in any order and deadlock
        for request in result.scalars():
            request.email_status = ConfirmationRequestStatusEnum.CONFIRMED
            request.confirmation_time = now
            request.updated_at = now

    async def confirm_by_checking_in(
        self, session: AsyncSession, user_id: int, event_id: UUID, now: datetime
    ) -> None:
        """Confirm this person's group, if they still have to. Commits."""
        result = await session.execute(
            select(Registration.group_id)
            .join(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .where(
                Registration.user_id == user_id,
                Registration.event_instance_id == event_id,
                Registration.status == RegistrationStatusEnum.ACCEPTED,
                unanswered(),
            )
        )
        group_id = result.scalar_one_or_none()
        if group_id is None:
            return
        await lock_event(session, event_id)
        await self.confirm_group(session, group_id, now)
        await session.commit()

    async def create_confirmation_request(
        self, session: AsyncSession, data: ConfirmationRequestCreate
    ) -> ConfirmationRequest:
        """Create a new confirmation request"""
        try:
            statement = select(Registration.id).where(Registration.id == data.registration_id)
            result = await session.execute(statement)
            if result.scalar_one_or_none() is None:
                raise RegistrationNotFoundError(
                    f"Registration {data.registration_id} does not exist"
                )

            confirmation_request = ConfirmationRequest(**data.model_dump())
            session.add(confirmation_request)
            await session.commit()
            await session.refresh(confirmation_request)
            return confirmation_request
        except RegistrationNotFoundError:
            await session.rollback()
            raise
        except IntegrityError as error:
            await session.rollback()
            existing_request = await session.execute(
                select(ConfirmationRequest.id).where(
                    ConfirmationRequest.registration_id == data.registration_id
                )
            )
            if existing_request.scalar_one_or_none() is not None:
                raise ConfirmationRequestAlreadyExistsError(
                    f"Registration {data.registration_id} already has a confirmation request"
                ) from error

            registration = await session.execute(
                select(Registration.id).where(Registration.id == data.registration_id)
            )
            if registration.scalar_one_or_none() is None:
                raise RegistrationNotFoundError(
                    f"Registration {data.registration_id} does not exist"
                ) from error

            self.logger.error(f"Failed to create confirmation request: {error!s}")
            raise
        except Exception as error:
            self.logger.error(f"Failed to create confirmation request: {error!s}")
            await session.rollback()
            raise error

    async def update_confirmation_request(
        self, session: AsyncSession, request_id: UUID, data: ConfirmationRequestUpdate
    ) -> ConfirmationRequest | None:
        """Update an existing confirmation request"""
        try:
            statement = select(ConfirmationRequest).where(ConfirmationRequest.id == request_id)
            result = await session.execute(statement)
            confirmation_request = result.scalars().first()

            if not confirmation_request:
                self.logger.warning(f"Confirmation request with id {request_id} not found")
                return None

            update_data = data.model_dump(exclude_unset=True)
            for field, value in update_data.items():
                setattr(confirmation_request, field, value)

            confirmation_request.updated_at = datetime.now(ZoneInfo("America/Toronto")).replace(
                tzinfo=None
            )

            await session.commit()
            await session.refresh(confirmation_request)
            return confirmation_request
        except Exception as error:
            self.logger.error(f"Failed to update confirmation request {request_id}: {error!s}")
            await session.rollback()
            raise error

    async def delete_confirmation_request(self, session: AsyncSession, request_id: UUID) -> bool:
        """Delete a confirmation request by ID"""
        try:
            statement = select(ConfirmationRequest).where(ConfirmationRequest.id == request_id)
            result = await session.execute(statement)
            confirmation_request = result.scalars().first()

            if not confirmation_request:
                self.logger.warning(f"Confirmation request with id {request_id} not found")
                return False

            await session.delete(confirmation_request)
            await session.commit()
            return True
        except Exception as error:
            self.logger.error(f"Failed to delete confirmation request {request_id}: {error!s}")
            await session.rollback()
            raise error
