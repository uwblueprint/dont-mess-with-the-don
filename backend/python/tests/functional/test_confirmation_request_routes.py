import uuid
from datetime import timedelta

import pytest

from app.dependencies.auth import get_current_user
from app.models.enum import UserRole
from app.models.user import User
from app.services.implementations.check_in_service import toronto_now

BASE = "/confirmation_requests/"
USERS_BASE = "/users/"
REGISTRATIONS_BASE = "/registrations/"


async def _create_event(client) -> str:
    start = toronto_now() + timedelta(days=14)
    response = await client.post(
        "/events",
        json={
            "name": "Confirmation test",
            "description": "Tests confirmation requests",
            "location": "Toronto",
            "max_attendees": 10,
            "event_status": "published",
            "headline_image_key": "headline-images/event.jpg",
            "start_datetime": start.isoformat(),
            "end_datetime": (start + timedelta(hours=2)).isoformat(),
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


async def _create_registration(client, email: str, event_id: str | None = None) -> dict:
    """Helper: create a user and registration, return registration data."""
    user_resp = await client.post(USERS_BASE, json={"email": email})
    assert user_resp.status_code == 201
    user_id = user_resp.json()["id"]

    event_id = event_id or await _create_event(client)
    reg_resp = await client.post(
        REGISTRATIONS_BASE,
        json={"user_ids": [user_id], "event_instance_id": event_id},
    )
    assert reg_resp.status_code == 201
    return reg_resp.json()[0]


def _confirmation_payload(registration_id: int, **overrides) -> dict:
    return {
        "registration_id": registration_id,
        "email_status": "pending",
        "deadline": "2026-01-07T00:00:00",
        **overrides,
    }


async def test_create_confirmation_request_returns_201(client):
    reg = await _create_registration(client, "cr_create@example.com")
    response = await client.post(BASE, json=_confirmation_payload(reg["id"]))
    assert response.status_code == 201
    data = response.json()
    assert "id" in data
    assert data["registration_id"] == reg["id"]
    assert data["email_status"] == "pending"
    assert data["confirmation_time"] is None


async def test_create_confirmation_request_rejects_invalid_email_status(client):
    reg = await _create_registration(client, "cr_invalid_status@example.com")

    response = await client.post(
        BASE,
        json=_confirmation_payload(reg["id"], email_status="invalid"),
    )

    assert response.status_code == 422


async def test_create_confirmation_request_rejects_unknown_registration(client):
    response = await client.post(BASE, json=_confirmation_payload(999))

    assert response.status_code == 400
    assert response.json()["detail"] == "Registration 999 does not exist"


async def test_create_confirmation_request_rejects_duplicate_registration(client):
    reg = await _create_registration(client, "cr_duplicate@example.com")
    payload = _confirmation_payload(reg["id"])

    first = await client.post(BASE, json=payload)
    duplicate = await client.post(BASE, json=payload)

    assert first.status_code == 201
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == (
        f"Registration {reg['id']} already has a confirmation request"
    )


async def test_get_confirmation_requests_returns_200(client):
    reg = await _create_registration(client, "cr_list@example.com")
    await client.post(BASE, json=_confirmation_payload(reg["id"]))

    response = await client.get(BASE)
    assert response.status_code == 200
    assert isinstance(response.json(), list)
    assert len(response.json()) >= 1


async def test_get_confirmation_request_by_id_returns_200(client):
    reg = await _create_registration(client, "cr_fetch@example.com")
    create_resp = await client.post(BASE, json=_confirmation_payload(reg["id"]))
    request_id = create_resp.json()["id"]

    response = await client.get(f"{BASE}{request_id}")
    assert response.status_code == 200
    assert response.json()["id"] == request_id


async def test_get_nonexistent_confirmation_request_returns_404(client):
    response = await client.get(f"{BASE}{uuid.uuid4()}")
    assert response.status_code == 404


async def test_get_confirmation_requests_filtered_by_event_returns_matching_records(client):
    event_id = await _create_event(client)
    other_event_id = await _create_event(client)

    # Two registrations for the target event, one for a different event
    reg1 = await _create_registration(client, "cr_event1@example.com", event_id)
    reg2 = await _create_registration(client, "cr_event2@example.com", event_id)
    reg_other = await _create_registration(client, "cr_other@example.com", other_event_id)

    await client.post(BASE, json=_confirmation_payload(reg1["id"]))
    await client.post(BASE, json=_confirmation_payload(reg2["id"]))
    await client.post(BASE, json=_confirmation_payload(reg_other["id"]))

    response = await client.get(BASE, params={"event_id": event_id})
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2
    returned_reg_ids = {r["registration_id"] for r in data}
    assert returned_reg_ids == {reg1["id"], reg2["id"]}


async def test_get_confirmation_requests_filtered_by_event_returns_empty_for_unknown_event(client):
    response = await client.get(BASE, params={"event_id": str(uuid.uuid4())})
    assert response.status_code == 200
    assert response.json() == []


async def test_get_confirmation_requests_rejects_invalid_event_id(client):
    response = await client.get(BASE, params={"event_id": "not-a-uuid"})
    assert response.status_code == 422


async def test_update_confirmation_request_returns_200(client):
    reg = await _create_registration(client, "cr_update@example.com")
    create_resp = await client.post(BASE, json=_confirmation_payload(reg["id"]))
    request_id = create_resp.json()["id"]

    response = await client.patch(
        f"{BASE}{request_id}",
        json={"email_status": "sent", "confirmation_time": "2026-01-03T12:00:00"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["email_status"] == "sent"
    assert data["confirmation_time"] == "2026-01-03T12:00:00"
    assert data["id"] == request_id


async def test_update_confirmation_request_partial_update_leaves_other_fields_unchanged(client):
    reg = await _create_registration(client, "cr_partial@example.com")
    create_resp = await client.post(BASE, json=_confirmation_payload(reg["id"]))
    request_id = create_resp.json()["id"]

    response = await client.patch(f"{BASE}{request_id}", json={"email_status": "failed"})
    assert response.status_code == 200
    data = response.json()
    assert data["email_status"] == "failed"
    assert data["deadline"] == "2026-01-07T00:00:00"


@pytest.mark.parametrize("field", ["email_status", "deadline"])
async def test_update_confirmation_request_rejects_null_required_fields(client, field):
    reg = await _create_registration(client, f"cr_null_{field}@example.com")
    create_resp = await client.post(BASE, json=_confirmation_payload(reg["id"]))
    request_id = create_resp.json()["id"]

    response = await client.patch(f"{BASE}{request_id}", json={field: None})
    assert response.status_code == 422

    unchanged = await client.get(f"{BASE}{request_id}")
    assert unchanged.json()[field] == _confirmation_payload(reg["id"])[field]


async def test_update_confirmation_request_keeps_creation_fields_immutable(client):
    reg = await _create_registration(client, "cr_immutable@example.com")
    other_reg = await _create_registration(client, "cr_immutable_other@example.com")
    create_resp = await client.post(BASE, json=_confirmation_payload(reg["id"]))
    request_id = create_resp.json()["id"]

    response = await client.patch(
        f"{BASE}{request_id}",
        json={"registration_id": other_reg["id"]},
    )

    assert response.status_code == 200
    assert response.json()["registration_id"] == reg["id"]


async def test_update_nonexistent_confirmation_request_returns_404(client):
    response = await client.patch(f"{BASE}{uuid.uuid4()}", json={"email_status": "sent"})
    assert response.status_code == 404


async def test_delete_confirmation_request_returns_204(client):
    reg = await _create_registration(client, "cr_delete@example.com")
    create_resp = await client.post(BASE, json=_confirmation_payload(reg["id"]))
    request_id = create_resp.json()["id"]

    response = await client.delete(f"{BASE}{request_id}")
    assert response.status_code == 204

    get_resp = await client.get(f"{BASE}{request_id}")
    assert get_resp.status_code == 404


async def test_delete_nonexistent_confirmation_request_returns_404(client):
    response = await client.delete(f"{BASE}{uuid.uuid4()}")
    assert response.status_code == 404


ALL_CONFIRMATION_REQUEST_ROUTES = [
    ("GET", BASE, None),
    ("GET", f"{BASE}{uuid.uuid4()}", None),
    ("POST", BASE, _confirmation_payload(1)),
    ("PATCH", f"{BASE}{uuid.uuid4()}", {"email_status": "sent"}),
    ("DELETE", f"{BASE}{uuid.uuid4()}", None),
]


@pytest.mark.parametrize(("method", "url", "body"), ALL_CONFIRMATION_REQUEST_ROUTES)
async def test_confirmation_request_routes_reject_attendees(app, client, method, url, body):
    attendee = User(id=1, email="attendee@example.com", role=UserRole.ATTENDEE)
    app.dependency_overrides[get_current_user] = lambda: attendee

    response = await client.request(method, url, json=body)

    assert response.status_code == 403


@pytest.mark.parametrize(("method", "url", "body"), ALL_CONFIRMATION_REQUEST_ROUTES)
async def test_confirmation_request_routes_require_login(app, client, method, url, body):
    app.dependency_overrides.pop(get_current_user)

    response = await client.request(method, url, json=body)

    assert response.status_code == 401
