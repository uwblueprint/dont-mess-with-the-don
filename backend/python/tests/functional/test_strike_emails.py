import logging
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import col, select

from app.models.enum import RegistrationStatusEnum, StrikeReasonEnum
from app.models.event import Event
from app.models.registration import Registration
from app.models.strike import Strike
from app.models.user import User
from app.services.implementations import notification_service as notification_module
from app.services.implementations import strike_service as strike_module
from app.services.implementations.logging_email_service import LoggingEmailService
from app.services.implementations.notification_service import NotificationService
from app.services.interfaces.email_service import EmailSendError

NOW = datetime(2027, 3, 1, 12)
START = datetime(2027, 2, 27, 10)
EXPIRES = datetime(2027, 9, 1, 12)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
LOGGER = logging.getLogger("test_strike_emails")

NO_SHOW = StrikeReasonEnum.NO_SHOW
LATE_CANCELLATION = StrikeReasonEnum.LATE_CANCELLATION

COUNT = "You now have 1 active strike. This one expires on Wednesday, September 1, 2027."
BEFORE_THE_LIMIT = (
    "At 2 active strikes, you'll need to confirm your spot before each event, or you'll lose it."
)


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
    """The time strikes change at: NOW, until a test moves it."""
    clock = SimpleNamespace(now=NOW)
    monkeypatch.setattr(strike_module, "toronto_now", lambda: clock.now)
    monkeypatch.setattr(notification_module, "PAUSE_BETWEEN_SENDS", 0)
    return clock


@pytest.fixture
def emails():
    return FakeEmails()


@pytest.fixture
def run(db_session, clock, emails, fake_storage):
    """Runs the job's work, and returns the emails it sent."""
    service = NotificationService(LOGGER, emails, fake_storage)
    new_session = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def _run() -> list[dict]:
        await db_session.commit()
        before = len(emails.sent)
        async with new_session() as session:
            count = await service.send_due_emails(session, clock.now)
        sent = emails.sent[before:]
        assert count == len(sent)
        return sent

    return _run


@pytest.fixture
def make_cleanup(make_event):
    async def _make(start: datetime = START, **fields) -> Event:
        return await make_event(start, **{"name": "River Cleanup", **fields})

    return _make


@pytest.fixture
def parent(make_user):
    async def _make(**fields) -> User:
        return await make_user(**{"email": "parent@example.com", "first_name": "Ana", **fields})

    return _make


@pytest.fixture
def strike_for(make_user, make_cleanup, make_registration, make_strike):
    """A strike for someone who was registered. It goes to their guardian if they're a child."""

    async def _make(person: User, reason: StrikeReasonEnum = NO_SHOW, **fields) -> Strike:
        cancelled = reason == LATE_CANCELLATION
        registration: Registration = await make_registration(
            person,
            await make_cleanup(),
            RegistrationStatusEnum.CANCELLED if cancelled else RegistrationStatusEnum.ACCEPTED,
        )
        guardian = SimpleNamespace(id=person.guardian_id or person.id)
        return await make_strike(
            guardian,
            registration=registration,
            reason=reason,
            **{"expires_at": EXPIRES, "created_at": NOW, **fields},
        )

    return _make


@pytest.fixture
def give_by_hand(client, db_session):
    async def _give(user: User, note: str = "Left early", event: Event | None = None) -> dict:
        await db_session.commit()
        response = await client.post(
            "/strikes",
            json={"user_id": user.id, "note": note, "event_id": str(event.id) if event else None},
        )
        assert response.status_code == 201, response.text
        return response.json()

    return _give


@pytest.fixture
def revoke(client, db_session):
    async def _revoke(strike_id) -> None:
        await db_session.commit()
        response = await client.post(f"/strikes/{strike_id}/revoke", json={"reason": "Secret"})
        assert response.status_code == 200, response.text

    return _revoke


@pytest.fixture
def check_in(client, db_session):
    """Staff record that someone with a no-show strike was there. Returns the attendance id."""

    async def _check_in(person: User, strike: Strike) -> int:
        await db_session.commit()
        response = await client.post(
            "/attendance/",
            json={
                "user_id": person.id,
                "event_instance_id": str(strike.event_id),
                "attended_at": START.isoformat(),
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return _check_in


@pytest.fixture
def undo_check_in(client):
    async def _undo(attendance_id: int) -> None:
        response = await client.delete(f"/attendance/{attendance_id}")
        assert response.status_code == 204, response.text

    return _undo


@pytest.fixture
def emailed_active(db_session):
    """What each strike's last email said, oldest strike first"""

    async def _emailed() -> list[bool | None]:
        result = await db_session.execute(
            select(Strike.emailed_active).order_by(col(Strike.created_at))
        )
        return list(result.scalars())

    return _emailed


def paragraphs(email: dict) -> list[str]:
    return email["text"].split("\n\n")


# --- What the emails say ---


@pytest.mark.parametrize(
    ("reason", "child_name", "opening"),
    [
        (
            NO_SHOW,
            None,
            "You had a spot at River Cleanup on Saturday, February 27, 2027 "
            "but weren't checked in.",
        ),
        (
            NO_SHOW,
            "Ben",
            "Ben had a spot at River Cleanup on Saturday, February 27, 2027 but wasn't checked in.",
        ),
        (
            NO_SHOW,
            "",
            "Your child had a spot at River Cleanup on Saturday, February 27, 2027 "
            "but wasn't checked in.",
        ),
        (
            LATE_CANCELLATION,
            None,
            "This strike is because your spot at River Cleanup on Saturday, February 27, 2027 "
            "was cancelled too close to the start.",
        ),
        (
            LATE_CANCELLATION,
            "Ben",
            "This strike is because Ben's spot at River Cleanup on Saturday, February 27, 2027 "
            "was cancelled too close to the start.",
        ),
        (
            LATE_CANCELLATION,
            "",
            "This strike is because your child's spot at River Cleanup on Saturday, "
            "February 27, 2027 was cancelled too close to the start.",
        ),
    ],
)
async def test_given_email(
    make_user, parent, strike_for, run, emailed_active, reason, child_name, opening
):
    person = account_holder = await parent()
    if child_name is not None:
        person = await make_user(
            email=None,
            profile_type="child",
            guardian_id=account_holder.id,
            first_name=child_name or None,
        )
    strike = await strike_for(person, reason)

    [email] = await run()

    assert email["to"] == ["parent@example.com"]
    assert email["subject"] == "You got a strike for River Cleanup"
    assert email["idempotency_key"] == f"strike/{strike.id}/given/2027-03-01T12:00:00"
    assert paragraphs(email) == [opening, COUNT, BEFORE_THE_LIMIT]
    assert await emailed_active() == [True]
    assert await run() == []


async def test_given_by_hand(make_user, make_cleanup, parent, give_by_hand, run):
    account_holder = await parent()
    child = await make_user(email=None, profile_type="child", guardian_id=account_holder.id)
    await give_by_hand(child, "Left early.\nTwice.", await make_cleanup())

    [email] = await run()

    assert (email["to"], email["subject"]) == (
        ["parent@example.com"],
        "You got a strike for River Cleanup",
    )
    assert paragraphs(email) == [
        "Our staff gave you a strike for River Cleanup on Saturday, February 27, 2027.",
        "Note from staff: Left early.\nTwice.",
        COUNT,
        BEFORE_THE_LIMIT,
    ]
    assert await run() == []


async def test_given_by_hand_without_an_event(parent, give_by_hand, revoke, run):
    strike = await give_by_hand(await parent())

    [given] = await run()
    await revoke(strike["id"])
    [removed] = await run()

    assert given["subject"] == "You got a strike"
    assert paragraphs(given)[:2] == ["Our staff gave you a strike.", "Note from staff: Left early"]
    assert removed["subject"] == "Your strike was removed"
    assert paragraphs(removed) == [
        "Your strike from Monday, March 1, 2027 was removed, so it no longer counts.",
        "You have no active strikes left.",
    ]


async def test_what_happens_at_two(make_user, make_strike, parent, strike_for, run):
    account_holder = await parent()
    await make_strike(account_holder, EXPIRES, revoked_at=NOW)
    await make_strike(account_holder, NOW)
    await make_strike(await make_user(), EXPIRES, emailed_active=True)
    await strike_for(account_holder)

    [first] = await run()
    await strike_for(account_holder, created_at=NOW + HOUR)
    [second] = await run()

    assert paragraphs(first)[1:] == [COUNT, BEFORE_THE_LIMIT]
    assert paragraphs(second)[1:] == [
        "You now have 2 active strikes. This one expires on Wednesday, September 1, 2027.",
        "With 2 or more active strikes, you'll need to confirm your spot before each event, "
        "or you'll lose it. We'll email you when it's time.",
    ]


@pytest.mark.parametrize("how", ["an admin", "corrected attendance"])
async def test_removed_email(
    make_user, parent, strike_for, revoke, check_in, clock, run, emailed_active, how
):
    account_holder = await parent()
    ben, unnamed = [
        await make_user(
            email=None, profile_type="child", guardian_id=account_holder.id, first_name=name
        )
        for name in ("Ben", None)
    ]
    people = [account_holder, ben, unnamed]
    strikes = [
        await strike_for(person, created_at=NOW + timedelta(minutes=minute))
        for minute, person in enumerate(people)
    ]
    assert len(await run()) == 3
    sent = []
    for person, strike in zip(people, strikes, strict=True):
        clock.now += HOUR
        if how == "an admin":
            await revoke(strike.id)
        else:
            await check_in(person, strike)
        sent += await run()

    assert [email["to"] for email in sent] == [["parent@example.com"]] * 3
    assert {email["subject"] for email in sent} == {"Your strike for River Cleanup was removed"}
    assert sent[0]["idempotency_key"] == f"strike/{strikes[0].id}/removed/2027-03-01T13:00:00"
    event = "River Cleanup on Saturday, February 27, 2027"
    assert [paragraphs(email) for email in sent] == [
        [
            f"Your strike for {event} was removed, so it no longer counts.",
            "You have 2 active strikes left.",
        ],
        [
            f"Your strike for Ben's spot at {event} was removed, so it no longer counts.",
            "You have 1 active strike left.",
        ],
        [
            f"Your strike for your child's spot at {event} was removed, so it no longer counts.",
            "You have no active strikes left.",
        ],
    ]
    assert await emailed_active() == [False] * 3
    assert await run() == []


async def test_note_is_escaped(parent, make_cleanup, give_by_hand, run):
    script = '<script>"hi" & bye</script>'
    escaped = "&lt;script&gt;&quot;hi&quot; &amp; bye&lt;/script&gt;"
    event = await make_cleanup(name=f"River\r\nCleanup {script}")
    await give_by_hand(await parent(), script, event)

    [email] = await run()

    assert email["subject"] == f"You got a strike for River Cleanup {script}"
    assert "<script>" not in email["html"]
    assert email["html"].count(escaped) == email["text"].count(script) == 2
    assert "<p></p>" not in email["html"]


# --- What is due ---


async def test_given_and_revoked_before_the_run_sends_nothing(
    parent, strike_for, revoke, emails, run, emailed_active
):
    strike = await strike_for(await parent())
    await revoke(strike.id)

    assert await run() == emails.tried == []
    assert await emailed_active() == [None]


async def test_restored_strike_is_emailed_again(
    parent, strike_for, check_in, undo_check_in, clock, run, emailed_active
):
    person = await parent()
    strike = await strike_for(person)
    [given] = await run()
    clock.now = NOW + HOUR
    attendance_id = await check_in(person, strike)
    [removed] = await run()
    clock.now = NOW + 2 * HOUR
    await undo_check_in(attendance_id)

    [again] = await run()

    assert [email["idempotency_key"] for email in (given, removed, again)] == [
        f"strike/{strike.id}/given/2027-03-01T12:00:00",
        f"strike/{strike.id}/removed/2027-03-01T13:00:00",
        f"strike/{strike.id}/given/2027-03-01T14:00:00",
    ]
    assert again["text"] == given["text"]
    assert await emailed_active() == [True]
    assert await run() == []


async def test_restored_before_the_removed_email_sends_nothing(
    parent, strike_for, check_in, undo_check_in, run
):
    person = await parent()
    strike = await strike_for(person)
    assert len(await run()) == 1

    await undo_check_in(await check_in(person, strike))

    assert await run() == []


async def test_expired_strikes_and_people_without_email_are_skipped(
    parent, strike_for, emails, run, emailed_active
):
    account_holder = await parent(email=None)
    await strike_for(account_holder, expires_at=NOW)
    await strike_for(
        account_holder,
        expires_at=NOW,
        created_at=NOW + HOUR,
        revoked_at=NOW - DAY,
        emailed_active=True,
    )
    await strike_for(account_holder, expires_at=NOW + HOUR, created_at=NOW + 2 * HOUR)

    assert await run() == emails.tried == []
    assert await emailed_active() == [None, True, None]

    account_holder.email = "parent@example.com"

    assert [email["to"] for email in await run()] == [["parent@example.com"]]
    assert await emailed_active() == [None, True, True]


async def test_mark_is_not_in_the_api(client, parent, strike_for, run):
    strike = await strike_for(await parent())
    await run()

    [body] = (await client.get("/strikes")).json()

    assert (body["id"], body["updated_at"]) == (str(strike.id), None)
    assert "emailed_active" not in body


# --- Sending safely ---


async def test_revoked_while_sending(parent, strike_for, revoke, emails, run):
    strike = await strike_for(await parent())

    async def on_send(count: int) -> None:
        if count == 1:
            await revoke(strike.id)

    emails.on_send = on_send

    assert [email["subject"] for email in await run()] == ["You got a strike for River Cleanup"]
    assert [email["subject"] for email in await run()] == [
        "Your strike for River Cleanup was removed"
    ]
    assert await run() == []


async def test_revoked_during_the_run_is_noticed(parent, strike_for, revoke, emails, run):
    account_holder = await parent()
    await strike_for(account_holder)
    second = await strike_for(account_holder, created_at=NOW + HOUR)

    async def on_send(count: int) -> None:
        await revoke(second.id)

    emails.on_send = on_send

    assert len(await run()) == len(emails.tried) == 1


async def test_a_slow_run_does_not_overwrite_a_newer_one(
    db_session, parent, strike_for, emails, run, emailed_active
):
    strike = await strike_for(await parent())

    async def on_send(count: int) -> None:
        strike.emailed_active = False
        await db_session.commit()

    emails.on_send = on_send

    await run()

    assert await emailed_active() == [False]


async def test_sending_limit_stops_strikes_too(
    make_user, make_cleanup, make_registration, parent, strike_for, emails, run, emailed_active
):
    account_holder = await parent()
    first = await strike_for(account_holder)
    second = await strike_for(account_holder, created_at=NOW + HOUR)
    registration = await make_registration(await make_user(), await make_cleanup(NOW + 7 * DAY))

    async def on_send(count: int) -> None:
        if count == 2:
            raise EmailSendError("Limit", 429, "daily_quota_exceeded")

    emails.on_send = on_send

    [signed_up] = await run()

    assert signed_up["idempotency_key"] == f"registration/{registration.group_id}/accepted"
    assert len(emails.tried) == 2
    assert await emailed_active() == [None, None]
    assert [email["idempotency_key"] for email in await run()] == [
        f"strike/{first.id}/given/2027-03-01T12:00:00",
        f"strike/{second.id}/given/2027-03-01T13:00:00",
    ]


async def test_one_failure_does_not_stop_the_rest(caplog, parent, strike_for, emails, run):
    account_holder = await parent()
    first = await strike_for(account_holder)
    second = await strike_for(account_holder, created_at=NOW + HOUR)

    async def on_send(count: int) -> None:
        if count == 1:
            raise EmailSendError("Invalid to", 422, "validation_error")

    emails.on_send = on_send

    [email] = await run()

    assert str(second.id) in email["idempotency_key"]
    assert str(first.id) in caplog.text
    assert "Ana" not in caplog.text and "parent@example.com" not in caplog.text
    [retried] = await run()
    assert retried["idempotency_key"] == emails.tried[0]
