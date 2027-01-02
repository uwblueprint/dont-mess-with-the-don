import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import col, select

from app import models
from app.config import settings
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import (
    ConfirmationRequestStatusEnum,
    RegistrationStatusEnum,
    ShownStatusEnum,
)
from app.models.event import Event
from app.models.registration import Registration
from app.models.strike import Strike
from app.models.user import User
from app.routers import confirmation_routes
from app.services.implementations import notification_service as notification_module
from app.services.implementations import registration_service as registration_module
from app.services.implementations.confirmation_service import ConfirmationService
from app.services.implementations.logging_email_service import LoggingEmailService
from app.services.implementations.notification_service import NotificationService
from app.services.implementations.waitlist_service import WaitlistService
from app.services.interfaces.email_service import EmailSendError
from app.services.jobs import email_jobs

START = datetime(2027, 3, 15, 10)
SECOND = timedelta(seconds=1)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
NOW = START - 3 * DAY  # when people with strikes are asked
DEADLINE = datetime(2027, 3, 14, 10)
LOGGER = logging.getLogger("test_asking_to_confirm")

DRAWN_LOTTERY = {
    "registration_type": "lottery",
    "registration_closes_at": NOW - DAY,
    "lottery_drawn_at": NOW - HOUR,
}
ASKED = ("accepted", "pending", None)
NOT_ASKED = ("accepted", None, None)


class FakeEmails(LoggingEmailService):
    """Keeps every email. `on_send` runs during each one, and can change things or raise."""

    def __init__(self) -> None:
        super().__init__(LOGGER)
        self.tried: list[str | None] = []
        self.on_send = None

    async def send_email(self, to, subject, html, *, text=None, idempotency_key=None) -> str:
        self.tried.append(idempotency_key)
        if self.on_send:
            await self.on_send(len(self.tried))
        return await super().send_email(
            to, subject, html, text=text, idempotency_key=idempotency_key
        )


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """The time people answer and cancel at: when the job last ran."""
    clock = SimpleNamespace(now=NOW)
    for module in (confirmation_routes, registration_module):
        monkeypatch.setattr(module, "toronto_now", lambda: clock.now)
    monkeypatch.setattr(notification_module, "PAUSE_BETWEEN_SENDS", 0)
    return clock


@pytest.fixture
def emails():
    return FakeEmails()


@pytest.fixture
def run(monkeypatch, db_session, clock, emails, fake_storage):
    """One run of the job at `now`. Returns the emails it sent."""
    monkeypatch.setattr(
        models,
        "async_session_maker_instance",
        async_sessionmaker(db_session.bind, expire_on_commit=False),
    )
    service = NotificationService(LOGGER, emails, fake_storage)
    monkeypatch.setattr(email_jobs, "get_notification_service", lambda: service)

    async def _run(now: datetime = NOW) -> list[dict]:
        clock.now = now
        await db_session.commit()
        before = len(emails.sent)
        count = await email_jobs.send_due_emails(now)
        sent = emails.sent[before:]
        assert count == len(sent)
        return sent

    return _run


@pytest.fixture
def ask(db_session):
    """The asking step of the job, on its own"""
    new_session = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def _ask(now: datetime = NOW) -> None:
        await db_session.commit()
        async with new_session() as session:
            await ConfirmationService(LOGGER).ask_people_with_strikes(session, now)

    return _ask


@pytest.fixture
def release(db_session):
    """The releasing step of the job, on its own. Returns how many spots it freed."""
    new_session = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def _release(now: datetime) -> int:
        await db_session.commit()
        async with new_session() as session:
            return await ConfirmationService(LOGGER).release_unconfirmed(session, now)

    return _release


@pytest.fixture
def make_cleanup(make_event):
    async def _make(start: datetime = START, **fields) -> Event:
        return await make_event(start, **{"name": "River Cleanup", **fields})

    return _make


@pytest.fixture
def add_requests(db_session):
    async def _add(
        group: list[Registration], email_status: str = "sent", deadline: datetime | None = DEADLINE
    ) -> list[Registration]:
        db_session.add_all(
            ConfirmationRequest(
                registration_id=registration.id,
                email_status=ConfirmationRequestStatusEnum(email_status),
                confirmation_time=NOW - DAY if email_status == "confirmed" else None,
                deadline=deadline,
            )
            for registration in group
            if registration.id is not None
        )
        await db_session.flush()
        return group

    return _add


@pytest.fixture
def join(make_user, make_registration, make_strike):
    """Signs up a parent and their children as one group. The parent has `strikes` strikes."""

    async def _join(
        event: Event,
        *first_names: str,
        status: str = "accepted",
        strikes: int = 0,
        told: str | None = None,
        **parent_fields,
    ) -> list[Registration]:
        parent: User | None = None
        group_id = uuid4()
        group = []
        for first_name in first_names or ("Ana",):
            if parent is None:
                person = parent = await make_user(first_name=first_name, **parent_fields)
            else:
                person = await make_user(
                    first_name=first_name,
                    email=None,
                    profile_type="child",
                    guardian_id=parent.id,
                )
            group.append(
                await make_registration(
                    person,
                    event,
                    RegistrationStatusEnum(status),
                    group_id=group_id,
                    emailed_status=told and ShownStatusEnum(told),
                )
            )
        for _ in range(strikes):
            await make_strike(parent, START + 30 * DAY, emailed_active=True)
        return group

    return _join


@pytest.fixture
def saved(db_session):
    """(status, the request's email_status and deadline) of each person, in order"""

    async def _saved(group: list[Registration]) -> list[tuple]:
        result = await db_session.execute(
            select(
                Registration.status, ConfirmationRequest.email_status, ConfirmationRequest.deadline
            )
            .outerjoin(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .where(col(Registration.id).in_([registration.id for registration in group]))
            .order_by(col(Registration.id))
        )
        return [
            (status.value, asked and asked.value, deadline) for status, asked, deadline in result
        ]

    return _saved


@pytest.fixture
def check_in(db_session):
    """The row that a QR code check-in and staff both save"""

    async def _check_in(
        registration: Registration,
        event: Event | None = None,
        attended_at: datetime | None = START - 14 * MINUTE,
    ) -> None:
        db_session.add(
            Attendance(
                user_id=registration.user_id,
                event_instance_id=event.id if event else registration.event_instance_id,
                attended_at=attended_at,
            )
        )
        await db_session.flush()

    return _check_in


@pytest.fixture
def strike_count(db_session):
    async def _count() -> int:
        return len((await db_session.execute(select(Strike.id))).all())

    return _count


def subjects(sent: list[dict]) -> list[str]:
    return [email["subject"] for email in sent]


# --- Asking people with strikes ---


async def test_asked_72_hours_before(make_cleanup, join, ask, saved):
    family = await join(await make_cleanup(), "Ana", "Ben", "Cy", strikes=2)

    await ask(NOW - SECOND)
    assert await saved(family) == [NOT_ASKED] * 3

    await ask(NOW)
    assert await saved(family) == [ASKED] * 3


@pytest.mark.parametrize(
    ("active", "others", "asked"),
    [
        (1, [], False),
        (2, [], True),
        (3, [], True),
        (1, [{"expires_at": START, "revoked_at": NOW}], False),
        (1, [{"expires_at": NOW}], False),
    ],
    ids=["one", "two", "three", "one was revoked", "one has expired"],
)
async def test_who_is_asked(
    db_session, make_cleanup, join, make_strike, ask, saved, active, others, asked
):
    [registration] = group = await join(await make_cleanup(), strikes=active)
    person = await db_session.get_one(User, registration.user_id)
    for strike in others:
        await make_strike(person, **strike)

    await ask()

    assert await saved(group) == [ASKED if asked else NOT_ASKED]


async def test_a_child_is_asked_for_their_guardians_strikes(
    make_user, make_cleanup, make_registration, make_strike, ask, saved
):
    guardian = await make_user()
    child = await make_user(email=None, profile_type="child", guardian_id=guardian.id)
    for _ in range(2):
        await make_strike(guardian, START)
    registration = await make_registration(child, await make_cleanup())

    await ask()

    assert await saved([registration]) == [ASKED]


async def test_signed_up_inside_72_hours_is_asked(make_cleanup, join, run):
    await join(await make_cleanup(), strikes=2)

    assert subjects(await run(START - 60 * HOUR)) == [
        "You got a spot at River Cleanup. Please confirm it"
    ]
    assert await run(START - 59 * HOUR) == []


async def test_second_strike_inside_72_hours_is_asked(
    db_session, make_cleanup, join, make_strike, run
):
    [registration] = await join(await make_cleanup(), strikes=1, told="accepted")
    assert await run(NOW) == []

    person = await db_session.get_one(User, registration.user_id)
    await make_strike(person, START + DAY, emailed_active=True)

    assert subjects(await run(START - 50 * HOUR)) == ["Please confirm your spot at River Cleanup"]


async def test_nobody_is_asked_twice(client, make_cleanup, join, add_requests, ask, run, saved):
    lottery, event = await make_cleanup(**DRAWN_LOTTERY), await make_cleanup()
    winner = await add_requests(await join(lottery, strikes=2), "confirmed")
    added_by_staff = await join(event, strikes=2, status="waitlist")
    asked_before = await add_requests(await join(event, strikes=2))
    response = await client.patch(
        f"/registrations/{added_by_staff[0].id}", json={"status": "accepted"}
    )
    assert response.status_code == 200, response.text
    before = [await saved(group) for group in (winner, added_by_staff, asked_before)]

    await ask()

    assert [await saved(group) for group in (winner, added_by_staff, asked_before)] == before
    assert not any("confirm" in subject for subject in subjects(await run()))


async def test_they_stay_asked_when_a_strike_is_removed(
    db_session, make_cleanup, join, ask, run, saved
):
    group = await join(await make_cleanup(), strikes=2)
    await ask()
    strikes = (await db_session.execute(select(Strike))).scalars().all()
    strikes[0].revoked_at = NOW

    await run(NOW + HOUR)

    assert await saved(group) == [("accepted", "sent", DEADLINE)]


async def test_no_email_address_counts_as_confirmed(make_cleanup, join, run, db_session, saved):
    group = await join(await make_cleanup(), "Ana", "Ben", strikes=2, email=None)

    assert await run() == []

    assert await saved(group) == [("accepted", "confirmed", None)] * 2
    times = await db_session.execute(select(ConfirmationRequest.confirmation_time))
    assert list(times.scalars()) == [NOW] * 2


@pytest.mark.parametrize(
    ("event_fields", "status"),
    [
        ({}, "waitlist"),
        ({}, "cancelled"),
        ({"event_status": "cancelled"}, "accepted"),
        ({"event_status": "draft"}, "accepted"),
        ({"start": NOW}, "accepted"),
    ],
)
async def test_not_asked(make_cleanup, join, ask, saved, event_fields, status):
    # Nobody gets the waiting person's spot
    event = await make_cleanup(**{"max_attendees": 0, **event_fields})
    group = await join(event, strikes=2, status=status)

    await ask()

    assert await saved(group) == [(status, None, None)]


@pytest.mark.parametrize("arrived", [1, 2], ids=["one of them", "both"])
async def test_nobody_at_the_event_is_asked(make_cleanup, join, check_in, ask, saved, arrived):
    """They signed up at the door, so there was nothing to confirm when they checked in."""
    family = await join(await make_cleanup(), "Ana", "Ben", strikes=2)
    for registration in family[:arrived]:
        await check_in(registration)

    await ask(START - 10 * MINUTE)

    assert await saved(family) == [NOT_ASKED] * 2


async def test_asked_when_only_others_are_at_the_event(make_cleanup, join, check_in, ask, saved):
    event = await make_cleanup()
    earlier_event = await make_cleanup(START - DAY)
    group, others = await join(event, strikes=2), await join(event, strikes=2)
    await check_in(others[0])
    await check_in(group[0], earlier_event)
    await check_in(group[0], attended_at=None)

    await ask(START - 10 * MINUTE)

    assert await saved(group) == [ASKED]
    assert await saved(others) == [NOT_ASKED]


# --- Releasing ---


async def test_released_at_the_deadline(
    db_session, make_cleanup, join, add_requests, release, saved, strike_count
):
    event = await make_cleanup(max_attendees=1)
    group = await add_requests(await join(event, strikes=2))
    waiting = await join(event, status="waitlist")

    assert await release(DEADLINE - SECOND) == 0
    assert await saved(group) == [("accepted", "sent", DEADLINE)]

    assert await release(DEADLINE) == 1
    assert await saved(group) == [("cancelled", "released", DEADLINE)]
    assert await saved(waiting) == [("accepted", "pending", None)]
    await db_session.refresh(group[0])
    assert (group[0].cancelled_at, group[0].is_late_cancellation) == (DEADLINE, False)
    assert await strike_count() == 2
    assert await release(DEADLINE) == 0


async def test_a_missed_deadline_frees_every_spot(make_cleanup, join, add_requests, release, saved):
    event = await make_cleanup(max_attendees=3)
    family = await add_requests(await join(event, "Ana", "Ben", "Cy"))
    waiting = await join(event, "Dee", "Eli", "Fay", status="waitlist")

    assert await release(DEADLINE) == 3

    assert await saved(family) == [("cancelled", "released", DEADLINE)] * 3
    assert await saved(waiting) == [("accepted", "pending", None)] * 3


async def test_spots_released_together_fit_a_family(
    make_cleanup, join, add_requests, release, saved
):
    event = await make_cleanup(max_attendees=3)
    for hours in range(3):
        await add_requests(await join(event), deadline=DEADLINE - hours * HOUR)
    family = await join(event, "Dee", "Eli", "Fay", status="waitlist")
    alone = await join(event, status="waitlist")

    assert await release(DEADLINE) == 3

    assert [status for status, *_ in await saved(family)] == ["accepted"] * 3
    assert [status for status, *_ in await saved(alone)] == ["waitlist"]


@pytest.mark.parametrize(
    ("event_fields", "email_status", "deadline"),
    [
        ({}, "confirmed", DEADLINE),
        ({}, "pending", None),
        ({}, "pending", DEADLINE),
        ({}, "sent", None),
        ({"event_status": "cancelled"}, "sent", DEADLINE),
        ({"event_status": "completed"}, "sent", DEADLINE),
        ({"start": DEADLINE + HOUR}, "sent", DEADLINE),
    ],
    ids=[
        "confirmed",
        "not sent",
        "not marked as sent",
        "no deadline",
        "cancelled",
        "over",
        "started",
    ],
)
async def test_never_released(
    make_cleanup, join, add_requests, release, saved, event_fields, email_status, deadline
):
    group = await add_requests(
        await join(await make_cleanup(**event_fields)), email_status, deadline
    )

    assert await release(DEADLINE + HOUR) == 0

    assert await saved(group) == [("accepted", email_status, deadline)]


async def test_confirmed_by_staff_is_never_released(
    db_session, make_cleanup, join, add_requests, release, saved
):
    """Staff can set only the time, which counts as confirmed."""
    group = await add_requests(await join(await make_cleanup()))
    request = (await db_session.execute(select(ConfirmationRequest))).scalar_one()
    request.confirmation_time = NOW

    assert await release(DEADLINE) == 0

    assert await saved(group) == [("accepted", "sent", DEADLINE)]


async def test_nobody_at_the_event_is_released(
    make_cleanup, join, add_requests, check_in, release, saved
):
    """Staff marking someone present doesn't confirm them."""
    event = await make_cleanup(max_attendees=3)
    family = await add_requests(await join(event, "Ana", "Ben"))
    late = await add_requests(await join(event))
    waiting = await join(event, "Dee", "Eli", status="waitlist")
    await check_in(family[1])

    assert await release(DEADLINE) == 1

    assert await saved(family) == [("accepted", "sent", DEADLINE)] * 2
    assert await saved(late) == [("cancelled", "released", DEADLINE)]
    assert await saved(waiting) == [("waitlist", None, None)] * 2


async def test_released_spot_in_a_drawn_lottery(make_cleanup, join, add_requests, run, saved):
    event = await make_cleanup(**DRAWN_LOTTERY, max_attendees=1)
    await add_requests(await join(event, email="late@example.com", told="pending"))
    waiting = await join(event, status="waitlist", email="next@example.com", told="waitlisted")

    sent = await run(DEADLINE)

    assert [(email["to"], email["subject"]) for email in sent] == [
        (["next@example.com"], "You got a spot at River Cleanup. Please confirm it"),
        (["late@example.com"], "You lost your spot at River Cleanup"),
    ]
    assert await saved(waiting) == [("accepted", "sent", DEADLINE + 12 * HOUR)]


@pytest.mark.parametrize("step", ["ask", "release"])
async def test_one_failing_event_does_not_stop_the_others(
    monkeypatch, caplog, make_cleanup, join, add_requests, ask, release, saved, step
):
    events = [await make_cleanup(START + hours * HOUR) for hours in (-1, 0)]
    broken, fine = [await join(event, strikes=2) for event in events]
    method = {"ask": "ask_to_confirm", "release": "fill_spots"}[step]
    real = getattr(WaitlistService, method)

    async def fail_for_one(self, session, group_or_event, now):
        about = group_or_event[0].event_instance_id if step == "ask" else group_or_event.id
        await real(self, session, group_or_event, now)
        if about == events[0].id:
            raise RuntimeError("Something broke")

    monkeypatch.setattr(WaitlistService, method, fail_for_one)

    if step == "ask":
        await ask()
        assert (await saved(broken), await saved(fine)) == ([NOT_ASKED], [ASKED])
    else:
        await add_requests(broken + fine)
        assert await release(DEADLINE) == 1
        assert await saved(broken) == [("accepted", "sent", DEADLINE)]
        assert await saved(fine) == [("cancelled", "released", DEADLINE)]
    [error] = [record.message for record in caplog.records if record.levelname == "ERROR"]
    assert str(events[0].id) in error
    assert "Something broke" in error


# --- The confirm email ---


@pytest.mark.parametrize(
    ("told", "subject", "opening"),
    [
        (
            "accepted",
            "Please confirm your spot at River Cleanup",
            "River Cleanup is coming up. People with 2 or more active strikes need to confirm "
            "their spot before each event.",
        ),
        (
            "waitlisted",
            "You got a spot at River Cleanup. Please confirm it",
            "Good news, you got a spot! Please tell us if you're coming.",
        ),
        (
            None,
            "You got a spot at River Cleanup. Please confirm it",
            "Good news, you got a spot! Please tell us if you're coming.",
        ),
    ],
)
async def test_confirm_email(
    monkeypatch, make_cleanup, join, add_requests, run, saved, told, subject, opening
):
    monkeypatch.setattr(settings, "frontend_url", "https://dmwtd.test/")
    event = await make_cleanup(notification_body="Bring boots")
    group = await add_requests(
        await join(event, "Ana", "Ben", told=told, email="ana@example.com"), "pending", None
    )

    [email] = await run()

    link = f"https://dmwtd.test/confirm/{group[0].group_id}"
    assert email["to"] == ["ana@example.com"]
    assert email["subject"] == subject
    assert email["idempotency_key"] == f"confirm/{group[0].group_id}/2027-03-14T10:00:00"
    assert email["text"] == "\n\n".join(
        [
            opening,
            "Confirm by Sunday, March 14, 2027, 10:00 AM, or you'll lose the spot.",
            "Event: River Cleanup\n"
            "When: Monday, March 15, 2027, 10:00 AM to 12:00 PM\n"
            "Where: Toronto\n"
            "Who: Ana, Ben",
            "Can't make it? Say so on the same page, and someone else can come. "
            "You won't get a strike.",
            f"Confirm or give up your spot: {link}",
        ]
    )
    assert f'<a href="{link}">Confirm or give up your spot</a>' in email["html"]
    assert await saved(group) == [("accepted", "sent", DEADLINE)] * 2
    assert await run() == []


async def test_family_gets_one_confirm_email(
    client, db_session, make_cleanup, join, add_requests, run, saved
):
    family = await add_requests(
        await join(await make_cleanup(), "Ana", "Ben", "Cy", "Dee"), "pending", None
    )
    cancelled = await client.post(f"/registrations/{family[1].id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    request = await db_session.execute(
        select(ConfirmationRequest).where(ConfirmationRequest.registration_id == family[3].id)
    )
    request.scalar_one().email_status = ConfirmationRequestStatusEnum.CONFIRMED

    [email] = await run()

    assert "Who: Ana, Cy\n" in email["text"]
    asked = ("accepted", "sent", DEADLINE)
    assert await saved(family) == [
        asked,
        ("cancelled", "pending", None),
        asked,
        ("accepted", "confirmed", None),
    ]


@pytest.mark.parametrize("error", [EmailSendError("down", 500), RuntimeError("broken")])
async def test_deadline_is_set_once(make_cleanup, join, add_requests, emails, run, saved, error):
    group = await add_requests(await join(await make_cleanup()), "pending", None)
    texts = []

    async def fail_once(tries: int) -> None:
        if tries == 1:
            raise error

    emails.on_send = fail_once
    real_send = emails.send_email

    async def remember_text(*args, **kwargs):
        texts.append((args, kwargs))
        return await real_send(*args, **kwargs)

    emails.send_email = remember_text

    assert await run() == []
    assert await saved(group) == [("accepted", "pending", DEADLINE)]

    assert len(await run(NOW + HOUR)) == 1
    assert texts[0] == texts[1]
    assert await saved(group) == [("accepted", "sent", DEADLINE)]


async def test_unsent_at_the_deadline_gets_a_new_one(make_cleanup, join, add_requests, run, saved):
    group = await add_requests(await join(await make_cleanup(), "Ana", "Ben"), "pending")

    [email] = await run(DEADLINE)

    # Half of the 24 hours that are left
    assert email["idempotency_key"].endswith("/2027-03-14T22:00:00")
    assert await saved(group) == [("accepted", "sent", DEADLINE + 12 * HOUR)] * 2


@pytest.mark.parametrize(
    ("late", "deadline"),
    [(timedelta(0), NOW + DAY), (SECOND, NOW + SECOND + 2 * DAY)],
    ids=["half left", "less than half left"],
)
async def test_held_back_email_gets_a_fair_deadline(
    make_cleanup, join, add_requests, run, saved, late, deadline
):
    """Ten days before the event, a fresh reply time is 48 hours"""
    event = await make_cleanup(NOW + 10 * DAY)
    group = await add_requests(await join(event), "pending", NOW + DAY)

    assert len(await run(NOW + late)) == 1

    assert await saved(group) == [("accepted", "sent", deadline)]


@pytest.mark.parametrize(("answer", "after"), [("confirm", "confirmed"), ("decline", "declined")])
async def test_answered_while_sending(
    client, make_cleanup, join, add_requests, emails, run, saved, answer, after
):
    group = await add_requests(await join(await make_cleanup(), "Ana", "Ben"), "pending", None)
    link = f"/confirmations/{group[0].group_id}"

    async def answer_during_the_first(tries: int) -> None:
        if tries == 1:
            assert (await client.post(f"{link}/{answer}")).status_code == 200

    emails.on_send = answer_during_the_first
    await run()

    status = "accepted" if answer == "confirm" else "cancelled"
    assert await saved(group) == [(status, after, DEADLINE)] * 2
    assert (await client.get(link)).json()["state"] == after


async def test_answered_before_their_turn_gets_no_confirm_email(
    client, make_cleanup, join, add_requests, emails, run
):
    event = await make_cleanup()
    await add_requests(await join(event, "Ana"), "pending", None)
    second = await add_requests(await join(event, "Ben"), "pending", None)

    async def answer_during_the_first(tries: int) -> None:
        if tries == 1:
            response = await client.post(f"/confirmations/{second[0].group_id}/confirm")
            assert response.status_code == 200

    emails.on_send = answer_during_the_first

    [email] = await run()

    assert "Who: Ana\n" in email["text"]


async def test_a_newer_deadline_is_not_marked_as_sent(
    db_session, make_cleanup, join, add_requests, emails, run, saved
):
    """Another run can set a later deadline while this one is stuck sending the old one."""
    group = await add_requests(await join(await make_cleanup()), "pending", None)

    async def newer_deadline(_: int) -> None:
        request = (await db_session.execute(select(ConfirmationRequest))).scalar_one()
        request.deadline = DEADLINE + HOUR
        await db_session.commit()

    emails.on_send = newer_deadline
    await run()

    assert await saved(group) == [("accepted", "pending", DEADLINE + HOUR)]


async def test_an_address_removed_after_asking(
    db_session, make_cleanup, join, add_requests, run, saved
):
    group = await add_requests(await join(await make_cleanup()), "pending", None)
    (await db_session.get_one(User, group[0].user_id)).email = None

    assert await run() == []
    assert await run(START - HOUR) == []

    assert await saved(group) == [ASKED]


async def test_confirm_emails_go_first(make_cleanup, join, add_requests, emails, run):
    soon, later = await make_cleanup(), await make_cleanup(START + 5 * DAY, max_attendees=1)
    await join(soon)
    await add_requests(await join(soon), deadline=NOW)
    await add_requests(await join(later), "pending", None)

    async def one_email(tries: int) -> None:
        if tries == 2:
            raise EmailSendError("limit", 429)

    emails.on_send = one_email

    assert subjects(await run()) == ["You got a spot at River Cleanup. Please confirm it"]
    emails.on_send = None
    assert subjects(await run()) == [
        "You lost your spot at River Cleanup",
        "You're in: River Cleanup",
    ]


# --- The released email ---


async def test_released_email(
    client, db_session, monkeypatch, make_cleanup, join, add_requests, run
):
    monkeypatch.setattr(settings, "frontend_url", "https://dmwtd.test")
    event = await make_cleanup()
    family = await add_requests(
        await join(event, "Ana", "Ben", "Cy", email="ana@example.com", told="waitlisted")
    )
    await add_requests(await join(event, "Dee", told="waitlisted"), "declined")
    for group in (
        [family[1]],
        await add_requests(await join(event, "Eli", told="waitlisted")),
    ):
        response = await client.post(f"/registrations/{group[0].id}/cancel")
        assert response.status_code == 200, response.text
    for registration in (await db_session.execute(select(Registration))).scalars():
        await db_session.refresh(registration)
        if registration.user_id not in {member.user_id for member in family}:
            registration.status = RegistrationStatusEnum.CANCELLED

    [email] = await run(DEADLINE)

    assert email["to"] == ["ana@example.com"]
    assert email["subject"] == "You lost your spot at River Cleanup"
    assert email["idempotency_key"] == f"registration/{family[0].group_id}/released"
    assert email["text"] == "\n\n".join(
        [
            "You didn't confirm your spot in time, so it's no longer yours. "
            "You didn't get a strike for this.",
            "Event: River Cleanup\n"
            "When: Monday, March 15, 2027, 10:00 AM to 12:00 PM\n"
            "Where: Toronto\n"
            "Who: Ana, Cy",
            "Still want to come? Check if you can sign up again.",
            f"See the event: https://dmwtd.test/events/{event.id}",
        ]
    )
    told = await db_session.execute(
        select(Registration.emailed_status)
        .where(Registration.group_id == family[0].group_id)
        .order_by(col(Registration.id))
    )
    assert [status.value for status in told.scalars()] == ["cancelled", "waitlisted", "cancelled"]
    assert await run(DEADLINE) == []


@pytest.mark.parametrize("error", [EmailSendError("down", 500), RuntimeError("broken")])
async def test_released_email_is_tried_again(make_cleanup, join, add_requests, emails, run, error):
    group = await add_requests(await join(await make_cleanup()))

    async def fail_once(tries: int) -> None:
        if tries == 1:
            raise error

    emails.on_send = fail_once

    assert await run(DEADLINE) == []
    assert subjects(await run(DEADLINE + HOUR)) == ["You lost your spot at River Cleanup"]
    assert emails.tried == [f"registration/{group[0].group_id}/released"] * 2


async def test_released_without_an_address_or_after_the_start(
    db_session, make_cleanup, join, add_requests, release, emails, run
):
    event = await make_cleanup()
    with_address = await add_requests(await join(event))
    no_address = await add_requests(await join(event))
    assert await release(DEADLINE) == 2
    (await db_session.get_one(User, no_address[0].user_id)).email = None

    assert await run(START) == []
    assert len(await run(START - SECOND)) == 1
    assert emails.tried == [f"registration/{with_address[0].group_id}/released"]


async def test_names_are_escaped_in_the_new_emails(make_cleanup, join, add_requests, run):
    script = '<script>"hi" & bye</script>'
    escaped = "&lt;script&gt;&quot;hi&quot; &amp; bye&lt;/script&gt;"
    event = await make_cleanup(name=f"River\r\nCleanup {script}", location=script)
    await add_requests(await join(event, script, told="accepted"), "pending", None)
    await add_requests(await join(event, script))

    confirm, released = await run(DEADLINE)

    assert confirm["subject"] == f"Please confirm your spot at River Cleanup {script}"
    assert released["subject"] == f"You lost your spot at River Cleanup {script}"
    for email, count in ((confirm, 4), (released, 3)):
        assert "<script>" not in email["html"]
        assert email["html"].count(escaped) == email["text"].count(script) == count
