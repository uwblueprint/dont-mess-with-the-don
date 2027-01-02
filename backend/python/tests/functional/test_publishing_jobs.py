from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import models
from app.dependencies.auth import get_optional_user
from app.models.enum import UserRole
from app.models.user import User
from app.services.jobs import init_jobs
from app.services.jobs.publishing_jobs import publish_scheduled_events

NOW = datetime(2030, 6, 1, 12)
START = NOW + timedelta(days=7)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def db_session(client_session, monkeypatch):
    """Point the conftest factories and the job at the database `client` uses."""
    monkeypatch.setattr(
        models,
        "async_session_maker_instance",
        async_sessionmaker(client_session.bind, expire_on_commit=False),
    )
    return client_session


async def test_publishes_only_what_is_due(client, db_session, make_event):
    due = [
        await make_event(START, event_status="scheduled", publish_at=publish_at)
        for publish_at in (NOW - MINUTE, NOW)
    ]
    later = await make_event(START, event_status="scheduled", publish_at=NOW + MINUTE)
    others = [
        await make_event(START, event_status=status, publish_at=NOW - MINUTE)
        for status in ("draft", "completed", "cancelled")
    ]
    await db_session.commit()
    before = {event["id"]: event for event in (await client.get("/events")).json()}

    assert await publish_scheduled_events(NOW) == 2

    after = {event["id"]: event for event in (await client.get("/events")).json()}
    for event in due:
        assert after[str(event.id)]["event_status"] == "published"
        assert after[str(event.id)]["publish_at"] is None
    for event in (later, *others):
        assert after[str(event.id)] == before[str(event.id)]
    assert await publish_scheduled_events(NOW) == 0


async def test_published_event_becomes_visible(app, client, db_session, make_event):
    event = await make_event(START, event_status="scheduled", publish_at=NOW)
    await db_session.commit()
    app.dependency_overrides[get_optional_user] = lambda: User(id=1, role=UserRole.ATTENDEE)
    assert (await client.get(f"/events/{event.id}")).status_code == 404

    await publish_scheduled_events(NOW)

    assert (await client.get(f"/events/{event.id}")).status_code == 200


async def test_job_does_nothing_without_a_database(monkeypatch):
    monkeypatch.setattr(models, "async_session_maker_instance", None)

    assert await publish_scheduled_events(NOW) == 0


def test_job_runs_every_5_minutes():
    scheduler = Mock()

    init_jobs(scheduler)

    jobs = {call.kwargs["job_id"]: call for call in scheduler.add_cron_job.call_args_list}
    call = jobs["publish_scheduled_events"]
    assert call.args[0] is publish_scheduled_events
    assert call.kwargs["minute"] == "*/5"
