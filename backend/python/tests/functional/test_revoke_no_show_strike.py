import logging
from datetime import datetime

import pytest

from app.models.enum import RegistrationStatusEnum, StrikeReasonEnum
from app.models.event import Event
from app.models.registration import Registration
from app.models.strike import Strike
from app.models.user import User
from app.services.implementations.strike_service import ATTENDANCE_CORRECTED, StrikeService

NOW = datetime(2026, 12, 1, 20, 0)
EARLIER = datetime(2026, 12, 1, 19, 0)
EXPIRES = datetime(2027, 6, 1)


@pytest.fixture
def service() -> StrikeService:
    return StrikeService(logging.getLogger("test_revoke_no_show"))


@pytest.fixture
async def admin(make_user) -> User:
    return await make_user()


@pytest.fixture
async def attendee(make_user, make_event, make_registration) -> tuple[User, Registration]:
    user = await make_user()
    event = await make_event(start=datetime(2026, 12, 1, 16, 0))
    registration = await make_registration(user, event, RegistrationStatusEnum.ACCEPTED)
    return user, registration


async def _revoke(db_session, service, registration: Registration, admin: User) -> Strike | None:
    revoked = await service.revoke_no_show_strike_for_attendance(
        db_session, registration.user_id, registration.event_instance_id, admin.id, now=NOW
    )
    await db_session.commit()
    return revoked


async def test_revokes_the_no_show_strike(db_session, service, make_strike, attendee, admin):
    user, registration = attendee
    strike = await make_strike(
        user, EXPIRES, reason=StrikeReasonEnum.NO_SHOW, registration=registration
    )

    revoked = await _revoke(db_session, service, registration, admin)

    assert revoked is strike
    assert strike.revoked_at == NOW
    assert strike.revoked_by == admin.id
    assert strike.revoke_reason == ATTENDANCE_CORRECTED
    assert strike.updated_at == NOW


async def test_nothing_to_revoke_without_a_strike(db_session, service, attendee, admin):
    _, registration = attendee

    assert await _revoke(db_session, service, registration, admin) is None


async def test_leaves_an_already_revoked_strike_alone(
    db_session, service, make_strike, attendee, admin
):
    user, registration = attendee
    strike = await make_strike(
        user,
        EXPIRES,
        revoked_at=EARLIER,
        reason=StrikeReasonEnum.NO_SHOW,
        registration=registration,
        revoke_reason="Had a doctor's note",
    )

    assert await _revoke(db_session, service, registration, admin) is None
    assert strike.revoked_at == EARLIER
    assert strike.revoke_reason == "Had a doctor's note"


async def test_leaves_a_late_cancellation_strike_alone(
    db_session, service, make_strike, attendee, admin
):
    user, registration = attendee
    strike = await make_strike(
        user, EXPIRES, reason=StrikeReasonEnum.LATE_CANCELLATION, registration=registration
    )

    assert await _revoke(db_session, service, registration, admin) is None
    assert strike.revoked_at is None


async def test_leaves_a_manual_strike_for_the_event_alone(
    db_session, service, make_strike, attendee, admin
):
    user, registration = attendee
    strike = await make_strike(user, EXPIRES, reason=StrikeReasonEnum.MANUAL)
    strike.event_id = registration.event_instance_id
    await db_session.flush()

    assert await _revoke(db_session, service, registration, admin) is None
    assert strike.revoked_at is None


async def test_leaves_other_peoples_strikes_alone(
    db_session, service, make_user, make_registration, make_strike, attendee, admin
):
    _, registration = attendee
    event = await db_session.get(Event, registration.event_instance_id)
    other = await make_user()
    other_registration = await make_registration(other, event)
    strike = await make_strike(
        other, EXPIRES, reason=StrikeReasonEnum.NO_SHOW, registration=other_registration
    )

    assert await _revoke(db_session, service, registration, admin) is None
    assert strike.revoked_at is None
