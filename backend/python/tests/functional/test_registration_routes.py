from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = "/registrations/"


async def create_event(client, **fields) -> str:
    start = datetime.now(ZoneInfo("America/Toronto")).replace(tzinfo=None) + timedelta(days=14)
    response = await client.post(
        "/events",
        json={
            "name": "Registration test",
            "description": "Tests registrations",
            "location": "Toronto",
            "max_attendees": 10,
            "event_status": "published",
            "headline_image_key": "headline-images/event.jpg",
            "start_datetime": start.isoformat(),
            "end_datetime": (start + timedelta(hours=2)).isoformat(),
            **fields,
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


async def create_full_event(client) -> str:
    """An event whose only spot is taken, so the next sign-up is waitlisted"""
    event_id = await create_event(client, max_attendees=1, max_waitlist=5)
    user = await client.post("/users/", json={"email": "took_the_spot@example.com"})
    signup = await client.post(
        BASE, json={"user_ids": [user.json()["id"]], "event_instance_id": event_id}
    )
    assert signup.json()[0]["status"] == "accepted"
    return event_id


async def test_eligible_signup_creates_pending_confirmation_request(client):
    user_response = await client.post("/users/", json={"email": "two_strikes@example.com"})
    user_id = user_response.json()["id"]
    now = datetime.now(ZoneInfo("America/Toronto")).replace(tzinfo=None)

    async def create_event(start: datetime) -> str:
        response = await client.post(
            "/events",
            json={
                "name": "Registration confirmation test",
                "description": "Tests automatic confirmation requests",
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

    # Two active strikes mean every new signup needs confirming
    for note in ("Missed cleanup", "Missed hockey"):
        response = await client.post("/strikes", json={"user_id": user_id, "note": note})
        assert response.status_code == 201

    event_start = now + timedelta(days=14)
    upcoming_event_id = await create_event(event_start)
    signup = await client.post(
        BASE,
        json={"user_ids": [user_id], "event_instance_id": upcoming_event_id},
    )
    assert signup.status_code == 201

    requests = await client.get("/confirmation_requests/", params={"event_id": upcoming_event_id})
    assert requests.status_code == 200
    assert len(requests.json()) == 1
    request = requests.json()[0]
    assert request["registration_id"] == signup.json()[0]["id"]
    assert request["email_status"] == "pending"
    assert datetime.fromisoformat(request["deadline"]) == event_start - timedelta(hours=72)

    other_user = await client.post("/users/", json={"email": "no_strikes@example.com"})
    other_signup = await client.post(
        BASE,
        json={
            "user_ids": [other_user.json()["id"]],
            "event_instance_id": upcoming_event_id,
        },
    )
    assert other_signup.status_code == 201
    requests = await client.get("/confirmation_requests/", params={"event_id": upcoming_event_id})
    assert len(requests.json()) == 1


async def test_late_eligible_signup_gets_deadline_24h_after_signup(client):
    user_response = await client.post("/users/", json={"email": "late_signup@example.com"})
    user_id = user_response.json()["id"]
    now = datetime.now(ZoneInfo("America/Toronto")).replace(tzinfo=None)

    async def create_event(start: datetime) -> str:
        response = await client.post(
            "/events",
            json={
                "name": "Late signup confirmation test",
                "description": "Tests confirmation deadlines for late signups",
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

    # Two active strikes mean every new signup needs confirming
    for note in ("Missed cleanup", "Missed hockey"):
        response = await client.post("/strikes", json={"user_id": user_id, "note": note})
        assert response.status_code == 201

    # 48h out, so the usual 72h-before deadline would already have passed
    event_start = now + timedelta(hours=48)
    upcoming_event_id = await create_event(event_start)
    signup = await client.post(
        BASE,
        json={"user_ids": [user_id], "event_instance_id": upcoming_event_id},
    )
    assert signup.status_code == 201
    signed_up_at = datetime.fromisoformat(signup.json()[0]["created_at"])

    requests = await client.get("/confirmation_requests/", params={"event_id": upcoming_event_id})
    assert len(requests.json()) == 1
    deadline = datetime.fromisoformat(requests.json()[0]["deadline"])
    assert deadline == signed_up_at + timedelta(hours=24)
    assert signed_up_at < deadline <= event_start


async def test_create_registration_returns_201(client):
    # Create a user to get a valid user_id
    user_response = await client.post("/users/", json={"email": "volunteer@example.com"})
    assert user_response.status_code == 201
    user_id = user_response.json()["id"]

    event_id = await create_full_event(client)

    reg_payload = {"user_ids": [user_id], "event_instance_id": event_id}

    response = await client.post(BASE, json=reg_payload)
    assert response.status_code == 201
    [data] = response.json()
    assert data["user_id"] == user_id
    assert data["event_instance_id"] == event_id
    assert data["status"] == "waitlist"
    assert "id" in data


async def test_get_registrations_returns_200(client):
    user_response = await client.post("/users/", json={"email": "volunteer2@example.com"})
    user_id = user_response.json()["id"]
    event_id = await create_full_event(client)

    await client.post(BASE, json={"user_ids": [user_id], "event_instance_id": event_id})

    response = await client.get(BASE)
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1


async def test_get_registration_by_id_returns_200(client):
    user_response = await client.post("/users/", json={"email": "volunteer3@example.com"})
    user_id = user_response.json()["id"]
    event_id = await create_full_event(client)

    create_resp = await client.post(
        BASE, json={"user_ids": [user_id], "event_instance_id": event_id}
    )
    registration_id = create_resp.json()[0]["id"]

    response = await client.get(f"{BASE}{registration_id}")
    assert response.status_code == 200
    assert response.json()["id"] == registration_id


async def test_get_nonexistent_registration_returns_404(client):
    response = await client.get(f"{BASE}99999")
    assert response.status_code == 404


async def test_update_registration_returns_200(client):
    user_response = await client.post("/users/", json={"email": "volunteer4@example.com"})
    user_id = user_response.json()["id"]
    event_id = await create_full_event(client)

    create_resp = await client.post(
        BASE, json={"user_ids": [user_id], "event_instance_id": event_id}
    )
    registration_id = create_resp.json()[0]["id"]

    response = await client.patch(
        f"{BASE}{registration_id}", json={"status": "accepted", "is_late_cancellation": True}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "accepted"
    assert data["is_late_cancellation"] is True
    assert data["id"] == registration_id


async def test_update_registration_status_to_cancelled(client):
    user_response = await client.post("/users/", json={"email": "volunteer5@example.com"})
    user_id = user_response.json()["id"]
    event_id = await create_full_event(client)

    create_resp = await client.post(
        BASE, json={"user_ids": [user_id], "event_instance_id": event_id}
    )
    registration_id = create_resp.json()[0]["id"]

    # Waitlist -> Accepted
    accept_resp = await client.patch(f"{BASE}{registration_id}", json={"status": "accepted"})
    assert accept_resp.status_code == 200

    response = await client.patch(
        f"{BASE}{registration_id}",
        json={"status": "cancelled", "cancelled_at": "2026-06-12T12:00:00"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "cancelled"
    assert data["cancelled_at"] == "2026-06-12T12:00:00"
    assert data["id"] == registration_id


async def test_update_nonexistent_registration_returns_404(client):
    response = await client.patch(f"{BASE}99999", json={"status": "accepted"})
    assert response.status_code == 404


async def test_delete_registration_success(client):
    user_response = await client.post("/users/", json={"email": "volunteer_del@example.com"})
    user_id = user_response.json()["id"]
    event_id = await create_full_event(client)

    create_resp = await client.post(
        BASE, json={"user_ids": [user_id], "event_instance_id": event_id}
    )
    registration_id = create_resp.json()[0]["id"]

    # Delete registration
    del_resp = await client.delete(f"{BASE}{registration_id}")
    assert del_resp.status_code == 204

    # Verify registration is deleted
    get_resp = await client.get(f"{BASE}{registration_id}")
    assert get_resp.status_code == 404


async def test_delete_nonexistent_registration_returns_404(client):
    response = await client.delete(f"{BASE}99999")
    assert response.status_code == 404


async def test_get_registrations_filtering(client):
    user_resp1 = await client.post("/users/", json={"email": "filter1@example.com"})
    user_id1 = user_resp1.json()["id"]
    user_resp2 = await client.post("/users/", json={"email": "filter2@example.com"})
    user_id2 = user_resp2.json()["id"]

    event_id1 = await create_event(client, max_attendees=1, max_waitlist=1)
    event_id2 = await create_event(client)

    # User 2 takes event 1's only spot, user 1 is waitlisted, then user 2 cancels
    taken = await client.post(BASE, json={"user_ids": [user_id2], "event_instance_id": event_id1})
    await client.post(BASE, json={"user_ids": [user_id1], "event_instance_id": event_id1})
    await client.post(BASE, json={"user_ids": [user_id1], "event_instance_id": event_id2})
    await client.patch(f"{BASE}{taken.json()[0]['id']}", json={"status": "cancelled"})

    # Filter by user_id
    resp_user = await client.get(f"{BASE}?user_id={user_id1}")
    assert resp_user.status_code == 200
    data = resp_user.json()
    assert len(data) == 2
    assert all(r["user_id"] == user_id1 for r in data)

    # Filter by event_instance_id
    resp_event = await client.get(f"{BASE}?event_instance_id={event_id1}")
    assert resp_event.status_code == 200
    data = resp_event.json()
    assert len(data) == 2
    assert all(r["event_instance_id"] == event_id1 for r in data)

    # Filter by status
    resp_status = await client.get(f"{BASE}?status=waitlist")
    assert resp_status.status_code == 200
    data = resp_status.json()
    assert len(data) == 1
    assert data[0]["status"] == "waitlist"

    # Multiple filters
    resp_multi = await client.get(f"{BASE}?user_id={user_id1}&status=waitlist")
    assert resp_multi.status_code == 200
    data = resp_multi.json()
    assert len(data) == 1
    assert data[0]["user_id"] == user_id1
    assert data[0]["status"] == "waitlist"


async def test_status_transition_constraints(client):
    user_response = await client.post(
        "/users/", json={"email": "volunteer_transitions@example.com"}
    )
    user_id = user_response.json()["id"]
    event_id = await create_full_event(client)

    create_resp = await client.post(
        BASE, json={"user_ids": [user_id], "event_instance_id": event_id}
    )
    registration_id = create_resp.json()[0]["id"]

    # 1. Waitlist -> Cancelled is prohibited
    resp1 = await client.patch(f"{BASE}{registration_id}", json={"status": "cancelled"})
    assert resp1.status_code == 400
    assert "Cannot transition status from waitlist to cancelled" in resp1.json()["detail"]

    # 2. Waitlist -> Accepted is allowed
    resp2 = await client.patch(f"{BASE}{registration_id}", json={"status": "accepted"})
    assert resp2.status_code == 200
    assert resp2.json()["status"] == "accepted"

    # 3. Accepted -> Waitlist is prohibited
    resp3 = await client.patch(f"{BASE}{registration_id}", json={"status": "waitlist"})
    assert resp3.status_code == 400
    assert "Cannot transition status from accepted to waitlist" in resp3.json()["detail"]

    # 4. Accepted -> Cancelled is allowed
    resp4 = await client.patch(f"{BASE}{registration_id}", json={"status": "cancelled"})
    assert resp4.status_code == 200
    assert resp4.json()["status"] == "cancelled"

    # 5. Cancelled -> Accepted (or anything else) is prohibited
    resp5 = await client.patch(f"{BASE}{registration_id}", json={"status": "accepted"})
    assert resp5.status_code == 400
    assert "Cannot transition status from cancelled to accepted" in resp5.json()["detail"]
