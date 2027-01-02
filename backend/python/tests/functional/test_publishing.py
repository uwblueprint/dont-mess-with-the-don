from datetime import datetime, timedelta
from uuid import UUID

import pytest

from app.dependencies.auth import get_current_user, get_optional_user
from app.dependencies.services import get_event_service
from app.models.attendance import Attendance
from app.models.enum import RegistrationStatusEnum, UserRole
from app.models.registration import Registration
from app.models.user import User
from app.services.implementations import event_service

NOW = datetime(2030, 6, 1, 12)
START = NOW + timedelta(days=7)
MINUTE = timedelta(minutes=1)
SECOND = timedelta(seconds=1)
PUBLISH_AT = (NOW + timedelta(days=1)).isoformat()

EVENT = {
    "name": "River Cleanup",
    "description": "Clean up the Don Valley shoreline.",
    "location": "Toronto",
    "max_attendees": 10,
    "event_status": "published",
    "headline_image_key": "headline-images/river.jpg",
    "start_datetime": START.isoformat(),
    "end_datetime": (START + timedelta(hours=2)).isoformat(),
}
SCHEDULED = {**EVENT, "event_status": "scheduled", "publish_at": PUBLISH_AT}
SERIES = {
    "recurrence": "FREQ=WEEKLY",
    "name": "River Cleanup",
    "description": "Clean up the Don Valley shoreline.",
    "location": "Toronto",
    "max_attendees": 10,
    "max_waitlist": 5,
    "event_status": "published",
    "headline_image_key": "headline-images/river.jpg",
    "start_time": "10:00:00",
    "end_time": "12:00:00",
    "registration_type": "auto_approve",
}

ADMIN = User(id=0, role=UserRole.ADMIN)
ATTENDEE = User(id=1, role=UserRole.ATTENDEE)


@pytest.fixture(autouse=True)
def set_now(monkeypatch):
    def _set(now: datetime) -> None:
        monkeypatch.setattr(event_service, "toronto_now", lambda: now)

    _set(NOW)
    return _set


@pytest.fixture
def act_as(app):
    """Switch to another user, or to nobody."""

    def _act_as(user: User | None) -> None:
        app.dependency_overrides[get_optional_user] = lambda: user
        if user is None:
            app.dependency_overrides.pop(get_current_user)
        else:
            app.dependency_overrides[get_current_user] = lambda: user

    return _act_as


@pytest.fixture
def register(client_session):
    """Insert a row directly, for statuses that can't be requested"""

    async def _register(event: dict, status: str, user_id: int = 1) -> None:
        client_session.add(
            Registration(
                user_id=user_id,
                event_instance_id=UUID(event["id"]),
                status=RegistrationStatusEnum(status),
            )
        )
        await client_session.commit()

    return _register


async def create(client, payload: dict, url: str = "/events") -> dict:
    response = await client.post(url, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def item_url(item: dict, url: str = "/events") -> str:
    return f"{url.rstrip('/')}/{item['id']}"


async def saved(client, event: dict) -> dict:
    response = await client.get(item_url(event))
    assert response.status_code == 200, response.text
    return response.json()


# --- Statuses ---


@pytest.mark.parametrize(
    ("url", "payload", "bad"),
    [("/events", EVENT, status) for status in ("active", "Published", None)]
    + [
        ("/event-series/", SERIES, status)
        for status in ("active", None, "scheduled", "completed", "cancelled")
    ],
)
async def test_unknown_status_is_422(client, url, payload, bad):
    assert (await client.post(url, json={**payload, "event_status": bad})).status_code == 422
    assert (await client.get(url)).json() == []
    item = await create(client, payload, url)

    response = await client.patch(item_url(item, url), json={"event_status": bad})

    assert response.status_code == 422
    assert (await client.get(item_url(item, url))).json()["event_status"] == "published"


async def test_unknown_status_filter_is_422(client):
    assert (await client.get("/events", params={"status": "active"})).status_code == 422


@pytest.mark.parametrize("status", ["draft", "scheduled", "published", "completed", "cancelled"])
async def test_every_event_status_can_be_saved(client, status):
    fields = {"event_status": status}
    if status == "scheduled":
        fields["publish_at"] = PUBLISH_AT
    created = await create(client, {**EVENT, **fields})
    assert created["event_status"] == status
    other = await create(client, {**EVENT, "event_status": "draft"})

    updated = await client.patch(item_url(other), json=fields)

    assert updated.status_code == 200
    assert updated.json()["event_status"] == status
    listed = (await client.get("/events", params={"status": status})).json()
    assert {event["id"] for event in listed} == {created["id"], other["id"]}


# --- Who sees an event ---


@pytest.mark.parametrize("hidden_fields", [{"event_status": "draft"}, SCHEDULED])
async def test_unpublished_events_are_admin_only(client, act_as, hidden_fields):
    template = (
        await client.post("/waiver-templates", json={"document_key": "waiver-templates/v1.pdf"})
    ).json()
    hidden = await create(client, {**EVENT, **hidden_fields, "waiver_template_id": template["id"]})
    shown = await create(client, EVENT)
    by_status = {"status": hidden["event_status"]}
    not_found = {"detail": f"Event with id {hidden['id']} not found"}

    for caller in (ATTENDEE, None):
        act_as(caller)
        assert [event["id"] for event in (await client.get("/events")).json()] == [shown["id"]]
        assert (await client.get("/events", params=by_status)).json() == []
        by_id = await client.get(item_url(hidden))
        assert (by_id.status_code, by_id.json()) == (404, not_found)
        waiver = await client.get(f"{item_url(hidden)}/waiver")
        if caller is None:
            assert waiver.status_code == 401
        else:
            assert (waiver.status_code, waiver.json()) == (404, not_found)

    act_as(ADMIN)
    listed = (await client.get("/events")).json()
    assert {event["id"] for event in listed} == {hidden["id"], shown["id"]}
    listed = (await client.get("/events", params=by_status)).json()
    assert [event["id"] for event in listed] == [hidden["id"]]
    assert (await client.get(item_url(hidden))).status_code == 200
    assert (await client.get(f"{item_url(hidden)}/waiver")).status_code == 200


@pytest.mark.parametrize("status", ["published", "completed", "cancelled"])
async def test_other_statuses_stay_public(client, act_as, status):
    event = await create(client, {**EVENT, "event_status": status})

    for caller in (ATTENDEE, None):
        act_as(caller)
        for params in ({}, {"status": status}):
            listed = (await client.get("/events", params=params)).json()
            assert [e["id"] for e in listed] == [event["id"]]
        assert (await client.get(item_url(event))).status_code == 200


async def test_my_events_leaves_out_hidden_events(client, client_session, act_as, register):
    user = (await client.post("/users/", json={"email": "sam@example.com"})).json()
    caller = User(id=user["id"], role=UserRole.ATTENDEE)
    cancelled = await create(client, EVENT)
    await register(cancelled, "cancelled", user["id"])
    attended = await create(client, EVENT)
    client_session.add(
        Attendance(user_id=user["id"], event_instance_id=UUID(attended["id"]), attended_at=NOW)
    )
    await client_session.commit()

    async def my_events() -> tuple[list[str], list[str]]:
        act_as(caller)
        body = (await client.get("/users/me/events")).json()
        act_as(ADMIN)
        return (
            [row["event"]["id"] for row in body["upcoming"]],
            [row["event"]["id"] for row in body["attended"]],
        )

    assert await my_events() == ([cancelled["id"]], [attended["id"]])
    for hidden in ({"event_status": "draft"}, SCHEDULED):
        for event in (cancelled, attended):
            assert (await client.patch(item_url(event), json=hidden)).status_code == 200
        assert await my_events() == ([], [attended["id"]])


@pytest.mark.parametrize("hidden_fields", [{"event_status": "draft"}, SCHEDULED])
async def test_scheduled_events_take_no_sign_ups(client, hidden_fields):
    user = (await client.post("/users/", json={"email": "sam@example.com"})).json()
    event = await create(client, {**EVENT, **hidden_fields})
    assert event["registration_state"] == "closed"

    response = await client.post(
        "/registrations/", json={"user_ids": [user["id"]], "event_instance_id": event["id"]}
    )

    assert response.status_code == 409


# --- The publishing date ---


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"publish_at": None},
        {"publish_at": (NOW - MINUTE).isoformat()},
        {"publish_at": NOW.isoformat()},
        {"publish_at": START.isoformat()},
        {"publish_at": (START + MINUTE).isoformat()},
    ],
)
async def test_scheduled_needs_a_usable_date(client, fields):
    scheduled = {"event_status": "scheduled", **fields}
    created = await client.post("/events", json={**EVENT, **scheduled})
    assert created.status_code == 422
    assert "publish_at" in created.json()["detail"]
    assert (await client.get("/events")).json() == []
    draft = await create(client, {**EVENT, "event_status": "draft"})

    updated = await client.patch(item_url(draft), json={"name": "Renamed", **scheduled})

    assert updated.status_code == 422
    assert "publish_at" in updated.json()["detail"]
    assert await saved(client, draft) == draft


@pytest.mark.parametrize("publish_at", [NOW + SECOND, START - SECOND])
async def test_first_and_last_usable_date(client, publish_at):
    event = await create(client, {**SCHEDULED, "publish_at": publish_at.isoformat()})

    assert event["publish_at"] == publish_at.isoformat()


async def test_publish_at_with_z_is_toronto_time(client):
    event = await create(client, {**SCHEDULED, "publish_at": "2030-06-02T16:00:00Z"})
    assert event["publish_at"] == "2030-06-02T12:00:00"

    updated = await client.patch(item_url(event), json={"publish_at": "2030-06-03T16:00:00Z"})
    assert updated.json()["publish_at"] == "2030-06-03T12:00:00"


async def test_moving_the_start_before_publish_at_is_422(client):
    event = await create(client, SCHEDULED)

    response = await client.patch(item_url(event), json={"start_datetime": PUBLISH_AT})

    assert response.status_code == 422
    assert await saved(client, event) == event


@pytest.mark.parametrize("sent", [{}, {"publish_at": PUBLISH_AT}])
@pytest.mark.parametrize("status", ["draft", "published", "completed", "cancelled"])
async def test_publish_at_is_cleared_for_other_statuses(client, status, sent):
    created = await create(client, {**EVENT, "event_status": status, **sent})
    assert created["publish_at"] is None
    scheduled = await create(client, SCHEDULED)

    updated = await client.patch(item_url(scheduled), json={"event_status": status, **sent})

    assert updated.status_code == 200
    assert (updated.json()["event_status"], updated.json()["publish_at"]) == (status, None)


async def test_a_due_event_can_still_be_edited(client, set_now):
    event = await create(client, SCHEDULED)
    set_now(datetime.fromisoformat(PUBLISH_AT) + MINUTE)

    renamed = await client.patch(item_url(event), json={"name": "Renamed"})
    assert renamed.status_code == 200
    whole_form = {"name": "Again", "event_status": "scheduled", "publish_at": PUBLISH_AT}
    resent = await client.patch(item_url(event), json=whole_form)
    assert resent.status_code == 200
    assert whole_form.items() <= (await saved(client, event)).items()

    for passed in (NOW, datetime.fromisoformat(PUBLISH_AT) + SECOND):
        moved = await client.patch(item_url(event), json={"publish_at": passed.isoformat()})
        assert moved.status_code == 422


async def test_an_old_form_cannot_hide_a_published_event(client, client_session, set_now):
    event = await create(client, SCHEDULED)
    due = datetime.fromisoformat(PUBLISH_AT)
    set_now(due + MINUTE)
    assert await get_event_service().publish_due_events(client_session, due) == 1

    response = await client.patch(
        item_url(event), json={"event_status": "scheduled", "publish_at": PUBLISH_AT}
    )

    assert response.status_code == 422
    assert (await saved(client, event))["event_status"] == "published"


# --- Hiding an event people signed up for ---


@pytest.mark.parametrize("before", ["published", "completed", "cancelled"])
@pytest.mark.parametrize("hidden_fields", [{"event_status": "draft"}, SCHEDULED])
@pytest.mark.parametrize(
    ("registration", "expected"), [("accepted", 409), ("waitlist", 409), ("cancelled", 200)]
)
async def test_cannot_hide_an_event_people_signed_up_for(
    client, register, before, hidden_fields, registration, expected
):
    event = await create(client, {**EVENT, "event_status": before})
    await register(event, registration)

    response = await client.patch(item_url(event), json=hidden_fields)

    assert response.status_code == expected
    if expected == 409:
        assert "signed up" in response.json()["detail"]
    after = (await saved(client, event))["event_status"]
    assert after == (before if expected == 409 else hidden_fields["event_status"])


async def test_a_hidden_event_with_sign_ups_can_still_be_edited(client, register):
    event = await create(client, {**EVENT, "event_status": "draft"})
    await register(event, "accepted")

    for fields in ({"event_status": "draft", "name": "Renamed"}, SCHEDULED, EVENT):
        assert (await client.patch(item_url(event), json=fields)).status_code == 200
