import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlmodel import col, select

from app.dependencies.auth import get_current_user, get_optional_user
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import (
    ConfirmationRequestStatusEnum,
    RegistrationStatusEnum,
    ShownStatusEnum,
)
from app.models.event import Event
from app.models.registration import Registration
from app.models.strike import Strike
from app.routers import confirmation_routes
from app.services.implementations import notification_service as notification_module
from app.services.implementations.confirmation_request_service import unanswered
from app.services.implementations.logging_email_service import LoggingEmailService
from app.services.implementations.notification_service import NotificationService
from app.services.implementations.registration_service import RegistrationService
from app.utilities.shown_status import shown_status

NOW = datetime(2027, 3, 1, 12)
START = datetime(2027, 3, 15, 10)
DEADLINE = datetime(2027, 3, 3, 12)
SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
LOGGER = logging.getLogger("test_confirmations")

ACCEPTED, CANCELLED = RegistrationStatusEnum.ACCEPTED, RegistrationStatusEnum.CANCELLED
SENT, CONFIRMED, DECLINED, RELEASED = (
    ConfirmationRequestStatusEnum(status)
    for status in ("sent", "confirmed", "declined", "released")
)
STILL_ASKED = (ACCEPTED, None, SENT, None)


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The time people answer at: NOW, until a test moves it."""
    clock = SimpleNamespace(now=NOW)
    monkeypatch.setattr(confirmation_routes, "toronto_now", lambda: clock.now)
    monkeypatch.setattr(notification_module, "PAUSE_BETWEEN_SENDS", 0)
    return clock


@pytest.fixture(autouse=True)
def logged_out(app, client):
    del app.dependency_overrides[get_current_user]
    del app.dependency_overrides[get_optional_user]


@pytest.fixture
def make_cleanup(make_event):
    async def _make(start: datetime = START, **fields) -> Event:
        return await make_event(start, **{"name": "River Cleanup", **fields})

    return _make


@pytest.fixture
def join(db_session, make_user, make_registration):
    """A parent and their children in one sign-up, with a confirmation request each if `asked`."""

    async def _join(
        event: Event,
        *first_names: str | None,
        status: RegistrationStatusEnum = ACCEPTED,
        asked: ConfirmationRequestStatusEnum | None = SENT,
        deadline: datetime | None = DEADLINE,
        **fields,
    ) -> list[Registration]:
        group_id = uuid4()
        parent = None
        group = []
        for first_name in first_names or ("Ana",):
            child = {"email": None, "profile_type": "child", "guardian_id": parent and parent.id}
            person = await make_user(
                first_name=first_name, last_name="Secret", **(child if parent else {})
            )
            parent = parent or person
            group.append(
                await make_registration(person, event, status, group_id=group_id, **fields)
            )
        if asked:
            db_session.add_all(
                ConfirmationRequest(
                    registration_id=registration.id,
                    email_status=asked,
                    confirmation_time=NOW if asked == CONFIRMED else None,
                    deadline=deadline,
                )
                for registration in group
            )
        await db_session.commit()
        return group

    return _join


@pytest.fixture
def saved(db_session):
    """(status, cancelled_at, the request's email_status and confirmation_time) of each person"""

    async def _saved(group: list[Registration]) -> list[tuple]:
        result = await db_session.execute(
            select(
                Registration.status,
                Registration.cancelled_at,
                ConfirmationRequest.email_status,
                ConfirmationRequest.confirmation_time,
            )
            .outerjoin(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .where(col(Registration.id).in_([registration.id for registration in group]))
            .order_by(col(Registration.id))
        )
        return [tuple(row) for row in result]

    return _saved


@pytest.fixture
def look(client):
    async def _look(group: list[Registration]) -> dict:
        response = await client.get(f"/confirmations/{group[0].group_id}")
        assert response.status_code == 200, response.text
        return response.json()

    return _look


@pytest.fixture
def answer(client):
    async def _answer(group: list[Registration], answer: str):
        return await client.post(f"/confirmations/{group[0].group_id}/{answer}")

    return _answer


# --- The link ---


async def test_link_shows_the_event_and_the_family(make_cleanup, join, look):
    event = await make_cleanup(notification_body="Secret", notes=["Secret"])
    group = await join(event, "Ana", "Ben", None)

    assert await look(group) == {
        "state": "needs_confirmation",
        "deadline": "2027-03-03T12:00:00",
        "first_names": ["Ana", "Ben"],
        "event": {
            "id": str(event.id),
            "name": "River Cleanup",
            "location": "Toronto",
            "start_datetime": "2027-03-15T10:00:00",
            "end_datetime": "2027-03-15T12:00:00",
            "event_status": "published",
        },
    }


async def test_opening_the_link_answers_nothing(make_cleanup, join, look, saved):
    group = await join(await make_cleanup(), "Ana", "Ben")

    await look(group)
    await look(group)

    assert await saved(group) == [STILL_ASKED] * 2


@pytest.mark.parametrize(
    ("event_fields", "status", "asked", "deadline", "state"),
    [
        ({"event_status": "cancelled"}, ACCEPTED, SENT, DEADLINE, "closed"),
        ({"event_status": "cancelled"}, ACCEPTED, SENT, NOW, "closed"),
        ({"start": NOW}, ACCEPTED, SENT, NOW, "closed"),
        ({"start": NOW}, ACCEPTED, CONFIRMED, None, "closed"),
        ({"start": NOW + SECOND}, ACCEPTED, CONFIRMED, None, "confirmed"),
        ({}, ACCEPTED, SENT, NOW, "expired"),
        ({}, ACCEPTED, SENT, NOW + SECOND, "needs_confirmation"),
        ({}, ACCEPTED, ConfirmationRequestStatusEnum.PENDING, None, "needs_confirmation"),
        ({}, ACCEPTED, CONFIRMED, NOW, "confirmed"),
        ({}, CANCELLED, RELEASED, NOW, "expired"),
        ({}, CANCELLED, DECLINED, DEADLINE, "declined"),
        ({}, CANCELLED, SENT, DEADLINE, "closed"),
        ({}, CANCELLED, CONFIRMED, DEADLINE, "closed"),
    ],
)
async def test_each_state(make_cleanup, join, look, event_fields, status, asked, deadline, state):
    group = await join(
        await make_cleanup(**event_fields), "Ana", status=status, asked=asked, deadline=deadline
    )

    page = await look(group)

    assert (page["state"], page["first_names"]) == (state, ["Ana"])
    can_answer = state == "needs_confirmation" and deadline is not None
    assert page["deadline"] == (deadline.isoformat() if can_answer else None)


@pytest.mark.parametrize("event_status", ["draft", "scheduled"])
async def test_link_to_a_hidden_event_is_404(make_cleanup, join, client, event_status):
    """Staff can hide an event again once nobody has a spot."""
    event = await make_cleanup(event_status=event_status, publish_at=NOW + DAY)
    [registration] = await join(event, status=CANCELLED, asked=DECLINED)
    path = f"/confirmations/{registration.group_id}"

    assert (await client.get(path)).status_code == 404
    assert (await client.post(f"{path}/decline")).status_code == 404


async def test_unknown_link_is_404(client, make_cleanup, join):
    [never_asked] = await join(await make_cleanup(), asked=None)

    for group_id, code in ((uuid4(), 404), (never_asked.group_id, 404), ("not-an-id", 422)):
        path = f"/confirmations/{group_id}"
        assert (await client.get(path)).status_code == code
        assert (await client.post(f"{path}/confirm")).status_code == code
        assert (await client.post(f"{path}/decline")).status_code == code


# --- Answering ---


async def test_one_confirm_covers_the_family(make_cleanup, join, answer, saved):
    event = await make_cleanup()
    group, others = await join(event, "Ana", "Ben", "Cy"), await join(event, "Dee")

    response = await answer(group, "confirm")

    assert response.status_code == 200
    page = response.json()
    assert (page["state"], page["deadline"]) == ("confirmed", None)
    assert page["first_names"] == ["Ana", "Ben", "Cy"]
    assert await saved(group) == [(ACCEPTED, None, CONFIRMED, NOW)] * 3
    assert await saved(others) == [STILL_ASKED]


@pytest.mark.parametrize("before", [14 * DAY, 20 * HOUR])
async def test_one_decline_frees_every_spot(db_session, make_cleanup, join, answer, saved, before):
    event = await make_cleanup(NOW + before, max_attendees=3)
    group = await join(event, "Ana", "Ben", "Cy")
    waiting = await join(
        event, "Dee", "Eli", "Fay", status=RegistrationStatusEnum.WAITLIST, asked=None
    )

    response = await answer(group, "decline")

    assert response.status_code == 200
    page = response.json()
    assert (page["state"], page["deadline"]) == ("declined", None)
    assert page["first_names"] == ["Ana", "Ben", "Cy"]
    assert await saved(group) == [(CANCELLED, NOW, DECLINED, None)] * 3
    assert [status for status, *_ in await saved(waiting)] == [ACCEPTED] * 3
    late = select(Registration.id).where(col(Registration.is_late_cancellation).is_(True))
    assert (await db_session.execute(late)).all() == []
    assert (await db_session.execute(select(Strike))).all() == []


@pytest.mark.parametrize(
    ("choice", "answered"),
    [
        ("confirm", (ACCEPTED, None, CONFIRMED, NOW)),
        ("decline", (CANCELLED, NOW, DECLINED, None)),
    ],
)
async def test_someone_who_already_confirmed_keeps_their_answer(
    db_session, make_cleanup, join, answer, saved, choice, answered
):
    """Staff can confirm one person in a family."""
    group = await join(await make_cleanup(), "Ana", "Ben")
    request = (
        await db_session.execute(
            select(ConfirmationRequest).where(ConfirmationRequest.registration_id == group[0].id)
        )
    ).scalar_one()
    request.email_status, request.confirmation_time = CONFIRMED, NOW - DAY
    await db_session.commit()

    response = await answer(group, choice)

    assert (response.status_code, response.json()["state"]) == (200, "confirmed")
    assert await saved(group) == [(ACCEPTED, None, CONFIRMED, NOW - DAY), answered]


@pytest.mark.parametrize(("choice", "times"), [("confirm", (None, NOW)), ("decline", (NOW, NOW))])
async def test_answers_update_the_rows_they_change(
    db_session, make_cleanup, join, answer, choice, times
):
    await answer(await join(await make_cleanup()), choice)

    [updated] = await db_session.execute(
        select(Registration.updated_at, ConfirmationRequest.updated_at).join(
            ConfirmationRequest, col(ConfirmationRequest.registration_id) == col(Registration.id)
        )
    )
    assert tuple(updated) == times


@pytest.mark.parametrize("choice", ["confirm", "decline"])
async def test_the_same_answer_twice_is_200(make_cleanup, join, answer, saved, clock, choice):
    group = await join(await make_cleanup(), "Ana", "Ben")
    first = await answer(group, choice)
    after_first = await saved(group)
    clock.now = DEADLINE + HOUR

    second = await answer(group, choice)

    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json() == first.json()
    assert await saved(group) == after_first


@pytest.mark.parametrize(
    ("first", "second", "detail"),
    [
        ("confirm", "decline", "To give up your spot, cancel your registration"),
        ("decline", "confirm", "You already gave up this spot"),
    ],
)
async def test_the_other_answer_is_409(make_cleanup, join, answer, saved, first, second, detail):
    group = await join(await make_cleanup(), "Ana", "Ben")
    await answer(group, first)
    after_first = await saved(group)

    response = await answer(group, second)

    assert (response.status_code, response.json()["detail"]) == (409, detail)
    assert await saved(group) == after_first


@pytest.mark.parametrize("choice", ["confirm", "decline"])
async def test_deadline(make_cleanup, join, answer, saved, clock, choice):
    event = await make_cleanup()
    in_time, late = await join(event, "Ana"), await join(event, "Ben")

    clock.now = DEADLINE - SECOND
    assert (await answer(in_time, choice)).status_code == 200

    for now in (DEADLINE, DEADLINE + SECOND):
        clock.now = now
        assert (await answer(late, choice)).status_code == 409
    assert await saved(late) == [STILL_ASKED]


@pytest.mark.parametrize("choice", ["confirm", "decline"])
async def test_no_answers_once_it_is_closed(make_cleanup, join, answer, saved, choice):
    started = await join(await make_cleanup(NOW), deadline=None)
    cancelled = await join(await make_cleanup(event_status="cancelled"))

    for group in (started, cancelled):
        assert (await answer(group, choice)).status_code == 409
        assert await saved(group) == [STILL_ASKED]


async def test_no_deadline_yet(make_cleanup, join, answer, saved):
    group = await join(
        await make_cleanup(), asked=ConfirmationRequestStatusEnum.PENDING, deadline=None
    )

    assert (await answer(group, "confirm")).status_code == 200

    assert await saved(group) == [(ACCEPTED, None, CONFIRMED, NOW)]


@pytest.mark.parametrize(
    ("choice", "answered"),
    [
        ("confirm", (ACCEPTED, None, CONFIRMED, NOW)),
        ("decline", (CANCELLED, NOW, DECLINED, None)),
    ],
)
async def test_link_after_one_member_is_gone(
    db_session, make_cleanup, join, look, answer, saved, choice, answered
):
    """The parent cancelled, and staff deleted Ben's registration."""
    group = await join(await make_cleanup(), "Ana", "Ben", "Cy")
    parent, ben, cy = group
    parent.status, parent.cancelled_at = CANCELLED, NOW - DAY
    await db_session.commit()
    assert await RegistrationService(LOGGER).delete_registration(db_session, ben.id)

    page = await look(group)
    response = await answer(group, choice)

    assert (page["state"], page["first_names"]) == ("needs_confirmation", ["Cy"])
    assert response.status_code == 200
    assert await saved([parent, cy]) == [(CANCELLED, NOW - DAY, SENT, None), answered]


async def test_after_confirming_they_get_the_usual_email(
    db_session, make_cleanup, join, answer, fake_storage
):
    emails = LoggingEmailService(LOGGER)
    service = NotificationService(LOGGER, emails, fake_storage)
    event = await make_cleanup()
    promoted = await join(event, "Ana", emailed_status=ShownStatusEnum.WAITLISTED)
    already_in = await join(event, "Ben", emailed_status=ShownStatusEnum.ACCEPTED)
    assert await service.send_due_emails(db_session, NOW) == 0

    for group in (promoted, already_in):
        assert (await answer(group, "confirm")).status_code == 200
    await service.send_due_emails(db_session, NOW)

    assert [email["subject"] for email in emails.sent] == ["You got a spot at River Cleanup"]


@pytest.mark.parametrize("confirmation_time", [None, NOW])
@pytest.mark.parametrize("email_status", list(ConfirmationRequestStatusEnum))
async def test_unanswered_matches_the_shown_status(
    db_session, make_cleanup, join, email_status, confirmation_time
):
    event = await make_cleanup()
    [registration] = await join(event, asked=None)
    request = ConfirmationRequest(
        registration_id=registration.id,
        email_status=email_status,
        confirmation_time=confirmation_time,
    )
    db_session.add(request)
    await db_session.flush()

    found = (await db_session.execute(select(ConfirmationRequest.id).where(unanswered()))).all()

    status = shown_status(registration, event, request)
    assert bool(found) == (status == ShownStatusEnum.NEEDS_CONFIRMATION)
