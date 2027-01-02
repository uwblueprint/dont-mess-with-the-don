import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import col, select

from app import models
from app.config import settings
from app.dependencies.auth import get_current_user
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import ConfirmationRequestStatusEnum, RegistrationStatusEnum, UserRole
from app.models.event import Event
from app.models.registration import Registration
from app.models.user import User
from app.routers import confirmation_reminder_routes, confirmation_routes
from app.services.implementations import notification_service as notification_module
from app.services.implementations.logging_email_service import LoggingEmailService
from app.services.implementations.notification_service import NotificationService
from app.services.interfaces.email_service import EmailSendError
from app.services.jobs import email_jobs

START = datetime(2027, 3, 15, 10)
SECOND = timedelta(seconds=1)
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
NOW = START - 3 * DAY
DEADLINE = datetime(2027, 3, 14, 10)
LOGGER = logging.getLogger("test_confirmation_reminders")


class FakeEmails(LoggingEmailService):
    """Keeps every email, or fails with `error`."""

    def __init__(self) -> None:
        super().__init__(LOGGER)
        self.tried: list[str | None] = []
        self.error: EmailSendError | None = None

    async def send_email(self, to, subject, html, *, text=None, idempotency_key=None) -> str:
        self.tried.append(idempotency_key)
        if self.error:
            raise self.error
        return await super().send_email(
            to, subject, html, text=text, idempotency_key=idempotency_key
        )


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    clock = SimpleNamespace(now=NOW)
    for module in (confirmation_reminder_routes, confirmation_routes):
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

    async def _run(now: datetime) -> list[dict]:
        clock.now = now
        await db_session.commit()
        before = len(emails.sent)
        await email_jobs.send_due_emails(now)
        return emails.sent[before:]

    return _run


@pytest.fixture
def remind(client, db_session, clock):
    """Staff press the button at `now`. Returns how many people will be reminded."""

    async def _remind(event: Event, now: datetime = NOW) -> int:
        clock.now = now
        await db_session.commit()
        response = await client.post(f"/events/{event.id}/confirmation-reminders")
        assert response.status_code == 202, response.text
        assert list(response.json()) == ["people"]
        return response.json()["people"]

    return _remind


@pytest.fixture
def join(db_session, make_user, make_registration):
    """Signs up a parent and their children. `asked` is the email_status of their requests."""

    async def _join(
        event: Event,
        *first_names: str,
        asked: str | None = "sent",
        status: str = "accepted",
        deadline: datetime | None = DEADLINE,
        confirmed_at: datetime | None = None,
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
            registration = await make_registration(
                person, event, RegistrationStatusEnum(status), group_id=group_id
            )
            group.append(registration)
            if asked and registration.id is not None:
                db_session.add(
                    ConfirmationRequest(
                        registration_id=registration.id,
                        email_status=ConfirmationRequestStatusEnum(asked),
                        confirmation_time=confirmed_at,
                        deadline=deadline,
                    )
                )
        await db_session.flush()
        return group

    return _join


@pytest.fixture
def saved(db_session):
    """(email_status, deadline, reminder_sent_at) of each person's request, in order"""

    async def _saved(group: list[Registration]) -> list[tuple]:
        result = await db_session.execute(
            select(
                ConfirmationRequest.email_status,
                ConfirmationRequest.deadline,
                ConfirmationRequest.reminder_sent_at,
            )
            .where(
                col(ConfirmationRequest.registration_id).in_(
                    [registration.id for registration in group]
                )
            )
            .order_by(col(ConfirmationRequest.registration_id))
        )
        return [(status.value, deadline, sent_at) for status, deadline, sent_at in result]

    return _saved


def reminders(sent: list[dict]) -> list[dict]:
    return [email for email in sent if "/reminder/" in email["idempotency_key"]]


async def test_reminds_only_people_who_have_not_answered(make_event, join, remind, run):
    event, other_event = await make_event(START), await make_event(START)
    await join(event, "Ana", "Ben", email="ana@example.com")
    await join(event, asked="confirmed", confirmed_at=NOW - HOUR)
    await join(event, confirmed_at=NOW - HOUR)
    await join(event, asked="declined", status="cancelled")
    await join(event, asked="released", status="cancelled")
    await join(event, status="cancelled")
    await join(event, asked=None)
    await join(event, asked=None, status="waitlist")
    await join(event, asked="pending", deadline=None)
    await join(event, asked="pending")
    await join(event, deadline=NOW)
    await join(other_event)

    assert await remind(event) == 2

    assert [email["to"] for email in reminders(await run(NOW + MINUTE))] == [["ana@example.com"]]


async def test_nobody_at_the_event_is_reminded(db_session, make_event, join, remind, run):
    """Staff marking someone present doesn't confirm them, but their group keeps its spots."""
    event = await make_event(START)
    family = await join(event, "Ana", "Ben")
    await join(event, email="dee@example.com")
    db_session.add(
        Attendance(user_id=family[1].user_id, event_instance_id=event.id, attended_at=NOW)
    )

    assert await remind(event) == 1

    assert [email["to"] for email in reminders(await run(NOW + MINUTE))] == [["dee@example.com"]]


async def test_nobody_to_remind(make_event, remind, run):
    assert await remind(await make_event(START)) == 0
    assert await run(NOW) == []


async def test_a_double_click_sends_one(make_event, join, remind, run):
    event = await make_event(START)
    group = await join(event, "Ana", "Ben")

    assert await remind(event) == 2
    assert await remind(event, NOW + SECOND) == 0
    [first] = await run(NOW + MINUTE)
    assert await remind(event, NOW + HOUR - SECOND) == 0
    assert await run(NOW + HOUR - SECOND) == []

    assert await remind(event, NOW + HOUR) == 2
    [second] = await run(NOW + HOUR)
    assert await run(NOW + HOUR) == []
    assert [email["idempotency_key"] for email in (first, second)] == [
        f"confirm/{group[0].group_id}/reminder/2027-03-12T10:00:00",
        f"confirm/{group[0].group_id}/reminder/2027-03-12T11:00:00",
    ]


async def test_reminder_email(monkeypatch, make_event, join, remind, run, saved):
    monkeypatch.setattr(settings, "frontend_url", "https://dmwtd.test/")
    event = await make_event(START, name="River\nCleanup", notification_body="Bring boots")
    group = await join(
        event, "Ana", "<Ben>", asked="pending", deadline=None, email="ana@example.com"
    )
    [first] = await run(NOW)

    assert await remind(event, NOW + HOUR) == 2
    [email] = await run(NOW + HOUR + MINUTE)

    assert email["to"] == first["to"] == ["ana@example.com"]
    assert email["subject"] == "Reminder: please confirm your spot at River Cleanup"
    opening, *rest = email["text"].split("\n\n")
    assert opening == "You haven't told us yet if you're coming to River Cleanup."
    assert rest == first["text"].split("\n\n")[1:]
    assert "Confirm by Sunday, March 14, 2027, 10:00 AM, or you'll lose the spot." in rest
    assert f"https://dmwtd.test/confirm/{group[0].group_id}" in email["text"]
    assert "Who: Ana, &lt;Ben&gt;" in email["html"]
    assert await saved(group) == [("sent", DEADLINE, NOW + HOUR + MINUTE)] * 2
    assert await run(NOW + 2 * HOUR) == []


async def test_only_lists_who_still_has_to_answer(
    client, db_session, make_event, join, remind, run
):
    event = await make_event(START)
    [*_, confirmed, cancelled] = await join(event, "Ana", "Ben", "Cy", "Dee")
    assert await remind(event) == 4
    result = await db_session.execute(
        select(ConfirmationRequest).where(ConfirmationRequest.registration_id == confirmed.id)
    )
    result.scalar_one().confirmation_time = NOW
    await db_session.commit()
    response = await client.post(f"/registrations/{cancelled.id}/cancel")
    assert response.status_code == 200, response.text

    [email] = reminders(await run(NOW + MINUTE))

    assert "Who: Ana, Ben\n" in email["text"]


@pytest.mark.parametrize("answer", ["confirm", "decline"])
async def test_answered_before_the_run_sends_nothing(client, make_event, join, remind, run, answer):
    event = await make_event(START)
    [registration] = await join(event)
    assert await remind(event) == 1
    response = await client.post(f"/confirmations/{registration.group_id}/{answer}")
    assert response.status_code == 200, response.text

    assert reminders(await run(NOW + MINUTE)) == []


@pytest.mark.parametrize("is_there", [False, True], ids=["released", "already there"])
async def test_expired_before_the_run_sends_nothing(
    db_session, make_event, join, remind, run, is_there
):
    event = await make_event(START)
    [registration] = await join(event)
    assert await remind(event, DEADLINE - SECOND) == 1
    if is_there:
        # Keeps their spot without an answer
        db_session.add(
            Attendance(user_id=registration.user_id, event_instance_id=event.id, attended_at=NOW)
        )

    assert reminders(await run(DEADLINE)) == []


async def test_a_failed_reminder_is_tried_again(make_event, join, remind, run, emails, saved):
    event = await make_event(START)
    group = await join(event)
    await remind(event)
    emails.error = EmailSendError("down", 500)
    assert await run(NOW) == []
    assert await saved(group) == [("sent", DEADLINE, None)]

    emails.error = None
    assert len(await run(NOW + MINUTE)) == 1
    assert emails.tried == [f"confirm/{group[0].group_id}/reminder/2027-03-12T10:00:00"] * 2


async def test_reminders_go_after_confirm_emails(make_event, join, remind, run):
    """Both have a deadline, so they go before everything else."""
    reminded, asked = await make_event(START, name="A"), await make_event(START + DAY, name="B")
    await join(await make_event(START - DAY, name="C"), asked=None)
    await join(reminded)
    await join(asked, asked="released", status="cancelled")
    await join(asked, asked="pending", deadline=None)
    await remind(reminded)

    assert [email["subject"] for email in await run(NOW)] == [
        "You got a spot at B. Please confirm it",
        "Reminder: please confirm your spot at A",
        "You lost your spot at B",
        "You're in: C",
    ]


async def test_no_address_sends_nothing(make_event, join, remind, run, emails):
    event = await make_event(START)
    await join(event, email=None)
    await remind(event)

    await run(NOW)

    assert emails.tried == []


async def test_reminders_stay_out_of_the_request_api(client, make_event, join, remind):
    event = await make_event(START)
    await join(event)
    await remind(event)

    [request] = (await client.get("/confirmation_requests/")).json()

    assert not [field for field in request if "reminder" in field]


@pytest.mark.parametrize(
    "fields",
    [
        {"event_status": "cancelled"},
        {"event_status": "draft"},
        {"event_status": "completed"},
        {"start": NOW},
    ],
    ids=["cancelled", "draft", "completed", "started"],
)
async def test_reminders_refused(client, db_session, make_event, join, fields):
    event = await make_event(**{"start": START, **fields})
    await join(event)
    await db_session.commit()

    response = await client.post(f"/events/{event.id}/confirmation-reminders")

    assert response.status_code == 409
    assert response.json()["detail"] == "This event has started or isn't published"


async def test_who_can_send_reminders(app, client, db_session, make_event):
    event = await make_event(START)
    await db_session.commit()
    path = f"/events/{event.id}/confirmation-reminders"

    unknown = uuid4()
    response = await client.post(f"/events/{unknown}/confirmation-reminders")
    assert response.status_code == 404
    assert response.json()["detail"] == f"Event with id {unknown} not found"

    app.dependency_overrides[get_current_user] = lambda: User(id=1, role=UserRole.ATTENDEE)
    assert (await client.post(path)).status_code == 403
    del app.dependency_overrides[get_current_user]
    assert (await client.post(path)).status_code == 401
