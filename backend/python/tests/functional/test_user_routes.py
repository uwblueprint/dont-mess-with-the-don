from datetime import datetime

from sqlalchemy.exc import IntegrityError

from app.dependencies.services import get_user_service
from app.models.user import User

BASE = "/users/"


async def test_create_user_returns_201(client):
    response = await client.post(BASE, json={"email": "create@example.com"})
    assert response.status_code == 201
    data = response.json()
    assert data["email"] == "create@example.com"
    assert "id" in data


async def test_create_user_duplicate_email_returns_409(client):
    await client.post(BASE, json={"email": "dup@example.com"})
    response = await client.post(BASE, json={"email": "dup@example.com"})
    assert response.status_code == 409


async def test_create_user_profile_pic_url_instead_of_key_returns_422(client):
    response = await client.post(
        BASE,
        json={"email": "pic@example.com", "profile_pic_key": "https://example.com/pic.jpg"},
    )
    assert response.status_code == 422


async def test_user_response_signs_profile_pic_and_hides_key(client):
    response = await client.post(
        BASE, json={"email": "pic@example.com", "profile_pic_key": "users/1/abc.jpg"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["profile_pic_url"] == "https://private.test/users/1/abc.jpg?expires=3600"
    assert "profile_pic_key" not in body


async def test_user_without_profile_pic_has_null_url(client):
    response = await client.post(BASE, json={"email": "nopic@example.com"})
    assert response.json()["profile_pic_url"] is None


async def test_get_users_returns_200(client):
    await client.post(BASE, json={"email": "list@example.com"})
    response = await client.get(BASE)
    assert response.status_code == 200
    assert isinstance(response.json(), list)
    assert len(response.json()) >= 1


async def test_get_user_by_id_returns_200(client):
    create = await client.post(BASE, json={"email": "fetch@example.com"})
    user_id = create.json()["id"]
    response = await client.get(f"{BASE}{user_id}")
    assert response.status_code == 200
    assert response.json()["id"] == user_id


async def test_get_nonexistent_user_returns_404(client):
    response = await client.get(f"{BASE}99999")
    assert response.status_code == 404


async def test_update_user_returns_200(client):
    create = await client.post(BASE, json={"email": "update@example.com"})
    user_id = create.json()["id"]
    response = await client.patch(f"{BASE}{user_id}", json={"region": "Toronto"})
    assert response.status_code == 200
    assert response.json()["region"] == "Toronto"


async def test_update_user_with_used_email_returns_409(client):
    await client.post(BASE, json={"email": "taken@example.com"})
    create = await client.post(BASE, json={"email": "update@example.com"})
    url = f"{BASE}{create.json()['id']}"

    response = await client.patch(url, json={"email": "taken@example.com"})

    assert response.status_code == 409
    assert (await client.get(url)).json()["email"] == "update@example.com"
    same = await client.patch(url, json={"email": "update@example.com", "region": "Toronto"})
    assert same.status_code == 200


async def test_update_nonexistent_user_returns_404(client):
    response = await client.patch(f"{BASE}99999", json={"region": "Toronto"})
    assert response.status_code == 404


async def test_delete_user_returns_204(client):
    create = await client.post(BASE, json={"email": "delete@example.com"})
    user_id = create.json()["id"]
    response = await client.delete(f"{BASE}{user_id}")
    assert response.status_code == 204


async def test_delete_nonexistent_user_returns_404(client):
    response = await client.delete(f"{BASE}99999")
    assert response.status_code == 404


async def test_delete_user_with_signed_waivers_returns_409(app, client):
    # waiver_signed.user_id / signed_by_user_id are ON DELETE RESTRICT
    class RestrictedUserService:
        async def delete_user(self, session, user_id):
            raise IntegrityError("DELETE", {}, Exception("fk"))

    app.dependency_overrides[get_user_service] = lambda: RestrictedUserService()
    response = await client.delete(f"{BASE}1")
    assert response.status_code == 409


async def test_delete_user_with_children_returns_409(client):
    guardian = await client.post(BASE, json={"email": "guardian@example.com"})
    guardian_id = guardian.json()["id"]
    child = await client.post(BASE, json={"profile_type": "child", "guardian_id": guardian_id})
    child_url = f"{BASE}{child.json()['id']}"

    response = await client.delete(f"{BASE}{guardian_id}")

    assert response.status_code == 409
    assert "children" in response.json()["detail"]
    assert (await client.get(child_url)).json()["guardian_id"] == guardian_id
    assert (await client.delete(child_url)).status_code == 204
    assert (await client.delete(f"{BASE}{guardian_id}")).status_code == 204


async def test_delete_user_whose_child_was_deleted_returns_204(client, client_session):
    parent = User(email="parent@example.com")
    client_session.add(parent)
    await client_session.flush()
    client_session.add(
        User(profile_type="child", guardian_id=parent.id, deleted_at=datetime(2027, 1, 1))
    )
    await client_session.commit()

    response = await client.delete(f"{BASE}{parent.id}")

    assert response.status_code == 204


async def test_get_user_children_returns_200(client):
    guardian = await client.post(BASE, json={"email": "guardian@example.com"})
    guardian_id = guardian.json()["id"]

    child = await client.post(BASE, json={"email": "child@example.com", "guardian_id": guardian_id})
    child_id = child.json()["id"]

    response = await client.get(f"{BASE}{guardian_id}/children")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["id"] == child_id


async def test_get_user_children_returns_empty_list_when_no_children(client):
    guardian = await client.post(BASE, json={"email": "lonely@example.com"})
    guardian_id = guardian.json()["id"]

    response = await client.get(f"{BASE}{guardian_id}/children")
    assert response.status_code == 200
    assert response.json() == []


async def test_get_user_children_nonexistent_user_returns_404(client):
    response = await client.get(f"{BASE}99999/children")
    assert response.status_code == 404
