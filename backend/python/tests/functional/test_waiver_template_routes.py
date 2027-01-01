from app.dependencies.auth import get_current_user
from app.models.enum import UserRole
from app.models.user import User

BASE = "/waiver-templates"


async def test_create_and_list_templates(client):
    created = []
    for name in ("v1", "v2", "v3"):
        response = await client.post(BASE, json={"document_key": f"waiver-templates/{name}.pdf"})
        assert response.status_code == 201, response.text
        created.append(response.json())

    response = await client.get(BASE)

    assert response.status_code == 200
    assert response.json() == created[::-1]
    newest = response.json()[0]
    assert newest["document_url"] == "https://public.test/waiver-templates/v3.pdf"
    assert "document_key" not in newest


async def test_templates_are_admin_only(app, client):
    async def status_codes() -> list[int]:
        created = await client.post(BASE, json={"document_key": "waiver-templates/v1.pdf"})
        return [created.status_code, (await client.get(BASE)).status_code]

    attendee = User(id=1, email="sam@example.com", role=UserRole.ATTENDEE)
    app.dependency_overrides[get_current_user] = lambda: attendee
    assert await status_codes() == [403, 403]

    app.dependency_overrides.pop(get_current_user)
    assert await status_codes() == [401, 401]


async def test_document_key_must_be_a_key(client):
    response = await client.post(BASE, json={"document_key": "https://example.com/waiver.pdf"})

    assert response.status_code == 422
    assert (await client.get(BASE)).json() == []
