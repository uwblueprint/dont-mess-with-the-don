from datetime import datetime, timedelta

import pytest
from dateutil.relativedelta import relativedelta
from sqlalchemy import text

from app.dependencies.auth import get_current_user, get_token_claims
from app.models.enum import UserRole
from app.models.user import (
    ChildCreate,
    ChildUpdate,
    User,
    UserCreate,
    UserRegister,
    UserSelfUpdate,
    UserUpdate,
)
from app.services.implementations.check_in_service import toronto_now

BASE = "/users/me/children"


def born(years_ago: int, days_later: int = 0) -> str:
    today = toronto_now().date()
    return (today - relativedelta(years=years_ago) + timedelta(days=days_later)).isoformat()


CHILD_BODY = {
    "first_name": "Kim",
    "last_name": "Lee",
    "date_of_birth": born(years_ago=10),
    "guardian_relationship": "Mother",
}


@pytest.fixture
def create_parent(client, admin_login):
    async def _create(email: str) -> int:
        admin_login()
        response = await client.post("/users/", json={"email": email})
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return _create


@pytest.fixture
def admin_login(app, client):
    fake_admin = app.dependency_overrides[get_current_user]

    def _log_in():
        app.dependency_overrides[get_current_user] = fake_admin

    return _log_in


@pytest.fixture
def act_as(app):
    def _act_as(user_id: int, role: UserRole = UserRole.ATTENDEE) -> None:
        app.dependency_overrides[get_current_user] = lambda: User(id=user_id, role=role)

    return _act_as


async def add_child(client, **fields) -> dict:
    response = await client.post(BASE, json={**CHILD_BODY, **fields})
    assert response.status_code == 201, response.text
    return response.json()


async def test_add_child(client, create_parent, act_as):
    parent = await create_parent("parent@example.com")
    act_as(parent)

    child = await add_child(client, city="Toronto", guardian_id=999, profile_type="default")

    assert child["profile_type"] == "child"
    assert child["guardian_id"] == parent
    assert child["guardian_relationship"] == "Mother"
    assert (child["first_name"], child["last_name"], child["city"]) == ("Kim", "Lee", "Toronto")
    assert (child["email"], child["role"]) == (None, "attendee")
    response = await client.get(BASE)
    assert response.status_code == 200
    assert response.json() == [child]


async def test_list_only_my_children_in_order(client, client_session, create_parent, act_as):
    # Postgres returns an edited row last. SQLite returns rows by id unless told otherwise
    await client_session.execute(text("PRAGMA reverse_unordered_selects = ON"))
    parent = await create_parent("parent@example.com")
    other_parent = await create_parent("other@example.com")
    act_as(other_parent)
    await add_child(client)
    act_as(parent)
    first = await add_child(client)
    second = await add_child(client)

    response = await client.patch(f"{BASE}/{first['id']}", json={"first_name": "Kai"})

    assert response.status_code == 200
    children = (await client.get(BASE)).json()
    assert [(c["id"], c["first_name"]) for c in children] == [
        (first["id"], "Kai"),
        (second["id"], "Kim"),
    ]


async def test_update_child(client, create_parent, act_as):
    act_as(await create_parent("parent@example.com"))
    child = await add_child(client)
    changes = {"last_name": "Ng", "guardian_relationship": "Aunt", "city": "Toronto"}

    response = await client.patch(f"{BASE}/{child['id']}", json=changes)

    assert response.status_code == 200
    assert response.json() == {**child, **changes}


async def test_update_child_only_changes_allowed_fields(client, create_parent, act_as):
    act_as(await create_parent("parent@example.com"))
    child = await add_child(client)

    response = await client.patch(
        f"{BASE}/{child['id']}",
        json={
            "first_name": "Kai",
            "role": "admin",
            "guardian_id": 999,
            "email": "kim@example.com",
            "profile_type": "default",
        },
    )

    assert response.status_code == 200
    assert response.json() == {**child, "first_name": "Kai"}


@pytest.mark.parametrize("target", ["other parent's child", "unknown id", "myself", "as an admin"])
async def test_cannot_update_someone_elses_child(
    client, create_parent, act_as, admin_login, target
):
    me = await create_parent("me@example.com")
    other_parent = await create_parent("other@example.com")
    act_as(other_parent)
    child = await add_child(client)
    user_id = {"unknown id": 999, "myself": me}.get(target, child["id"])
    admin_login()
    before = (await client.get("/users/")).json()

    act_as(me, UserRole.ADMIN if target == "as an admin" else UserRole.ATTENDEE)
    response = await client.patch(f"{BASE}/{user_id}", json={"first_name": "Changed"})

    assert response.status_code == 404
    admin_login()
    assert (await client.get("/users/")).json() == before


@pytest.mark.parametrize(
    ("years_ago", "days_later", "allowed"),
    [(18, 0, False), (18, 1, True), (0, 0, True), (0, 1, False)],
    ids=["18 today", "18 tomorrow", "born today", "born tomorrow"],
)
async def test_child_must_be_under_18(
    client, create_parent, act_as, years_ago, days_later, allowed
):
    act_as(await create_parent("parent@example.com"))
    child = await add_child(client)
    birth_date = {"date_of_birth": born(years_ago, days_later)}

    created = await client.post(BASE, json={**CHILD_BODY, **birth_date})
    updated = await client.patch(f"{BASE}/{child['id']}", json=birth_date)

    assert created.status_code == (201 if allowed else 422)
    assert updated.status_code == (200 if allowed else 422)


@pytest.mark.parametrize("field", CHILD_BODY)
async def test_required_child_fields(client, create_parent, act_as, field):
    act_as(await create_parent("parent@example.com"))
    child = await add_child(client)
    without_field = {name: value for name, value in CHILD_BODY.items() if name != field}

    assert (await client.post(BASE, json=without_field)).status_code == 422
    for empty in (None, ""):
        body = {field: empty}
        assert (await client.post(BASE, json={**CHILD_BODY, **body})).status_code == 422
        assert (await client.patch(f"{BASE}/{child['id']}", json=body)).status_code == 422
    assert (await client.get(BASE)).json() == [child]


@pytest.mark.parametrize("time", ["T00:00:00Z", "T23:30:00-05:00"])
async def test_birth_date_with_z_keeps_its_day(app, client, create_parent, act_as, time):
    act_as(await create_parent("parent@example.com"))
    day = born(years_ago=10)
    child = await add_child(client, date_of_birth=day + time)
    assert child["date_of_birth"].startswith(day)
    other_day = born(years_ago=9)
    response = await client.patch(f"{BASE}/{child['id']}", json={"date_of_birth": other_day + time})
    assert response.json()["date_of_birth"].startswith(other_day)

    app.dependency_overrides[get_token_claims] = lambda: {"uid": "sam", "email": "sam@example.com"}
    response = await client.post(
        "/auth/register",
        json={"first_name": "Sam", "last_name": "Lee", "date_of_birth": "2000-01-01" + time},
    )
    assert response.status_code == 201
    assert response.json()["date_of_birth"].startswith("2000-01-01")


@pytest.mark.parametrize(
    "model", [UserCreate, UserUpdate, UserRegister, UserSelfUpdate, ChildCreate, ChildUpdate]
)
def test_birth_date_is_stored_without_a_timezone(model):
    # Postgres refuses a timezone here but SQLite drops it, so check the value itself
    day = born(years_ago=16)  # Old enough to register, young enough to be a child
    data = model(**{**CHILD_BODY, "date_of_birth": f"{day}T00:00:00Z"})
    assert data.date_of_birth == datetime.fromisoformat(day)


async def test_children_need_login(app, client):
    app.dependency_overrides.pop(get_current_user)
    assert (await client.get(BASE)).status_code == 401
    assert (await client.post(BASE, json=CHILD_BODY)).status_code == 401
    assert (await client.patch(f"{BASE}/1", json={"first_name": "Kai"})).status_code == 401


async def test_parent_signs_up_a_new_child(client, create_parent, act_as):
    parent = await create_parent("parent@example.com")
    start = toronto_now() + timedelta(days=14)
    event = await client.post(
        "/events",
        json={
            "name": "Cleanup",
            "description": "d",
            "location": "Toronto",
            "max_attendees": 10,
            "event_status": "published",
            "headline_image_key": "headline-images/cleanup.jpg",
            "start_datetime": start.isoformat(),
            "end_datetime": (start + timedelta(hours=2)).isoformat(),
        },
    )
    act_as(parent)
    child = await add_child(client)

    response = await client.post(
        "/registrations/",
        json={"event_instance_id": event.json()["id"], "user_ids": [parent, child["id"]]},
    )

    assert response.status_code == 201
    assert [(r["user_id"], r["status"]) for r in response.json()] == [
        (parent, "accepted"),
        (child["id"], "accepted"),
    ]
