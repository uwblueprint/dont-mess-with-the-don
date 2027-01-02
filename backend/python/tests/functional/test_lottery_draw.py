import random
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlmodel import select

from app.dependencies.auth import get_current_user
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import RegistrationStatusEnum, UserRole
from app.models.event import Event
from app.models.registration import Registration
from app.models.user import User
from app.routers import my_events_routes
from app.services.implementations import event_service as event_module
from app.services.implementations import registration_service as registration_module

NOW = datetime(2027, 3, 1, 12)
START = NOW + timedelta(days=14)
DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)

PENDING = ("pending", None, None)
CONFIRMED_NOW = ("confirmed", NOW, None)


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The time for the routes: NOW, until a test moves it."""
    clock = SimpleNamespace(now=NOW)
    for module in (event_module, registration_module, my_events_routes):
        monkeypatch.setattr(module, "toronto_now", lambda: clock.now)
    return clock


@pytest.fixture
def last_entry_first(monkeypatch):
    """Draw in the opposite order to signing up, instead of at random."""
    monkeypatch.setattr(random.SystemRandom, "shuffle", lambda self, groups: groups.reverse())


@pytest.fixture
def make_lottery(make_event):
    """A lottery whose entries closed a day ago."""

    async def _make(max_attendees: int = 10, **fields) -> Event:
        return await make_event(
            START,
            **{
                "max_attendees": max_attendees,
                "registration_type": "lottery",
                "registration_closes_at": NOW - DAY,
                **fields,
            },
        )

    return _make


@pytest.fixture
def enter(make_user, make_registration):
    """Adds one entry to a lottery: a new person, or the people given."""
    entered = 0

    async def _enter(event: Event, *people: User) -> list[Registration]:
        nonlocal entered
        entered += 1
        group_id = uuid4()
        return [
            await make_registration(
                person,
                event,
                RegistrationStatusEnum.WAITLIST,
                registered_at=NOW - 2 * DAY + timedelta(minutes=entered),
                group_id=group_id,
            )
            for person in people or [await make_user()]
        ]

    return _enter


@pytest.fixture
def draw(client, db_session):
    async def _draw(event: Event):
        await db_session.commit()
        return await client.post(f"/events/{event.id}/lottery/draw")

    return _draw


@pytest.fixture
def saved(db_session):
    """Each person's status in the database."""

    async def _saved(*groups: list[Registration]) -> list[list[str]]:
        rows = await db_session.execute(select(Registration.id, Registration.status))
        statuses = {registration_id: status.value for registration_id, status in rows}
        return [[statuses[registration.id] for registration in group] for group in groups]

    return _saved


@pytest.fixture
def saved_requests(db_session):
    """(email_status, confirmation_time, deadline) of every request, by registration."""

    async def _requests() -> dict[int, tuple]:
        result = await db_session.execute(select(ConfirmationRequest))
        return {
            r.registration_id: (r.email_status.value, r.confirmation_time, r.deadline)
            for r in result.scalars()
        }

    return _requests


async def test_draw_fills_every_spot(make_lottery, enter, draw, saved):
    event = await make_lottery(max_attendees=3)
    entries = [await enter(event) for _ in range(5)]

    response = await draw(event)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == str(event.id)
    assert (body["spots_filled"], body["waitlist_count"]) == (3, 2)
    assert body["lottery_drawn_at"] == NOW.isoformat()
    assert sorted(await saved(*entries)) == [["accepted"]] * 3 + [["waitlist"]] * 2


async def test_every_winner_must_confirm(make_lottery, enter, draw, saved, saved_requests):
    event = await make_lottery(max_attendees=3)
    entries = [await enter(event) for _ in range(5)]

    await draw(event)

    statuses = await saved(*entries)
    winners = [
        entry[0].id
        for entry, status in zip(entries, statuses, strict=True)
        if status == ["accepted"]
    ]
    assert len(winners) == 3
    assert await saved_requests() == dict.fromkeys(winners, PENDING)


async def test_fewer_entries_than_spots_accepts_everyone(make_lottery, enter, draw, saved):
    event = await make_lottery(max_attendees=3)
    entries = [await enter(event) for _ in range(2)]

    response = await draw(event)

    assert (response.json()["spots_filled"], response.json()["waitlist_count"]) == (2, 0)
    assert await saved(*entries) == [["accepted"]] * 2


async def test_families_are_one_entry(
    last_entry_first, make_user, make_lottery, enter, draw, saved, saved_requests
):
    event = await make_lottery(max_attendees=2)
    guardian = await make_user()
    children = [
        await make_user(email=None, profile_type="child", guardian_id=guardian.id) for _ in range(2)
    ]
    first, second, third = [await enter(event) for _ in range(3)]
    family = await enter(event, guardian, *children)

    await draw(event)

    assert await saved(family, third, second, first) == [
        ["waitlist"] * 3,
        ["accepted"],
        ["accepted"],
        ["waitlist"],
    ]
    assert await saved_requests() == {second[0].id: PENDING, third[0].id: PENDING}


NOT_A_LOTTERY = "This event isn't a lottery"
ALREADY_DRAWN = "This lottery has already been drawn"
NOT_RUNNING = "This event has started or isn't published"
STILL_OPEN = "Entries for this lottery are still open"


@pytest.mark.parametrize(
    ("fields", "now", "detail"),
    [
        ({"registration_type": "auto_approve"}, NOW, NOT_A_LOTTERY),
        ({"lottery_drawn_at": NOW - DAY}, NOW, ALREADY_DRAWN),
        ({"event_status": "draft"}, NOW, NOT_RUNNING),
        ({"event_status": "scheduled", "publish_at": NOW + DAY}, NOW, NOT_RUNNING),
        ({"event_status": "cancelled"}, NOW, NOT_RUNNING),
        ({"event_status": "completed"}, NOW, NOT_RUNNING),
        ({}, START, NOT_RUNNING),
        ({}, NOW - DAY - SECOND, STILL_OPEN),
        ({"registration_closes_at": None}, NOW, STILL_OPEN),
        ({"registration_type": "auto_approve", "event_status": "draft"}, NOW, NOT_A_LOTTERY),
        ({"registration_type": "auto_approve", "lottery_drawn_at": NOW - DAY}, NOW, NOT_A_LOTTERY),
        ({"lottery_drawn_at": NOW - DAY, "event_status": "cancelled"}, NOW, ALREADY_DRAWN),
        ({"event_status": "cancelled"}, NOW - DAY - SECOND, NOT_RUNNING),
    ],
    ids=[
        "not a lottery",
        "already drawn",
        "draft",
        "scheduled",
        "cancelled",
        "completed",
        "started",
        "one second before closing",
        "no closing time",
        "draft and not a lottery",
        "no longer a lottery",
        "cancelled after the draw",
        "cancelled and still open",
    ],
)
async def test_draw_is_refused(
    db_session, clock, make_lottery, enter, draw, saved, fields, now, detail
):
    event = await make_lottery(**fields)
    entry = await enter(event)
    clock.now = now

    response = await draw(event)

    assert (response.status_code, response.json()["detail"]) == (409, detail)
    assert await saved(entry) == [["waitlist"]]
    await db_session.refresh(event)
    assert event.lottery_drawn_at == fields.get("lottery_drawn_at")


async def test_draw_at_closing(clock, make_lottery, enter, draw, saved):
    event = await make_lottery()
    entry = await enter(event)
    clock.now = NOW - DAY

    assert (await draw(event)).status_code == 200

    assert await saved(entry) == [["accepted"]]


async def test_second_draw_changes_nothing(
    client, clock, make_lottery, enter, draw, saved, saved_requests
):
    event = await make_lottery(max_attendees=3, post_event_photo_keys=["event-photos/a.jpg"])
    entries = [await enter(event) for _ in range(5)]
    drawn = (await draw(event)).json()
    before = (await saved(*entries), await saved_requests())
    clock.now = NOW + timedelta(hours=1)

    assert (await draw(event)).status_code == 409

    assert (await saved(*entries), await saved_requests()) == before
    assert (await client.get(f"/events/{event.id}")).json() == drawn


async def test_spots_given_out_by_staff_are_kept(
    client, db_session, clock, make_lottery, enter, draw, saved, saved_requests
):
    event = await make_lottery(max_attendees=3)
    chosen, *others = [await enter(event) for _ in range(5)]
    await db_session.commit()
    accepted = await client.patch(f"/registrations/{chosen[0].id}", json={"status": "accepted"})
    assert accepted.status_code == 200
    clock.now = NOW + timedelta(hours=1)

    response = await draw(event)

    assert (response.json()["spots_filled"], response.json()["waitlist_count"]) == (3, 2)
    assert await saved(chosen) == [["accepted"]]
    assert sorted(await saved(*others)) == [["accepted"]] * 2 + [["waitlist"]] * 2
    requests = await saved_requests()
    assert requests.pop(chosen[0].id) == CONFIRMED_NOW
    assert list(requests.values()) == [PENDING] * 2


async def test_who_can_draw(app, client, db_session, make_lottery, enter, draw, saved):
    event = await make_lottery()
    entry = await enter(event)
    await db_session.commit()
    unknown = await client.post(f"/events/{uuid4()}/lottery/draw")
    app.dependency_overrides[get_current_user] = lambda: User(id=1, role=UserRole.ATTENDEE)
    as_attendee = await draw(event)
    app.dependency_overrides.pop(get_current_user)
    without_login = await draw(event)

    codes = [response.status_code for response in (unknown, as_attendee, without_login)]
    assert codes == [404, 403, 401]
    assert await saved(entry) == [["waitlist"]]
    await db_session.refresh(event)
    assert event.lottery_drawn_at is None


async def test_shown_status_changes_after_the_draw(
    app, client, db_session, last_entry_first, make_user, make_lottery, enter, draw
):
    event = await make_lottery(max_attendees=1)
    parent = await make_user()
    child = await make_user(email=None, profile_type="child", guardian_id=parent.id)
    [parent_entry], [child_entry] = await enter(event, parent), await enter(event, child)
    await db_session.commit()

    async def shown() -> dict[int, str]:
        admin_login = app.dependency_overrides[get_current_user]
        app.dependency_overrides[get_current_user] = lambda: parent
        my_events = (await client.get("/users/me/events")).json()
        app.dependency_overrides[get_current_user] = admin_login
        return {row["registration_id"]: row["status"] for row in my_events["upcoming"]}

    assert await shown() == {parent_entry.id: "pending", child_entry.id: "pending"}

    await draw(event)

    assert await shown() == {parent_entry.id: "waitlisted", child_entry.id: "needs_confirmation"}


async def test_draw_with_no_entries(make_lottery, draw):
    event = await make_lottery()

    response = await draw(event)

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["spots_filled"], body["waitlist_count"]) == (0, 0)
    assert body["lottery_drawn_at"] == NOW.isoformat()
    assert (await draw(event)).status_code == 409
