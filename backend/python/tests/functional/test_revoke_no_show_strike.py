import logging
from datetime import datetime

import pytest

from app.models import get_session
from app.models.attendance import AttendanceCreate
from app.models.enum import RegistrationStatusEnum, StrikeReasonEnum
from app.models.event import Event
from app.models.registration import Registration
from app.models.strike import Strike
from app.models.user import User
from app.services.implementations.attendance_service import AttendanceService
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


# --- Recording attendance revokes the strike ---


async def test_recording_attendance_revokes_the_no_show_strike(
    db_session, make_strike, attendee, admin
):
    user, registration = attendee
    strike = await make_strike(
        user, EXPIRES, reason=StrikeReasonEnum.NO_SHOW, registration=registration
    )
    await db_session.commit()

    await AttendanceService(logging.getLogger("test")).create_attendance(
        db_session,
        AttendanceCreate(
            user_id=user.id,
            event_instance_id=registration.event_instance_id,
            attended_at=EARLIER,
        ),
        created_by=admin.id,
    )

    await db_session.refresh(strike)
    assert strike.revoked_at is not None
    assert strike.revoked_by == admin.id
    assert strike.revoke_reason == ATTENDANCE_CORRECTED


async def test_attendance_without_attended_at_keeps_the_strike(
    db_session, make_strike, attendee, admin
):
    # The no-show job still counts a row with no attended_at as a no-show
    user, registration = attendee
    strike = await make_strike(
        user, EXPIRES, reason=StrikeReasonEnum.NO_SHOW, registration=registration
    )
    await db_session.commit()

    await AttendanceService(logging.getLogger("test")).create_attendance(
        db_session,
        AttendanceCreate(user_id=user.id, event_instance_id=registration.event_instance_id),
        created_by=admin.id,
    )

    await db_session.refresh(strike)
    assert strike.revoked_at is None


async def test_post_attendance_revokes_the_strike_as_the_admin(client, app):
    async for session in app.dependency_overrides[get_session]():
        user = User(email="late_scan@example.com")
        event = Event(
            name="Cleanup",
            description="d",
            location="Toronto",
            max_attendees=10,
            event_status="published",
            headline_image_key="event-images/event.jpg",
            start_datetime=datetime(2026, 12, 1, 16, 0),
            end_datetime=datetime(2026, 12, 1, 18, 0),
        )
        session.add_all([user, event])
        await session.flush()
        assert user.id is not None
        registration = Registration(user_id=user.id, event_instance_id=event.id)
        session.add(registration)
        await session.flush()
        assert registration.id is not None
        strike = Strike(
            user_id=user.id,
            event_id=event.id,
            registration_id=registration.id,
            reason=StrikeReasonEnum.NO_SHOW,
            expires_at=EXPIRES,
        )
        session.add(strike)
        await session.commit()
        strike_id, user_id, event_id = strike.id, user.id, event.id

    response = await client.post(
        "/attendance/",
        json={
            "user_id": user_id,
            "event_instance_id": str(event_id),
            "attended_at": EARLIER.isoformat(),
        },
    )
    assert response.status_code == 201, response.text

    [revoked] = (await client.get("/strikes", params={"user_id": user_id})).json()
    assert revoked["id"] == str(strike_id)
    assert revoked["active"] is False
    # The conftest's fake admin, who every test is logged in as
    assert revoked["revoked_by"] == 0
    assert revoked["revoke_reason"] == ATTENDANCE_CORRECTED
