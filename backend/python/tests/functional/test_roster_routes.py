from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event as sqlalchemy_event

from app.dependencies.auth import get_current_user
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import RegistrationStatusEnum, UserRole
from app.models.user import User
from app.services.implementations.check_in_service import toronto_now

START = datetime(2027, 6, 1, 10)
SIGNED_UP = datetime(2027, 5, 1, 12)
DEADLINE = datetime(2027, 5, 29, 10)
MINUTE = timedelta(minutes=1)

ACCEPTED = RegistrationStatusEnum.ACCEPTED
WAITLIST = RegistrationStatusEnum.WAITLIST
CANCELLED = RegistrationStatusEnum.CANCELLED


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture
def make_request(db_session):
    async def _make(registration, email_status="sent", **fields) -> ConfirmationRequest:
        request = ConfirmationRequest(
            registration_id=registration.id, email_status=email_status, deadline=DEADLINE, **fields
        )
        db_session.add(request)
        await db_session.flush()
        return request

    return _make


@pytest.fixture
def make_attendance(db_session):
    async def _make(user, event, attended_at: datetime | None = START) -> Attendance:
        attendance = Attendance(
            user_id=user.id, event_instance_id=event.id, attended_at=attended_at
        )
        db_session.add(attendance)
        await db_session.flush()
        return attendance

    return _make


@pytest.fixture
def get_roster(client, db_session):
    async def _get(event) -> dict:
        await db_session.commit()
        response = await client.get(f"/events/{event.id}/roster")
        assert response.status_code == 200, response.text
        return response.json()

    return _get


async def test_roster_lists_everyone(
    get_roster, make_user, make_event, make_registration, make_request, make_attendance
):
    event = await make_event(START, max_attendees=25)
    other_event = await make_event(START + timedelta(days=7))
    drop_in = await make_user(first_name="Dee", last_name="Drop", email=None, profile_type="guest")
    cancelled = await make_user(first_name="Cam", last_name="Cancel")
    waitlisted = await make_user(first_name="Wes", last_name="Wait")
    confirmed = await make_user(first_name="Con", last_name="Firm")
    guardian = await make_user(first_name="Pat", last_name="Parent")
    child = await make_user(
        first_name="Kim",
        last_name="Parent",
        email=None,
        profile_type="child",
        guardian_id=guardian.id,
    )
    adult = await make_user(first_name="Ada", last_name="Adult")

    async def register(user, minutes: int, status=ACCEPTED):
        return await make_registration(
            user, event, status, registered_at=SIGNED_UP + minutes * MINUTE
        )

    cancelled_registration = await register(cancelled, 5, CANCELLED)
    waitlisted_registration = await register(waitlisted, 4, WAITLIST)
    confirmed_registration = await register(confirmed, 3)
    child_registration = await register(child, 2)
    adult_registration = await register(adult, 1)
    await make_request(confirmed_registration, confirmation_time=SIGNED_UP)
    await make_request(child_registration)
    await make_attendance(adult, other_event, START + timedelta(days=7))
    adult_attendance = await make_attendance(adult, event, START + MINUTE)
    drop_in_attendance = await make_attendance(drop_in, event, START + 2 * MINUTE)
    # Only registered for the other event, so not on this roster
    await make_registration(guardian, other_event)

    roster = await get_roster(event)

    def row(user, registration, status, **fields) -> dict:
        return {
            "user_id": user.id,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "profile_type": "default",
            "guardian_name": None,
            "registration_id": registration.id,
            "group_id": str(registration.group_id),
            "status": status,
            "active_strikes": 0,
            "confirm_by": None,
            "checked_in": False,
            "attended_at": None,
            "attendance_id": None,
            **fields,
        }

    assert roster == {
        "event_id": str(event.id),
        "totals": {
            "accepted": 1,
            "needs_confirmation": 1,
            "confirmed": 1,
            "waitlisted": 1,
            "pending": 0,
            "cancelled": 1,
            "checked_in": 2,
            "capacity": 25,
        },
        "people": [
            row(
                adult,
                adult_registration,
                "accepted",
                checked_in=True,
                attended_at="2027-06-01T10:01:00",
                attendance_id=adult_attendance.id,
            ),
            row(
                child,
                child_registration,
                "needs_confirmation",
                profile_type="child",
                guardian_name="Pat Parent",
                confirm_by="2027-05-29T10:00:00",
            ),
            row(confirmed, confirmed_registration, "confirmed"),
            row(waitlisted, waitlisted_registration, "waitlisted"),
            row(cancelled, cancelled_registration, "cancelled"),
            {
                "user_id": drop_in.id,
                "first_name": "Dee",
                "last_name": "Drop",
                "profile_type": "guest",
                "guardian_name": None,
                "registration_id": None,
                "group_id": None,
                "status": None,
                "active_strikes": 0,
                "confirm_by": None,
                "checked_in": True,
                "attended_at": "2027-06-01T10:02:00",
                "attendance_id": drop_in_attendance.id,
            },
        ],
    }


async def test_entries_in_an_undrawn_lottery_are_pending(
    get_roster, make_user, make_event, make_registration
):
    event = await make_event(START, registration_type="lottery")
    for _ in range(2):
        await make_registration(await make_user(), event, WAITLIST)

    roster = await get_roster(event)

    assert [person["status"] for person in roster["people"]] == ["pending", "pending"]
    assert roster["totals"]["pending"] == 2
    assert roster["totals"]["waitlisted"] == 0


async def test_child_shows_the_guardians_strikes(
    get_roster, make_user, make_event, make_registration, make_strike
):
    event = await make_event(START)
    guardian = await make_user()
    child = await make_user(email=None, profile_type="child", guardian_id=guardian.id)
    stranger = await make_user()
    for user in (child, stranger):
        await make_registration(user, event)
    now = toronto_now()
    await make_strike(guardian, expires_at=now + timedelta(days=30))
    await make_strike(guardian, expires_at=now + timedelta(days=60))
    await make_strike(guardian, expires_at=now - timedelta(days=1))

    roster = await get_roster(event)

    strikes = {person["user_id"]: person["active_strikes"] for person in roster["people"]}
    assert strikes == {child.id: 2, stranger.id: 0}


async def test_confirm_by_only_while_unanswered(
    get_roster, make_user, make_event, make_registration, make_request
):
    event = await make_event(START)
    unanswered, answered, marked_confirmed, waitlisted, cancelled = [
        await make_registration(await make_user(), event, status)
        for status in (ACCEPTED, ACCEPTED, ACCEPTED, WAITLIST, CANCELLED)
    ]
    await make_request(unanswered)
    await make_request(answered, confirmation_time=SIGNED_UP)
    await make_request(marked_confirmed, email_status="confirmed")
    await make_request(waitlisted)
    await make_request(cancelled)

    roster = await get_roster(event)

    confirm_by = {person["registration_id"]: person["confirm_by"] for person in roster["people"]}
    assert confirm_by == {
        unanswered.id: "2027-05-29T10:00:00",
        answered.id: None,
        marked_confirmed.id: None,
        waitlisted.id: None,
        cancelled.id: None,
    }


async def test_cancelled_then_signed_up_again_appears_once(
    get_roster, make_user, make_event, make_registration
):
    event = await make_event(START)
    returned, returned_at_once, other = [await make_user() for _ in range(3)]
    # The newest registration is the latest one, even if it has a lower id
    newest = await make_registration(returned, event, registered_at=SIGNED_UP + 2 * MINUTE)
    await make_registration(returned, event, CANCELLED, registered_at=SIGNED_UP)
    # At the same moment, the higher id is the newest
    await make_registration(returned_at_once, event, CANCELLED, registered_at=SIGNED_UP)
    newest_at_once = await make_registration(
        returned_at_once, event, WAITLIST, registered_at=SIGNED_UP
    )
    only = await make_registration(other, event, registered_at=SIGNED_UP + MINUTE)

    roster = await get_roster(event)

    assert [(person["registration_id"], person["status"]) for person in roster["people"]] == [
        (newest_at_once.id, "waitlisted"),
        (only.id, "accepted"),
        (newest.id, "accepted"),
    ]
    totals = roster["totals"]
    assert (totals["accepted"], totals["waitlisted"], totals["cancelled"]) == (2, 1, 0)


async def test_attendance_without_attended_at_is_not_checked_in(
    get_roster, make_user, make_event, make_registration, make_attendance
):
    event = await make_event(START)
    registered = await make_user()
    await make_registration(registered, event)
    attendance = await make_attendance(registered, event, attended_at=None)

    roster = await get_roster(event)

    [person] = roster["people"]
    assert person["attendance_id"] == attendance.id
    assert person["checked_in"] is False
    assert roster["totals"]["checked_in"] == 0


async def test_drop_ins_come_last_in_order_of_attended_at(
    get_roster, make_user, make_event, make_registration, make_attendance
):
    event = await make_event(START)
    no_time, late, early, registered = [await make_user() for _ in range(4)]
    await make_attendance(no_time, event, attended_at=None)
    await make_attendance(late, event, START + MINUTE)
    await make_attendance(early, event, START)
    await make_registration(registered, event)
    await make_attendance(registered, event, START + 2 * MINUTE)

    roster = await get_roster(event)

    assert [person["user_id"] for person in roster["people"]] == [
        registered.id,
        early.id,
        late.id,
        no_time.id,
    ]


async def test_query_count_does_not_grow(
    client_session,
    get_roster,
    make_user,
    make_event,
    make_registration,
    make_request,
    make_attendance,
    make_strike,
):
    async def count_queries(people: int) -> int:
        event = await make_event(START)
        for _ in range(people):
            guardian = await make_user(first_name="Pat")
            child = await make_user(email=None, profile_type="child", guardian_id=guardian.id)
            await make_request(await make_registration(child, event))
            await make_attendance(child, event)
            await make_attendance(guardian, event)
            await make_strike(guardian, expires_at=toronto_now() + timedelta(days=30))
        await client_session.commit()

        statements = []

        def record(_conn, _cursor, statement, *_args) -> None:
            statements.append(statement)

        engine = client_session.bind.sync_engine
        sqlalchemy_event.listen(engine, "before_cursor_execute", record)
        roster = await get_roster(event)
        sqlalchemy_event.remove(engine, "before_cursor_execute", record)
        assert len(roster["people"]) == 2 * people
        return len(statements)

    few = await count_queries(1)
    assert few > 0
    assert await count_queries(15) == few


async def test_unknown_event_is_404(client):
    event_id = uuid4()

    response = await client.get(f"/events/{event_id}/roster")

    assert response.status_code == 404
    assert response.json()["detail"] == f"Event with id {event_id} not found"


async def test_attendee_gets_403(app, client):
    app.dependency_overrides[get_current_user] = lambda: User(id=1, role=UserRole.ATTENDEE)

    response = await client.get(f"/events/{uuid4()}/roster")

    assert response.status_code == 403


async def test_empty_event(get_roster, make_event):
    event = await make_event(START, max_attendees=25)

    roster = await get_roster(event)

    assert roster["people"] == []
    assert roster["totals"] == {
        "accepted": 0,
        "needs_confirmation": 0,
        "confirmed": 0,
        "waitlisted": 0,
        "pending": 0,
        "cancelled": 0,
        "checked_in": 0,
        "capacity": 25,
    }
