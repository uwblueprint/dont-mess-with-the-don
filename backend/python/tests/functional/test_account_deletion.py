import logging
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func
from sqlmodel import col, select

from app.dependencies.auth import get_current_user, get_token_claims
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import RegistrationStatusEnum, StrikeReasonEnum
from app.models.form_submission import FormSubmission
from app.models.form_template import FormTemplate
from app.models.strike import Strike
from app.models.unused_file import UnusedFile
from app.models.user import User
from app.models.waiver_signed import WaiverSigned
from app.models.waiver_template import WaiverTemplate
from app.routers import analytics_routes
from app.services.implementations import account_deletion_service as deletion_module
from app.services.implementations import registration_service as registration_module
from app.services.implementations.logging_email_service import LoggingEmailService
from app.services.implementations.notification_service import NotificationService
from app.services.implementations.user_service import UserService

NOW = datetime(2027, 6, 1, 12)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
LOGGER = logging.getLogger("test_account_deletion")

ACCEPTED = RegistrationStatusEnum.ACCEPTED
WAITLIST = RegistrationStatusEnum.WAITLIST
CANCELLED = RegistrationStatusEnum.CANCELLED

KEPT = (
    "id",
    "role",
    "profile_type",
    "guardian_id",
    "gender",
    "city",
    "province",
    "created_at",
)


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    for module in (analytics_routes, deletion_module, registration_module):
        monkeypatch.setattr(module, "toronto_now", lambda: NOW)


@pytest.fixture
def db_session(client_session):
    """Point the conftest factories at the database `client` uses."""
    return client_session


@pytest.fixture
def make_person(make_user, db_session):
    """Someone with a value in every column. With a guardian, their child."""

    async def _make(first_name: str, guardian: User | None = None, **fields) -> User:
        person = await make_user(
            **{
                "email": f"{first_name}@example.com".lower(),
                "provider": "google",
                "first_name": first_name,
                "last_name": "Roy",
                "phone_number": f"416-555-{first_name}",
                "date_of_birth": datetime(1990, 7, 15),
                "gender": "Woman",
                "address": "1 Don Valley Rd",
                "city": "Toronto",
                "province": "Ontario",
                "zip_code": "M4W 1A1",
                "region": "East York",
                "profile_type": "child" if guardian else "default",
                "guardian_id": guardian.id if guardian else None,
                "guardian_relationship": "Mother",
                "firebase_uid": f"uid-{first_name}",
                **fields,
            }
        )
        person.profile_pic_key = f"users/{person.id}/profile-pic/{uuid4()}.jpg"
        await db_session.flush()
        return person

    return _make


@pytest.fixture
def as_caller(app, db_session):
    """Logs in as someone, or as the fake admin again without a caller."""
    fake_admin = app.dependency_overrides[get_current_user]

    async def _log_in(caller: User | None = None) -> None:
        await db_session.commit()
        login = User(id=caller.id, role=caller.role) if caller else fake_admin()
        app.dependency_overrides[get_current_user] = lambda: login

    return _log_in


@pytest.fixture
def delete(client, as_caller):
    """Deletes the caller's account, or only `child`, and logs back in as the admin."""

    async def _delete(caller: User, child: User | None = None, status: int = 204) -> None:
        await as_caller(caller)
        path = f"/users/me/children/{child.id}" if child else "/users/me"
        response = await client.delete(path)
        assert response.status_code == status, response.text
        await as_caller()

    return _delete


@pytest.fixture
def saved(db_session):
    """The rows as they are in the database now."""

    async def _saved(*rows) -> list[dict]:
        for row in rows:
            await db_session.refresh(row)
        return [row.model_dump() for row in rows]

    return _saved


@pytest.fixture
def get(client):
    async def _get(path: str):
        response = await client.get(path)
        assert response.status_code == 200, response.text
        return response.json()

    return _get


def anonymous(before: dict) -> dict:
    return {
        **dict.fromkeys(before),
        **{column: before[column] for column in KEPT},
        "date_of_birth": datetime(1990, 1, 1),
        "updated_at": NOW,
        "deleted_at": NOW,
    }


async def test_nothing_personal_is_left(delete, saved, make_person, db_session):
    parent = await make_person("Ana")
    child = await make_person("Ben", guardian=parent)
    someone_else = await make_person("Cleo")
    people = (parent, child, someone_else)
    before = await saved(*people)
    # So a column that's added later can't be forgotten here
    assert {column for column, value in before[1].items() if value is None} <= {
        "updated_at",
        "deleted_at",
    }

    await delete(parent)

    assert await saved(*people) == [anonymous(before[0]), anonymous(before[1]), before[2]]
    files = (await db_session.execute(select(UnusedFile.key))).scalars()
    assert sorted(files) == sorted(person["profile_pic_key"] for person in before[:2])


async def test_an_empty_profile(delete, saved, make_user, db_session):
    user = await make_user(email=None)

    await delete(user)

    [after] = await saved(user)
    assert (after["date_of_birth"], after["deleted_at"]) == (None, NOW)
    assert await db_session.scalar(select(func.count(col(UnusedFile.id)))) == 0


async def test_answers_are_deleted_and_the_rest_stays(
    delete, saved, make_person, make_event, make_registration, db_session
):
    parent, someone_else = await make_person("Ana"), await make_person("Cleo")
    child = await make_person("Ben", guardian=parent)
    past, upcoming = await make_event(NOW - 9 * DAY), await make_event(NOW + 9 * DAY)
    form = FormTemplate(form_json={"questions": []})
    waiver = WaiverTemplate(document_key="waiver-templates/w.pdf")
    db_session.add_all([form, waiver])
    await db_session.flush()
    registrations, answers, kept = [], [], []
    for person in (parent, child, someone_else):
        for event in (past, upcoming):
            answer = FormSubmission(
                user_id=person.id, event_instance_id=event.id, response_json={"q": "a"}
            )
            db_session.add(answer)
            await db_session.flush()
            answers.append(answer.id)
            registrations.append(await make_registration(person, event, response_id=answer.id))
        ids = {"user_id": person.id, "event_instance_id": past.id}
        kept += [
            Attendance(**ids, attended_at=NOW - 9 * DAY),
            FormSubmission(**ids, form_id=form.id, response_json={"q": "fun"}),
            WaiverSigned(
                user_id=person.id,
                signed_by_user_id=parent.id,
                event_id=past.id,
                waiver_template_id=waiver.id,
            ),
        ]
    db_session.add_all(kept)
    await db_session.flush()
    before = await saved(*kept)

    await delete(parent)

    assert await saved(*kept) == before
    left = await db_session.execute(
        select(FormSubmission.id).where(col(FormSubmission.form_id).is_(None))
    )
    assert sorted(left.scalars()) == answers[4:]
    rows = await saved(*registrations)
    assert [row["response_id"] for row in rows] == [None] * 4 + answers[4:]
    assert [row["status"] for row in rows] == [ACCEPTED, CANCELLED] * 2 + [ACCEPTED] * 2


async def test_only_upcoming_registrations_are_cancelled(
    delete, saved, make_person, make_event, make_registration, db_session
):
    user = await make_person("Ana")
    child = await make_person("Ben", guardian=user)
    shared_event = await make_event(NOW + 3 * DAY)
    lottery = {"registration_type": "lottery", "registration_closes_at": NOW + DAY}
    upcoming = [
        await make_registration(user, await make_event(NOW + HOUR), ACCEPTED),
        await make_registration(user, await make_event(NOW + DAY), WAITLIST),
        await make_registration(user, await make_event(NOW + 2 * DAY, **lottery), WAITLIST),
        await make_registration(
            user, await make_event(NOW + 3 * DAY, event_status="cancelled"), ACCEPTED
        ),
        await make_registration(child, shared_event, ACCEPTED),
    ]
    unconfirmed = await make_registration(user, await make_event(NOW + 4 * DAY), ACCEPTED)
    db_session.add(ConfirmationRequest(registration_id=unconfirmed.id, email_status="sent"))
    upcoming.append(unconfirmed)
    others = [
        await make_registration(user, await make_event(NOW - DAY)),
        await make_registration(user, await make_event(NOW, NOW + HOUR)),
        await make_registration(
            user, await make_event(NOW + 5 * DAY), CANCELLED, cancelled_at=NOW - DAY
        ),
        await make_registration(user, shared_event, CANCELLED, cancelled_at=NOW - DAY),
    ]
    before = await saved(*others)

    await delete(user)

    assert [(row["status"], row["cancelled_at"]) for row in await saved(*upcoming)] == [
        (CANCELLED, NOW)
    ] * 6
    assert await saved(*others) == before
    # Even though the first event is in an hour
    assert await db_session.scalar(select(func.count(col(Strike.id)))) == 0


async def test_a_waiting_family_gets_the_whole_familys_spots(
    delete, saved, make_person, make_event, make_registration
):
    event = await make_event(NOW + 9 * DAY, max_attendees=2, max_waitlist=9)
    leaving, waiting, alone = [await make_person(name) for name in ("Ana", "Cleo", "Eve")]
    line = [
        (leaving, ACCEPTED, 4),
        (await make_person("Ben", guardian=leaving), ACCEPTED, 4),
        (waiting, WAITLIST, 3),
        (await make_person("Dan", guardian=waiting), WAITLIST, 3),
        (alone, WAITLIST, 2),
    ]
    groups = {person.guardian_id or person.id: uuid4() for person, *_ in line}
    registrations = [
        await make_registration(
            person,
            event,
            status,
            group_id=groups[person.guardian_id or person.id],
            registered_at=NOW - days * DAY,
        )
        for person, status, days in line
    ]

    await delete(leaving)

    statuses = [row["status"] for row in await saved(*registrations)]
    assert statuses == [CANCELLED, CANCELLED, ACCEPTED, ACCEPTED, WAITLIST]


async def test_nobody_is_emailed_afterwards(
    delete, fake_storage, make_person, make_event, make_registration, make_strike, db_session
):
    user = await make_person("Ana")
    await make_registration(user, await make_event(NOW + HOUR))
    await make_strike(user, expires_at=NOW + DAY)
    emails = LoggingEmailService(LOGGER)

    await delete(user)

    assert (
        await NotificationService(LOGGER, emails, fake_storage).send_due_emails(db_session, NOW)
        == 0
    )
    assert emails.sent == []


async def test_notes_on_strikes(delete, saved, make_person, make_strike):
    parent, someone_else = await make_person("Ana"), await make_person("Cleo")
    child = await make_person("Ben", guardian=parent)
    fields = {"note": "Ana was rude", "revoke_reason": "Ana said sorry", "revoked_at": NOW}
    strikes = [
        await make_strike(person, expires_at=NOW + DAY, **fields)
        for person in (parent, someone_else)
    ]
    before = await saved(*strikes)

    await delete(parent, child)
    assert await saved(*strikes) == before

    await delete(parent)
    assert await saved(*strikes) == [{**before[0], "note": None, "revoke_reason": None}, before[1]]


async def test_deleted_people_count_but_are_not_listed(
    client, get, delete, make_person, make_event, make_registration, db_session
):
    event = await make_event(NOW - DAY)
    parent, someone_else = await make_person("Ana"), await make_person("Cleo")
    child = await make_person("Ben", guardian=parent)
    for person in (parent, child, someone_else):
        await make_registration(person, event)
    for person in (parent, someone_else):
        db_session.add(
            Attendance(user_id=person.id, event_instance_id=event.id, attended_at=NOW - DAY)
        )
    await db_session.commit()
    totals = ["/analytics/summary", "/analytics/events", f"/analytics/events/{event.id}"]
    roster = f"/events/{event.id}/roster"
    before = [await get(path) for path in totals]
    roster_before = await get(roster)
    assert before[0]["people"]["by_gender"] == [{"label": "Woman", "count": 3}]

    await delete(parent)

    assert [await get(path) for path in totals] == before
    assert await get(roster) == {**roster_before, "people": roster_before["people"][2:]}
    for path, key in (("/analytics/people", "user_id"), ("/users/", "id")):
        assert [person[key] for person in await get(path)] == [someone_else.id]
    for path in (f"/analytics/people/{child.id}", f"/users/{child.id}", f"/users/{parent.id}"):
        assert (await client.get(path)).status_code == 404
    assert (await client.get(f"/users/{parent.id}/children")).status_code == 404


async def test_signing_up_again(app, client, delete, make_person):
    user = await make_person("Ana")
    body = {
        "first_name": "Ana",
        "last_name": "Roy",
        "phone_number": user.phone_number,
        "date_of_birth": "1990-07-15",
    }
    await delete(user)

    app.dependency_overrides.pop(get_current_user)
    app.dependency_overrides[get_token_claims] = lambda: {
        "uid": "uid-Ana",
        "email": "ana@example.com",
    }
    assert (await client.get("/users/me")).status_code == 403
    response = await client.post("/auth/register", json=body)
    assert response.status_code == 201, response.text
    assert (await client.get("/users/me")).json()["id"] == response.json()["id"] != user.id


async def test_delete_one_child(
    client, get, as_caller, delete, saved, make_person, make_event, make_registration, db_session
):
    parent = await make_person("Ana")
    child, sibling = [await make_person(name, guardian=parent) for name in ("Ben", "Dan")]
    past, upcoming = await make_event(NOW - DAY), await make_event(NOW + DAY)
    family = (parent, child, sibling)
    group = uuid4()
    registrations = [await make_registration(person, upcoming, group_id=group) for person in family]
    for person in family:
        db_session.add(
            Attendance(user_id=person.id, event_instance_id=past.id, attended_at=NOW - DAY)
        )
    await db_session.flush()
    before = await saved(*family)

    await delete(parent, child)

    assert await saved(*family) == [before[0], anonymous(before[1]), before[2]]
    statuses = [row["status"] for row in await saved(*registrations)]
    assert statuses == [ACCEPTED, CANCELLED, ACCEPTED]
    left = [parent.id, sibling.id]
    assert [row["id"] for row in await get(f"/users/{parent.id}/children")] == [sibling.id]
    await as_caller(parent)
    assert [row["id"] for row in await get("/users/me/children")] == [sibling.id]
    mine = await get("/users/me/events")
    assert [row["user_id"] for row in mine["upcoming"]] == left
    assert [row["user_id"] for row in mine["attended"]] == left
    check_in = await get(f"/events/{upcoming.id}/check-in?token={upcoming.check_in_token}")
    assert [row["user_id"] for row in check_in["people"]] == left


async def test_who_can_delete_a_child(delete, saved, make_person):
    parent, someone_else = await make_person("Ana"), await make_person("Cleo")
    child = await make_person("Ben", guardian=parent)
    people = (parent, child, someone_else)
    before = await saved(*people)

    await delete(someone_else, child, status=404)
    await delete(parent, parent, status=404)
    await delete(parent, someone_else, status=404)
    assert await saved(*people) == before

    await delete(parent, child)
    await delete(parent, child, status=404)


async def test_login_is_required(app, client):
    app.dependency_overrides.pop(get_current_user)
    for path in ("/users/me", "/users/me/children/1"):
        assert (await client.delete(path)).status_code == 401


async def test_a_deleted_child_cannot_be_changed_or_signed_up(
    client, as_caller, delete, saved, make_person, make_event
):
    parent = await make_person("Ana")
    child = await make_person("Ben", guardian=parent)
    event = await make_event(NOW + DAY)
    await delete(parent, child)
    [before] = await saved(child)
    sign_up = {"event_instance_id": str(event.id), "user_ids": [child.id]}
    name = {"first_name": "Ben"}
    strike = {"user_id": child.id, "note": "Ben was rude"}

    assert (await client.post("/strikes", json=strike)).status_code == 400
    assert (await client.post("/registrations/", json=sign_up)).status_code == 404
    assert (await client.patch(f"/users/{child.id}", json=name)).status_code == 404
    assert (await client.delete(f"/users/{child.id}")).status_code == 404
    await as_caller(parent)
    assert (await client.post("/registrations/", json=sign_up)).status_code == 403
    response = await client.patch(f"/users/me/children/{child.id}", json=name)
    assert response.status_code == 404
    assert await saved(child) == [before]


async def test_a_child_deleted_before_their_parent(delete, saved, make_person, monkeypatch):
    parent = await make_person("Ana")
    child = await make_person("Ben", guardian=parent)
    await delete(parent, child)
    before = await saved(child)
    monkeypatch.setattr(deletion_module, "toronto_now", lambda: NOW + DAY)

    await delete(parent)

    assert await saved(child) == before


async def test_a_child_deleted_while_being_saved(
    client, as_caller, delete, make_person, monkeypatch
):
    parent = await make_person("Ana")
    child = await make_person("Ben", guardian=parent)
    await delete(parent, child)
    # As if they were still there when the route checked
    monkeypatch.setattr(UserService, "get_user", lambda _, session, id: session.get(User, id))

    await as_caller(parent)
    response = await client.patch(f"/users/me/children/{child.id}", json={"first_name": "Ben"})

    assert response.status_code == 404


async def test_deleting_again_changes_nothing(delete, saved, make_person):
    user = await make_person("Ana")
    await delete(user)
    [before] = await saved(user)

    await delete(user)

    assert await saved(user) == [before]


async def test_a_deleted_childs_strike_stays(
    delete, saved, make_person, make_event, make_registration, make_strike
):
    """A deleted child's strikes are the guardian's, who still has an account."""
    parent = await make_person("Ana")
    child = await make_person("Ben", guardian=parent)
    registration = await make_registration(child, await make_event(NOW - DAY))
    strike = await make_strike(
        parent, NOW + DAY, reason=StrikeReasonEnum.NO_SHOW, registration=registration
    )
    before = await saved(strike, registration)

    await delete(parent, child)

    assert await saved(strike, registration) == before
