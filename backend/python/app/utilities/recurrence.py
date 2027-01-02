"""When a recurring event series happens."""

from datetime import datetime
from uuid import UUID

from dateutil.rrule import rrulestr
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.event import Event
from app.models.event_series import EventSeries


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


async def starts_without_an_event(
    session: AsyncSession,
    series: EventSeries,
    starts: list[datetime],
    *,
    ignoring: UUID | None = None,
) -> list[datetime]:
    """The starts that none of the series' events take, leaving out the event `ignoring`.

    An event the series made takes its whole day, even if staff moved it. One that staff
    added has no series_date, and only takes its own time.
    """
    statement = select(col(Event.series_date), Event.start_datetime).where(
        Event.event_series_id == series.id
    )
    if ignoring is not None:
        statement = statement.where(Event.id != ignoring)
    taken = {day or start for day, start in await session.execute(statement)}
    return [start for start in starts if start.date() not in taken and start not in taken]
