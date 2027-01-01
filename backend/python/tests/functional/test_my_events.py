from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event as sqlalchemy_event

from app.dependencies.auth import get_current_user
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import RegistrationStatusEnum, UserRole
from app.models.form_submission import FormSubmission
from app.models.form_template import FormTemplate
from app.models.user import User
from app.routers import my_events_routes

NOW = datetime(2027, 6, 1, 12)
DEADLINE = datetime(2027, 6, 2, 9)
SIGNED_UP = datetime(2027, 5, 1, 12)
SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)

ACCEPTED = RegistrationStatusEnum.ACCEPTED
WAITLIST = RegistrationStatusEnum.WAITLIST
CANCELLED = RegistrationStatusEnum.CANCELLED


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture
def make_child(make_user):
    async def _make(guardian: User, **fields) -> User:
        return await make_user(
            **{"email": None, "profile_type": "child", "guardian_id": guardian.id, **fields}
        )

    return _make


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
    async def _make(user, event, attended_at: datetime | None = NOW) -> Attendance:
        attendance = Attendance(
            user_id=user.id, event_instance_id=event.id, attended_at=attended_at
        )
        db_session.add(attendance)
        await db_session.flush()
        return attendance

    return _make


@pytest.fixture
def get_my_events(app, client, db_session, monkeypatch):
    monkeypatch.setattr(my_events_routes, "toronto_now", lambda: NOW)

    async def _get(caller: User) -> dict:
        await db_session.commit()
        app.dependency_overrides[get_current_user] = lambda: caller
        response = await client.get("/users/me/events")
        assert response.status_code == 200, response.text
        return response.json()

    return _get


def who_and_where(rows: list[dict]) -> list[tuple[int, str]]:
    return [(row["user_id"], row["event"]["id"]) for row in rows]


async def test_family_events(
    get_my_events,
    make_user,
    make_child,
    make_event,
    make_registration,
    make_request,
    make_attendance,
):
    parent = await make_user(first_name="Pat", last_name="Parent")
    kim = await make_child(parent, first_name="Kim", last_name="Parent")
    lee = await make_child(parent, first_name="Lee", last_name=None)
    beach = await make_event(
        NOW + DAY, name="Beach Cleanup", location="Cherry Beach", notification_body="Bring gloves"
    )
    hockey = await make_event(NOW + 2 * DAY, name="Hockey Night")
    park = await make_event(NOW - DAY, name="Park Cleanup", event_status="completed")
    parent_beach = await make_registration(parent, beach)
    kim_beach = await make_registration(kim, beach, group_id=parent_beach.group_id)
    await make_request(kim_beach)
    lee_beach = await make_registration(lee, beach, WAITLIST)
    lee_hockey = await make_registration(lee, hockey)
    await make_registration(kim, park)
    await make_attendance(kim, park, NOW - DAY)

    def row(user, event, **fields) -> dict:
        return {
            "user_id": user.id,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "is_self": user is parent,
            "event": event,
            **fields,
        }

    def upcoming(user, event, registration, status, confirm_by=None) -> dict:
        return row(
            user,
            event,
            registration_id=registration.id,
            group_id=str(registration.group_id),
            status=status,
            confirm_by=confirm_by,
        )

    beach_summary = {
        "id": str(beach.id),
        "name": "Beach Cleanup",
        "location": "Cherry Beach",
        "start_datetime": "2027-06-02T12:00:00",
        "end_datetime": "2027-06-02T14:00:00",
        "event_status": "published",
        "headline_image_url": "https://public.test/headline-images/cleanup.jpg",
    }
    hockey_summary = {
        **beach_summary,
        "id": str(hockey.id),
        "name": "Hockey Night",
        "location": "Toronto",
        "start_datetime": "2027-06-03T12:00:00",
        "end_datetime": "2027-06-03T14:00:00",
    }
    park_summary = {
        **hockey_summary,
        "id": str(park.id),
        "name": "Park Cleanup",
        "start_datetime": "2027-05-31T12:00:00",
        "end_datetime": "2027-05-31T14:00:00",
        "event_status": "completed",
    }
    assert await get_my_events(parent) == {
        "upcoming": [
            upcoming(parent, beach_summary, parent_beach, "accepted"),
            upcoming(kim, beach_summary, kim_beach, "needs_confirmation", "2027-06-02T09:00:00"),
            upcoming(lee, beach_summary, lee_beach, "waitlisted"),
            upcoming(lee, hockey_summary, lee_hockey, "accepted"),
        ],
        "attended": [
            row(kim, park_summary, attended_at="2027-05-31T12:00:00", feedback_given=False)
        ],
    }


async def test_only_my_family(
    get_my_events, make_user, make_child, make_event, make_registration, make_attendance
):
    admin = await make_user(role=UserRole.ADMIN)
    parent = await make_user()
    admins_child = await make_child(admin)
    parents_child = await make_child(parent)
    event = await make_event(NOW + DAY)
    past_event = await make_event(NOW - DAY)
    for user in (admin, parent, admins_child, parents_child):
        await make_registration(user, event)
        await make_attendance(user, past_event)

    for caller, child in ((admin, admins_child), (parent, parents_child)):
        my_events = await get_my_events(caller)
        for rows in (my_events["upcoming"], my_events["attended"]):
            assert [(row["user_id"], row["is_self"]) for row in rows] == [
                (caller.id, True),
                (child.id, False),
            ]
    # A child's events don't include their guardian's
    assert len((await get_my_events(parents_child))["upcoming"]) == 1


async def test_each_status(
    get_my_events, make_user, make_child, make_event, make_registration, make_request
):
    parent = await make_user()
    event = await make_event(NOW + DAY)
    lottery = await make_event(NOW + DAY, registration_type="lottery")

    async def register(status, event=event):
        return await make_registration(await make_child(parent), event, status)

    pending = await register(WAITLIST, lottery)
    waitlisted = await register(WAITLIST)
    unanswered = await register(ACCEPTED)
    confirmed = await register(ACCEPTED)
    accepted = await register(ACCEPTED)
    cancelled = await register(CANCELLED)
    for registration in (waitlisted, unanswered, cancelled):
        await make_request(registration)
    await make_request(confirmed, confirmation_time=SIGNED_UP)

    my_events = await get_my_events(parent)

    shown = {
        row["registration_id"]: (row["status"], row["confirm_by"]) for row in my_events["upcoming"]
    }
    assert shown == {
        pending.id: ("pending", None),
        waitlisted.id: ("waitlisted", None),
        unanswered.id: ("needs_confirmation", "2027-06-02T09:00:00"),
        confirmed.id: ("confirmed", None),
        accepted.id: ("accepted", None),
        cancelled.id: ("cancelled", None),
    }


async def test_newest_registration_counts(
    get_my_events, make_user, make_child, make_event, make_registration
):
    parent = await make_user()
    child = await make_child(parent)
    event = await make_event(NOW + DAY)
    # The newest registration is the latest one, even if it has a lower id
    newest = await make_registration(parent, event, registered_at=SIGNED_UP + HOUR)
    await make_registration(parent, event, CANCELLED, registered_at=SIGNED_UP)
    # At the same moment, the higher id is the newest
    await make_registration(child, event, CANCELLED, registered_at=SIGNED_UP)
    newest_at_once = await make_registration(child, event, WAITLIST, registered_at=SIGNED_UP)

    my_events = await get_my_events(parent)

    assert [(row["registration_id"], row["status"]) for row in my_events["upcoming"]] == [
        (newest.id, "accepted"),
        (newest_at_once.id, "waitlisted"),
    ]


async def test_upcoming_until_the_event_ends(
    get_my_events, make_user, make_event, make_registration
):
    user = await make_user()
    ends_now = await make_event(NOW - HOUR, NOW)
    just_ended = await make_event(NOW - HOUR, NOW - SECOND)
    for event in (ends_now, just_ended):
        await make_registration(user, event)

    my_events = await get_my_events(user)

    assert who_and_where(my_events["upcoming"]) == [(user.id, str(ends_now.id))]


async def test_checked_in_moves_to_attended(
    get_my_events, make_user, make_child, make_event, make_registration, make_attendance
):
    parent = await make_user()
    checked_in = await make_child(parent)
    no_time = await make_child(parent)
    event = await make_event(NOW - HOUR)
    later_event = await make_event(NOW + DAY)
    for user in (parent, checked_in, no_time):
        await make_registration(user, event)
    await make_registration(checked_in, later_event)
    await make_attendance(checked_in, event, NOW - HOUR)
    await make_attendance(no_time, event, attended_at=None)

    my_events = await get_my_events(parent)

    assert who_and_where(my_events["upcoming"]) == [
        (parent.id, str(event.id)),
        (no_time.id, str(event.id)),
        (checked_in.id, str(later_event.id)),
    ]
    assert who_and_where(my_events["attended"]) == [(checked_in.id, str(event.id))]
    assert my_events["attended"][0]["attended_at"] == "2027-06-01T11:00:00"


async def test_drop_in_is_attended(get_my_events, make_user, make_event, make_attendance):
    user = await make_user()
    event = await make_event(NOW - DAY)
    await make_attendance(user, event)

    my_events = await get_my_events(user)

    assert my_events["upcoming"] == []
    assert who_and_where(my_events["attended"]) == [(user.id, str(event.id))]


async def test_missed_event_is_in_neither_list(
    get_my_events, make_user, make_child, make_event, make_registration, make_attendance
):
    parent = await make_user()
    child = await make_child(parent)
    event = await make_event(NOW - DAY)
    for user in (parent, child):
        await make_registration(user, event)
    await make_attendance(child, event, attended_at=None)

    assert await get_my_events(parent) == {"upcoming": [], "attended": []}


async def test_feedback_given(
    get_my_events, db_session, make_user, make_child, make_event, make_attendance
):
    parent = await make_user()
    child = await make_child(parent)
    newer, older = await make_event(NOW - DAY), await make_event(NOW - 2 * DAY)
    for user in (parent, child):
        for event in (newer, older):
            await make_attendance(user, event)
    form = FormTemplate(form_json={"formId": "event_feedback"})
    # The child's answers to the older event's own registration form aren't feedback
    for user, event, form_id in ((child, newer, form.id), (child, older, None)):
        db_session.add(FormSubmission(user_id=user.id, event_instance_id=event.id, form_id=form_id))
    db_session.add(form)

    my_events = await get_my_events(parent)

    given = [
        (row["user_id"], row["event"]["id"], row["feedback_given"]) for row in my_events["attended"]
    ]
    assert given == [
        (parent.id, str(newer.id), False),
        (child.id, str(newer.id), True),
        (parent.id, str(older.id), False),
        (child.id, str(older.id), False),
    ]


async def test_order(
    get_my_events, make_user, make_child, make_event, make_registration, make_attendance
):
    # The caller comes first even with a higher id than a child
    older_child = await make_user(email=None, profile_type="child")
    parent = await make_user()
    younger_child = await make_child(parent)
    older_child.guardian_id = parent.id
    family = [parent, older_child, younger_child]

    async def make_events(first: datetime, second: datetime):
        """One event at `first` and two at `second`, as the response should order them"""
        low, middle, high = sorted(uuid4() for _ in range(3))
        return [
            await make_event(first, id=high),
            await make_event(second, id=low),
            await make_event(second, id=middle),
        ]

    upcoming = await make_events(NOW + DAY, NOW + 2 * DAY)
    attended = await make_events(NOW - DAY, NOW - 2 * DAY)
    for event in reversed(upcoming):
        for user in reversed(family):
            await make_registration(user, event)
    for event in reversed(attended):
        for user in reversed(family):
            await make_attendance(user, event)

    my_events = await get_my_events(parent)

    assert who_and_where(my_events["upcoming"]) == [
        (user.id, str(event.id)) for event in upcoming for user in family
    ]
    assert who_and_where(my_events["attended"]) == [
        (user.id, str(event.id)) for event in attended for user in family
    ]


async def test_query_count_does_not_grow(
    client_session,
    get_my_events,
    make_user,
    make_child,
    make_event,
    make_registration,
    make_request,
    make_attendance,
):
    async def count_queries(children: int, events: int) -> int:
        parent = await make_user()
        family = [parent, *[await make_child(parent) for _ in range(children)]]
        for _ in range(events):
            event, past_event = await make_event(NOW + DAY), await make_event(NOW - DAY)
            for user in family:
                await make_request(await make_registration(user, event))
                await make_attendance(user, past_event)
        await client_session.commit()

        statements = []

        def record(_conn, _cursor, statement, *_args) -> None:
            statements.append(statement)

        engine = client_session.bind.sync_engine
        sqlalchemy_event.listen(engine, "before_cursor_execute", record)
        my_events = await get_my_events(parent)
        sqlalchemy_event.remove(engine, "before_cursor_execute", record)
        assert len(my_events["upcoming"]) == len(family) * events
        assert len(my_events["attended"]) == len(family) * events
        return len(statements)

    few = await count_queries(1, 1)
    assert few > 0
    assert await count_queries(10, 5) == few


async def test_my_events_needs_login(app, client):
    app.dependency_overrides.pop(get_current_user)

    assert (await client.get("/users/me/events")).status_code == 401


async def test_no_events(get_my_events, make_user):
    assert await get_my_events(await make_user()) == {"upcoming": [], "attended": []}
