import logging
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.event_type import EventType, EventTypeCreate, EventTypeUpdate
from app.services.interfaces.event_type_service import IEventTypeService
from app.utilities.references import check_ids_exist
from app.utilities.registration_window import check_default_window
from app.utilities.unused_files import note_unused_files


class EventTypeService(IEventTypeService):
    """Service for managing event types"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger

    async def get_event_types(self, session: AsyncSession) -> list[EventType]:
        """Get all event types"""
        statement = select(EventType)
        result = await session.execute(statement)
        return list(result.scalars().all())

    async def get_event_type(self, session: AsyncSession, event_type_id: UUID) -> EventType | None:
        """Get event type by ID"""
        statement = select(EventType).where(EventType.id == event_type_id)
        result = await session.execute(statement)
        event_type = result.scalars().first()

        if not event_type:
            self.logger.error(f"Event type with id {event_type_id} not found")
            return None

        return event_type

    async def create_event_type(
        self, session: AsyncSession, event_type_data: EventTypeCreate
    ) -> EventType:
        """Create new event type"""
        try:
            data = event_type_data.model_dump()
            await check_ids_exist(session, data)
            event_type = EventType(**data)
            session.add(event_type)
            await session.commit()
            await session.refresh(event_type)
            return event_type
        except IntegrityError as error:
            await session.rollback()
            self.logger.warning(f"Duplicate event type name on create: {event_type_data.name}")
            raise ValueError(
                f"Event type with name {event_type_data.name} already exists"
            ) from error
        except Exception as error:
            self.logger.error(f"Failed to create event type: {error!s}")
            await session.rollback()
            raise error

    async def update_event_type(
        self, session: AsyncSession, event_type_id: UUID, event_type_data: EventTypeUpdate
    ) -> EventType | None:
        """Update existing event type"""
        try:
            statement = select(EventType).where(EventType.id == event_type_id).with_for_update()
            result = await session.execute(statement)
            event_type = result.scalars().first()

            if not event_type:
                self.logger.error(f"Event type with id {event_type_id} not found")
                return None

            update_data = event_type_data.model_dump(exclude_unset=True, exclude_none=True)
            await check_ids_exist(session, update_data)
            if "notification_body" in event_type_data.model_fields_set:
                body = event_type_data.notification_body
                update_data["notification_body"] = (body.strip() or None) if body else None
            for field in (
                "max_children",
                "registration_opens_hours_before",
                "registration_closes_hours_before",
            ):
                if field in event_type_data.model_fields_set:
                    update_data[field] = getattr(event_type_data, field)
            previous_image = event_type.headline_image_key
            for field, value in update_data.items():
                setattr(event_type, field, value)
            if event_type.headline_image_key != previous_image:
                note_unused_files(session, {previous_image})
            check_default_window(
                event_type.registration_type,
                event_type.registration_opens_hours_before,
                event_type.registration_closes_hours_before,
            )

            await session.commit()
            await session.refresh(event_type)
            return event_type
        except IntegrityError as error:
            await session.rollback()
            self.logger.warning(f"Duplicate event type name on update: {event_type_data.name}")
            raise ValueError(
                f"Event type with name {event_type_data.name} already exists"
            ) from error
        except Exception as error:
            self.logger.error(f"Failed to update event type: {error!s}")
            await session.rollback()
            raise error

    async def delete_event_type(self, session: AsyncSession, event_type_id: UUID) -> bool:
        """Delete event type by ID"""
        try:
            statement = select(EventType).where(EventType.id == event_type_id).with_for_update()
            result = await session.execute(statement)
            event_type = result.scalars().first()

            if not event_type:
                self.logger.error(f"Event type with id {event_type_id} not found")
                return False

            note_unused_files(session, {event_type.headline_image_key})
            await session.delete(event_type)
            await session.commit()
            return True
        except Exception as error:
            self.logger.error(f"Failed to delete event type: {error!s}")
            await session.rollback()
            raise error
