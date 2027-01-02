from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from dateutil.relativedelta import relativedelta
from sqlalchemy import event as sqlalchemy_event

from app.dependencies.auth import get_current_user
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import RegistrationStatusEnum, UserProfileType, UserRole
from app.models.user import User
from app.routers import analytics_routes
from app.services.implementations.check_in_service import toronto_now

NOW = datetime(2027, 6, 1, 12)
DAY = timedelta(days=1)
CAME = {"registered": 1, "attended": 1, "no_shows": 0}
MISSED = {"registered": 1, "attended": 0, "no_shows": 1}


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setattr(analytics_routes, "toronto_now", lambda: NOW)


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture
def check_in(db_session):
    async def _check_in(user, event, attended_at: datetime | None = NOW - DAY) -> None:
        db_session.add(
            Attendance(user_id=user.id, event_instance_id=event.id, attended_at=attended_at)
        )
        await db_session.flush()

    return _check_in


@pytest.fixture
def get(client, db_session):
    async def _get(path: str, **params):
        await db_session.commit()
        response = await client.get(f"/analytics{path}", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    return _get


def numbers(event: dict) -> dict:
    return {key: event[key] for key in ("registered", "attended", "no_shows")}


def born(years_ago: int, days_later: int = 0) -> datetime:
    """A birth date. People born `days_later` than today are still a year younger."""
    today = toronto_now().replace(hour=0, minute=0, second=0, microsecond=0)
    return today - relativedelta(years=years_ago) + timedelta(days=days_later)


async def test_which_events_are_past(get, make_event):
    hour = timedelta(hours=1)
    await make_event(NOW - 9 * DAY, name="Old")
    await make_event(NOW - 2 * DAY, name="Recent", event_status="completed")
    await make_event(NOW - 3 * hour, NOW - timedelta(seconds=1), name="Just over")
    await make_event(NOW - hour, NOW + hour, name="Still going")
    await make_event(NOW + DAY, name="Upcoming")
    for status in ("cancelled", "draft", "scheduled"):
        await make_event(NOW - DAY, name=status, event_status=status)

    assert [event["name"] for event in await get("/events")] == ["Just over", "Recent", "Old"]
    assert (await get("/summary"))["events"]["past_events"] == 3


@pytest.mark.parametrize(
    ("status", "request_fields", "came", "expected"),
    [
        ("accepted", None, True, CAME),
        ("accepted", None, False, MISSED),
        ("accepted", {"email_status": "confirmed", "confirmation_time": NOW}, False, MISSED),
        # Never confirmed, so it isn't a no-show
        ("accepted", {"email_status": "sent"}, False, {**MISSED, "no_shows": 0}),
        ("accepted", {"email_status": "sent"}, True, CAME),
        ("cancelled", None, False, {"registered": 0, "attended": 0, "no_shows": 0}),
        ("waitlist", None, False, {"registered": 0, "attended": 0, "no_shows": 0}),
        # Staff let them in anyway
        ("waitlist", None, True, {"registered": 0, "attended": 1, "no_shows": 0}),
    ],
)
async def test_who_counts(
    get,
    db_session,
    make_user,
    make_event,
    make_registration,
    check_in,
    status,
    request_fields,
    came,
    expected,
):
    user = await make_user()
    event = await make_event(NOW - DAY)
    registration = await make_registration(user, event, RegistrationStatusEnum(status))
    if request_fields:
        db_session.add(ConfirmationRequest(registration_id=registration.id, **request_fields))
    if came:
        await check_in(user, event)

    assert numbers(await get(f"/events/{event.id}")) == expected
    person = await get(f"/people/{user.id}")
    assert person["events_attended"] == expected["attended"]
    assert person["no_shows"] == expected["no_shows"]


async def test_attendance_that_was_undone_is_a_no_show(
    get, make_user, make_event, make_registration, check_in
):
    user, event = await make_user(), await make_event(NOW - DAY)
    await make_registration(user, event)
    await check_in(user, event, attended_at=None)

    assert numbers(await get(f"/events/{event.id}")) == MISSED


async def test_removing_a_strike_does_not_change_the_numbers(
    get, make_user, make_event, make_registration, make_strike
):
    user, event = await make_user(), await make_event(NOW - DAY)
    registration = await make_registration(user, event)
    await make_strike(user, NOW + DAY, revoked_at=NOW, registration=registration)

    assert numbers(await get(f"/events/{event.id}")) == MISSED


async def test_summary_of_events(get, make_user, make_event, make_registration, check_in):
    people = [await make_user() for _ in range(5)]
    walk = await make_event(NOW - 3 * DAY, name="Walk", max_attendees=4)
    for person in people[:4]:
        await make_registration(person, walk)
    for person in people[:3]:
        await check_in(person, walk)
    drop_in = await make_event(NOW - 2 * DAY, name="Drop-in", registration_type="dropin")
    await check_in(people[0], drop_in)
    await check_in(people[4], drop_in)
    cancelled = await make_event(NOW - DAY, event_status="cancelled")
    await make_registration(people[0], cancelled)
    await check_in(people[1], cancelled)
    still_going = await make_event(NOW - DAY, NOW + DAY)
    await check_in(people[3], still_going)
    upcoming = await make_event(NOW + DAY)
    await make_registration(people[0], upcoming)

    events = await get("/events")
    assert [(event["name"], event["capacity"], numbers(event)) for event in events] == [
        ("Drop-in", 10, {"registered": 0, "attended": 2, "no_shows": 0}),
        ("Walk", 4, {"registered": 4, "attended": 3, "no_shows": 1}),
    ]
    summary = await get("/summary")
    # 3 of 4 at the walk. The drop-in would make it look better than it is
    assert summary["events"] == {
        "past_events": 2,
        "registered": 4,
        "attended": 5,
        "no_shows": 1,
        "attendance_rate": 0.75,
    }
    assert summary["people"]["total"] == 5
    assert summary["people"]["attended"] == 4
    assert summary["people"]["came_back"] == 1


async def test_nothing_yet(get):
    summary = await get("/summary")

    assert summary["events"]["attendance_rate"] is None
    assert summary["people"]["total"] == 0
    assert summary["people"]["by_city"] == []
    assert await get("/events") == []
    assert await get("/people") == []


async def test_summary_of_people(get, make_user):
    await make_user(role=UserRole.ADMIN, city="Toronto", gender="Woman", date_of_birth=born(40))
    await make_user(city="toronto ", gender="Woman", date_of_birth=born(13))
    await make_user(city="Toronto", gender="woman", date_of_birth=born(13, days_later=1))
    await make_user(city="Toronto", gender="Man", date_of_birth=born(65))
    await make_user(city="Montréal", gender="", date_of_birth=born(64))
    await make_user(city="MONTRÉAL")

    people = (await get("/summary"))["people"]

    assert people["total"] == 5
    assert [(group["label"], group["count"]) for group in people["by_age_group"]] == [
        ("0-12", 1),
        ("13-17", 1),
        ("18-24", 0),
        ("25-34", 0),
        ("35-49", 0),
        ("50-64", 1),
        ("65+", 1),
        (None, 1),
    ]
    assert people["by_gender"] == [
        {"label": None, "count": 2},
        {"label": "Woman", "count": 2},
        {"label": "Man", "count": 1},
    ]
    assert people["by_city"] == [
        {"label": "Toronto", "count": 3},
        {"label": "Montréal", "count": 2},
    ]


async def test_list_of_people(get, make_user, make_strike):
    parent = await make_user(
        first_name="Ana", last_name="Silva", phone_number="416-555-0101", email="ana@example.com"
    )
    await make_user(
        first_name="Zoe",
        last_name="silva",
        email=None,
        profile_type=UserProfileType.CHILD,
        guardian_id=parent.id,
        date_of_birth=born(9),
        city="Toronto",
    )
    await make_user(first_name="Ben", last_name="Adams")
    await make_user(first_name="Cher", last_name=None)
    await make_user(first_name="Sam", last_name="Staff", role=UserRole.ADMIN)
    await make_strike(parent, NOW + DAY)
    await make_strike(parent, NOW - DAY)
    await make_strike(parent, NOW + DAY, revoked_at=NOW)

    people = await get("/people")

    assert [person["first_name"] for person in people] == ["Ben", "Ana", "Zoe", "Cher"]
    zoe = people[2]
    assert zoe.pop("user_id") == parent.id + 1
    assert zoe == {
        "first_name": "Zoe",
        "last_name": "silva",
        "profile_type": "child",
        "guardian_name": "Ana Silva",
        "email": "ana@example.com",
        "phone_number": "416-555-0101",
        "age": 9,
        "gender": None,
        "city": "Toronto",
        "events_attended": 0,
        "no_shows": 0,
        "active_strikes": 1,
    }


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, ["Ana", "Bo", "Cy", "Di"]),
        ({"min_age": 18}, ["Bo", "Cy"]),
        ({"max_age": 17}, ["Ana"]),
        ({"min_age": 18, "max_age": 30}, ["Bo"]),
        ({"min_age": 31, "max_age": 30}, []),
        ({"city": " toronto"}, ["Ana", "Bo"]),
        ({"city": "Tor"}, []),
        ({"gender": "WOMAN"}, ["Ana", "Cy"]),
        ({"name": "o li"}, ["Bo"]),
        ({"name": "%"}, ["Di"]),
        ({"name": "_"}, []),
        ({"city": "Toronto", "gender": "woman", "max_age": 17, "name": "an"}, ["Ana"]),
        ({"city": "Toronto", "gender": "woman", "min_age": 18}, []),
    ],
)
async def test_filters(get, make_user, filters, expected):
    await make_user(
        first_name="Ana", last_name="A", city="Toronto", gender="Woman", date_of_birth=born(17)
    )
    await make_user(
        first_name="Bo", last_name="Li", city="toronto", gender="Man", date_of_birth=born(18)
    )
    await make_user(
        first_name="Cy", last_name="M", city="Ajax", gender="woman", date_of_birth=born(31)
    )
    await make_user(first_name="Di", last_name="N%")

    assert [person["first_name"] for person in await get("/people", **filters)] == expected


async def test_same_queries_for_any_number_of_people(get, client_session, make_user):
    queries: list[str] = []

    @sqlalchemy_event.listens_for(client_session.bind.sync_engine, "before_cursor_execute")
    def record(conn, cursor, statement, *args):
        if statement.startswith("SELECT"):
            queries.append(statement)

    await make_user()
    await get("/people")
    for_one = queries.copy()
    queries.clear()
    for _ in range(5):
        await make_user()
    await get("/people")

    # Listing every id makes the queries slow, and fails above 32,767 people
    assert queries == for_one


async def test_one_person(get, make_user, make_event, make_registration, check_in):
    user, someone_else = await make_user(first_name="Ana"), await make_user()
    missed = await make_event(NOW - 5 * DAY, name="Missed")
    came = await make_event(NOW - 3 * DAY, name="Came")
    await make_registration(user, missed)
    await make_registration(user, came)
    await check_in(user, came)
    await make_registration(user, await make_event(NOW + DAY, name="Upcoming"))
    await make_registration(someone_else, await make_event(NOW - DAY, name="Not theirs"))
    await check_in(someone_else, missed)
    await check_in(someone_else, await make_event(NOW - 2 * DAY, name="Not theirs either"))

    person = await get(f"/people/{user.id}")

    assert person["first_name"] == "Ana"
    assert (person["events_attended"], person["no_shows"]) == (1, 1)
    assert person["past_events"] == [
        {
            "event_id": str(event.id),
            "name": event.name,
            "start_datetime": event.start_datetime.isoformat(),
            "attended": attended,
        }
        for event, attended in ((came, True), (missed, False))
    ]


async def test_not_found(client, client_session, make_event):
    upcoming = await make_event(NOW + DAY)
    await client_session.commit()

    for event_id in (uuid4(), upcoming.id):
        response = await client.get(f"/analytics/events/{event_id}")
        assert response.status_code == 404
        assert response.json()["detail"] == f"There is no past event with id {event_id}"
    assert (await client.get("/analytics/people/999")).status_code == 404


@pytest.mark.parametrize(
    "path", ["/summary", "/events", f"/events/{uuid4()}", "/people", "/people/1"]
)
async def test_only_for_admins(app, client, path):
    app.dependency_overrides[get_current_user] = lambda: User(id=1, role=UserRole.ATTENDEE)
    assert (await client.get(f"/analytics{path}")).status_code == 403

    del app.dependency_overrides[get_current_user]
    assert (await client.get(f"/analytics{path}")).status_code == 401
