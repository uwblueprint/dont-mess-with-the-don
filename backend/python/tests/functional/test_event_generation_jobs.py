import logging
from datetime import date, datetime, time, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel, col, select

from app import models
from app.config import settings
from app.models.enum import EventRegistrationTypeEnum, EventSeriesStatusEnum, SignUpModeEnum
from app.models.event import Event, EventUpdate
from app.models.event_series import EventSeries
from app.models.event_type import EventType
from app.models.waiver_template import WaiverTemplate
from app.services.implementations import event_service as event_module
from app.services.implementations.event_service import EventService, SeriesEventDeleteRefusedError
from app.services.jobs.event_generation_jobs import generate_recurring_events

NOW = datetime(2026, 1, 2, 9)


@pytest_asyncio.fixture
async def job_session_maker(monkeypatch):
    models.register_models()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(SQLModel.metadata.create_all)

    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(models, "async_session_maker_instance", session_maker)
    yield session_maker
    await engine.dispose()


def make_series(**overrides) -> EventSeries:
    values: dict[str, Any] = {
        "recurrence": "FREQ=DAILY",
        "is_active": True,
        "name": "Morning Cleanup",
        "description": "Clean the trail.",
        "location": "Don Valley",
        "max_attendees": 20,
        "max_waitlist": 5,
        "event_status": "published",
        "headline_image_key": "headline-images/event.jpg",
        "start_time": time(9),
        "end_time": time(11),
        "registration_type": EventRegistrationTypeEnum.AUTO_APPROVE,
        "created_at": datetime(2026, 1, 1, 12),
    }
    values.update(overrides)
    return EventSeries(**values)


async def test_generates_missing_instances_and_is_idempotent(job_session_maker, monkeypatch):
    monkeypatch.setattr(settings, "event_generation_horizon_days", 2)
    series = make_series()

    async with job_session_maker() as session:
        session.add(series)
        await session.commit()

    now = datetime(2026, 1, 2, 9)
    assert await generate_recurring_events(now) == 3
    assert await generate_recurring_events(now) == 0

    async with job_session_maker() as session:
        events = list(
            (await session.execute(select(Event).order_by(Event.start_datetime))).scalars()
        )

    assert [event.start_datetime for event in events] == [
        datetime(2026, 1, 2, 9),
        datetime(2026, 1, 3, 9),
        datetime(2026, 1, 4, 9),
    ]
    assert all(event.event_series_id == series.id for event in events)
    assert all(event.end_datetime - event.start_datetime == timedelta(hours=2) for event in events)


async def test_ignores_inactive_series(job_session_maker):
    series = make_series(is_active=False)
    async with job_session_maker() as session:
        session.add(series)
        await session.commit()

    assert await generate_recurring_events(datetime(2026, 1, 2, 8)) == 0

    async with job_session_maker() as session:
        assert list((await session.execute(select(Event))).scalars()) == []


async def test_events_copy_the_series_waiver_when_generated(job_session_maker, monkeypatch):
    monkeypatch.setattr(settings, "event_generation_horizon_days", 1)
    old_waiver = WaiverTemplate(document_key="waiver-templates/v1.pdf")
    new_waiver = WaiverTemplate(document_key="waiver-templates/v2.pdf")
    series = make_series(waiver_template_id=old_waiver.id)
    async with job_session_maker() as session:
        session.add_all([old_waiver, new_waiver, series])
        await session.commit()

    assert await generate_recurring_events(datetime(2026, 1, 2, 9)) == 2

    # Changing the series default only affects events generated afterwards
    async with job_session_maker() as session:
        stored = await session.get(EventSeries, series.id)
        assert stored is not None
        stored.waiver_template_id = new_waiver.id
        await session.commit()
    assert await generate_recurring_events(datetime(2026, 1, 3, 9)) == 1

    async with job_session_maker() as session:
        events = list(
            (await session.execute(select(Event).order_by(Event.start_datetime))).scalars()
        )
    assert [event.waiver_template_id for event in events] == [
        old_waiver.id,
        old_waiver.id,
        new_waiver.id,
    ]


async def test_generated_events_get_the_default_notification_body(job_session_maker, monkeypatch):
    monkeypatch.setattr(settings, "event_generation_horizon_days", 1)
    event_type = EventType(
        name="Cleanup",
        headline_image_key="headline-images/cleanup.jpg",
        description="d",
        location="Don Valley",
        max_attendees=20,
        notification_body="Bring water and gloves",
    )
    async with job_session_maker() as session:
        session.add(event_type)
        await session.flush()
        session.add(make_series(event_type_id=event_type.id))
        session.add(make_series(name="No type"))
        await session.commit()

    await generate_recurring_events(datetime(2026, 1, 2, 9))

    async with job_session_maker() as session:
        events = list((await session.execute(select(Event))).scalars())
    with_type = [e.notification_body for e in events if e.event_type_id == event_type.id]
    without_type = [e.notification_body for e in events if e.event_type_id is None]
    assert with_type and all(body == "Bring water and gloves" for body in with_type)
    assert without_type and all(body is None for body in without_type)


async def test_generated_events_inherit_registration_settings(job_session_maker, monkeypatch):
    monkeypatch.setattr(settings, "event_generation_horizon_days", 2)
    lottery = make_series(
        registration_type=EventRegistrationTypeEnum.LOTTERY,
        max_waitlist=5,
        sign_up_mode=SignUpModeEnum.CHILD_ONLY,
        max_children=2,
        registration_opens_hours_before=168,
        registration_closes_hours_before=24,
    )
    always_open = make_series(name="No window", max_waitlist=0)
    async with job_session_maker() as session:
        session.add_all([lottery, always_open])
        await session.commit()

    assert await generate_recurring_events(datetime(2026, 1, 2, 9)) == 6

    async with job_session_maker() as session:
        events = list((await session.execute(select(Event))).scalars())
    lottery_events = [e for e in events if e.event_series_id == lottery.id]
    assert len(lottery_events) == 3
    for event in lottery_events:
        assert event.registration_type == EventRegistrationTypeEnum.LOTTERY
        assert event.max_waitlist == 5
        assert event.sign_up_mode == SignUpModeEnum.CHILD_ONLY
        assert event.max_children == 2
        assert event.registration_opens_at == event.start_datetime - timedelta(days=7)
        assert event.registration_closes_at == event.start_datetime - timedelta(days=1)
        assert event.lottery_drawn_at is None
    always_open_events = [e for e in events if e.event_series_id == always_open.id]
    assert len(always_open_events) == 3
    for event in always_open_events:
        assert event.registration_type == EventRegistrationTypeEnum.AUTO_APPROVE
        assert event.max_waitlist == 0
        assert event.sign_up_mode == SignUpModeEnum.GROUP
        assert event.max_children is None
        assert event.registration_opens_at is None
        assert event.registration_closes_at is None


async def generated_starts(job_session_maker, now: datetime) -> list[datetime]:
    """Run the job, then return every event's start."""
    await generate_recurring_events(now)
    async with job_session_maker() as session:
        result = await session.execute(
            select(Event.start_datetime).order_by(col(Event.start_datetime))
        )
        return list(result.scalars())


async def test_series_ends_with_an_event_on_the_last_day(job_session_maker):
    async with job_session_maker() as session:
        session.add(make_series(recurrence="FREQ=DAILY;UNTIL=20260103T235959"))
        await session.commit()

    assert await generated_starts(job_session_maker, datetime(2026, 1, 2, 8)) == [
        datetime(2026, 1, 2, 9),
        datetime(2026, 1, 3, 9),
    ]


async def test_draft_series_creates_nothing_until_published(job_session_maker, monkeypatch):
    monkeypatch.setattr(settings, "event_generation_horizon_days", 1)
    series = make_series(event_status="draft")
    async with job_session_maker() as session:
        session.add(series)
        await session.commit()

    async def set_status(status: EventSeriesStatusEnum) -> None:
        async with job_session_maker() as session:
            stored = await session.get(EventSeries, series.id)
            stored.event_status = status
            await session.commit()

    assert await generate_recurring_events(datetime(2026, 1, 2, 9)) == 0

    await set_status(EventSeriesStatusEnum.PUBLISHED)
    assert await generate_recurring_events(datetime(2026, 1, 2, 9)) == 2

    await set_status(EventSeriesStatusEnum.DRAFT)
    assert await generate_recurring_events(datetime(2026, 1, 3, 9)) == 0
    async with job_session_maker() as session:
        events = list((await session.execute(select(Event))).scalars())
    assert [event.event_status for event in events] == ["published", "published"]


@pytest.mark.parametrize(
    ("starts_on", "expected_days"),
    [
        # created_at is Thursday January 1
        (None, [15, 29]),
        (date(2026, 1, 20), [20]),
        (date(2025, 12, 25), [8, 22]),
    ],
)
async def test_starts_on(job_session_maker, monkeypatch, starts_on, expected_days):
    monkeypatch.setattr(settings, "event_generation_horizon_days", 28)
    async with job_session_maker() as session:
        session.add(make_series(recurrence="FREQ=WEEKLY;INTERVAL=2", starts_on=starts_on))
        await session.commit()

    assert await generated_starts(job_session_maker, datetime(2026, 1, 2, 8)) == [
        datetime(2026, 1, day, 9) for day in expected_days
    ]


@pytest_asyncio.fixture
async def daily_events(job_session_maker, monkeypatch):
    """A daily series at 9:00, and its events on January 2, 3 and 4."""
    monkeypatch.setattr(settings, "event_generation_horizon_days", 2)
    monkeypatch.setattr(event_module, "toronto_now", lambda: NOW)
    async with job_session_maker() as session:
        session.add(make_series())
        await session.commit()
    await generate_recurring_events(NOW)
    async with job_session_maker() as session:
        return list((await session.execute(select(Event).order_by(Event.start_datetime))).scalars())


async def change(job_session_maker, model, row_id, **fields) -> None:
    async with job_session_maker() as session:
        row = await session.get(model, row_id)
        for field, value in fields.items():
            setattr(row, field, value)
        await session.commit()


@pytest.mark.parametrize(
    "new_start",
    [datetime(2026, 1, 3, 14), datetime(2026, 1, 4, 9), datetime(2026, 3, 1, 9)],
    ids=["later that day", "same time as another", "much later"],
)
async def test_moved_event_is_not_created_again(job_session_maker, daily_events, new_start):
    await change(
        job_session_maker,
        Event,
        daily_events[1].id,
        start_datetime=new_start,
        end_datetime=new_start + timedelta(hours=2),
    )

    assert await generate_recurring_events(NOW) == 0


async def test_event_moved_onto_a_later_day_does_not_replace_it(job_session_maker, daily_events):
    later = datetime(2026, 1, 5, 9)
    await change(
        job_session_maker,
        Event,
        daily_events[1].id,
        start_datetime=later,
        end_datetime=later + timedelta(hours=2),
    )

    assert await generate_recurring_events(NOW + timedelta(days=1)) == 1

    async with job_session_maker() as session:
        starts = (await session.execute(select(Event.start_datetime))).scalars().all()
    assert starts.count(later) == 2


async def test_new_start_time_applies_only_to_new_events(job_session_maker, daily_events):
    await change(
        job_session_maker, EventSeries, daily_events[0].event_series_id, start_time=time(10)
    )

    assert await generate_recurring_events(NOW + timedelta(days=1, hours=1)) == 1

    async with job_session_maker() as session:
        starts = (
            (await session.execute(select(Event.start_datetime).order_by(Event.start_datetime)))
            .scalars()
            .all()
        )
    assert starts == [
        datetime(2026, 1, 2, 9),
        datetime(2026, 1, 3, 9),
        datetime(2026, 1, 4, 9),
        datetime(2026, 1, 5, 10),
    ]


async def test_event_staff_added_at_the_same_time_is_not_doubled(job_session_maker, daily_events):
    async with job_session_maker() as session:
        event = await session.get(Event, daily_events[1].id)
        copied = event.model_dump(exclude={"id", "check_in_token", "series_date"})
        await session.delete(event)
        await session.flush()
        session.add(Event(**copied))
        await session.commit()

    assert await generate_recurring_events(NOW) == 0


async def add_by_hand(job_session_maker, like: Event, start: datetime) -> Event:
    """Staff add their own event to the same series as `like`."""
    copied = like.model_dump(
        exclude={"id", "check_in_token", "series_date", "start_datetime", "end_datetime"}
    )
    event = Event(**copied, start_datetime=start, end_datetime=start + timedelta(hours=2))
    async with job_session_maker() as session:
        session.add(event)
        await session.commit()
    return event


async def test_extra_event_does_not_replace_the_series_own(job_session_maker, daily_events):
    await add_by_hand(job_session_maker, daily_events[0], datetime(2026, 1, 5, 18))

    assert await generate_recurring_events(NOW + timedelta(days=1)) == 1

    async with job_session_maker() as session:
        starts = (await session.execute(select(Event.start_datetime))).scalars().all()
    assert {datetime(2026, 1, 5, 9), datetime(2026, 1, 5, 18)} <= set(starts)


async def delete(job_session_maker, event: Event) -> bool:
    async with job_session_maker() as session:
        return await EventService(logging.getLogger(__name__)).delete_event(session, event.id)


async def test_upcoming_event_of_a_running_series_cant_be_deleted(job_session_maker, daily_events):
    moved = daily_events[1]
    await change(job_session_maker, Event, moved.id, start_datetime=datetime(2026, 1, 1, 9))

    for event in (daily_events[0], moved, daily_events[2]):
        with pytest.raises(SeriesEventDeleteRefusedError):
            await delete(job_session_maker, event)

    async with job_session_maker() as session:
        assert len((await session.execute(select(Event))).all()) == 3


@pytest.mark.parametrize("stopped", [{"is_active": False}, {"event_status": "draft"}])
async def test_event_of_a_stopped_series_can_be_deleted(job_session_maker, daily_events, stopped):
    event = daily_events[1]
    await change(job_session_maker, EventSeries, event.event_series_id, **stopped)

    assert await delete(job_session_maker, event)
    assert await generate_recurring_events(NOW) == 0


async def test_past_event_of_a_running_series_can_be_deleted(
    job_session_maker, daily_events, monkeypatch
):
    later = NOW + timedelta(days=1)
    monkeypatch.setattr(event_module, "toronto_now", lambda: later)

    assert await delete(job_session_maker, daily_events[0])
    assert await generate_recurring_events(later) == 1  # January 5, not January 2 again


@pytest.mark.parametrize(
    "recurrence",
    ["FREQ=DAILY;UNTIL=20260102T235959", "FREQ=WEEKLY;BYDAY=FR", "not a rule"],
    ids=["ended early", "other days", "invalid"],
)
async def test_leftover_event_can_be_deleted(job_session_maker, daily_events, recurrence):
    saturday = daily_events[1]
    async with job_session_maker() as session:
        # The model refuses an invalid rule, but an old row could still have one
        await session.execute(update(EventSeries).values(recurrence=recurrence))
        await session.commit()

    assert await delete(job_session_maker, saturday)
    assert await generate_recurring_events(NOW) == 0


async def test_event_can_be_deleted_once_its_time_has_passed(
    job_session_maker, daily_events, monkeypatch
):
    later = NOW + timedelta(seconds=1)
    monkeypatch.setattr(event_module, "toronto_now", lambda: later)

    assert await delete(job_session_maker, daily_events[0])
    assert await generate_recurring_events(later) == 0


async def test_extra_event_can_be_deleted(job_session_maker, daily_events):
    extra = await add_by_hand(job_session_maker, daily_events[0], datetime(2026, 1, 3, 18))

    assert await delete(job_session_maker, extra)
    assert await generate_recurring_events(NOW) == 0


async def update_event(job_session_maker, event_id, **fields) -> Event:
    """Change an event the way staff do."""
    async with job_session_maker() as session:
        event = await EventService(logging.getLogger(__name__)).update_event(
            session, event_id, EventUpdate(**fields)
        )
    assert event is not None
    return event


async def test_event_moved_by_staff_is_not_created_again(job_session_maker, daily_events):
    event = daily_events[1]
    new_start = datetime(2026, 1, 3, 14)

    # A form can send the same series back along with the new time
    await update_event(
        job_session_maker,
        event.id,
        start_datetime=new_start,
        end_datetime=new_start + timedelta(hours=2),
        event_series_id=event.event_series_id,
    )

    assert await generate_recurring_events(NOW) == 0


@pytest.mark.parametrize("first", [0, 1], ids=["the one put back", "the series' own"])
async def test_one_of_two_events_at_the_same_time_can_be_deleted(
    job_session_maker, daily_events, first
):
    event = daily_events[1]
    await update_event(job_session_maker, event.id, event_series_id=None)
    assert await generate_recurring_events(NOW) == 1
    await update_event(job_session_maker, event.id, event_series_id=event.event_series_id)
    async with job_session_maker() as session:
        rows = await session.execute(
            select(Event).where(Event.start_datetime == event.start_datetime)
        )
        pair = sorted(rows.scalars(), key=lambda row: row.id != event.id)
    assert len(pair) == 2

    assert await delete(job_session_maker, pair[first])
    with pytest.raises(SeriesEventDeleteRefusedError):
        await delete(job_session_maker, pair[1 - first])

    assert await generate_recurring_events(NOW) == 0


async def test_event_can_move_to_a_series_that_has_that_day(job_session_maker, daily_events):
    async with job_session_maker() as session:
        other = make_series()
        session.add(other)
        await session.commit()
    await generate_recurring_events(NOW)

    moved = await update_event(job_session_maker, daily_events[1].id, event_series_id=other.id)

    assert (moved.event_series_id, moved.series_date) == (other.id, None)
