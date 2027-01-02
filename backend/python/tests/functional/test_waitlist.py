import logging
import random
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import col, select

from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import RegistrationStatusEnum
from app.models.event import Event
from app.models.registration import Registration
from app.models.user import User
from app.services.implementations import event_service as event_module
from app.services.implementations import registration_service as registration_module
from app.services.implementations.confirmation_request_service import ConfirmationRequestService
from app.services.implementations.waitlist_service import WaitlistService

NOW = datetime(2027, 3, 1, 12)
START = NOW + timedelta(days=14)
DAY = timedelta(days=1)
DRAWN_LOTTERY = {
    "registration_type": "lottery",
    "registration_closes_at": NOW - DAY,
    "lottery_drawn_at": NOW,
}

PENDING = ("pending", None, None)
CONFIRMED_NOW = ("confirmed", NOW, None)


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The time for the routes: NOW, until a test moves it."""
    clock = SimpleNamespace(now=NOW)
    for module in (event_module, registration_module):
        monkeypatch.setattr(module, "toronto_now", lambda: clock.now)
    return clock


@pytest.fixture
def join(make_user, make_registration):
    """Adds a family (or one person) to an event, each a minute after the one before."""
    joined = 0

    async def _join(
        event: Event, size: int = 1, status: str = "waitlist", people: list[User] | None = None
    ) -> list[Registration]:
        nonlocal joined
        joined += 1
        if people is None:
            people = [await make_user()]
            people += [
                await make_user(email=None, profile_type="child", guardian_id=people[0].id)
                for _ in range(size - 1)
            ]
        first = await make_registration(
            people[0],
            event,
            RegistrationStatusEnum(status),
            registered_at=NOW - DAY + timedelta(minutes=joined),
        )
        return [first] + [
            await make_registration(
                person,
                event,
                RegistrationStatusEnum(status),
                registered_at=first.registered_at,
                group_id=first.group_id,
            )
            for person in people[1:]
        ]

    return _join


@pytest.fixture
def fill(db_session):
    service = WaitlistService(logging.getLogger("test_waitlist"))

    async def _fill(event: Event, now: datetime = NOW) -> list[Registration]:
        promoted = await service.fill_spots(db_session, event, now)
        await db_session.commit()
        return promoted

    return _fill


@pytest.fixture
def saved(db_session):
    """Each person's status in the database."""

    async def _saved(*groups: list[Registration]) -> list[list[str]]:
        rows = await db_session.execute(select(Registration.id, Registration.status))
        statuses = {registration_id: status.value for registration_id, status in rows}
        return [[statuses[registration.id] for registration in group] for group in groups]

    return _saved


@pytest.fixture
def requests_for(db_session):
    """(email_status, confirmation_time, deadline) of each confirmation request a group has."""

    async def _requests(group: list[Registration]) -> list[tuple]:
        result = await db_session.execute(
            select(ConfirmationRequest)
            .where(col(ConfirmationRequest.registration_id).in_([r.id for r in group]))
            .execution_options(populate_existing=True)
        )
        return [(r.email_status.value, r.confirmation_time, r.deadline) for r in result.scalars()]

    return _requests


# --- Filling spots ---


async def test_requests_for_a_group(db_session, make_event, join, requests_for):
    service = ConfirmationRequestService(logging.getLogger("test_waitlist"))
    event = await make_event(START)
    asked, not_asked = await join(event, 2), await join(event, 2)

    await service.add_for_group(db_session, asked, confirmed_at=None)
    await service.add_for_group(db_session, not_asked, confirmed_at=NOW)
    await db_session.commit()

    assert await requests_for(asked) == [PENDING] * 2
    assert await requests_for(not_asked) == [CONFIRMED_NOW] * 2

    await service.add_for_group(db_session, asked, confirmed_at=NOW)
    await service.add_for_group(db_session, not_asked, confirmed_at=None)
    await db_session.commit()

    assert await requests_for(asked) == [PENDING] * 2
    assert await requests_for(not_asked) == [CONFIRMED_NOW] * 2


async def test_earliest_in_line_gets_the_spot(
    make_user, make_event, make_registration, fill, saved, requests_for
):
    event = await make_event(START, max_attendees=1)
    last, middle, first = [
        [
            await make_registration(
                await make_user(),
                event,
                RegistrationStatusEnum.WAITLIST,
                registered_at=NOW - timedelta(hours=hours),
            )
        ]
        for hours in (1, 2, 3)
    ]

    promoted = await fill(event)

    assert [r.id for r in promoted] == [first[0].id]
    assert await saved(first, middle, last) == [["accepted"], ["waitlist"], ["waitlist"]]
    assert promoted[0].updated_at == NOW
    assert promoted[0].registered_at == NOW - timedelta(hours=3)
    # Two weeks ahead and no strikes, so there's nothing to confirm
    assert await requests_for(first) == []


async def test_family_that_does_not_fit_keeps_its_place(db_session, make_event, join, fill, saved):
    event = await make_event(START, max_attendees=3)
    await join(event, 2, "accepted")
    family, person = await join(event, 3), await join(event)
    await db_session.commit()
    before = [registration.model_dump() for registration in family]

    promoted = await fill(event)

    assert [r.id for r in promoted] == [person[0].id]
    assert await saved(family, person) == [["waitlist"] * 3, ["accepted"]]
    for registration in family:
        await db_session.refresh(registration)
    assert [registration.model_dump() for registration in family] == before


async def test_family_that_fits_is_promoted_together(make_event, join, fill, saved):
    event = await make_event(START, max_attendees=5)
    await join(event, 2, "accepted")
    family, person = await join(event, 3), await join(event)
    group_id = family[0].group_id

    promoted = await fill(event)

    assert {r.id for r in promoted} == {r.id for r in family}
    assert {r.group_id for r in promoted} == {group_id}
    assert await saved(family, person) == [["accepted"] * 3, ["waitlist"]]


async def test_only_waiting_members_count_towards_a_groups_size(
    make_user, make_event, make_registration, join, fill, saved
):
    event = await make_event(START, max_attendees=2)
    family = await join(event, 2)
    cancelled = await make_registration(
        await make_user(),
        event,
        RegistrationStatusEnum.CANCELLED,
        registered_at=family[0].registered_at,
        group_id=family[0].group_id,
    )

    await fill(event)

    assert await saved(family, [cancelled]) == [["accepted"] * 2, ["cancelled"]]


async def test_keeps_going_until_nobody_fits(make_event, join, fill, saved):
    event = await make_event(START, max_attendees=4)
    groups = [await join(event, size) for size in (2, 3, 1, 1)]

    assert len(await fill(event)) == 4

    assert await saved(*groups) == [
        ["accepted"] * 2,
        ["waitlist"] * 3,
        ["accepted"],
        ["accepted"],
    ]


async def test_empty_waitlist_and_full_event(make_event, join, fill, saved):
    empty = await make_event(START, max_attendees=5)
    accepted = await join(empty, 1, "accepted")
    full = await make_event(START, max_attendees=1)
    taken, waiting = await join(full, 1, "accepted"), await join(full)

    assert await fill(empty) == []
    assert await fill(full) == []

    assert await saved(accepted, taken, waiting) == [["accepted"], ["accepted"], ["waitlist"]]


@pytest.mark.parametrize(
    ("fields", "now"),
    [
        ({"event_status": "cancelled"}, NOW),
        ({"event_status": "draft"}, NOW),
        ({}, START),
        ({}, START + timedelta(minutes=1)),
        ({"registration_type": "lottery", "registration_closes_at": NOW - DAY}, NOW),
    ],
    ids=["cancelled", "draft", "starting now", "started", "undrawn lottery"],
)
async def test_nothing_moves_when_the_event_is_closed(make_event, join, fill, saved, fields, now):
    event = await make_event(START, **fields)
    waiting = await join(event)

    assert await fill(event, now) == []

    assert await saved(waiting) == [["waitlist"]]


async def test_drawn_lottery_picks_at_random(
    monkeypatch, make_event, join, fill, saved, requests_for
):
    monkeypatch.setattr(random.SystemRandom, "shuffle", lambda self, groups: groups.reverse())
    event = await make_event(START, max_attendees=2, **DRAWN_LOTTERY)
    first, second, last = await join(event), await join(event), await join(event, 2)

    await fill(event)

    assert await saved(first, second, last) == [["waitlist"], ["waitlist"], ["accepted"] * 2]
    assert await requests_for(last) == [PENDING] * 2


async def test_promoted_close_to_the_event_must_confirm(make_event, join, fill, requests_for):
    soon = await make_event(NOW + timedelta(hours=47))
    later = await make_event(NOW + timedelta(hours=48))
    asked, not_asked = await join(soon, 2), await join(later, 2)

    assert len(await fill(soon)) == 2
    assert len(await fill(later)) == 2

    assert await requests_for(asked) == [PENDING] * 2
    assert await requests_for(not_asked) == []


async def test_promoted_with_two_strikes_must_confirm(
    make_user, make_event, make_strike, join, fill, requests_for
):
    event = await make_event(START)
    adult, guardian, one_strike = [await make_user() for _ in range(3)]
    child = await make_user(email=None, profile_type="child", guardian_id=guardian.id)
    for user in (adult, adult, guardian, guardian, one_strike):
        await make_strike(user, expires_at=NOW + DAY)
    # Expired by the time the spot opens
    await make_strike(one_strike, expires_at=NOW - DAY)
    groups = [await join(event, people=[person]) for person in (adult, child, one_strike)]

    assert len(await fill(event)) == 3

    assert [await requests_for(group) for group in groups] == [[PENDING], [PENDING], []]


async def test_no_email_is_never_asked(make_user, make_event, join, fill, requests_for):
    event = await make_event(NOW + timedelta(hours=47))
    adult = await make_user(email=None)
    reachable, unreachable = await make_user(), await make_user(email=None)
    groups = [
        await join(event, people=[person])
        for person in (
            adult,
            await make_user(email=None, profile_type="child", guardian_id=reachable.id),
            await make_user(email=None, profile_type="child", guardian_id=unreachable.id),
        )
    ]

    assert len(await fill(event)) == 3

    assert [await requests_for(group) for group in groups] == [
        [CONFIRMED_NOW],
        [PENDING],
        [CONFIRMED_NOW],
    ]


# --- Staff edits and deletes ---


@pytest.fixture
def patch(client, db_session):
    async def _patch(registration: Registration, **body):
        await db_session.commit()
        return await client.patch(f"/registrations/{registration.id}", json=body)

    return _patch


@pytest.fixture
def delete(client, db_session):
    async def _delete(registration: Registration):
        await db_session.commit()
        return await client.delete(f"/registrations/{registration.id}")

    return _delete


async def test_staff_accept_the_whole_family(
    make_user, make_event, make_registration, join, patch, saved, requests_for
):
    event = await make_event(
        START, max_attendees=3, registration_type="lottery", registration_closes_at=START - DAY
    )
    family, other = await join(event, 3), await join(event)
    gave_up = await make_registration(
        await make_user(), event, RegistrationStatusEnum.CANCELLED, group_id=family[0].group_id
    )
    child = family[1]

    response = await patch(child, status="accepted", is_late_cancellation=True)

    assert response.status_code == 200
    body = response.json()
    assert (body["id"], body["status"]) == (child.id, "accepted")
    assert body["is_late_cancellation"] is True
    assert await saved(family, [gave_up], other) == [["accepted"] * 3, ["cancelled"], ["waitlist"]]
    assert await requests_for(family) == [CONFIRMED_NOW] * 3
    assert await requests_for([gave_up, *other]) == []


async def test_only_the_edited_registration_gets_the_other_fields(
    db_session, make_event, join, patch
):
    event = await make_event(START)
    child, *others = await join(event, 3)

    assert (await patch(child, status="accepted", is_late_cancellation=True)).status_code == 200

    for registration in (child, *others):
        await db_session.refresh(registration)
    assert [r.is_late_cancellation for r in (child, *others)] == [True, False, False]


async def test_staff_accept_needs_enough_spots(make_event, join, patch, saved, requests_for):
    event = await make_event(START, max_attendees=3)
    taken, family = await join(event, 1, "accepted"), await join(event, 3)

    response = await patch(family[0], status="accepted")

    assert response.status_code == 409
    assert response.json()["detail"] == "There aren't enough spots for this group"
    assert await saved(taken, family) == [["accepted"], ["waitlist"] * 3]
    assert await requests_for(family) == []


@pytest.mark.parametrize(
    ("fields", "now"),
    [({"event_status": "cancelled"}, NOW), ({}, START)],
    ids=["cancelled", "started"],
)
async def test_staff_cannot_accept_once_the_event_is_closed(
    clock, make_event, join, patch, saved, fields, now
):
    waiting = await join(await make_event(START, **fields))
    clock.now = now

    response = await patch(waiting[0], status="accepted")

    assert response.status_code == 409
    assert await saved(waiting) == [["waitlist"]]


async def test_staff_cancel_fills_the_spot(make_event, join, patch, saved):
    event = await make_event(START, max_attendees=1)
    taken, waiting = await join(event, 1, "accepted"), await join(event)
    cancelled_at = (NOW - DAY).isoformat()

    response = await patch(taken[0], status="cancelled", cancelled_at=cancelled_at)

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["cancelled_at"]) == (
        "cancelled",
        cancelled_at,
    )
    assert await saved(taken, waiting) == [["cancelled"], ["accepted"]]


async def test_staff_cancel_recorded_after_the_start_moves_nobody(
    clock, make_event, join, patch, saved
):
    event = await make_event(START, max_attendees=1)
    taken, waiting = await join(event, 1, "accepted"), await join(event)
    clock.now = START + timedelta(hours=1)

    response = await patch(
        taken[0], status="cancelled", cancelled_at=(START - timedelta(hours=1)).isoformat()
    )

    assert response.status_code == 200
    assert response.json()["is_late_cancellation"] is True
    assert await saved(taken, waiting) == [["cancelled"], ["waitlist"]]


async def test_update_ignores_person_and_event(make_user, make_event, join, patch):
    event, other_event = await make_event(START), await make_event(START)
    [registration] = await join(event, 1, "accepted")
    other_user = await make_user()

    response = await patch(
        registration, user_id=other_user.id, event_instance_id=str(other_event.id)
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["user_id"], body["event_instance_id"]) == (registration.user_id, str(event.id))


async def test_delete_fills_the_spot_and_removes_the_request(
    db_session, make_event, join, delete, saved, requests_for
):
    event = await make_event(START, max_attendees=1)
    taken, waiting = await join(event, 1, "accepted"), await join(event)
    db_session.add(ConfirmationRequest(registration_id=taken[0].id, email_status="pending"))

    response = await delete(taken[0])

    assert response.status_code == 204
    remaining = await db_session.execute(select(Registration.id))
    assert list(remaining.scalars()) == [waiting[0].id]
    assert await saved(waiting) == [["accepted"]]
    assert await requests_for(taken) == []


@pytest.mark.parametrize("revoked_at", [None, NOW])
async def test_delete_with_a_strike_is_409(
    db_session, make_user, make_event, make_strike, join, delete, saved, requests_for, revoked_at
):
    event = await make_event(START, max_attendees=1)
    user = await make_user()
    [registration] = await join(event, 1, "accepted", people=[user])
    waiting = await join(event)
    db_session.add(ConfirmationRequest(registration_id=registration.id, email_status="pending"))
    await make_strike(user, expires_at=NOW + DAY, revoked_at=revoked_at, registration=registration)

    response = await delete(registration)

    assert response.status_code == 409
    assert response.json()["detail"] == "This registration has a strike. Cancel it instead"
    assert await saved([registration], waiting) == [["accepted"], ["waitlist"]]
    assert await requests_for([registration]) == [PENDING]


# --- Changing an event's capacity ---


@pytest.fixture
def patch_event(client, db_session):
    async def _patch(event: Event, **body) -> dict:
        await db_session.commit()
        response = await client.patch(f"/events/{event.id}", json=body)
        assert response.status_code == 200, response.text
        return response.json()

    return _patch


async def test_raising_capacity_fills_spots(make_event, join, patch_event, saved):
    event = await make_event(START, max_attendees=1)
    taken, family, person = [
        await join(event, 1, "accepted"),
        await join(event, 2),
        await join(event),
    ]

    body = await patch_event(event, max_attendees=3)

    assert (body["spots_filled"], body["waitlist_count"]) == (3, 1)
    assert await saved(taken, family, person) == [["accepted"], ["accepted"] * 2, ["waitlist"]]


async def test_lowering_capacity_removes_nobody(client, make_event, join, patch_event, saved):
    event = await make_event(START, max_attendees=3)
    people = await join(event, 3, "accepted")
    waiting = await join(event)

    body = await patch_event(event, max_attendees=1)

    assert (body["spots_filled"], body["waitlist_count"]) == (3, 1)
    assert await saved(people, waiting) == [["accepted"] * 3, ["waitlist"]]

    response = await client.post(f"/registrations/{people[0].id}/cancel")

    assert response.status_code == 200
    assert await saved(people, waiting) == [["cancelled", "accepted", "accepted"], ["waitlist"]]


async def test_raising_capacity_of_a_cancelled_event_moves_nobody(
    make_event, join, patch_event, saved
):
    event = await make_event(START, max_attendees=1, event_status="cancelled")
    taken, waiting = await join(event, 1, "accepted"), await join(event)

    body = await patch_event(event, max_attendees=5)

    assert (body["spots_filled"], body["waitlist_count"]) == (1, 1)
    assert await saved(taken, waiting) == [["accepted"], ["waitlist"]]


async def test_publishing_a_cancelled_event_again_fills_spots(make_event, join, patch_event, saved):
    event = await make_event(START, max_attendees=1, event_status="cancelled")
    waiting = await join(event)

    await patch_event(event, event_status="published")

    assert await saved(waiting) == [["accepted"]]
