import io
from datetime import datetime
from uuid import uuid4

import pytest_asyncio
from PIL import Image
from sqlalchemy import update
from sqlmodel import col

from app import DEFAULT_MAX_BODY_SIZE
from app.dependencies.auth import get_current_user
from app.models.enum import BucketVisibility, UserRole
from app.models.event import MAX_PHOTOS_PER_EVENT, Event
from app.models.user import User
from app.routers.upload_routes import MAX_PHOTOS_PER_REQUEST
from app.utilities.uploads import HEADLINE_IMAGE, MB, PROFILE_PIC, request_body_limit


def image_bytes(image_format: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (16, 8), "white").save(buffer, image_format)
    return buffer.getvalue()


JPEG_BYTES = image_bytes("JPEG")
PNG_BYTES = image_bytes("PNG")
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
    data, *stored_as = fake_storage.uploaded[body["key"]]
    assert stored_as == [BucketVisibility.PUBLIC, "image/jpeg"]
    stored, sent = Image.open(io.BytesIO(data)), Image.open(io.BytesIO(JPEG_BYTES))
    assert (stored.format, stored.size) == ("JPEG", (16, 8))
    assert stored.tobytes() == sent.tobytes()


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


async def test_post_event_photos_unreadable_file_stores_nothing(client, fake_storage, event):
    response = await client.post(
        f"/uploads/events/{event.id}/photos",
        files=[("files", jpeg("a.jpg")), ("files", ("b.jpg", JPEG_BYTES[:-20], "image/jpeg"))],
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


# Request body limits (checked as the body arrives, before parsing or auth)


async def test_oversized_body_is_413_before_auth(app, client, fake_storage):
    # Logged out: a normal upload is 401, so a 413 means the limit ran first
    app.dependency_overrides.pop(get_current_user)
    small = await client.post("/uploads/headline-image", files={"file": jpeg()})
    assert small.status_code == 401

    big = JPEG_BYTES + b"\x00" * request_body_limit(HEADLINE_IMAGE)
    response = await client.post(
        "/uploads/headline-image", files={"file": ("big.jpg", big, "image/jpeg")}
    )
    assert response.status_code == 413
    assert fake_storage.uploaded == {}


async def test_oversized_body_without_content_length_is_cut_off(app, client, fake_storage):
    app.dependency_overrides.pop(get_current_user)
    chunks_total = 20  # 20 MB, over the headline image route's limit
    chunks_sent = 0

    async def body():
        nonlocal chunks_sent
        yield (
            b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.jpg"\r\n'
            b"Content-Type: image/jpeg\r\n\r\n" + JPEG_BYTES
        )
        for _ in range(chunks_total):
            chunks_sent += 1
            yield b"\x00" * MB
        yield b"\r\n--b--\r\n"

    # A generator body is sent chunked, with no Content-Length header
    response = await client.post(
        "/uploads/headline-image",
        content=body(),
        headers={"Content-Type": "multipart/form-data; boundary=b"},
    )
    assert response.status_code == 413
    assert chunks_sent < chunks_total  # stopped reading early
    assert fake_storage.uploaded == {}


async def test_file_at_the_size_limit_fits_in_the_body_limit(client, fake_storage, family):
    exact = JPEG_BYTES + b"\x00" * (PROFILE_PIC.max_bytes - len(JPEG_BYTES))
    response = await client.post(
        f"/uploads/users/{CHILD_ID}/profile-pic", files={"file": ("me.jpg", exact, "image/jpeg")}
    )
    assert response.status_code == 201


async def test_full_photo_batch_is_allowed(client, event):
    response = await client.post(
        f"/uploads/events/{event.id}/photos",
        files=[("files", jpeg(f"{i}.jpg")) for i in range(MAX_PHOTOS_PER_REQUEST)],
    )
    assert response.status_code == 201
    assert len(response.json()) == MAX_PHOTOS_PER_REQUEST


async def test_other_routes_have_the_default_body_limit(client):
    response = await client.post(
        "/events", json={"description": "x" * DEFAULT_MAX_BODY_SIZE, "name": "Too big"}
    )
    assert response.status_code == 413


# Photos per event


async def test_upload_to_full_event_is_allowed_and_leaves_event_alone(client, session, event):
    keys = [f"events/{event.id}/photos/{i}.jpg" for i in range(MAX_PHOTOS_PER_EVENT)]
    event.post_event_photo_keys = keys
    await session.commit()

    response = await client.post(f"/uploads/events/{event.id}/photos", files=[("files", jpeg())])
    assert response.status_code == 201

    await session.refresh(event)
    assert event.post_event_photo_keys == keys


async def test_replace_photo_on_full_event(client, session, event):
    keys = [f"events/{event.id}/photos/{i}.jpg" for i in range(MAX_PHOTOS_PER_EVENT)]
    event.post_event_photo_keys = keys
    await session.commit()

    uploaded = await client.post(f"/uploads/events/{event.id}/photos", files=[("files", jpeg())])
    assert uploaded.status_code == 201
    new_key = uploaded.json()[0]["key"]

    replaced = [new_key, *keys[1:]]
    patched = await client.patch(f"/events/{event.id}", json={"post_event_photo_keys": replaced})
    assert patched.status_code == 200

    await session.refresh(event)
    assert event.post_event_photo_keys == replaced


async def test_event_update_rejects_more_than_photo_limit(client, event):
    keys = [f"events/{event.id}/photos/{i}.jpg" for i in range(MAX_PHOTOS_PER_EVENT + 1)]
    response = await client.patch(f"/events/{event.id}", json={"post_event_photo_keys": keys})
    assert response.status_code == 422


async def test_patch_null_photo_list_is_refused(client, session, event):
    """People who aren't admins get null, so it must not count as an empty list"""
    photos = [f"events/{event.id}/photos/a.jpg"]
    event.post_event_photo_keys = photos
    await session.commit()
    path = f"/events/{event.id}"

    assert (await client.patch(path, json={"post_event_photo_keys": None})).status_code == 422
    assert (await client.get(path)).json()["post_event_photo_keys"] == photos

    patched = await client.patch(path, json={"post_event_photo_keys": []})
    assert patched.status_code == 200
    assert patched.json()["post_event_photo_urls"] == []


async def test_null_photo_list_in_database_counts_as_empty(client, session, event):
    # The column is nullable, so rows can hold NULL (e.g. from seeds or direct SQL)
    event_id = event.id
    await session.execute(
        update(Event).where(col(Event.id) == event_id).values(post_event_photo_keys=None)
    )
    await session.commit()
    session.expire_all()

    fetched = await client.get(f"/events/{event_id}")
    assert fetched.status_code == 200
    assert fetched.json()["post_event_photo_urls"] == []

    response = await client.post(f"/uploads/events/{event_id}/photos", files=[("files", jpeg())])
    assert response.status_code == 201
