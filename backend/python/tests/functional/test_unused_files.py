import io
import logging
from datetime import datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest
import pytest_asyncio
from PIL import Image
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlmodel import select

from app import models
from app.dependencies.auth import get_current_user
from app.models.enum import BucketVisibility, UserProfileType
from app.models.event import Event
from app.models.event_series import EventSeries
from app.models.event_type import EventType
from app.models.unused_file import UnusedFile
from app.models.user import User, UserUpdate
from app.services.implementations.unconfigured_storage_service import UnconfiguredStorageService
from app.services.implementations.user_service import UserService
from app.services.jobs import file_cleanup_jobs, init_jobs
from app.services.jobs.file_cleanup_jobs import delete_unused_files

PUBLIC, PRIVATE = BucketVisibility.PUBLIC, BucketVisibility.PRIVATE


def image_key() -> str:
    return f"headline-images/{uuid4()}.jpg"


def photo_key(event_id) -> str:
    return f"events/{event_id}/photos/{uuid4()}.jpg"


def pic_key(user_id) -> str:
    return f"users/{user_id}/profile-pic/{uuid4()}.jpg"


@pytest.fixture
def save(client_session):
    async def _save(row):
        client_session.add(row)
        await client_session.commit()
        return row

    return _save


@pytest.fixture
def noted(client_session):
    """The keys waiting to be deleted"""

    async def _noted() -> list[str]:
        return sorted((await client_session.execute(select(UnusedFile.key))).scalars())

    return _noted


@pytest.fixture
def new_user(save):
    async def _new(**fields) -> User:
        return await save(User(email=f"{uuid4()}@example.com", **fields))

    return _new


@pytest.fixture
def new_event(save):
    async def _new(**fields) -> Event:
        return await save(
            Event(
                **{
                    "name": "Cleanup",
                    "description": "d",
                    "location": "Toronto",
                    "max_attendees": 10,
                    "event_status": "published",
                    "headline_image_key": image_key(),
                    "start_datetime": datetime(2027, 5, 1, 9),
                    "end_datetime": datetime(2027, 5, 1, 11),
                    **fields,
                }
            )
        )

    return _new


@pytest.fixture
def new_type(save):
    async def _new(**fields) -> EventType:
        return await save(
            EventType(
                **{
                    "name": "Beach cleanup",
                    "headline_image_key": image_key(),
                    "description": "d",
                    "location": "Toronto",
                    "max_attendees": 10,
                    **fields,
                }
            )
        )

    return _new


@pytest.fixture
def new_series(save):
    async def _new(**fields) -> EventSeries:
        return await save(
            EventSeries(
                **{
                    "name": "Weekly",
                    "description": "d",
                    "location": "Toronto",
                    "max_attendees": 10,
                    "headline_image_key": image_key(),
                    "start_time": datetime(2027, 5, 1, 9).time(),
                    "end_time": datetime(2027, 5, 1, 11).time(),
                    "recurrence": "FREQ=WEEKLY",
                    "event_status": "published",
                    "registration_type": "auto_approve",
                    "max_waitlist": 0,
                    **fields,
                }
            )
        )

    return _new


@pytest.fixture
def log_in(app):
    def _log_in(user: User) -> None:
        app.dependency_overrides[get_current_user] = lambda: User(id=user.id, email=user.email)

    return _log_in


# Profile pictures


async def test_upload_and_save_my_picture(client, new_user, log_in, noted):
    user = await new_user()
    log_in(user)
    data = io.BytesIO()
    Image.new("RGB", (2, 2)).save(data, "JPEG")
    upload = await client.post(
        f"/uploads/users/{user.id}/profile-pic", files={"file": ("me.jpg", data.getvalue())}
    )

    response = await client.patch("/users/me", json={"profile_pic_key": upload.json()["key"]})

    assert response.status_code == 200, response.text
    assert upload.json()["key"] in response.json()["profile_pic_url"]
    assert await noted() == []


async def test_replace_then_remove_my_picture(client, new_user, log_in, noted):
    user = await new_user()
    first, second = pic_key(user.id), pic_key(user.id)
    log_in(user)
    await client.patch("/users/me", json={"profile_pic_key": first})
    assert await noted() == []

    await client.patch("/users/me", json={"profile_pic_key": second})
    assert await noted() == [first]

    response = await client.patch("/users/me", json={"profile_pic_key": None})
    assert response.json()["profile_pic_url"] is None
    assert await noted() == sorted([first, second])


async def test_other_changes_keep_my_picture(client, new_user, log_in, noted):
    user = await new_user()
    log_in(user)
    await client.patch("/users/me", json={"profile_pic_key": pic_key(user.id)})

    response = await client.patch("/users/me", json={"first_name": "Kim"})

    assert response.json()["profile_pic_url"] is not None
    assert await noted() == []


async def test_childs_picture(client, new_user, log_in, noted):
    parent = await new_user()
    child = await new_user(profile_type=UserProfileType.CHILD, guardian_id=parent.id)
    log_in(parent)
    key = pic_key(child.id)

    response = await client.patch(f"/users/me/children/{child.id}", json={"profile_pic_key": key})
    assert key in response.json()["profile_pic_url"]

    response = await client.patch(f"/users/me/children/{child.id}", json={"profile_pic_key": None})
    assert response.json()["profile_pic_url"] is None
    assert await noted() == [key]


async def test_picture_changed_after_the_user_was_loaded(db_session, make_user):
    user = await make_user()
    first, second = pic_key(user.id), pic_key(user.id)
    # Another request saves a picture while this one still has the old values
    await db_session.execute(
        text("UPDATE users SET profile_pic_key = :key WHERE id = :id"),
        {"key": first, "id": user.id},
    )

    service = UserService(logging.getLogger("test"))
    await service.update_user(db_session, user.id, UserUpdate(profile_pic_key=second))

    assert (await db_session.execute(select(UnusedFile.key))).scalars().all() == [first]


@pytest.mark.parametrize("route", ["me", "child", "admin"])
@pytest.mark.parametrize(
    "key",
    [
        "users/999/profile-pic/a.jpg",
        "waivers/999/a.pdf",
        "events/a/photos/a.jpg",
        "users/{id}9/profile-pic/a.jpg",
        "users/{id}/profile-pic",
    ],
)
async def test_someone_elses_file_is_refused(client, new_user, log_in, noted, route, key):
    parent = await new_user()
    person = parent
    if route == "child":
        person = await new_user(profile_type=UserProfileType.CHILD, guardian_id=parent.id)
    if route != "admin":
        log_in(parent)
    path = {"me": "me", "child": f"me/children/{person.id}", "admin": f"{person.id}"}[route]
    mine = pic_key(person.id)
    assert (await client.patch(f"/users/{path}", json={"profile_pic_key": mine})).is_success

    response = await client.patch(
        f"/users/{path}", json={"first_name": "New", "profile_pic_key": key.format(id=person.id)}
    )

    assert response.status_code == 422
    unchanged = await client.patch(f"/users/{path}", json={})
    assert mine in unchanged.json()["profile_pic_url"]
    assert unchanged.json()["first_name"] is None
    assert await noted() == []


async def test_new_child_has_no_picture(client, new_user, log_in):
    parent = await new_user()
    log_in(parent)

    response = await client.post(
        "/users/me/children",
        json={
            "first_name": "Kim",
            "last_name": "Lee",
            "date_of_birth": "2018-01-01",
            "guardian_relationship": "Mother",
            "profile_pic_key": "waivers/999/a.pdf",
        },
    )

    assert response.status_code == 201
    assert response.json()["profile_pic_url"] is None


async def test_deleted_user(client, new_user, noted):
    with_picture = await new_user(profile_pic_key="users/1/profile-pic/a.jpg")
    without = await new_user()

    assert (await client.delete(f"/users/{with_picture.id}")).status_code == 204
    assert (await client.delete(f"/users/{without.id}")).status_code == 204

    assert await noted() == ["users/1/profile-pic/a.jpg"]


# Events, series and event types


async def test_removed_event_photos(client, new_event, noted):
    event = await new_event()
    photos = [photo_key(event.id) for _ in range(3)]
    await client.patch(f"/events/{event.id}", json={"post_event_photo_keys": photos})
    assert await noted() == []

    added = photo_key(event.id)
    kept = [photos[2], added, photos[0]]
    await client.patch(f"/events/{event.id}", json={"post_event_photo_keys": kept})
    assert await noted() == [photos[1]]

    await client.patch(f"/events/{event.id}", json={"post_event_photo_keys": None})
    assert await noted() == sorted([*photos, added])


async def test_replaced_event_image(client, new_event, noted):
    event = await new_event()
    old = event.headline_image_key

    await client.patch(f"/events/{event.id}", json={"name": "Renamed"})
    assert await noted() == []
    await client.patch(f"/events/{event.id}", json={"headline_image_key": image_key()})
    assert await noted() == [old]


async def test_refused_change_notes_nothing(client, new_event, noted):
    event = await new_event()

    response = await client.patch(
        f"/events/{event.id}",
        json={
            "headline_image_key": image_key(),
            "registration_opens_at": "2027-04-02T09:00:00",
            "registration_closes_at": "2027-04-01T09:00:00",
        },
    )

    assert response.status_code == 422
    assert await noted() == []


async def test_deleted_event(client, save, new_event, noted):
    event = await new_event()
    event.post_event_photo_keys = photos = [photo_key(event.id), photo_key(event.id)]
    await save(event)

    assert (await client.delete(f"/events/{event.id}")).status_code == 204

    assert await noted() == sorted([event.headline_image_key, *photos])


@pytest.mark.parametrize("kind", ["event-series", "event-types"])
async def test_series_and_type_images(client, new_series, new_type, noted, kind):
    row = await (new_series if kind == "event-series" else new_type)()
    first, second = row.headline_image_key, image_key()

    assert (await client.patch(f"/{kind}/{row.id}", json={"name": "Renamed"})).is_success
    assert await noted() == []
    assert (await client.patch(f"/{kind}/{row.id}", json={"headline_image_key": second})).is_success
    assert await noted() == [first]
    assert (await client.delete(f"/{kind}/{row.id}")).is_success
    assert await noted() == sorted([first, second])


@pytest.mark.parametrize("change", ["replace", "delete"])
@pytest.mark.parametrize("kind", ["events", "event-series", "event-types", "users"])
async def test_rows_that_still_have_a_url(
    client, client_session, new_event, new_series, new_type, new_user, bucket, kind, change
):
    """Rows from before the columns held keys"""
    make = {
        "events": new_event,
        "event-series": new_series,
        "event-types": new_type,
        "users": new_user,
    }[kind]
    row = await make()
    column = "profile_pic_key" if kind == "users" else "headline_image_key"
    url = "https://example.com/img/old photo.jpg"
    await client_session.execute(
        update(type(row)).where(type(row).id == row.id).values({column: url})
    )
    await client_session.commit()

    if change == "delete":
        response = await client.delete(f"/{kind}/{row.id}")
    else:
        new = None if kind == "users" else image_key()
        response = await client.patch(f"/{kind}/{row.id}", json={column: new})

    assert response.is_success, response.text
    assert await delete_unused_files() == 0
    assert bucket.deleted == []


# The job


class Bucket:
    def __init__(self) -> None:
        self.deleted: list[tuple[str, BucketVisibility]] = []
        self.broken: set[str] = set()

    async def delete_file(self, key: str, visibility: BucketVisibility) -> None:
        if key in self.broken:
            raise RuntimeError("R2 is down")
        self.deleted.append((key, visibility))


@pytest_asyncio.fixture
async def bucket(client_session, monkeypatch):
    """Point the job at this test's database and a fake bucket"""
    maker = async_sessionmaker(client_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(models, "async_session_maker_instance", maker)
    bucket = Bucket()
    monkeypatch.setattr(file_cleanup_jobs, "get_storage_service", lambda: bucket)
    return bucket


@pytest.fixture
def note(save):
    async def _note(*keys: str) -> None:
        for key in keys:
            await save(UnusedFile(key=key))

    return _note


async def test_job_deletes_unused_files_from_the_right_bucket(bucket, new_event, note, noted):
    event = await new_event()
    image, photo, gone, pic = image_key(), photo_key(event.id), photo_key(uuid4()), pic_key(5)
    await note(image, photo, gone, pic)

    assert await delete_unused_files() == 4

    assert sorted(bucket.deleted) == sorted(
        [(image, PUBLIC), (photo, PRIVATE), (gone, PRIVATE), (pic, PRIVATE)]
    )
    assert await noted() == []
    assert await delete_unused_files() == 0


@pytest.mark.parametrize("user_of_image", ["event", "series", "type"])
async def test_job_keeps_an_image_until_its_last_use(
    bucket, client, new_event, new_series, new_type, note, noted, user_of_image
):
    image = image_key()
    make = {"event": new_event, "series": new_series, "type": new_type}[user_of_image]
    path = {"event": "events", "series": "event-series", "type": "event-types"}[user_of_image]
    row = await make(headline_image_key=image)
    await note(image)

    assert await delete_unused_files() == 0
    assert bucket.deleted == []
    assert await noted() == []

    await client.patch(f"/{path}/{row.id}", json={"headline_image_key": image_key()})
    assert await delete_unused_files() == 1
    assert bucket.deleted == [(image, PUBLIC)]


async def test_job_keeps_photos_and_pictures_that_are_used_again(
    bucket, save, new_event, new_user, note, noted
):
    event, user = await new_event(), await new_user()
    event.post_event_photo_keys = [photo_key(event.id), photo_key(event.id)]
    user.profile_pic_key = pic_key(user.id)
    await save(event)
    await save(user)
    await note(event.post_event_photo_keys[1], user.profile_pic_key)

    assert await delete_unused_files() == 0
    assert bucket.deleted == []
    assert await noted() == []


@pytest.mark.parametrize(
    "key",
    [
        "headline-images/beach-cleanup.jpg",
        f"waiver-templates/{uuid4()}.pdf",
        f"waivers/5/{uuid4()}.pdf",
        f"events/not-an-id/photos/{uuid4()}.jpg",
        f"events/{'-' * 36}/photos/{uuid4()}.jpg",
        f"users/5/waivers/{uuid4()}.pdf",
        f"old/headline-images/{uuid4()}.jpg",
    ],
)
async def test_job_never_deletes_other_files(bucket, note, noted, key):
    await note(key)

    assert await delete_unused_files() == 0
    assert bucket.deleted == []
    assert await noted() == []


async def test_job_tries_again_when_storage_fails(bucket, note, noted):
    first, second, third = image_key(), image_key(), image_key()
    await note(first, second, third)
    bucket.broken = {second}

    assert await delete_unused_files() == 2
    assert bucket.deleted == [(first, PUBLIC), (third, PUBLIC)]
    assert await noted() == [second]

    bucket.broken = set()
    assert await delete_unused_files() == 1
    assert await noted() == []


async def test_job_handles_the_same_file_noted_twice(bucket, note, noted):
    image = image_key()
    await note(image, image)

    await delete_unused_files()

    assert {key for key, _ in bucket.deleted} == {image}
    assert await noted() == []


async def test_job_does_nothing_without_storage(bucket, note, noted, monkeypatch):
    image = image_key()
    await note(image)
    monkeypatch.setattr(file_cleanup_jobs, "get_storage_service", UnconfiguredStorageService)

    assert await delete_unused_files() == 0
    assert await noted() == [image]


def test_job_runs_every_five_minutes():
    scheduler = Mock()
    init_jobs(scheduler)
    jobs = {call.kwargs["job_id"]: call for call in scheduler.add_cron_job.call_args_list}
    assert jobs["delete_unused_files"].args == (delete_unused_files,)
    assert jobs["delete_unused_files"].kwargs["minute"] == "*/5"
