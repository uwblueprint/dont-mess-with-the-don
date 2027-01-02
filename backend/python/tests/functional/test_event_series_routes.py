import uuid

import pytest

from app.dependencies.auth import get_current_user
from app.models.enum import UserRole
from app.models.user import User
from app.routers import event_series_routes

BASE = "/event-series/"


def _test_payload(**overrides):
    payload = {
        "recurrence": "FREQ=WEEKLY",
        "is_active": True,
        "name": "Test Event Series",
        "description": "A test event series",
        "location": "Test Location",
        "max_attendees": 10,
        "max_waitlist": 5,
        "event_status": "published",
        "headline_image_key": "headline-images/test.png",
        "start_time": "10:00:00",
        "end_time": "12:00:00",
        "registration_type": "lottery",
        "registration_closes_hours_before": 24,
    }
    payload.update(overrides)
    return payload


async def test_create_event_series_returns_201(client):
    response = await client.post(BASE, json=_test_payload(recurrence="FREQ=WEEKLY"))
    assert response.status_code == 201
    data = response.json()
    assert data["recurrence"] == "FREQ=WEEKLY"
    assert data["is_active"] is True
    assert "id" in data


async def test_create_event_series_with_is_active_returns_201(client):
    response = await client.post(BASE, json=_test_payload(recurrence="FREQ=DAILY", is_active=False))
    assert response.status_code == 201
    assert response.json()["is_active"] is False


async def test_create_event_series_missing_recurrence_returns_422(client):
    payload = _test_payload()
    del payload["recurrence"]
    response = await client.post(BASE, json=payload)
    assert response.status_code == 422


async def test_create_event_series_empty_recurrence_returns_422(client):
    response = await client.post(BASE, json=_test_payload(recurrence=""))
    assert response.status_code == 422


async def test_create_event_series_invalid_recurrence_returns_422(client):
    response = await client.post(BASE, json=_test_payload(recurrence="not a recurrence rule"))
    assert response.status_code == 422


@pytest.mark.parametrize(
    "recurrence",
    [
        "FREQ=SECONDLY",
        "FREQ=MINUTELY",
        "FREQ=HOURLY",
        "FREQ=DAILY;INTERVAL=0",
        "FREQ=DAILY;BYHOUR=9,10",
        "DTSTART:20260101T090000Z\nRRULE:FREQ=DAILY",
        "DTSTART:20260101T090000",
    ],
)
async def test_create_event_series_unsupported_recurrence_returns_422(client, recurrence):
    response = await client.post(BASE, json=_test_payload(recurrence=recurrence))
    assert response.status_code == 422


@pytest.mark.parametrize(
    "recurrence",
    ["FREQ=WEEKLY;BYDAY=SA", "RRULE:FREQ=DAILY;INTERVAL=2", "FREQ=MONTHLY;BYMONTHDAY=1"],
)
async def test_create_event_series_supported_recurrence_returns_201(client, recurrence):
    response = await client.post(BASE, json=_test_payload(recurrence=recurrence))
    assert response.status_code == 201


async def test_update_event_series_unsupported_recurrence_returns_422(client):
    created = await client.post(BASE, json=_test_payload())
    response = await client.patch(
        f"{BASE}{created.json()['id']}", json={"recurrence": "FREQ=MINUTELY"}
    )
    assert response.status_code == 422


async def test_get_event_series_list_returns_200(client):
    await client.post(BASE, json=_test_payload(recurrence="FREQ=WEEKLY"))
    response = await client.get(BASE)
    assert response.status_code == 200
    assert isinstance(response.json(), list)
    assert len(response.json()) >= 1


async def test_get_event_series_by_id_returns_200(client):
    create = await client.post(BASE, json=_test_payload(recurrence="FREQ=MONTHLY"))
    event_series_id = create.json()["id"]
    response = await client.get(f"{BASE}{event_series_id}")
    assert response.status_code == 200
    assert response.json()["id"] == event_series_id


async def test_get_nonexistent_event_series_returns_404(client):
    response = await client.get(f"{BASE}{uuid.uuid4()}")
    assert response.status_code == 404


async def test_update_event_series_returns_200(client):
    create = await client.post(BASE, json=_test_payload(recurrence="FREQ=WEEKLY"))
    event_series_id = create.json()["id"]
    response = await client.patch(f"{BASE}{event_series_id}", json={"recurrence": "FREQ=DAILY"})
    assert response.status_code == 200
    assert response.json()["recurrence"] == "FREQ=DAILY"


async def test_update_event_series_is_active_returns_200(client):
    create = await client.post(BASE, json=_test_payload(recurrence="FREQ=WEEKLY"))
    event_series_id = create.json()["id"]
    response = await client.patch(f"{BASE}{event_series_id}", json={"is_active": False})
    assert response.status_code == 200
    assert response.json()["is_active"] is False


async def test_update_nonexistent_event_series_returns_404(client):
    response = await client.patch(f"{BASE}{uuid.uuid4()}", json={"recurrence": "FREQ=DAILY"})
    assert response.status_code == 404


async def test_delete_event_series_returns_204(client):
    create = await client.post(BASE, json=_test_payload(recurrence="FREQ=WEEKLY"))
    event_series_id = create.json()["id"]
    response = await client.delete(f"{BASE}{event_series_id}")
    assert response.status_code == 204


async def test_delete_nonexistent_event_series_returns_404(client):
    response = await client.delete(f"{BASE}{uuid.uuid4()}")
    assert response.status_code == 404


async def test_event_series_has_no_post_event_photos(client):
    response = await client.post(
        BASE,
        json=_test_payload(recurrence="FREQ=WEEKLY", post_event_photo_keys=["events/x/a.jpg"]),
    )
    assert response.status_code == 201
    body = response.json()
    assert not [field for field in body if field.startswith("post_event_photo")]
    listed = (await client.get(BASE)).json()
    assert not [field for item in listed for field in item if field.startswith("post_event_photo")]


async def test_series_are_admin_only(app, client):
    created = await client.post(BASE, json=_test_payload())
    urls = (BASE, f"{BASE}{created.json()['id']}")

    app.dependency_overrides[get_current_user] = lambda: User(id=1, role=UserRole.ATTENDEE)
    assert [(await client.get(url)).status_code for url in urls] == [403, 403]

    app.dependency_overrides.pop(get_current_user)
    assert [(await client.get(url)).status_code for url in urls] == [401, 401]


@pytest.mark.parametrize(
    "recurrence",
    [
        "FREQ=WEEKLY;UNTIL=20270601",
        "FREQ=WEEKLY;UNTIL=20270601;BYDAY=SA",
        "freq=weekly;until=20270601",
        "FREQ=WEEKLY;UNTIL=20270601T235959Z",
        "FREQ=WEEKLY;UNTIL=2027-06-01",
    ],
)
async def test_until_needs_a_time(client, recurrence):
    created = await client.post(BASE, json=_test_payload())

    for response in (
        await client.post(BASE, json=_test_payload(recurrence=recurrence)),
        await client.patch(f"{BASE}{created.json()['id']}", json={"recurrence": recurrence}),
    ):
        assert response.status_code == 422
        assert "for example 20270601T235959" in response.json()["detail"][0]["msg"]


@pytest.mark.parametrize(
    "recurrence",
    [
        "FREQ=WEEKLY;UNTIL=20270601T235959",
        "RRULE:FREQ=WEEKLY;UNTIL=20270601T235959;BYDAY=SA",
        "freq=weekly;until=20270601t235959",
    ],
)
async def test_until_with_a_time_returns_201(client, recurrence):
    response = await client.post(BASE, json=_test_payload(recurrence=recurrence))
    assert response.status_code == 201


async def test_starts_on_can_be_set_and_cleared(client):
    created = await client.post(BASE, json=_test_payload(starts_on="2027-02-01"))
    assert created.json()["starts_on"] == "2027-02-01"
    url = f"{BASE}{created.json()['id']}"

    for starts_on in ("2027-03-01", None):
        assert (await client.patch(url, json={"starts_on": starts_on})).status_code == 200
        assert (await client.get(url)).json()["starts_on"] == starts_on


async def test_publishing_a_series_creates_its_events_right_away(client, monkeypatch):
    runs = []

    async def generate():
        runs.append(1)

    monkeypatch.setattr(event_series_routes, "generate_recurring_events", generate)

    draft = await client.post(BASE, json=_test_payload(event_status="draft"))
    url = f"{BASE}{draft.json()['id']}"
    for quiet in ({"name": "Renamed"}, {"event_status": "draft"}):
        assert (await client.patch(url, json=quiet)).status_code == 200
    refused = {"event_status": "published", "registration_closes_hours_before": None}
    assert (await client.patch(url, json=refused)).status_code == 422
    missing = await client.patch(f"{BASE}{uuid.uuid4()}", json={"event_status": "published"})
    assert missing.status_code == 404
    assert runs == []

    assert (await client.patch(url, json={"event_status": "published"})).status_code == 200
    assert len(runs) == 1
    assert (await client.patch(url, json={"name": "Renamed again"})).status_code == 200
    assert len(runs) == 1
    assert (await client.post(BASE, json=_test_payload())).status_code == 201
    assert len(runs) == 2
