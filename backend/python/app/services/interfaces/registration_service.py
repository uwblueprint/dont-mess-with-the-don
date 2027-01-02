from abc import ABC, abstractmethod
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enum import RegistrationStatusEnum
from app.models.registration import Registration, RegistrationCreate, RegistrationUpdate


class IRegistrationService(ABC):
    """Interface to handle CRUD functionality for registrations"""

    @abstractmethod
    async def get_registrations(
        self,
        session: AsyncSession,
        user_id: int | None = None,
        event_instance_id: UUID | None = None,
        status: RegistrationStatusEnum | None = None,
    ) -> list[Registration]:
        pass

    @abstractmethod
    async def get_registration(
        self, session: AsyncSession, registration_id: int
    ) -> Registration | None:
        pass

    @abstractmethod
    async def create_registrations(
        self,
        session: AsyncSession,
        data: RegistrationCreate,
        *,
        by_admin: bool,
        signed_by: int,
        now: datetime | None = None,
    ) -> list[Registration]:
        pass

    @abstractmethod
    async def cancel_registration(
        self, session: AsyncSession, registration_id: int, now: datetime | None = None
    ) -> Registration | None:
        pass

    @abstractmethod
    async def update_registration(
        self,
        session: AsyncSession,
        registration_id: int,
        registration_data: RegistrationUpdate,
    ) -> Registration | None:
        pass

    @abstractmethod
    async def delete_registration(self, session: AsyncSession, registration_id: int) -> bool:
        pass
