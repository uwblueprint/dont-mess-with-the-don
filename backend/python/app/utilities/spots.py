"""Counting an event's spots and deciding who gets one.

Anything that changes who has a spot calls `lock_event` first and commits in the same
transaction, so two requests can't both take the last spot.
"""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.enum import (
    EventRegistrationTypeEnum,
    RegistrationStateEnum,
    RegistrationStatusEnum,
)
from app.models.event import Event
from app.models.registration import Registration


@dataclass(frozen=True)
class SpotCounts:
    """People accepted and waitlisted, and the size of the smallest group still waiting."""

    accepted: int = 0
    waitlisted: int = 0
    smallest_waiting_group: int | None = None


async def lock_event(session: AsyncSession, event_id: UUID) -> Event | None:
    """Load the event and lock its row until the transaction ends."""
    result = await session.execute(
        select(Event)
        .where(Event.id == event_id)
        # Anything that only points at the event, like a check-in, doesn't have to wait
        .with_for_update(key_share=True)
        # Without this, an already loaded event would keep its values from before the lock
        .execution_options(populate_existing=True)
    )
    return result.scalars().first()


async def get_spot_counts(session: AsyncSession, event_ids: list[UUID]) -> dict[UUID, SpotCounts]:
    """Each event's counts, in one query."""
    groups = (
        select(
            col(Registration.event_instance_id).label("event_id"),
            col(Registration.status).label("status"),
            func.count().label("size"),
        )
        .where(
            col(Registration.event_instance_id).in_(event_ids),
            col(Registration.status) != RegistrationStatusEnum.CANCELLED,
        )
        .group_by(
            col(Registration.event_instance_id),
            col(Registration.status),
            col(Registration.group_id),
        )
        .subquery()
    )
    is_accepted = groups.c.status == RegistrationStatusEnum.ACCEPTED
    is_waiting = groups.c.status == RegistrationStatusEnum.WAITLIST
    result = await session.execute(
        select(
            groups.c.event_id,
            func.sum(groups.c.size).filter(is_accepted),
            func.sum(groups.c.size).filter(is_waiting),
            func.min(groups.c.size).filter(is_waiting),
        ).group_by(groups.c.event_id)
    )
    counts = {event_id: SpotCounts() for event_id in event_ids}
    for event_id, accepted, waitlisted, smallest_waiting_group in result:
        # Postgres sums are Decimal, and NULL when nothing matched
        counts[event_id] = SpotCounts(
            int(accepted or 0), int(waitlisted or 0), smallest_waiting_group
        )
    return counts


def is_undrawn_lottery(event: Event) -> bool:
    return (
        event.registration_type == EventRegistrationTypeEnum.LOTTERY
        and event.lottery_drawn_at is None
    )


def place_for(event: Event, counts: SpotCounts, size: int) -> RegistrationStatusEnum | None:
    """The status a new group of this size gets, or None if the event is full.

    A group is accepted only if all of it fits and nobody already waiting would fit.
    Everyone waits until a lottery is drawn, with no cap.
    """
    if is_undrawn_lottery(event):
        return RegistrationStatusEnum.WAITLIST
    free = event.max_attendees - counts.accepted
    someone_waiting_fits = (
        counts.smallest_waiting_group is not None and counts.smallest_waiting_group <= free
    )
    if size <= free and not someone_waiting_fits:
        return RegistrationStatusEnum.ACCEPTED
    if counts.waitlisted + size <= event.max_waitlist:
        return RegistrationStatusEnum.WAITLIST
    return None


def registration_state(event: Event, counts: SpotCounts, now: datetime) -> RegistrationStateEnum:
    """What one more person signing up now would find."""
    if event.registration_type == EventRegistrationTypeEnum.DROPIN:
        return RegistrationStateEnum.DROP_IN
    closes_at = event.registration_closes_at or event.start_datetime
    if event.event_status != "published" or now >= closes_at:
        return RegistrationStateEnum.CLOSED
    if event.registration_opens_at is not None and now < event.registration_opens_at:
        return RegistrationStateEnum.NOT_OPEN
    if is_undrawn_lottery(event):
        return RegistrationStateEnum.OPEN
    place = place_for(event, counts, 1)
    if place is None:
        return RegistrationStateEnum.FULL
    if place == RegistrationStatusEnum.WAITLIST:
        return RegistrationStateEnum.WAITLIST
    return RegistrationStateEnum.OPEN
