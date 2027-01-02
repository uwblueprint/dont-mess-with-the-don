from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from app.models.enum import RegistrationStatusEnum
from app.models.registration import Registration
from app.services.implementations.check_in_service import toronto_now

START = (toronto_now() + timedelta(days=30)).replace(hour=10, minute=0, second=0, microsecond=0)

EVENT = {
    "name": "River Cleanup",
    "description": "Clean up the Don Valley shoreline.",
    "location": "Toronto",
    "max_attendees": 10,
    "event_status": "published",
    "headline_image_key": "headline-images/river.jpg",
    "start_datetime": START.isoformat(),
    "end_datetime": (START + timedelta(hours=2)).isoformat(),
}
EVENT_TYPE = {
    "name": "River Cleanup",
    "headline_image_key": "headline-images/river.jpg",
    "description": "Clean up the Don Valley shoreline.",
    "location": "Toronto",
    "max_attendees": 10,
}
EVENT_SERIES = {
    "recurrence": "FREQ=WEEKLY",
    "name": "River Cleanup",
    "description": "Clean up the Don Valley shoreline.",
    "location": "Toronto",
    "max_attendees": 10,
    "max_waitlist": 5,
    "event_status": "published",
    "headline_image_key": "headline-images/river.jpg",
    "start_time": "10:00:00",
    "end_time": "12:00:00",
    "registration_type": "auto_approve",
}
ALL_THREE = [("/events", EVENT), ("/event-types/", EVENT_TYPE), ("/event-series/", EVENT_SERIES)]


async def create(client, url: str, payload: dict) -> dict:
    response = await client.post(url, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def item_url(url: str, item: dict) -> str:
    return f"{url.rstrip('/')}/{item['id']}"


async def test_event_defaults(client):
    event = await create(client, "/events", EVENT)

    assert event["registration_type"] == "auto_approve"
    assert event["max_waitlist"] == 0
    assert event["sign_up_mode"] == "group"
    assert event["registration_opens_at"] is None
    assert event["registration_closes_at"] is None
    assert event["max_children"] is None
    assert event["lottery_drawn_at"] is None


async def test_lottery_drawn_at_cannot_be_set(client):
    drawn = {"lottery_drawn_at": START.isoformat()}
    event = await create(client, "/events", {**EVENT, **drawn})
    assert event["lottery_drawn_at"] is None

    updated = await client.patch(item_url("/events", event), json=drawn)
    assert updated.status_code == 200
    assert updated.json()["lottery_drawn_at"] is None


@pytest.mark.parametrize(
    ("url", "payload"),
    [
        ("/events", {**EVENT, "registration_closes_at": EVENT["end_datetime"]}),
        ("/events", {**EVENT, "registration_type": "lottery"}),
        ("/event-types/", {**EVENT_TYPE, "registration_type": "lottery"}),
        (
            "/event-types/",
            {
                **EVENT_TYPE,
                "registration_opens_hours_before": 1,
                "registration_closes_hours_before": 2,
            },
        ),
        ("/event-series/", {**EVENT_SERIES, "registration_type": "lottery"}),
        (
            "/event-series/",
            {
                **EVENT_SERIES,
                "registration_opens_hours_before": 1,
                "registration_closes_hours_before": 2,
            },
        ),
    ],
)
async def test_bad_window_is_422_on_create(client, url, payload):
    response = await client.post(url, json=payload)

    assert response.status_code == 422
    assert (await client.get(url)).json() == []


@pytest.mark.parametrize(
    ("url", "payload"), [("/event-types/", EVENT_TYPE), ("/event-series/", EVENT_SERIES)]
)
async def test_bad_window_is_422_on_update(client, url, payload):
    item = await create(client, url, payload)

    response = await client.patch(
        item_url(url, item), json={"name": "Renamed", "registration_type": "lottery"}
    )

    assert response.status_code == 422
    assert "lottery" in response.json()["detail"]
    saved = (await client.get(item_url(url, item))).json()
    assert saved["registration_type"] == "auto_approve"
    assert saved["name"] == payload["name"]


async def test_moving_an_event_before_its_closing_date_is_422(client):
    closes = (START - timedelta(days=1)).isoformat()
    event = await create(client, "/events", {**EVENT, "registration_closes_at": closes})

    response = await client.patch(
        item_url("/events", event),
        json={"start_datetime": (START - timedelta(days=2)).isoformat()},
    )

    assert response.status_code == 422
    assert "close" in response.json()["detail"]
    saved = (await client.get(item_url("/events", event))).json()
    assert saved["start_datetime"] == EVENT["start_datetime"]


@pytest.mark.parametrize(
    ("url", "payload"), [("/event-types/", EVENT_TYPE), ("/event-series/", EVENT_SERIES)]
)
async def test_default_settings_can_be_cleared(client, url, payload):
    settings = {
        "max_children": 2,
        "registration_opens_hours_before": 48,
        "registration_closes_hours_before": 24,
    }
    item = await create(client, url, {**payload, **settings})
    assert settings.items() <= item.items()
    cleared = dict.fromkeys(settings)

    response = await client.patch(item_url(url, item), json=cleared)

    assert response.status_code == 200
    saved = (await client.get(item_url(url, item))).json()
    assert cleared.items() <= saved.items()


@pytest.mark.parametrize("field", ["registration_type", "max_waitlist", "sign_up_mode"])
@pytest.mark.parametrize(("url", "payload"), ALL_THREE)
async def test_null_for_a_required_setting_is_422(client, url, payload, field):
    item = await create(client, url, payload)

    response = await client.patch(item_url(url, item), json={field: None})

    assert response.status_code == 422


SHARED_REQUIRED_FIELDS = ["name", "description", "location", "max_attendees", "notes"]


@pytest.mark.parametrize(
    ("url", "payload", "field"),
    [
        *[("/events", EVENT, f) for f in SHARED_REQUIRED_FIELDS],
        *[("/events", EVENT, f) for f in ("start_datetime", "end_datetime")],
        *[("/event-series/", EVENT_SERIES, f) for f in SHARED_REQUIRED_FIELDS],
        *[
            ("/event-series/", EVENT_SERIES, f)
            for f in ("recurrence", "is_active", "headline_image_key", "start_time", "end_time")
        ],
    ],
)
async def test_clearing_a_required_field_is_422(client, url, payload, field):
    item = await create(client, url, payload)

    response = await client.patch(item_url(url, item), json={field: None})

    assert response.status_code == 422
    assert (await client.get(item_url(url, item))).json()[field] == item[field]


@pytest.mark.parametrize("hours", [0, -24])
async def test_an_event_has_to_end_after_it_starts(client, hours):
    bad_end = {"end_datetime": (START + timedelta(hours=hours)).isoformat()}

    response = await client.post("/events", json={**EVENT, **bad_end})

    assert response.status_code == 422
    assert "must end after it starts" in response.text
    event = await create(client, "/events", EVENT)
    response = await client.patch(item_url("/events", event), json=bad_end)
    assert response.status_code == 422
    assert response.json()["detail"] == "An event must end after it starts"


async def test_postponing_an_event_needs_a_new_end_too(client):
    event = await create(client, "/events", EVENT)
    url = item_url("/events", event)
    new_start = {"start_datetime": (START + timedelta(days=7)).isoformat()}

    assert (await client.patch(url, json=new_start)).status_code == 422
    assert (await client.get(url)).json()["start_datetime"] == EVENT["start_datetime"]

    new_end = {"end_datetime": (START + timedelta(days=7, hours=2)).isoformat()}
    assert (await client.patch(url, json={**new_start, **new_end})).status_code == 200


@pytest.mark.parametrize(
    ("url", "payload", "field", "name"),
    [
        ("/events", EVENT, "event_type_id", "event type"),
        ("/events", EVENT, "event_series_id", "event series"),
        ("/events", EVENT, "waiver_template_id", "waiver"),
        ("/event-series/", EVENT_SERIES, "event_type_id", "event type"),
        ("/event-series/", EVENT_SERIES, "waiver_template_id", "waiver"),
        ("/event-types/", EVENT_TYPE, "waiver_template_id", "waiver"),
    ],
)
async def test_an_id_that_does_not_exist_is_422(client, url, payload, field, name):
    unknown = {field: str(uuid4())}

    created = await client.post(url, json={**payload, **unknown})
    item = await create(client, url, payload)
    updated = await client.patch(item_url(url, item), json=unknown)

    for response in (created, updated):
        assert response.status_code == 422
        assert response.json()["detail"] == f"This {name} doesn't exist: {unknown[field]}"


@pytest.mark.parametrize(
    ("url", "payload", "field"),
    [
        ("/event-types/", EVENT_TYPE, "event_type_id"),
        ("/event-series/", EVENT_SERIES, "event_series_id"),
    ],
)
async def test_deleting_a_type_or_series_with_events_is_409(
    client, client_session, url, payload, field
):
    await client_session.execute(text("PRAGMA foreign_keys = ON"))
    item = await create(client, url, payload)
    event = await create(client, "/events", {**EVENT, field: item["id"]})

    response = await client.delete(item_url(url, item))

    assert response.status_code == 409
    assert "has events" in response.json()["detail"]
    assert (await client.get(item_url(url, item))).status_code == 200
    assert (await client.patch(item_url("/events", event), json={field: None})).status_code == 200
    assert (await client.delete(item_url(url, item))).status_code == 204


@pytest.mark.parametrize("bad", [{"max_waitlist": -1}, {"max_children": 0}])
@pytest.mark.parametrize(("url", "payload"), ALL_THREE)
async def test_settings_out_of_range_are_422(client, url, payload, bad):
    assert (await client.post(url, json={**payload, **bad})).status_code == 422
    item = await create(client, url, payload)
    assert (await client.patch(item_url(url, item), json=bad)).status_code == 422


async def test_event_times_with_z_are_toronto_time(client):
    event = await create(
        client,
        "/events",
        {
            **EVENT,
            "start_datetime": "2030-06-01T14:00:00Z",
            "end_datetime": "2030-06-01T12:00:00-04:00",
            "registration_opens_at": "2030-01-01T15:00:00Z",
            "registration_closes_at": "2030-06-01T14:00:00Z",
        },
    )

    assert event["start_datetime"] == "2030-06-01T10:00:00"
    assert event["end_datetime"] == "2030-06-01T12:00:00"
    assert event["registration_opens_at"] == "2030-01-01T10:00:00"
    assert event["registration_closes_at"] == "2030-06-01T10:00:00"

    updated = await client.patch(
        item_url("/events", event), json={"registration_closes_at": "2030-05-01T14:00:00Z"}
    )
    assert updated.status_code == 200
    assert updated.json()["registration_closes_at"] == "2030-05-01T10:00:00"


async def test_event_time_outside_the_calendar_is_422(client):
    response = await client.post(
        "/events", json={**EVENT, "registration_opens_at": "0001-01-01T00:00:00Z"}
    )

    assert response.status_code == 422


# --- Spot counts and registration state on events ---


async def add_group(client_session, event: dict, status: str, first_user_id: int, size: int = 1):
    group_id = uuid4()
    client_session.add_all(
        Registration(
            user_id=first_user_id + n,
            event_instance_id=UUID(event["id"]),
            status=RegistrationStatusEnum(status),
            group_id=group_id,
        )
        for n in range(size)
    )
    await client_session.commit()


async def test_event_counts_people_in_each_status(client, client_session):
    event = await create(client, "/events", {**EVENT, "max_attendees": 4, "max_waitlist": 3})
    assert (event["spots_filled"], event["waitlist_count"]) == (0, 0)
    assert event["registration_state"] == "open"
    await add_group(client_session, event, "accepted", 1)
    await add_group(client_session, event, "accepted", 2)
    await add_group(client_session, event, "waitlist", 3, size=3)
    await add_group(client_session, event, "cancelled", 6)

    fetched = (await client.get(item_url("/events", event))).json()

    assert (fetched["spots_filled"], fetched["waitlist_count"]) == (2, 3)
    # The waiting family doesn't fit in the 2 free spots, so one person still gets in
    assert fetched["registration_state"] == "open"

    updated = await client.patch(item_url("/events", event), json={"max_attendees": 2})
    assert updated.status_code == 200
    body = updated.json()
    assert (body["spots_filled"], body["waitlist_count"]) == (2, 3)
    assert body["registration_state"] == "full"


async def test_a_waiting_group_that_fits_comes_before_new_sign_ups(client, client_session):
    event = await create(client, "/events", {**EVENT, "max_attendees": 2, "max_waitlist": 5})
    await add_group(client_session, event, "accepted", 1)
    await add_group(client_session, event, "waitlist", 2, size=2)
    url = item_url("/events", event)
    assert (await client.get(url)).json()["registration_state"] == "open"

    await add_group(client_session, event, "waitlist", 4)

    fetched = (await client.get(url)).json()
    assert (fetched["spots_filled"], fetched["waitlist_count"]) == (1, 3)
    assert fetched["registration_state"] == "waitlist"


async def test_event_list_counts_each_event_separately(client, client_session):
    first = await create(client, "/events", {**EVENT, "max_attendees": 1, "max_waitlist": 5})
    second = await create(client, "/events", EVENT)
    empty = await create(client, "/events", EVENT)
    await add_group(client_session, first, "accepted", 1)
    await add_group(client_session, first, "waitlist", 2, size=2)
    await add_group(client_session, second, "accepted", 1, size=3)

    events = (await client.get("/events")).json()

    counts = {
        e["id"]: (e["spots_filled"], e["waitlist_count"], e["registration_state"]) for e in events
    }
    assert counts == {
        first["id"]: (1, 2, "waitlist"),
        second["id"]: (3, 0, "open"),
        empty["id"]: (0, 0, "open"),
    }


# --- The registration type is locked once someone registers ---


@pytest.mark.parametrize(
    ("status", "expected"), [("accepted", 409), ("waitlist", 409), ("cancelled", 200)]
)
async def test_registration_type_is_locked_once_someone_registers(
    client, client_session, status, expected
):
    event = await create(client, "/events", EVENT)
    await add_group(client_session, event, status, 1)
    url = item_url("/events", event)

    same_type = await client.patch(url, json={"registration_type": "auto_approve", "name": "New"})
    assert same_type.status_code == 200
    assert same_type.json()["name"] == "New"

    changed = await client.patch(url, json={"registration_type": "dropin", "name": "Newer"})
    assert changed.status_code == expected
    saved = (await client.get(url)).json()
    assert saved["registration_type"] == ("dropin" if expected == 200 else "auto_approve")
    assert saved["name"] == ("Newer" if expected == 200 else "New")
