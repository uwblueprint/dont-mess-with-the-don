import logging
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import col, select

from app.config import settings
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import RegistrationStatusEnum, ShownStatusEnum
from app.models.event import Event
from app.models.registration import Registration
from app.models.user import User
from app.models.waiver_template import WaiverTemplate
from app.services.implementations import notification_service as notification_module
from app.services.implementations import registration_service as registration_module
from app.services.implementations.logging_email_service import LoggingEmailService
from app.services.implementations.notification_service import NotificationService
from app.services.interfaces.email_service import EmailSendError
from app.utilities.email_texts import EmailText

NOW = datetime(2027, 3, 1, 12)
START = datetime(2027, 3, 13, 10)
SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
LOGGER = logging.getLogger("test_status_emails")

PENDING = ShownStatusEnum.PENDING
WAITLISTED = ShownStatusEnum.WAITLISTED
ACCEPTED = ShownStatusEnum.ACCEPTED
NOT_EMAILED = (None, None)

LOTTERY = {"registration_type": "lottery", "registration_closes_at": START - DAY}
DRAWN_LOTTERY = {**LOTTERY, "lottery_drawn_at": NOW}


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
    monkeypatch.setattr(registration_module, "toronto_now", lambda: NOW)
    monkeypatch.setattr(notification_module, "PAUSE_BETWEEN_SENDS", 0)


@pytest.fixture
def emails():
    return FakeEmails()


@pytest.fixture
def run(db_session, emails, fake_storage):
    """Runs the job's work at `now`, and returns the emails it sent."""
    service = NotificationService(LOGGER, emails, fake_storage)
    new_session = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def _run(now: datetime = NOW) -> list[dict]:
        await db_session.commit()
        before = len(emails.sent)
        async with new_session() as session:
            count = await service.send_due_emails(session, now)
        sent = emails.sent[before:]
        assert count == len(sent)
        return sent

    return _run


@pytest.fixture
def make_cleanup(make_event):
    async def _make(start: datetime = START, **fields) -> Event:
        return await make_event(
            start, start + timedelta(hours=3), **{"name": "River Cleanup", **fields}
        )

    return _make


@pytest.fixture
def join(make_user, make_registration):
    """Signs up a new person, or the people given, as one group."""

    async def _join(
        event: Event, *people: User, status: str = "accepted", **fields
    ) -> list[Registration]:
        group_id = uuid4()
        return [
            await make_registration(
                person, event, RegistrationStatusEnum(status), group_id=group_id, **fields
            )
            for person in people or [await make_user()]
        ]

    return _join


@pytest.fixture
def make_child(make_user):
    async def _make(guardian: User, first_name: str | None = None) -> User:
        return await make_user(
            email=None, profile_type="child", guardian_id=guardian.id, first_name=first_name
        )

    return _make


@pytest.fixture
def ask_to_confirm(db_session):
    async def _ask(*registrations):
        requests = [
            ConfirmationRequest(registration_id=registration.id, email_status="sent")
            for registration in registrations
        ]
        db_session.add_all(requests)
        await db_session.flush()
        return requests

    return _ask


@pytest.fixture
def marks(db_session):
    """(emailed_status, reminder_sent_at) of each registration in a group"""

    async def _marks(group: list[Registration]) -> list[tuple]:
        result = await db_session.execute(
            select(Registration.emailed_status, Registration.reminder_sent_at)
            .where(col(Registration.id).in_([registration.id for registration in group]))
            .order_by(col(Registration.id))
        )
        return [tuple(row) for row in result]

    return _marks


@pytest.fixture
def cancel(client):
    async def _cancel(registration: Registration) -> None:
        response = await client.post(f"/registrations/{registration.id}/cancel")
        assert response.status_code == 200, response.text

    return _cancel


@pytest.fixture
def staff_accept(client):
    async def _accept(registration: Registration) -> None:
        response = await client.patch(
            f"/registrations/{registration.id}", json={"status": "accepted"}
        )
        assert response.status_code == 200, response.text

    return _accept


def subjects(sent: list[dict]) -> list[str]:
    return [email["subject"] for email in sent]


def recipients(sent: list[dict]) -> list[str]:
    return [address for email in sent for address in email["to"]]


# --- What is due ---


@pytest.mark.parametrize(
    ("fields", "status", "last", "now", "key", "subject", "opening"),
    [
        (
            LOTTERY,
            "waitlist",
            None,
            NOW,
            "registration/{}/pending",
            "We got your entry for River Cleanup",
            "Thanks for entering the lottery for River Cleanup. "
            "We'll email you once the spots have been drawn.",
        ),
        (
            {},
            "waitlist",
            None,
            NOW,
            "registration/{}/waitlisted",
            "You're on the waitlist for River Cleanup",
            "There aren't enough open spots at River Cleanup right now. "
            "You're on the waitlist, and we'll email you if a spot opens up.",
        ),
        (
            DRAWN_LOTTERY,
            "waitlist",
            PENDING,
            NOW,
            "registration/{}/waitlisted",
            "You're on the waitlist for River Cleanup",
            "The lottery for River Cleanup has been drawn, and you didn't get a spot this time. "
            "You're on the waitlist, and we'll email you if a spot opens up.",
        ),
        (
            {},
            "accepted",
            None,
            NOW,
            "registration/{}/accepted",
            "You're in: River Cleanup",
            "You're signed up!",
        ),
        (
            DRAWN_LOTTERY,
            "accepted",
            PENDING,
            NOW,
            "registration/{}/accepted",
            "You got a spot at River Cleanup",
            "Good news, you got a spot!",
        ),
        (
            {},
            "accepted",
            WAITLISTED,
            NOW,
            "registration/{}/accepted",
            "You got a spot at River Cleanup",
            "Good news, you got a spot!",
        ),
        (
            {},
            "accepted",
            ACCEPTED,
            START - 2 * DAY,
            "reminder/{}/2027-03-13T10:00:00",
            "Reminder: River Cleanup is coming up",
            "See you soon!",
        ),
    ],
    ids=[
        "lottery entry",
        "waitlist",
        "waitlist after a draw",
        "in",
        "won the lottery",
        "got a spot",
        "reminder",
    ],
)
async def test_each_status_gets_its_email(
    make_user, make_cleanup, join, run, marks, fields, status, last, now, key, subject, opening
):
    event = await make_cleanup(**fields)
    person = await make_user(first_name="Ana")
    group = await join(event, person, status=status, emailed_status=last)

    [email] = await run(now)

    assert email["to"] == [person.email]
    assert email["subject"] == subject
    assert email["idempotency_key"] == key.format(group[0].group_id)
    first, details, *_ = email["text"].split("\n\n")
    assert first == opening
    assert details == (
        "Event: River Cleanup\n"
        "When: Saturday, March 13, 2027, 10:00 AM to 1:00 PM\n"
        "Where: Toronto\n"
        "Who: Ana"
    )
    expected = {"waitlist": PENDING if fields == LOTTERY else WAITLISTED, "accepted": ACCEPTED}
    reminder_sent_at = now if last == ACCEPTED else None
    assert await marks(group) == [(expected[status], reminder_sent_at)]
    assert await run(now) == []


async def test_waiting_then_accepted_before_the_run_is_one_email(make_cleanup, join, run, cancel):
    event = await make_cleanup(max_attendees=1)
    [taken], [waiting] = await join(event), await join(event, status="waitlist")
    await run()
    newcomer = await join(event, status="waitlist")
    await cancel(taken)
    await cancel(waiting)

    [email] = await run()

    assert email["subject"] == "You're in: River Cleanup"
    assert email["idempotency_key"] == f"registration/{newcomer[0].group_id}/accepted"


async def test_cancelled_before_the_run_is_none(db_session, make_cleanup, join, run, cancel, marks):
    accepted = await join(await make_cleanup())
    waiting = await join(await make_cleanup(max_attendees=0), status="waitlist")
    await db_session.commit()
    for [registration] in (accepted, waiting):
        await cancel(registration)

    assert await run() == []
    assert await marks(accepted + waiting) == [NOT_EMAILED] * 2


@pytest.mark.parametrize("how", ["a cancel", "staff"])
async def test_accepted_after_the_waitlist_email_sends_got_a_spot(
    make_user, make_cleanup, join, run, cancel, staff_accept, how
):
    event = await make_cleanup(max_attendees=1 if how == "a cancel" else 2)
    person = await make_user()
    [taken], [waiting] = await join(event), await join(event, person, status="waitlist")
    assert sorted(subjects(await run())) == [
        "You're in: River Cleanup",
        "You're on the waitlist for River Cleanup",
    ]

    if how == "a cancel":
        await cancel(taken)
    else:
        await staff_accept(waiting)

    [email] = await run()
    assert (email["to"], email["subject"]) == ([person.email], "You got a spot at River Cleanup")
    assert await run() == []


@pytest.mark.parametrize("parent_first", [True, False])
async def test_has_to_confirm_is_skipped_until_answered(
    make_user, make_child, make_cleanup, join, run, marks, ask_to_confirm, parent_first
):
    parent = await make_user()
    group = await join(await make_cleanup(), parent, await make_child(parent))
    first, second = await ask_to_confirm(*(group if parent_first else reversed(group)))

    assert await run() == []
    assert await run(START - HOUR) == []
    first.confirmation_time = NOW
    assert await run() == []
    assert await marks(group) == [NOT_EMAILED] * 2

    second.confirmation_time = NOW

    assert subjects(await run()) == ["You're in: River Cleanup"]
    assert await marks(group) == [(ACCEPTED, None)] * 2
    assert await run() == []


async def test_confirming_after_the_first_email_sends_no_second_one(
    make_cleanup, join, run, marks, ask_to_confirm
):
    group = await join(await make_cleanup())
    assert subjects(await run()) == ["You're in: River Cleanup"]
    [request] = await ask_to_confirm(*group)
    request.confirmation_time = NOW

    assert await run(START - 3 * DAY) == []

    assert await marks(group) == [(ACCEPTED, None)]


async def test_reminder_waits_for_an_answer(make_cleanup, join, run, ask_to_confirm):
    group = await join(await make_cleanup(), emailed_status=ACCEPTED)
    [request] = await ask_to_confirm(*group)
    assert await run(START - 47 * HOUR) == []
    request.confirmation_time = NOW

    assert subjects(await run(START - 40 * HOUR)) == ["Reminder: River Cleanup is coming up"]


async def test_family_gets_one_email(
    make_user, make_child, make_cleanup, make_registration, join, run, marks
):
    event = await make_cleanup()
    parent = await make_user(first_name="Ana")
    ben, unnamed, cy, dee = [await make_child(parent, name) for name in ("Ben", None, "Cy", "Dee")]
    family = await join(event, parent, ben, unnamed, cy)
    left = await make_registration(
        dee, event, RegistrationStatusEnum.CANCELLED, group_id=family[0].group_id
    )
    children = await join(event, dee)

    both, only_child = await run()

    assert both["to"] == only_child["to"] == [parent.email]
    assert "\nWho: Ana, Ben, Cy\n" in both["text"]
    assert "\nWho: Dee\n" in only_child["text"]
    assert await marks(family + children) == [(ACCEPTED, None)] * 5
    assert await marks([left]) == [NOT_EMAILED]


async def test_reminder_timing(make_cleanup, join, run, marks):
    group = await join(await make_cleanup(), emailed_status=ACCEPTED)
    due_at = START - 2 * DAY

    assert await run(due_at - SECOND) == []
    assert subjects(await run(due_at)) == ["Reminder: River Cleanup is coming up"]
    assert await run(START - HOUR) == []

    assert await marks(group) == [(ACCEPTED, due_at)]


@pytest.mark.parametrize("last", [None, ACCEPTED])
async def test_an_event_moved_later_gets_a_new_reminder(make_cleanup, join, run, last):
    event = await make_cleanup()
    await join(event, emailed_status=last)
    [first] = await run(START - 2 * DAY)

    event.start_datetime, event.end_datetime = START + DAY, START + DAY + 3 * HOUR

    assert await run(START - DAY - SECOND) == []
    [second] = await run(START - DAY)
    assert second["subject"] == "Reminder: River Cleanup is coming up"
    assert "When: Sunday, March 14, 2027, 10:00 AM" in second["text"]
    # Resend drops an email that reuses a key within 24 hours
    assert second["idempotency_key"] != first["idempotency_key"]
    assert await run(START + 23 * HOUR) == []


@pytest.mark.parametrize("last", [None, WAITLISTED])
@pytest.mark.parametrize("has_confirmed", [False, True])
async def test_a_late_spot_gets_no_reminder(
    make_cleanup, join, run, marks, ask_to_confirm, last, has_confirmed
):
    due_at = START - 2 * DAY
    late = await join(await make_cleanup(), emailed_status=last)
    if has_confirmed:
        [request] = await ask_to_confirm(*late)
        request.confirmation_time = due_at

    assert len(await run(due_at)) == 1
    assert await marks(late) == [(ACCEPTED, due_at)]
    assert await run(START - HOUR) == []


async def test_a_spot_just_before_the_reminder_gets_both(make_cleanup, join, run):
    await join(await make_cleanup())

    assert subjects(await run(START - 2 * DAY - SECOND)) == ["You're in: River Cleanup"]
    assert subjects(await run(START - 2 * DAY)) == ["Reminder: River Cleanup is coming up"]


async def test_waiting_close_to_the_event_gets_no_reminder(make_cleanup, join, run, marks):
    group = await join(await make_cleanup(), status="waitlist")

    assert subjects(await run(START - HOUR)) == ["You're on the waitlist for River Cleanup"]
    assert await marks(group) == [(WAITLISTED, None)]
    assert await run(START - HOUR) == []


DETAILS = """\
Event: River Cleanup
When: Saturday, March 13, 2027, 10:00 AM to 1:00 PM
Where: Toronto"""


@pytest.mark.parametrize(
    ("now", "last", "opening", "closing"),
    [
        (START - 2 * DAY, ACCEPTED, "See you soon!", ""),
        (
            NOW,
            None,
            "You're signed up!",
            "Can't make it? Please cancel as early as you can, so someone else can come.\n\n",
        ),
        (
            NOW,
            WAITLISTED,
            "Good news, you got a spot!",
            "Can't make it? Please cancel as early as you can, so someone else can come.\n\n",
        ),
    ],
    ids=["reminder", "in", "got a spot"],
)
async def test_reminder_contents(db_session, make_cleanup, join, run, now, last, opening, closing):
    template = WaiverTemplate(document_key="waivers/river.pdf")
    db_session.add(template)
    full = await make_cleanup(
        notification_body="Bring gloves.\nPark on Pottery Road.", waiver_template_id=template.id
    )
    bare = await make_cleanup()
    await join(full, emailed_status=last)
    await join(bare, emailed_status=last)

    with_everything, without = await run(now)

    assert with_everything["text"] == (
        f"{opening}\n\n{DETAILS}\n\nBring gloves.\nPark on Pottery Road.\n\n{closing}"
        f"See the event: http://localhost:3000/events/{full.id}\n"
        "Read the waiver: https://public.test/waivers/river.pdf"
    )
    assert "<p>Bring gloves.<br>Park on Pottery Road.</p>" in with_everything["html"]
    assert (
        '<a href="https://public.test/waivers/river.pdf">Read the waiver</a>'
        in with_everything["html"]
    )
    assert without["text"] == (
        f"{opening}\n\n{DETAILS}\n\n{closing}See the event: http://localhost:3000/events/{bare.id}"
    )
    assert "waiver" not in without["html"]
    assert "<p></p>" not in without["html"]


async def test_event_over_several_days(make_event, join, run):
    await join(await make_event(START, START + timedelta(days=1, hours=2, minutes=30)))

    [email] = await run()

    assert (
        "When: Saturday, March 13, 2027, 10:00 AM to Sunday, March 14, 2027, 12:30 PM\n"
        in email["text"]
    )


@pytest.mark.parametrize(
    ("fields", "now"),
    [
        ({"event_status": "draft"}, NOW),
        ({"event_status": "scheduled", "publish_at": NOW + DAY}, NOW),
        ({"event_status": "cancelled"}, NOW),
        ({"event_status": "completed"}, NOW),
        ({}, START),
        ({}, START + HOUR),
    ],
    ids=["draft", "scheduled", "cancelled", "completed", "starting now", "started"],
)
async def test_other_events_send_nothing(make_cleanup, join, run, marks, fields, now):
    event = await make_cleanup(**fields)
    new = [await join(event), await join(event, status="waitlist")]
    reminder = await join(event, emailed_status=ACCEPTED)

    assert await run(now) == []

    assert [await marks(group) for group in new] == [[NOT_EMAILED]] * 2
    assert await marks(reminder) == [(ACCEPTED, None)]


async def test_no_email_address(make_user, make_child, make_cleanup, join, emails, run, marks):
    event = await make_cleanup()
    adult, guardian = await make_user(email=None), await make_user(email=None)
    groups = [await join(event, adult), await join(event, await make_child(guardian))]

    assert await run() == emails.tried == []
    assert [await marks(group) for group in groups] == [[NOT_EMAILED]] * 2

    adult.email, guardian.email = "adult@example.com", "guardian@example.com"

    assert recipients(await run()) == ["adult@example.com", "guardian@example.com"]


async def test_names_are_escaped(make_user, make_cleanup, join, run):
    script = '<script>"hi" & bye</script>'
    escaped = "&lt;script&gt;&quot;hi&quot; &amp; bye&lt;/script&gt;"
    event = await make_cleanup(
        name=f"River\r\nCleanup {script}", location=script, notification_body=script
    )
    await join(event, await make_user(first_name=script))

    [email] = await run()

    assert email["subject"] == f"You're in: River Cleanup {script}"
    assert "<script>" not in email["html"]
    assert email["html"].count(escaped) == email["text"].count(script) == 4


async def test_links(monkeypatch, make_cleanup, join, run):
    monkeypatch.setattr(settings, "frontend_url", "https://example.org/")
    event = await make_cleanup()
    await join(event)

    [email] = await run()

    assert f'<a href="https://example.org/events/{event.id}">See the event</a>' in email["html"]
    text = EmailText("Hi", [], [("A & B", 'https://example.org/?a="1"&b=2')])
    assert text.html == (
        '<p><a href="https://example.org/?a=&quot;1&quot;&amp;b=2">A &amp; B</a></p>'
    )


async def test_marks_are_not_in_the_api(client, db_session, make_cleanup, join):
    [registration] = await join(await make_cleanup())
    await db_session.commit()

    body = (await client.get(f"/registrations/{registration.id}")).json()

    assert body["id"] == registration.id
    assert body.keys().isdisjoint({"emailed_status", "reminder_sent_at"})


# --- Sending safely ---


@pytest.fixture
def three_people(make_user, make_cleanup, join):
    """Three people at one event, each due a "You're in" email, in this order."""

    async def _make() -> list[list[Registration]]:
        event = await make_cleanup()
        return [await join(event, await make_user(first_name="Secret")) for _ in range(3)]

    return _make


def fails_on(number: int, error: Exception):
    async def on_send(count: int) -> None:
        if count == number:
            raise error

    return on_send


@pytest.mark.parametrize(
    "error",
    [
        EmailSendError("Invalid to", 422, "validation_error"),
        EmailSendError("Could not reach Resend"),
        EmailSendError("Still sending", 409, "concurrent_idempotent_requests"),
        RuntimeError("unexpected"),
    ],
    ids=["422", "no answer", "still sending", "unexpected"],
)
async def test_one_failure_does_not_stop_the_rest(caplog, emails, three_people, run, marks, error):
    first, *others = await three_people()
    emails.on_send = fails_on(1, error)

    assert len(await run()) == 2

    assert await marks(first) == [NOT_EMAILED]
    assert [await marks(group) for group in others] == [[(ACCEPTED, None)]] * 2
    assert str(first[0].group_id) in caplog.text
    assert "Secret" not in caplog.text and "@example.com" not in caplog.text
    [retried] = await run()
    assert retried["idempotency_key"] == emails.tried[0]


async def test_pauses_after_each_send(monkeypatch, emails, three_people, run):
    await three_people()
    emails.on_send = fails_on(1, EmailSendError("Invalid to", 422, "validation_error"))
    pauses = []

    async def sleep(seconds: float) -> None:
        pauses.append((len(emails.tried), seconds))

    monkeypatch.setattr(notification_module, "PAUSE_BETWEEN_SENDS", 0.15)
    monkeypatch.setattr(notification_module.asyncio, "sleep", sleep)

    await run()

    assert pauses == [(1, 0.15), (2, 0.15), (3, 0.15)]


async def test_sending_limit_stops_the_run(emails, three_people, run, marks):
    groups = await three_people()
    emails.on_send = fails_on(2, EmailSendError("Limit", 429, "daily_quota_exceeded"))

    assert len(await run()) == 1

    assert len(emails.tried) == 2
    assert [await marks(group) for group in groups] == [
        [(ACCEPTED, None)],
        [NOT_EMAILED],
        [NOT_EMAILED],
    ]
    assert len(await run()) == 2
    assert await run() == []


async def test_a_reused_key_counts_as_sent(db_session, emails, fake_storage, three_people, marks):
    groups = await three_people()
    await db_session.commit()
    emails.on_send = fails_on(1, EmailSendError("Used", 409, "invalid_idempotent_request"))
    service = NotificationService(LOGGER, emails, fake_storage)

    assert await service.send_due_emails(db_session, NOW) == 3

    assert [await marks(group) for group in groups] == [[(ACCEPTED, None)]] * 3
    assert await service.send_due_emails(db_session, NOW) == 0


async def test_a_cancel_during_the_run_is_noticed(emails, three_people, run, marks, cancel):
    _, second, third = await three_people()

    async def on_send(count: int) -> None:
        if count == 1:
            await cancel(second[0])

    emails.on_send = on_send

    assert len(await run()) == 2

    assert f"registration/{second[0].group_id}/accepted" not in emails.tried
    assert await marks(second) == [NOT_EMAILED]
    assert await marks(third) == [(ACCEPTED, None)]


async def test_an_address_changed_during_the_run_is_used(
    db_session, emails, make_user, make_child, make_cleanup, join, run
):
    event = await make_cleanup()
    parent = await make_user(email="old@example.com")
    await join(event, parent)
    await join(event, await make_child(parent))

    async def on_send(count: int) -> None:
        parent.email = "new@example.com"
        await db_session.commit()

    emails.on_send = on_send

    assert recipients(await run()) == ["old@example.com", "new@example.com"]


async def test_an_event_that_starts_during_the_run_is_skipped(
    monkeypatch, db_session, emails, fake_storage, three_people
):
    await three_people()
    await db_session.commit()
    times = {"now": START - SECOND}
    monkeypatch.setattr(notification_module, "toronto_now", lambda: times["now"])

    async def on_send(count: int) -> None:
        times["now"] = START

    emails.on_send = on_send

    assert await NotificationService(LOGGER, emails, fake_storage).send_due_emails(db_session) == 1


async def test_a_promotion_during_sending_is_not_lost(
    emails, make_cleanup, join, run, staff_accept
):
    [waiting] = await join(await make_cleanup(), status="waitlist")

    async def on_send(count: int) -> None:
        if count == 1:
            await staff_accept(waiting)

    emails.on_send = on_send

    assert subjects(await run()) == ["You're on the waitlist for River Cleanup"]
    assert subjects(await run()) == ["You got a spot at River Cleanup"]
    assert await run() == []


async def test_a_slow_run_does_not_overwrite_a_newer_one(
    db_session, emails, make_cleanup, join, run, marks
):
    group = await join(await make_cleanup(), status="waitlist")

    async def on_send(count: int) -> None:
        group[0].emailed_status = ACCEPTED
        await db_session.commit()

    emails.on_send = on_send

    await run()

    assert await marks(group) == [(ACCEPTED, None)]


async def test_nothing_is_open_while_sending(
    db_session, emails, fake_storage, three_people, client_session
):
    await three_people()
    await db_session.commit()
    was_open = []

    async with async_sessionmaker(client_session.bind, expire_on_commit=False)() as session:

        async def on_send(count: int) -> None:
            was_open.append(session.in_transaction())

        emails.on_send = on_send
        await NotificationService(LOGGER, emails, fake_storage).send_due_emails(session, NOW)

    assert was_open == [False] * 3


async def test_marking_does_not_change_updated_at(db_session, make_cleanup, join, run):
    [registration] = await join(await make_cleanup())

    await run()

    await db_session.refresh(registration)
    assert registration.emailed_status == ACCEPTED
    assert registration.updated_at is None


async def test_soonest_event_goes_first(make_cleanup, join, run):
    later, sooner = await make_cleanup(START + DAY), await make_cleanup(START)
    groups: list[UUID] = [(await join(event))[0].group_id for event in (later, sooner, later)]

    sent = [email["idempotency_key"] for email in await run()]

    assert sent == [f"registration/{groups[i]}/accepted" for i in (1, 0, 2)]
