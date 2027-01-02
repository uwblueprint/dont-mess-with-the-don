import csv
import io
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from dateutil.relativedelta import relativedelta

from app.dependencies.auth import get_current_user
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import RegistrationStatusEnum, UserProfileType, UserRole
from app.models.user import User
from app.routers import analytics_routes
from app.services.implementations.check_in_service import toronto_now

NOW = datetime(2027, 6, 1, 12)
DAY = timedelta(days=1)
EVENTS = ["Event", "Start", "Location", "Capacity", "Registered", "Attended", "No-shows"]
CONTACT = ["First name", "Last name", "Guardian", "Email", "Phone number"]
PEOPLE = [*CONTACT, "Age", "Gender", "City", "Events attended", "No-shows", "Active strikes"]
ROSTER = [*CONTACT, "Status", "Checked in"]


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    monkeypatch.setattr(analytics_routes, "toronto_now", lambda: NOW)


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture
def download(client, db_session):
    """The rows of a file, read the way Excel does, with the header first"""

    async def _download(path: str, filename: str, **params) -> list[list[str]]:
        await db_session.commit()
        response = await client.get(path, params=params)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "text/csv; charset=utf-8"
        assert response.headers["content-disposition"] == f'attachment; filename="{filename}"'
        # Without this mark, Excel garbles accents
        assert response.content.startswith(b"\xef\xbb\xbf")
        return list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"), newline="")))

    return _download


async def test_events(download, db_session, make_user, make_event, make_registration):
    walk = await make_event(NOW - 2 * DAY, name="Walk, then lunch", max_attendees=4)
    await make_event(NOW - DAY, name='The "Big" One', location="Québec")
    await make_event(NOW + DAY, name="Upcoming")
    came, missed = await make_user(), await make_user()
    for user in (came, missed):
        await make_registration(user, walk)
    db_session.add(Attendance(user_id=came.id, event_instance_id=walk.id, attended_at=NOW))

    assert await download("/analytics/events/export", "events.csv") == [
        EVENTS,
        ['The "Big" One', "2027-05-31 12:00", "Québec", "10", "0", "0", "0"],
        ["Walk, then lunch", "2027-05-30 12:00", "Toronto", "4", "2", "1", "1"],
    ]


async def test_people(download, db_session, make_user, make_event, make_registration, make_strike):
    parent = await make_user(
        first_name="Ana",
        last_name="Roy",
        email="ana@example.com",
        phone_number="416-555-0101",
        date_of_birth=toronto_now() - relativedelta(years=30, days=1),
    )
    for days_ago in (1, 2, 3):
        event = await make_event(NOW - days_ago * DAY)
        await make_registration(parent, event)
        if days_ago > 1:
            db_session.add(
                Attendance(user_id=parent.id, event_instance_id=event.id, attended_at=NOW)
            )
    await make_user(
        first_name="Zoé",
        last_name="Roy",
        email=None,
        profile_type=UserProfileType.CHILD,
        guardian_id=parent.id,
        gender="Girl",
        city="Montréal",
    )
    await make_user(first_name="Sam", last_name="Staff", role=UserRole.ADMIN)
    await make_strike(parent, NOW + DAY)
    contact = ["ana@example.com", "416-555-0101"]
    zoe = ["Zoé", "Roy", "Ana Roy", *contact, "", "Girl", "Montréal", "0", "0", "1"]

    async def people(**filters) -> list[list[str]]:
        return await download("/analytics/people/export", "people.csv", **filters)

    ana = ["Ana", "Roy", "", *contact, "30", "", "", "2", "1", "1"]
    assert await people() == [PEOPLE, ana, zoe]
    assert await people(city="montréal") == [PEOPLE, zoe]
    assert await people(name="nobody") == [PEOPLE]


async def test_roster(download, db_session, make_user, make_event, make_registration):
    """Works before the event too."""
    event = await make_event(NOW + DAY)
    parent = await make_user(first_name="Ana", email="ana@example.com", phone_number="1")
    child = await make_user(
        first_name="Ben",
        email="ben@example.com",
        phone_number="2",
        profile_type=UserProfileType.CHILD,
        guardian_id=parent.id,
    )
    dropped_in = await make_user(first_name="Cy", email="cy@example.com")
    asked = await make_registration(parent, event, registered_at=NOW - 3 * DAY)
    db_session.add(ConfirmationRequest(registration_id=asked.id, email_status="sent"))
    await make_registration(
        child, event, RegistrationStatusEnum.WAITLIST, registered_at=NOW - 2 * DAY
    )
    await make_registration(await make_user(first_name="Dee"), await make_event(NOW + DAY))
    db_session.add(
        Attendance(
            user_id=dropped_in.id, event_instance_id=event.id, attended_at=NOW + timedelta(hours=1)
        )
    )

    assert await download(f"/events/{event.id}/roster/export", "roster.csv") == [
        ROSTER,
        ["Ana", "", "", "ana@example.com", "1", "Needs confirmation", ""],
        ["Ben", "", "Ana", "ana@example.com", "1", "Waitlisted", ""],
        ["Cy", "", "", "cy@example.com", "", "Not registered", "2027-06-01 13:00"],
    ]


@pytest.mark.parametrize(
    "typed",
    [
        '=HYPERLINK("http://bad.test","Click")',
        "+1-416-555-0101",
        "-1",
        "@SUM(1)",
        " =1+1",
        "\t=1+1",
        "\n=1+1",
        "\r=1+1",
    ],
)
async def test_text_never_becomes_a_formula(download, make_user, make_event, typed):
    """People choose their own names, and staff open the file in Excel."""
    user = await make_user(first_name=typed, last_name=typed, phone_number=typed, city=typed)
    await make_user(guardian_id=user.id, last_name="Z")
    await make_event(NOW - DAY, name=typed, location=typed)
    event = (await download("/analytics/events/export", "events.csv"))[1]
    _, adult, child = await download("/analytics/people/export", "people.csv")

    assert [event[0], event[2], adult[0], adult[1], adult[4], adult[7]] == [f"'{typed}"] * 6
    assert child[2].startswith("'")


async def test_ordinary_text_stays_the_same(download, make_user):
    await make_user(first_name="Anne-Marie", last_name="O'Neil", phone_number="(416) 555-0101")

    [_, row] = await download("/analytics/people/export", "people.csv")

    assert [row[0], row[1], row[4]] == ["Anne-Marie", "O'Neil", "(416) 555-0101"]


async def test_roster_of_an_unknown_event_is_404(client):
    assert (await client.get(f"/events/{uuid4()}/roster/export")).status_code == 404


@pytest.mark.parametrize(
    "path",
    ["/analytics/events/export", "/analytics/people/export", f"/events/{uuid4()}/roster/export"],
)
async def test_only_for_admins(app, client, path):
    app.dependency_overrides[get_current_user] = lambda: User(id=1, role=UserRole.ATTENDEE)
    assert (await client.get(path)).status_code == 403

    del app.dependency_overrides[get_current_user]
    assert (await client.get(path)).status_code == 401
