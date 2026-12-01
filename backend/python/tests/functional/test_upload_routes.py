from datetime import datetime
from uuid import uuid4

import pytest_asyncio

from app.dependencies.auth import get_current_user
from app.models.enum import BucketVisibility, UserRole
from app.models.event import Event
from app.models.user import User

JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 100
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
PDF_BYTES = b"%PDF-1.7\n" + b"\x00" * 100

GUARDIAN_ID = 20
CHILD_ID = 10
STRANGER_ID = 30


def jpeg(name: str = "pic.jpg"):
    return (name, JPEG_BYTES, "image/jpeg")


def act_as(app, user):
    app.dependency_overrides[get_current_user] = lambda: user


def attendee(user_id: int) -> User:
    return User(id=user_id, email=f"u{user_id}@example.com", role=UserRole.ATTENDEE)


@pytest_asyncio.fixture
async def session(client, app):
    from app.models import get_session

    session_gen = app.dependency_overrides[get_session]()
    yield await session_gen.__anext__()
    await session_gen.aclose()


@pytest_asyncio.fixture
async def event(session):
    event = Event(
        name="Cleanup",
        description="d",
        location="Toronto",
        max_attendees=10,
        event_status="published",
        headline_image_key="headline-images/cleanup.jpg",
        start_datetime=datetime(2026, 5, 10, 9),
        end_datetime=datetime(2026, 5, 10, 12),
    )
    session.add(event)
    await session.commit()
    return event


@pytest_asyncio.fixture
async def family(session):
    session.add(User(id=GUARDIAN_ID, email="guardian@example.com"))
    session.add(User(id=CHILD_ID, email="child@example.com", guardian_id=GUARDIAN_ID))
    session.add(User(id=STRANGER_ID, email="stranger@example.com"))
    await session.commit()


# Headline images


async def test_headline_image_upload(client, fake_storage):
    response = await client.post("/uploads/headline-image", files={"file": jpeg()})

    assert response.status_code == 201
    body = response.json()
    assert body["key"].startswith("headline-images/")
    assert body["key"].endswith(".jpg")
    assert body["url"] == f"https://public.test/{body['key']}"
    assert fake_storage.uploaded[body["key"]] == (JPEG_BYTES, BucketVisibility.PUBLIC, "image/jpeg")


async def test_headline_image_key_works_in_event_create(client):
    key = (await client.post("/uploads/headline-image", files={"file": jpeg()})).json()["key"]
    response = await client.post(
        "/events",
        json={
            "name": "Cleanup",
            "description": "d",
            "location": "Toronto",
            "max_attendees": 10,
            "event_status": "published",
            "headline_image_key": key,
            "start_datetime": "2026-05-10T09:00:00",
            "end_datetime": "2026-05-10T12:00:00",
        },
    )
    assert response.status_code == 201
    assert response.json()["headline_image_url"] == f"https://public.test/{key}"


async def test_headline_image_rejects_pdf_named_jpg(client, fake_storage):
    response = await client.post(
        "/uploads/headline-image", files={"file": ("pic.jpg", PDF_BYTES, "image/jpeg")}
    )
    assert response.status_code == 415
    assert fake_storage.uploaded == {}


async def test_headline_image_requires_admin(app, client, fake_storage):
    act_as(app, attendee(1))
    response = await client.post("/uploads/headline-image", files={"file": jpeg()})
    assert response.status_code == 403
    assert fake_storage.uploaded == {}


async def test_missing_file_is_422(client):
    response = await client.post("/uploads/headline-image")
    assert response.status_code == 422


# Waiver templates


async def test_waiver_template_upload(client, fake_storage):
    response = await client.post(
        "/uploads/waiver-template", files={"file": ("waiver.pdf", PDF_BYTES, "application/pdf")}
    )

    assert response.status_code == 201
    key = response.json()["key"]
    assert key.startswith("waiver-templates/") and key.endswith(".pdf")
    assert fake_storage.uploaded[key][1:] == (BucketVisibility.PUBLIC, "application/pdf")


async def test_waiver_template_rejects_image(client):
    response = await client.post("/uploads/waiver-template", files={"file": jpeg()})
    assert response.status_code == 415


async def test_waiver_template_requires_admin(app, client):
    act_as(app, attendee(1))
    response = await client.post(
        "/uploads/waiver-template", files={"file": ("waiver.pdf", PDF_BYTES, "application/pdf")}
    )
    assert response.status_code == 403


# Post-event photos


async def test_post_event_photos_upload(client, fake_storage, event):
    response = await client.post(
        f"/uploads/events/{event.id}/photos",
        files=[("files", jpeg("a.jpg")), ("files", ("b.png", PNG_BYTES, "image/png"))],
    )

    assert response.status_code == 201
    body = response.json()
    assert len(body) == 2
    for item in body:
        assert item["key"].startswith(f"events/{event.id}/photos/")
        assert item["url"] == f"https://private.test/{item['key']}?expires=3600"
        assert fake_storage.uploaded[item["key"]][1] == BucketVisibility.PRIVATE
    assert body[1]["key"].endswith(".png")


async def test_post_event_photos_bad_file_stores_nothing(client, fake_storage, event):
    response = await client.post(
        f"/uploads/events/{event.id}/photos",
        files=[("files", jpeg("a.jpg")), ("files", ("b.jpg", PDF_BYTES, "image/jpeg"))],
    )
    assert response.status_code == 415
    assert fake_storage.uploaded == {}


async def test_post_event_photos_missing_event(client, fake_storage):
    response = await client.post(f"/uploads/events/{uuid4()}/photos", files=[("files", jpeg())])
    assert response.status_code == 404
    assert fake_storage.uploaded == {}


async def test_post_event_photos_too_many_files(client, event):
    response = await client.post(
        f"/uploads/events/{event.id}/photos", files=[("files", jpeg()) for _ in range(21)]
    )
    assert response.status_code == 400


async def test_post_event_photos_requires_admin(app, client, event):
    act_as(app, attendee(1))
    response = await client.post(f"/uploads/events/{event.id}/photos", files=[("files", jpeg())])
    assert response.status_code == 403


# Profile pictures


async def test_profile_pic_upload_by_self(app, client, fake_storage, family):
    act_as(app, attendee(STRANGER_ID))
    response = await client.post(
        f"/uploads/users/{STRANGER_ID}/profile-pic", files={"file": jpeg()}
    )

    assert response.status_code == 201
    key = response.json()["key"]
    assert key.startswith(f"users/{STRANGER_ID}/profile-pic/")
    assert response.json()["url"] == f"https://private.test/{key}?expires=3600"
    assert fake_storage.uploaded[key][1] == BucketVisibility.PRIVATE


async def test_profile_pic_upload_by_guardian(app, client, family):
    act_as(app, attendee(GUARDIAN_ID))
    response = await client.post(f"/uploads/users/{CHILD_ID}/profile-pic", files={"file": jpeg()})
    assert response.status_code == 201


async def test_profile_pic_upload_by_admin(client, family):
    response = await client.post(f"/uploads/users/{CHILD_ID}/profile-pic", files={"file": jpeg()})
    assert response.status_code == 201


async def test_profile_pic_upload_by_unrelated_user(app, client, fake_storage, family):
    act_as(app, attendee(STRANGER_ID))
    response = await client.post(f"/uploads/users/{CHILD_ID}/profile-pic", files={"file": jpeg()})
    assert response.status_code == 403
    assert fake_storage.uploaded == {}


async def test_profile_pic_missing_user(client):
    response = await client.post("/uploads/users/999/profile-pic", files={"file": jpeg()})
    assert response.status_code == 404
