from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.config import settings
from app.dependencies.auth import get_current_user
from app.models.enum import UserRole
from app.models.event import Event
from app.models.user import User
from app.services.implementations import registration_service as registration_module

START = datetime(2027, 3, 15, 10)
TWO_WEEKS = 24 * 14


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The time people sign up and cancel at, two weeks before START until a test moves it."""
    clock = SimpleNamespace()

    def hours_before_start(hours: float) -> None:
        clock.now = START - timedelta(hours=hours)

    clock.set = hours_before_start
    clock.set(TWO_WEEKS)
    monkeypatch.setattr(registration_module, "toronto_now", lambda: clock.now)
    return clock


@pytest.fixture
def new_event(client):
    async def _make(max_attendees: int = 1, **fields) -> str:
        response = await client.post(
            "/events",
            json={
                "name": "Cleanup",
                "description": "d",
                "location": "Toronto",
                "max_attendees": max_attendees,
                "max_waitlist": 10,
                "event_status": "published",
                "headline_image_key": "headline-images/cleanup.jpg",
                "start_datetime": START.isoformat(),
                "end_datetime": (START + timedelta(hours=2)).isoformat(),
                **fields,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return _make


@pytest.fixture
def sign_up(client, clock):
    """Signs up a new parent and their children, a minute after the sign-up before."""
    count = 0

    async def _sign_up(event_id: str, children: int = 0) -> list[dict]:
        nonlocal count
        count += 1
        parent = await client.post("/users/", json={"email": f"person{count}@example.com"})
        user_ids = [parent.json()["id"]]
        for _ in range(children):
            child = await client.post(
                "/users/", json={"profile_type": "child", "guardian_id": user_ids[0]}
            )
            user_ids.append(child.json()["id"])
        clock.now += timedelta(minutes=1)
        response = await client.post(
            "/registrations/", json={"event_instance_id": event_id, "user_ids": user_ids}
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _sign_up


@pytest.fixture
def cancel(app, client):
    """Cancels a registration, logged in as `user_id` (the fake admin by default)."""

    async def _cancel(registration: dict, user_id: int | None = None):
        admin_login = app.dependency_overrides[get_current_user]
        if user_id is not None:
            attendee = User(id=user_id, role=UserRole.ATTENDEE)
            app.dependency_overrides[get_current_user] = lambda: attendee
        response = await client.post(f"/registrations/{registration['id']}/cancel")
        app.dependency_overrides[get_current_user] = admin_login
        return response

    return _cancel


@pytest.fixture
def saved(client):
    """Each registration as it is now."""

    async def _saved(registrations: list[dict]) -> list[dict]:
        return [(await client.get(f"/registrations/{r['id']}")).json() for r in registrations]

    return _saved


@pytest.fixture
def statuses(saved):
    async def _statuses(registrations: list[dict]) -> list[str]:
        return [registration["status"] for registration in await saved(registrations)]

    return _statuses


@pytest.fixture
def strikes(client):
    """(user_id, registration_id) of every strike."""

    async def _strikes() -> list[tuple[int, int]]:
        return [(s["user_id"], s["registration_id"]) for s in (await client.get("/strikes")).json()]

    return _strikes


@pytest.fixture
def requests(client):
    """Every confirmation request for an event."""

    async def _requests(event_id: str) -> list[dict]:
        return (await client.get("/confirmation_requests/", params={"event_id": event_id})).json()

    return _requests


async def test_cancelling_frees_the_spot_for_the_next_person(
    client, clock, new_event, sign_up, cancel, statuses, strikes, requests
):
    event_id = await new_event()
    [first], second, third = [await sign_up(event_id) for _ in range(3)]
    assert (first["status"], await statuses(second + third)) == ("accepted", ["waitlist"] * 2)

    response = await cancel(first, first["user_id"])

    assert response.status_code == 200
    cancelled = response.json()
    assert (cancelled["id"], cancelled["status"]) == (first["id"], "cancelled")
    assert cancelled["cancelled_at"] == clock.now.isoformat()
    assert cancelled["is_late_cancellation"] is False
    assert await statuses([first] + second + third) == ["cancelled", "accepted", "waitlist"]
    event = (await client.get(f"/events/{event_id}")).json()
    assert (event["spots_filled"], event["waitlist_count"]) == (1, 1)
    assert await strikes() == []
    assert await requests(event_id) == []


@pytest.mark.parametrize(("hours", "late"), [(47, True), (48, False), (49, False)])
async def test_late_at_47_hours_not_at_49(
    clock, new_event, sign_up, cancel, statuses, strikes, requests, hours, late
):
    event_id = await new_event()
    [first], second = await sign_up(event_id), await sign_up(event_id)
    clock.set(hours)

    response = await cancel(first, first["user_id"])

    assert response.status_code == 200
    assert response.json()["is_late_cancellation"] is late
    assert await strikes() == ([(first["user_id"], first["id"])] if late else [])
    assert await statuses(second) == ["accepted"]
    asked = [(r["registration_id"], r["email_status"]) for r in await requests(event_id)]
    assert asked == ([(second[0]["id"], "pending")] if late else [])


async def test_cancelled_at_set_by_staff_does_not_hide_a_late_cancellation(
    client, clock, new_event, sign_up, cancel, strikes
):
    [person] = await sign_up(await new_event())
    earlier = {"cancelled_at": clock.now.isoformat()}
    assert (await client.patch(f"/registrations/{person['id']}", json=earlier)).status_code == 200
    clock.set(47)

    response = await cancel(person, person["user_id"])

    assert response.json()["cancelled_at"] == clock.now.isoformat()
    assert response.json()["is_late_cancellation"] is True
    assert await strikes() == [(person["user_id"], person["id"])]


@pytest.mark.parametrize(
    ("type_cutoff", "hours", "late"),
    [(24, 30, False), (24, 24, False), (72, 60, True), (None, 30, False), (None, 11, True)],
)
async def test_cutoff_comes_from_the_event_type(
    monkeypatch, client, clock, new_event, sign_up, cancel, strikes, type_cutoff, hours, late
):
    monkeypatch.setattr(settings, "strike_late_cancellation_hours", 12)
    fields = {}
    if type_cutoff is not None:
        event_type = await client.post(
            "/event-types/",
            json={
                "name": "Cleanup",
                "headline_image_key": "headline-images/cleanup.jpg",
                "description": "d",
                "location": "Toronto",
                "max_attendees": 10,
                "cancellation_cutoff_hours": type_cutoff,
            },
        )
        fields = {"event_type_id": event_type.json()["id"]}
    [person] = await sign_up(await new_event(**fields))
    clock.set(hours)

    response = await cancel(person)

    assert response.json()["is_late_cancellation"] is late
    assert len(await strikes()) == (1 if late else 0)


@pytest.mark.parametrize(
    ("who", "expected"), [("self", 200), ("guardian", 200), ("admin", 200), ("stranger", 403)]
)
async def test_who_can_cancel(new_event, sign_up, cancel, statuses, who, expected):
    event_id = await new_event(max_attendees=10)
    parent, child = await sign_up(event_id, children=1)
    [stranger] = await sign_up(event_id)
    registration, user_id = {
        "self": (parent, parent["user_id"]),
        "guardian": (child, parent["user_id"]),
        "admin": (child, None),
        "stranger": (child, stranger["user_id"]),
    }[who]

    response = await cancel(registration, user_id)

    assert response.status_code == expected
    assert await statuses([registration]) == ["cancelled" if expected == 200 else "accepted"]


async def test_unknown_registration_is_404(cancel):
    assert (await cancel({"id": 99999})).status_code == 404
    assert (await cancel({"id": 99999}, user_id=1)).status_code == 404


async def test_cancelling_needs_a_login(app, client, new_event, sign_up):
    [person] = await sign_up(await new_event())
    app.dependency_overrides.pop(get_current_user)

    response = await client.post(f"/registrations/{person['id']}/cancel")

    assert response.status_code == 401


async def test_already_cancelled_or_started_is_409(
    clock, new_event, sign_up, cancel, saved, strikes
):
    event_id = await new_event(max_attendees=2)
    early, late, never, *waiting = [(await sign_up(event_id))[0] for _ in range(5)]
    await cancel(early)
    clock.set(47)
    await cancel(late)
    before = await saved([early, late, never, *waiting])
    assert await strikes() == [(late["user_id"], late["id"])]

    clock.set(1)
    for registration in (early, late):
        response = await cancel(registration)
        assert response.status_code == 409
        assert "already cancelled" in response.json()["detail"]
    clock.set(0)
    response = await cancel(never)
    assert response.status_code == 409
    assert "started" in response.json()["detail"]

    assert await saved([early, late, never, *waiting]) == before
    assert len(await strikes()) == 1


async def test_cancelling_one_child_keeps_the_others(
    clock, new_event, sign_up, cancel, saved, strikes
):
    parent, kid1, kid2 = await sign_up(await new_event(max_attendees=3), children=2)
    clock.set(47)

    response = await cancel(kid1, parent["user_id"])

    assert response.status_code == 200
    assert response.json()["group_id"] == parent["group_id"]
    others = await saved([parent, kid2])
    assert [(r["status"], r["group_id"]) for r in others] == [("accepted", parent["group_id"])] * 2
    assert await strikes() == [(parent["user_id"], kid1["id"])]


async def test_cancelling_a_waitlisted_spot(clock, new_event, sign_up, cancel, statuses, strikes):
    event_id = await new_event()
    taken, [waiting], others = [await sign_up(event_id) for _ in range(3)]
    clock.set(47)

    response = await cancel(waiting, waiting["user_id"])

    assert response.status_code == 200
    # It records when they cancelled, even though they had no spot to give up
    assert response.json()["is_late_cancellation"] is True
    assert await strikes() == []
    assert await statuses(taken + others) == ["accepted", "waitlist"]


async def test_the_rest_of_a_waiting_family_may_fit_once_one_cancels(
    new_event, sign_up, cancel, saved
):
    event_id = await new_event(max_attendees=3)
    await sign_up(event_id)
    parent, kid1, kid2 = await sign_up(event_id, children=2)
    assert kid1["status"] == "waitlist"

    await cancel(kid1, parent["user_id"])

    others = await saved([parent, kid2])
    assert [(r["status"], r["group_id"]) for r in others] == [("accepted", parent["group_id"])] * 2


@pytest.mark.parametrize("confirmed", [False, True])
async def test_unanswered_confirmation_gets_no_strike(
    client, clock, new_event, sign_up, cancel, statuses, strikes, requests, confirmed
):
    event_id = await new_event()
    [first], [second] = await sign_up(event_id), await sign_up(event_id)
    clock.set(49)
    await cancel(first)
    assert await requests(event_id) == []
    [third] = await sign_up(event_id)
    clock.set(47)
    await cancel(second)
    [request] = await requests(event_id)
    assert request["registration_id"] == third["id"]
    if confirmed:
        answer = {"email_status": "confirmed", "confirmation_time": clock.now.isoformat()}
        await client.patch(f"/confirmation_requests/{request['id']}", json=answer)
    clock.set(24)

    response = await cancel(third, third["user_id"])

    assert response.status_code == 200
    assert response.json()["is_late_cancellation"] is True
    expected = [second["id"], third["id"]] if confirmed else [second["id"]]
    assert sorted(registration_id for _, registration_id in await strikes()) == expected


async def test_event_cancelled_by_staff(
    client, clock, new_event, sign_up, cancel, statuses, strikes
):
    event_id = await new_event()
    [first], second = await sign_up(event_id), await sign_up(event_id)
    await client.patch(f"/events/{event_id}", json={"event_status": "cancelled"})
    clock.set(47)

    response = await cancel(first, first["user_id"])

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert response.json()["is_late_cancellation"] is False
    assert await strikes() == []
    assert await statuses(second) == ["waitlist"]


async def test_lottery_waitlist(
    client, client_session, clock, new_event, sign_up, cancel, statuses
):
    lottery = {
        "registration_type": "lottery",
        "registration_closes_at": (START - timedelta(days=3)).isoformat(),
    }
    event_id, other_id = [await new_event(max_attendees=2, **lottery) for _ in range(2)]
    other_waiting = await sign_up(other_id)
    first, second, waiting = [(await sign_up(event_id))[0] for _ in range(3)]
    for registration in (first, second):
        accepted = await client.patch(
            f"/registrations/{registration['id']}", json={"status": "accepted"}
        )
        assert accepted.status_code == 200

    await cancel(first)
    assert await statuses([waiting]) == ["waitlist"]

    for drawn_id in (event_id, other_id):
        event = await client_session.get(Event, UUID(drawn_id))
        event.lottery_drawn_at = clock.now
    await client_session.commit()
    await cancel(second)

    assert await statuses([waiting]) == ["accepted"]
    assert await statuses(other_waiting) == ["waitlist"]
