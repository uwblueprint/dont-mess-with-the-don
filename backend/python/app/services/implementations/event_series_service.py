import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.event_series import EventSeries, EventSeriesCreate, EventSeriesUpdate
from app.services.interfaces.event_series_service import IEventSeriesService
from app.utilities.references import check_ids_exist
from app.utilities.registration_window import check_default_window
from app.utilities.unused_files import note_unused_files


class EventSeriesService(IEventSeriesService):
    """Service for managing event series"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger

    async def get_event_series_list(self, session: AsyncSession) -> list[EventSeries]:
        """Get all event series"""
        statement = select(EventSeries)
        result = await session.execute(statement)
        return list(result.scalars().all())

    async def get_event_series(
        self, session: AsyncSession, event_series_id: UUID
    ) -> EventSeries | None:
        """Get event series by ID"""
        statement = select(EventSeries).where(EventSeries.id == event_series_id)
        result = await session.execute(statement)
        event_series = result.scalars().first()

        if not event_series:
            self.logger.error(f"Event series with id {event_series_id} not found")
            return None

        return event_series

    async def create_event_series(
        self, session: AsyncSession, event_series_data: EventSeriesCreate
    ) -> EventSeries:
        """Create new event series"""
        try:
            data = event_series_data.model_dump()
            await check_ids_exist(session, data)
            event_series = EventSeries(**data)
            session.add(event_series)
            await session.commit()
            await session.refresh(event_series)
            return event_series
        except Exception as error:
            self.logger.error(f"Failed to create event series: {error!s}")
            await session.rollback()
            raise error

    async def update_event_series(
        self, session: AsyncSession, event_series_id: UUID, event_series_data: EventSeriesUpdate
    ) -> EventSeries | None:
        """Update existing event series"""
        try:
            statement = (
                select(EventSeries).where(EventSeries.id == event_series_id).with_for_update()
            )
            result = await session.execute(statement)
            event_series = result.scalars().first()

            if not event_series:
                self.logger.error(f"Event series with id {event_series_id} not found")
                return None

            update_data = event_series_data.model_dump(exclude_unset=True)
            await check_ids_exist(session, update_data)
            previous_image = event_series.headline_image_key
            for field, value in update_data.items():
                setattr(event_series, field, value)
            if event_series.headline_image_key != previous_image:
                note_unused_files(session, {previous_image})
            check_default_window(
                event_series.registration_type,
                event_series.registration_opens_hours_before,
                event_series.registration_closes_hours_before,
            )

            await session.commit()
            await session.refresh(event_series)
            return event_series
        except Exception as error:
            self.logger.error(f"Failed to update event series: {error!s}")
            await session.rollback()
            raise error

    async def delete_event_series(self, session: AsyncSession, event_series_id: UUID) -> bool:
        """Delete event series by ID"""
        try:
            statement = (
                select(EventSeries).where(EventSeries.id == event_series_id).with_for_update()
            )
            result = await session.execute(statement)
            event_series = result.scalars().first()

            if not event_series:
                self.logger.error(f"Event series with id {event_series_id} not found")
                return False

            note_unused_files(session, {event_series.headline_image_key})
            await session.delete(event_series)
            await session.commit()
            return True
        except Exception as error:
            self.logger.error(f"Failed to delete event series: {error!s}")
            await session.rollback()
            raise error
