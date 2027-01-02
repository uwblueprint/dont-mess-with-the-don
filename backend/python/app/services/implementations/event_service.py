import logging
from datetime import datetime, time
from uuid import UUID

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.enum import EventRegistrationTypeEnum, EventSeriesStatusEnum, EventStatusEnum
from app.models.event import Event, EventCreate, EventUpdate
from app.models.event_series import EventSeries
from app.models.event_type import EventType
from app.services.implementations.check_in_service import toronto_now
from app.services.implementations.waitlist_service import WaitlistService
from app.utilities.publishing import UNPUBLISHED, check_publish_at
from app.utilities.recurrence import occurrence_datetimes, starts_without_an_event
from app.utilities.references import check_ids_exist
from app.utilities.registration_window import check_event_times, check_event_window
from app.utilities.spots import get_spot_counts, lock_event
from app.utilities.unused_files import note_unused_files


class RegistrationTypeLockedError(ValueError):
    """The registration type can't change because someone is already registered."""


class LotteryDrawRefusedError(ValueError):
    """The lottery can't be drawn, or already was."""


class SeriesEventDeleteRefusedError(ValueError):
    """The event's series would create it again, so it can't be deleted."""


class UnpublishRefusedError(ValueError):
    """The event can't go back to draft or scheduled because people have signed up."""


class EventService:
    """Service for managing events"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger
        self.waitlist_service = WaitlistService(logger)

    async def get_events(
        self,
        session: AsyncSession,
        status: str | None = None,
        event_type: UUID | None = None,
        location: str | None = None,
        starts_after: datetime | None = None,
        starts_before: datetime | None = None,
    ) -> list[Event]:
        """Get all events"""
        statement = select(Event)
        if status is not None:
            statement = statement.where(Event.event_status == status)
        if event_type is not None:
            statement = statement.where(Event.event_type_id == event_type)
        if location is not None:
            statement = statement.where(func.lower(Event.location) == location.lower())
        if starts_after is not None:
            statement = statement.where(Event.start_datetime >= starts_after)
        if starts_before is not None:
            statement = statement.where(Event.start_datetime <= starts_before)

        result = await session.execute(statement)
        return list(result.scalars().all())

    async def get_event(self, session: AsyncSession, event_id: UUID) -> Event | None:
        """Get event by ID"""
        statement = select(Event).where(Event.id == event_id)
        result = await session.execute(statement)
        event = result.scalars().first()

        if not event:
            self.logger.error(f"Event with id {event_id} not found")
            return None

        return event

    async def default_notification_body(
        self, session: AsyncSession, event_type_id: UUID | None
    ) -> str | None:
        """Most recent non-empty blast for this type, else the type's default.

        Also used by the recurring-event job, so generated events get the same default.
        """
        if event_type_id is None:
            return None

        latest = await session.execute(
            select(Event.notification_body)
            .where(Event.event_type_id == event_type_id)
            .where(func.trim(Event.notification_body) != "")
            .order_by(col(Event.created_at).desc(), col(Event.id).desc())
            .limit(1)
        )
        body = latest.scalar_one_or_none()
        if body and body.strip():
            return body.strip()

        event_type = await session.get(EventType, event_type_id)
        if event_type is None or not event_type.notification_body:
            return None
        fallback = event_type.notification_body.strip()
        return fallback or None

    async def create_event(self, session: AsyncSession, event_data: EventCreate) -> Event:
        """Create new event"""
        try:
            data = event_data.model_dump()
            await check_ids_exist(session, data)
            provided = data.get("notification_body")
            if provided is None or not provided.strip():
                data["notification_body"] = await self.default_notification_body(
                    session, event_data.event_type_id
                )
            else:
                data["notification_body"] = provided.strip()
            event = Event(**data)
            check_publish_at(event, toronto_now(), rescheduled=True)
            session.add(event)
            await session.commit()
            await session.refresh(event)
            return event
        except Exception as error:
            self.logger.error(f"Failed to create event: {error!s}")
            await session.rollback()
            raise error

    async def update_event(
        self, session: AsyncSession, event_id: UUID, event_data: EventUpdate
    ) -> Event | None:
        """Update existing event"""
        try:
            event = await lock_event(session, event_id)

            if not event:
                self.logger.error(f"Event with id {event_id} not found")
                return None

            update_data = event_data.model_dump(exclude_unset=True)
            await check_ids_exist(session, update_data)
            new_type = update_data.get("registration_type", event.registration_type)
            if new_type != event.registration_type:
                counts = (await get_spot_counts(session, [event_id]))[event_id]
                if counts.accepted or counts.waitlisted:
                    raise RegistrationTypeLockedError(
                        "The registration type can't change once someone has registered"
                    )
            new_status = update_data.get("event_status", event.event_status)
            if new_status in UNPUBLISHED and event.event_status not in UNPUBLISHED:
                counts = (await get_spot_counts(session, [event_id]))[event_id]
                if counts.accepted or counts.waitlisted:
                    raise UnpublishRefusedError(
                        "People have signed up for this event. Cancel it instead"
                    )
            if "notification_body" in update_data:
                body = update_data["notification_body"]
                update_data["notification_body"] = (body.strip() or None) if body else None
            if update_data.get("event_series_id", event.event_series_id) != event.event_series_id:
                event.series_date = None
            previous_publish_at = event.publish_at
            previous_files = _files(event)
            for field, value in update_data.items():
                setattr(event, field, value)
            note_unused_files(session, previous_files - _files(event))
            rescheduled = event.publish_at != previous_publish_at
            check_publish_at(event, toronto_now(), rescheduled=rescheduled)
            check_event_times(event.start_datetime, event.end_datetime)
            check_event_window(
                event.registration_type,
                event.registration_opens_at,
                event.registration_closes_at,
                event.start_datetime,
            )
            await self.waitlist_service.fill_spots(session, event, toronto_now())

            await session.commit()
            await session.refresh(event)
            return event
        except Exception as error:
            self.logger.error(f"Failed to update event: {error!s}")
            await session.rollback()
            raise error

    async def draw_lottery(self, session: AsyncSession, event_id: UUID) -> Event | None:
        """Give a lottery's spots to random groups. Everyone else stays on the waitlist."""
        try:
            event = await lock_event(session, event_id)

            if not event:
                self.logger.error(f"Event with id {event_id} not found")
                return None

            now = toronto_now()
            if event.registration_type != EventRegistrationTypeEnum.LOTTERY:
                raise LotteryDrawRefusedError("This event isn't a lottery")
            if event.lottery_drawn_at is not None:
                raise LotteryDrawRefusedError("This lottery has already been drawn")
            if event.event_status != "published" or event.start_datetime <= now:
                raise LotteryDrawRefusedError("This event has started or isn't published")
            if now < (event.registration_closes_at or event.start_datetime):
                raise LotteryDrawRefusedError("Entries for this lottery are still open")

            # fill_spots does nothing until this is set
            event.lottery_drawn_at = now
            await self.waitlist_service.fill_spots(session, event, now)

            await session.commit()
            await session.refresh(event)
            return event
        except Exception as error:
            self.logger.error(f"Failed to draw lottery: {error!s}")
            await session.rollback()
            raise error

    async def delete_event(self, session: AsyncSession, event_id: UUID) -> bool:
        """Delete event by ID"""
        try:
            event = await lock_event(session, event_id)

            if not event:
                self.logger.error(f"Event with id {event_id} not found")
                return False

            if event.event_series_id is not None:
                series = await session.get_one(EventSeries, event.event_series_id)
                if await _would_be_created_again(session, event, series, toronto_now()):
                    raise SeriesEventDeleteRefusedError(
                        "This event's series would create it again. Cancel the event instead"
                    )

            note_unused_files(session, _files(event))
            await session.delete(event)
            await session.commit()
            return True
        except Exception as error:
            self.logger.error(f"Failed to delete event: {error!s}")
            await session.rollback()
            raise error

    async def publish_due_events(self, session: AsyncSession, now: datetime) -> int:
        """Publish every scheduled event whose `publish_at` has passed. Returns how many.

        One statement, so if staff are saving an event, Postgres waits and checks it again.
        """
        result = await session.execute(
            update(Event)
            .where(
                col(Event.event_status) == EventStatusEnum.SCHEDULED, col(Event.publish_at) <= now
            )
            .values(event_status=EventStatusEnum.PUBLISHED, publish_at=None)
            .returning(col(Event.id))
        )
        published = len(result.all())
        await session.commit()
        return published


def _files(event: Event) -> set[str]:
    """The keys of every file the event uses."""
    return {event.headline_image_key, *(event.post_event_photo_keys or [])}


async def _would_be_created_again(
    session: AsyncSession, event: Event, series: EventSeries, now: datetime
) -> bool:
    """Whether the recurring-event job would make this event again if it was deleted."""
    if not series.is_active or series.event_status != EventSeriesStatusEnum.PUBLISHED:
        return False
    day = event.series_date or event.start_datetime.date()
    try:
        starts = occurrence_datetimes(
            series,
            max(now, datetime.combine(day, time.min)),
            datetime.combine(day, time.max),
        )
    except (TypeError, ValueError):
        # The job skips a series with an invalid rule
        return False
    if event.series_date is None:
        starts = [start for start in starts if start == event.start_datetime]
    return bool(await starts_without_an_event(session, series, starts, ignoring=event.id))
