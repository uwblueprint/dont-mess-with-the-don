from datetime import date, datetime, time, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel, col, select

from app import models
from app.config import settings
from app.models.enum import EventRegistrationTypeEnum, EventSeriesStatusEnum, SignUpModeEnum
from app.models.event import Event
from app.models.event_series import EventSeries
from app.models.event_type import EventType
from app.models.waiver_template import WaiverTemplate
from app.services.jobs.event_generation_jobs import generate_recurring_events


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
