from abc import ABC, abstractmethod
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.confirmation_requests import (
    ConfirmationRequest,
    ConfirmationRequestCreate,
    ConfirmationRequestUpdate,
)
from app.models.registration import Registration


class IConfirmationRequestService(ABC):
    """A class to handle CRUD functionality for confirmation requests"""

    @abstractmethod
    async def get_confirmation_requests(
        self, session: AsyncSession, event_id: UUID | None = None
    ) -> list[ConfirmationRequest]:
        pass

    @abstractmethod
    async def get_confirmation_request(
        self, session: AsyncSession, request_id: UUID
    ) -> ConfirmationRequest | None:
        pass

    @abstractmethod
    async def add_for_group(
        self,
        session: AsyncSession,
        registrations: list[Registration],
        *,
        confirmed_at: datetime | None,
    ) -> None:
        pass

    @abstractmethod
    async def confirm_group(self, session: AsyncSession, group_id: UUID, now: datetime) -> None:
        pass

    @abstractmethod
    async def confirm_by_checking_in(
        self, session: AsyncSession, user_id: int, event_id: UUID, now: datetime
    ) -> None:
        pass

    @abstractmethod
    async def create_confirmation_request(
        self, session: AsyncSession, data: ConfirmationRequestCreate
    ) -> ConfirmationRequest:
        pass

    @abstractmethod
    async def update_confirmation_request(
        self, session: AsyncSession, request_id: UUID, data: ConfirmationRequestUpdate
    ) -> ConfirmationRequest | None:
        pass

    @abstractmethod
    async def delete_confirmation_request(self, session: AsyncSession, request_id: UUID) -> bool:
        pass
