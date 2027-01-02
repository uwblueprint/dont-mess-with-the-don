"""Generate dated events from active, published recurring event series."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from sqlmodel import col, select

from app import models
from app.config import settings
from app.dependencies.services import get_event_service, get_logger
from app.models.enum import EventSeriesStatusEnum, EventStatusEnum
from app.models.event import Event
from app.models.event_series import EventSeries


def _local_now() -> datetime:
    """Return the scheduler's local time as the naive datetime stored by the app."""
    return datetime.now(ZoneInfo(settings.scheduler_timezone)).replace(tzinfo=None)


def _series_start(series: EventSeries, fallback: datetime) -> datetime:
    """Anchor the RRULE at `starts_on`, or else the creation date, and the start time."""
    anchor = series.starts_on or (series.created_at or fallback).date()
    return datetime.combine(anchor, series.start_time)


def occurrence_datetimes(
    series: EventSeries, window_start: datetime, window_end: datetime
) -> list[datetime]:
    """Expand a series' RRULE into occurrence starts within the requested window."""
    rule = rrulestr(series.recurrence, dtstart=_series_start(series, window_start))
    return list(rule.between(window_start, window_end, inc=True))


def _hours_before(start_datetime: datetime, hours: int | None) -> datetime | None:
    return None if hours is None else start_datetime - timedelta(hours=hours)


def _event_from_series(
    series: EventSeries, start_datetime: datetime, notification_body: str | None
) -> Event:
    """Create one dated event from the fields shared by an event series."""
    end_datetime = datetime.combine(start_datetime.date(), series.end_time)
    if end_datetime <= start_datetime:
        end_datetime += timedelta(days=1)

    return Event(
        name=series.name,
        description=series.description,
        location=series.location,
        max_attendees=series.max_attendees,
        event_status=EventStatusEnum.PUBLISHED,
        event_type_id=series.event_type_id,
        headline_image_key=series.headline_image_key,
        start_datetime=start_datetime,
        end_datetime=end_datetime,
        notes=series.notes,
        event_series_id=series.id,
        waiver_template_id=series.waiver_template_id,
        notification_body=notification_body,
        registration_type=series.registration_type,
        max_waitlist=series.max_waitlist,
        registration_opens_at=_hours_before(start_datetime, series.registration_opens_hours_before),
        registration_closes_at=_hours_before(
            start_datetime, series.registration_closes_hours_before
        ),
        sign_up_mode=series.sign_up_mode,
        max_children=series.max_children,
    )


async def generate_recurring_events(now: datetime | None = None) -> int:
    """Create missing event instances through the configured rolling horizon.

    ``event_series.recurrence`` is an RFC 5545 RRULE.  A series is anchored to its
    ``starts_on`` (or creation) date and start time; the rule's occurrences are then
    generated from the current time through the configured horizon.  Existing
    ``(event_series_id, start_datetime)`` pairs are skipped, so this is safe to
    run repeatedly.
    """
    logger = get_logger()
    if models.async_session_maker_instance is None:
        logger.error("Database session maker not initialized")
        return 0

    window_start = now or _local_now()
    window_end = window_start + timedelta(days=settings.event_generation_horizon_days)
    created_count = 0

    try:
        async with models.async_session_maker_instance() as session:
            # Locked so two runs at once take turns instead of both adding the same events
            result = await session.execute(
                select(EventSeries)
                .where(
                    col(EventSeries.is_active).is_(True),
                    EventSeries.event_status == EventSeriesStatusEnum.PUBLISHED,
                )
                .order_by(col(EventSeries.id))
                .with_for_update()
            )
            series_list = result.scalars().all()

            for series in series_list:
                try:
                    starts = occurrence_datetimes(series, window_start, window_end)
                except (TypeError, ValueError) as error:
                    logger.error(
                        "Skipping event series %s because its recurrence is invalid: %s",
                        series.id,
                        error,
                    )
                    continue

                existing_result = await session.execute(
                    select(Event.start_datetime).where(
                        Event.event_series_id == series.id,
                        Event.start_datetime >= window_start,
                        Event.start_datetime <= window_end,
                    )
                )
                existing_starts = set(existing_result.scalars().all())

                # Same default message POST /events would give (newest of this type, else
                # the type's own default)
                notification_body = await get_event_service().default_notification_body(
                    session, series.event_type_id
                )

                for start_datetime in starts:
                    if start_datetime in existing_starts:
                        continue
                    session.add(_event_from_series(series, start_datetime, notification_body))
                    created_count += 1

            await session.commit()
    except Exception as error:
        logger.error("Failed to generate recurring events: %s", error, exc_info=True)
        raise

    logger.info("Generated %d recurring event instances", created_count)
    return created_count
