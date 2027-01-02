"""Admins get the file keys, so they can send them back when saving. Nobody else does."""

from uuid import UUID

import pytest
from sqlalchemy import update

from app.dependencies.auth import get_optional_user
from app.models.event import Event
from app.models.event_series import EventSeries
from app.models.event_type import EventType
from app.models.registration import Registration
from app.models.user import User

IMAGE = "headline-images/a.jpg"
SHARED = {
    "name": "Cleanup",
    "headline_image_key": IMAGE,
    "description": "d",
    "location": "Toronto",
    "max_attendees": 10,
}
EVENT = {
    **SHARED,
    "event_status": "published",
    "start_datetime": "2027-05-01T09:00:00",
    "end_datetime": "2027-05-01T11:00:00",
}
SERIES = {
    **SHARED,
    "event_status": "published",
    "recurrence": "FREQ=WEEKLY",
    "max_waitlist": 0,
    "registration_type": "auto_approve",
    "start_time": "09:00:00",
    "end_time": "11:00:00",
    "is_active": False,
}


@pytest.fixture
def view_as(app, client):
    def _view_as(user: User | None) -> None:
        app.dependency_overrides[get_optional_user] = lambda: user

    return _view_as


async def create(client, path: str, body: dict) -> dict:
    response = await client.post(path, json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def both_reads(client, path: str, row_id: str) -> list[dict]:
    """The row from the list, and by its id"""
    listed = (await client.get(path)).json()
    return [listed[0], (await client.get(f"{path.rstrip('/')}/{row_id}")).json()]


async def test_admin_adds_and_removes_one_photo(client):
    event = await create(client, "/events", EVENT)
    path = f"/events/{event['id']}"
    photos = [f"events/{event['id']}/photos/{n}.jpg" for n in range(3)]
    await client.patch(path, json={"post_event_photo_keys": photos[:2]})

    for read in await both_reads(client, "/events", event["id"]):
        assert read["post_event_photo_keys"] == photos[:2]
        for key, url in zip(
            read["post_event_photo_keys"], read["post_event_photo_urls"], strict=True
        ):
            assert key in url

    keys = (await client.get(path)).json()["post_event_photo_keys"]
    added = await client.patch(path, json={"post_event_photo_keys": [*keys, photos[2]]})
    assert added.json()["post_event_photo_keys"] == photos
    removed = await client.patch(path, json={"post_event_photo_keys": [photos[0], photos[2]]})
    assert removed.json()["post_event_photo_keys"] == [photos[0], photos[2]]


@pytest.mark.parametrize("viewer", ["anonymous", "attendee"])
async def test_only_admins_get_event_keys(client, client_session, view_as, viewer):
    event = await create(client, "/events", EVENT)
    await client.patch(f"/events/{event['id']}", json={"post_event_photo_keys": ["events/a.jpg"]})
    person = User(email="attendee@example.com")
    client_session.add(person)
    await client_session.flush()
    client_session.add(
        Registration(user_id=person.id, event_instance_id=UUID(event["id"]), status="accepted")
    )
    await client_session.commit()
    view_as(person if viewer == "attendee" else None)

    for read in await both_reads(client, "/events", event["id"]):
        assert read["headline_image_key"] is None
        assert read["post_event_photo_keys"] is None
        assert IMAGE in read["headline_image_url"]
        assert len(read["post_event_photo_urls"]) == (viewer == "attendee")


async def test_admin_reuses_a_types_image(client, view_as):
    event_type = await create(client, "/event-types/", SHARED)

    for read in [event_type, *await both_reads(client, "/event-types/", event_type["id"])]:
        assert read["headline_image_key"] == IMAGE
    event = await create(
        client, "/events", {**EVENT, "headline_image_key": event_type["headline_image_key"]}
    )
    assert event["headline_image_key"] == IMAGE

    for viewer in (None, User(id=5, email="attendee@example.com")):
        view_as(viewer)
        for read in await both_reads(client, "/event-types/", event_type["id"]):
            assert read["headline_image_key"] is None
            assert IMAGE in read["headline_image_url"]


async def test_admin_gets_a_series_image_key(client):
    series = await create(client, "/event-series/", SERIES)

    for read in [series, *await both_reads(client, "/event-series/", series["id"])]:
        assert read["headline_image_key"] == IMAGE


@pytest.mark.parametrize(
    ("path", "body"), [("/events", EVENT), ("/event-types/", SHARED), ("/event-series/", SERIES)]
)
async def test_rows_that_still_have_a_url_can_be_read(client, client_session, path, body):
    """Rows from before the columns held keys"""
    row = await create(client, path, body)
    model = {"/events": Event, "/event-types/": EventType, "/event-series/": EventSeries}[path]
    url = "https://example.com/img/old photo.jpg"
    await client_session.execute(update(model).values(headline_image_key=url))
    await client_session.commit()

    for read in await both_reads(client, path, row["id"]):
        assert read["headline_image_key"] == url


@pytest.mark.parametrize(
    ("saved", "expected"),
    [(None, []), (["https://example.com/old photo.jpg"], ["https://example.com/old photo.jpg"])],
)
async def test_photo_lists_from_before_can_be_read(client, client_session, saved, expected):
    event = await create(client, "/events", EVENT)
    await client_session.execute(update(Event).values(post_event_photo_keys=saved))
    await client_session.commit()

    for read in await both_reads(client, "/events", event["id"]):
        assert read["post_event_photo_keys"] == expected


@pytest.mark.parametrize(("path", "body"), [("/events", EVENT), ("/event-types/", SHARED)])
async def test_changing_something_else_returns_the_image_key(client, path, body):
    row = await create(client, path, body)

    changed = await client.patch(f"{path.rstrip('/')}/{row['id']}", json={"name": "New name"})
    assert changed.json()["headline_image_key"] == IMAGE


@pytest.mark.parametrize(("path", "body"), [("/events", EVENT), ("/event-types/", SHARED)])
async def test_null_image_key_is_refused(client, path, body):
    row = await create(client, path, body)

    response = await client.patch(
        f"{path.rstrip('/')}/{row['id']}", json={"headline_image_key": None}
    )
    assert response.status_code == 422
