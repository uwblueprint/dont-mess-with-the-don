from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import models
from app.models.enum import ShownStatusEnum
from app.services.implementations import notification_service
from app.services.jobs import init_jobs
from app.services.jobs.email_jobs import send_due_emails

NOW = datetime(2027, 3, 1, 12)


@pytest.fixture
def db_session(client_session, monkeypatch):
    """Point the conftest factories and the job at the database `client` uses."""
    monkeypatch.setattr(
        models,
        "async_session_maker_instance",
        async_sessionmaker(client_session.bind, expire_on_commit=False),
    )
    monkeypatch.setattr(notification_service, "PAUSE_BETWEEN_SENDS", 0)
    return client_session


async def test_job_sends_and_marks(db_session, make_user, make_event, make_registration):
    event = await make_event(NOW + timedelta(days=7))
    registrations = [await make_registration(await make_user(), event) for _ in range(2)]
    await db_session.commit()

    assert await send_due_emails(NOW) == 2

    for registration in registrations:
        await db_session.refresh(registration)
        assert registration.emailed_status == ShownStatusEnum.ACCEPTED
    assert await send_due_emails(NOW) == 0


async def test_job_does_nothing_without_a_database(monkeypatch):
    monkeypatch.setattr(models, "async_session_maker_instance", None)

    assert await send_due_emails(NOW) == 0


def test_job_runs_every_5_minutes():
    scheduler = Mock()

    init_jobs(scheduler)

    jobs = {call.kwargs["job_id"]: call for call in scheduler.add_cron_job.call_args_list}
    call = jobs["send_due_emails"]
    assert call.args[0] is send_due_emails
    assert call.kwargs["minute"] == "*/5"
