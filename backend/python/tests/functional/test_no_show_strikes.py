import logging
from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import select

from app.config import settings
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import RegistrationStatusEnum, StrikeReasonEnum
from app.models.strike import Strike
from app.services.implementations.strike_service import StrikeService

NOW = datetime(2026, 12, 1, 20, 0)
CUTOFF = datetime(2026, 11, 1)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "strike_no_show_grace_minutes", 60)
    monkeypatch.setattr(settings, "strike_no_show_start", CUTOFF)
    monkeypatch.setattr(settings, "strike_expiry_months", 6)


@pytest.fixture
def service() -> StrikeService:
    return StrikeService(logging.getLogger("test_no_show"))


@pytest.fixture
def registration_for_event(make_user, make_event, make_registration):
    """An accepted registration for an event that ended `ended_minutes_ago` before NOW."""

    async def _make(
        ended_minutes_ago: int = 61,
        status: RegistrationStatusEnum = RegistrationStatusEnum.ACCEPTED,
        **event_fields,
    ):
        end = NOW - timedelta(minutes=ended_minutes_ago)
        user = await make_user()
        event = await make_event(start=end - timedelta(hours=2), end=end, **event_fields)
        return await make_registration(user, event, status)

    return _make


async def _strikes(db_session) -> list[Strike]:
    return list((await db_session.execute(select(Strike))).scalars().all())


async def test_no_show_strike_after_the_grace_period(db_session, service, registration_for_event):
    registration = await registration_for_event(ended_minutes_ago=61)
    await db_session.commit()

    issued = await service.issue_no_show_strikes(db_session, now=NOW)

    assert issued == 1
    [strike] = await _strikes(db_session)
    assert strike.reason == StrikeReasonEnum.NO_SHOW
    assert (strike.user_id, strike.registration_id) == (registration.user_id, registration.id)
    assert strike.issued_by is None
    # Given at NOW (2026-12-01 20:00), so the strike expires 6 months later
    assert strike.expires_at == datetime(2027, 6, 1, 20, 0)


async def test_two_children_missing_gives_the_guardian_two_strikes(
    db_session, service, make_user, make_event, make_registration
):
    guardian = await make_user()
    event = await make_event(start=NOW - timedelta(hours=4))
    registrations = [
        await make_registration(
            await make_user(email=None, profile_type="child", guardian_id=guardian.id), event
        )
        for _ in range(2)
    ]
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 2

    strikes = await _strikes(db_session)
    assert [strike.user_id for strike in strikes] == [guardian.id, guardian.id]
    assert {strike.registration_id for strike in strikes} == {r.id for r in registrations}


async def test_no_strike_during_the_grace_period(db_session, service, registration_for_event):
    await registration_for_event(ended_minutes_ago=59)
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 0
    assert await _strikes(db_session) == []


async def test_no_strike_for_someone_who_checked_in(db_session, service, registration_for_event):
    registration = await registration_for_event()
    db_session.add(
        Attendance(
            user_id=registration.user_id,
            event_instance_id=registration.event_instance_id,
            attended_at=NOW - timedelta(hours=3),
        )
    )
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 0


async def test_attendance_row_without_attended_at_is_still_a_no_show(
    db_session, service, registration_for_event
):
    registration = await registration_for_event()
    db_session.add(
        Attendance(user_id=registration.user_id, event_instance_id=registration.event_instance_id)
    )
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 1


@pytest.mark.parametrize(
    "status", [RegistrationStatusEnum.CANCELLED, RegistrationStatusEnum.WAITLIST]
)
async def test_no_strike_for_registrations_that_are_not_accepted(
    db_session, service, registration_for_event, status
):
    await registration_for_event(status=status)
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 0


@pytest.mark.parametrize(
    ("request_fields", "strikes"),
    [
        (None, 1),
        ({"email_status": "pending"}, 0),
        ({"email_status": "sent", "deadline": NOW + timedelta(hours=1)}, 0),
        ({"email_status": "sent", "deadline": NOW - timedelta(days=1)}, 0),
        ({"email_status": "confirmed", "confirmation_time": NOW - timedelta(days=1)}, 1),
        ({"email_status": "sent", "confirmation_time": NOW - timedelta(days=1)}, 1),
    ],
    ids=["never asked", "never emailed", "no answer", "past the deadline", "confirmed", "by staff"],
)
async def test_no_strike_for_someone_who_never_confirmed(
    db_session, service, registration_for_event, request_fields, strikes
):
    registration, never_asked = await registration_for_event(), await registration_for_event()
    if request_fields is not None:
        db_session.add(ConfirmationRequest(registration_id=registration.id, **request_fields))
    await db_session.commit()

    await service.issue_no_show_strikes(db_session, now=NOW)

    given = [strike.registration_id for strike in await _strikes(db_session)]
    assert sorted(given) == [registration.id, never_asked.id][1 - strikes :]


async def test_no_strike_when_the_event_was_cancelled(db_session, service, registration_for_event):
    await registration_for_event(event_status="cancelled")
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 0


async def test_no_strike_at_a_drop_in(db_session, service, registration_for_event):
    await registration_for_event(registration_type="dropin")
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 0


async def test_no_strike_for_events_that_ended_before_the_cutoff(
    db_session, service, make_user, make_event, make_registration
):
    user = await make_user()
    event = await make_event(start=CUTOFF - timedelta(hours=3), end=CUTOFF - timedelta(hours=1))
    await make_registration(user, event)
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 0


async def test_no_strikes_at_all_when_the_cutoff_is_unset(
    db_session, service, registration_for_event, monkeypatch
):
    monkeypatch.setattr(settings, "strike_no_show_start", None)
    await registration_for_event()
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 0


async def test_running_twice_does_not_duplicate(db_session, service, registration_for_event):
    await registration_for_event()
    await registration_for_event()
    await db_session.commit()

    assert await service.issue_no_show_strikes(db_session, now=NOW) == 2
    assert await service.issue_no_show_strikes(db_session, now=NOW) == 0
    assert len(await _strikes(db_session)) == 2


async def test_a_colliding_run_does_not_stop_the_rest(
    db_session, service, registration_for_event, monkeypatch
):
    # Another run inserts the first registration's strike between our check and our commit,
    # so our commit fails on the unique constraint and rolls back (expiring loaded rows)
    first = await registration_for_event()
    second = await registration_for_event()
    await db_session.commit()
    registration_ids = {first.id, second.id}
    real_commit = db_session.commit
    commits = 0

    async def commit_that_collides_once():
        nonlocal commits
        commits += 1
        if commits == 1:
            raise IntegrityError("INSERT INTO strikes", {}, Exception("unique violation"))
        await real_commit()

    monkeypatch.setattr(db_session, "commit", commit_that_collides_once)

    issued = await service.issue_no_show_strikes(db_session, now=NOW)

    assert issued == 1
    strikes = await _strikes(db_session)
    assert len(strikes) == 1
    assert strikes[0].registration_id in registration_ids
