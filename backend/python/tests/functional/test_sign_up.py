import logging
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select

from app.dependencies.auth import get_current_user
from app.models.enum import RegistrationStatusEnum, UserRole
from app.models.form_submission import FormSubmission
from app.models.registration import Registration, RegistrationCreate
from app.models.user import User
from app.services.implementations.check_in_service import EventNotFoundError, toronto_now
from app.services.implementations.registration_service import (
    RegistrationService,
    SignUpRefusedError,
    UserNotFoundError,
)

NOW = datetime(2027, 3, 1, 12)
START = NOW + timedelta(days=14)
SECOND = timedelta(seconds=1)

# --- The service, with a fixed clock ---

# These fixtures hand out ids rather than rows, because a refused sign-up rolls the
# session back and that expires every row it has loaded


@pytest.fixture
def new_event(db_session, make_event):
    async def _make(start: datetime = START, **fields) -> UUID:
        event = await make_event(start, **fields)
        await db_session.commit()
        return event.id

    return _make


@pytest.fixture
def new_family(db_session, make_user):
    """Returns the ids of a parent and their children, parent first."""

    async def _make(children: int = 0) -> list[int]:
        parent = await make_user(first_name="Pat")
        kids = [
            await make_user(
                email=None, first_name=f"Kid{n}", profile_type="child", guardian_id=parent.id
            )
            for n in range(1, children + 1)
        ]
        await db_session.commit()
        return [parent.id, *(kid.id for kid in kids)]

    return _make


@pytest.fixture
def sign_up(db_session):
    service = RegistrationService(logging.getLogger("test_sign_up"))

    async def _sign_up(
        event_id: UUID, user_ids: list[int], *, by_admin: bool = False, now: datetime = NOW
    ) -> list[Registration]:
        return await service.create_registrations(
            db_session,
            RegistrationCreate(event_instance_id=event_id, user_ids=user_ids),
            by_admin=by_admin,
            signed_by=user_ids[0],
            now=now,
        )

    return _sign_up


@pytest.fixture
def saved(db_session):
    """Returns the event's saved registrations, oldest first."""

    async def _saved(event_id: UUID) -> list[Registration]:
        result = await db_session.execute(
            select(Registration)
            .where(Registration.event_instance_id == event_id)
            .order_by(col(Registration.id))
        )
        return list(result.scalars().all())

    return _saved


@pytest.fixture
def cancel(db_session, saved):
    async def _cancel(event_id: UUID, user_id: int) -> None:
        for registration in await saved(event_id):
            if registration.user_id == user_id:
                registration.status = RegistrationStatusEnum.CANCELLED
        await db_session.commit()

    return _cancel


def statuses(registrations: list[Registration]) -> list[str]:
    return [RegistrationStatusEnum(r.status).value for r in registrations]


async def test_one_spot_one_waitlist_three_people(new_event, new_family, sign_up, saved):
    event_id = await new_event(max_attendees=1, max_waitlist=1)
    first, second, third = [await new_family() for _ in range(3)]

    assert statuses(await sign_up(event_id, first)) == ["accepted"]
    assert statuses(await sign_up(event_id, second)) == ["waitlist"]
    with pytest.raises(SignUpRefusedError, match="full"):
        await sign_up(event_id, third)

    assert statuses(await saved(event_id)) == ["accepted", "waitlist"]


async def test_family_of_three_fits(new_event, new_family, sign_up, saved):
    event_id = await new_event(max_attendees=3)
    parent, kid1, kid2 = await new_family(children=2)

    registrations = await sign_up(event_id, [kid2, parent, kid1])

    assert [r.user_id for r in registrations] == [kid2, parent, kid1]
    assert statuses(registrations) == ["accepted"] * 3
    assert len({r.group_id for r in registrations}) == 1
    assert {r.registered_at for r in registrations} == {NOW}
    assert len(await saved(event_id)) == 3


async def test_family_that_does_not_fit_waits_together_and_a_single_person_still_gets_in(
    new_event, new_family, sign_up
):
    event_id = await new_event(max_attendees=3, max_waitlist=3)
    await sign_up(event_id, await new_family())
    family = await new_family(children=2)
    single, next_single = await new_family(), await new_family()

    waiting = await sign_up(event_id, family)
    assert statuses(waiting) == ["waitlist"] * 3
    assert len({r.group_id for r in waiting}) == 1
    assert statuses(await sign_up(event_id, single)) == ["accepted"]
    assert statuses(await sign_up(event_id, next_single)) == ["accepted"]


async def test_waitlist_has_to_fit_the_whole_family(new_event, new_family, sign_up, saved):
    event_id = await new_event(max_attendees=3, max_waitlist=2)
    first = await new_family()
    await sign_up(event_id, first)

    with pytest.raises(SignUpRefusedError, match="full"):
        await sign_up(event_id, await new_family(children=2))

    assert [r.user_id for r in await saved(event_id)] == first


@pytest.mark.parametrize(
    "fields",
    [{}, {"registration_type": "lottery", "registration_closes_at": START - timedelta(days=1)}],
)
async def test_group_bigger_than_the_event_is_refused(
    new_event, new_family, sign_up, saved, fields
):
    event_id = await new_event(max_attendees=2, max_waitlist=10, **fields)

    with pytest.raises(SignUpRefusedError, match="capacity of 2"):
        await sign_up(event_id, await new_family(children=2))

    assert await saved(event_id) == []


async def test_lottery_waitlists_everyone_past_the_cap(new_event, new_family, sign_up):
    event_id = await new_event(
        max_attendees=1,
        max_waitlist=1,
        registration_type="lottery",
        registration_closes_at=START - timedelta(days=1),
    )

    for _ in range(4):
        assert statuses(await sign_up(event_id, await new_family())) == ["waitlist"]


async def test_one_duplicate_registers_nobody(new_event, new_family, sign_up, saved):
    event_id = await new_event()
    parent, kid1, kid2 = await new_family(children=2)
    await sign_up(event_id, [kid2])

    with pytest.raises(SignUpRefusedError, match="Already registered.*Kid2"):
        await sign_up(event_id, [parent, kid1, kid2])

    assert [r.user_id for r in await saved(event_id)] == [kid2]


@pytest.mark.parametrize("max_attendees", [1, 5])
async def test_signing_up_twice_is_refused(new_event, new_family, sign_up, saved, max_attendees):
    event_id = await new_event(max_attendees=max_attendees, max_waitlist=5)
    person = await new_family()
    await sign_up(event_id, person)

    with pytest.raises(SignUpRefusedError, match="Already registered.*Pat"):
        await sign_up(event_id, person)

    assert statuses(await saved(event_id)) == ["accepted"]


async def test_same_person_listed_twice_gets_one_registration(
    new_event, new_family, sign_up, saved
):
    event_id = await new_event(max_attendees=2)
    parent, kid = await new_family(children=1)

    registrations = await sign_up(event_id, [parent, kid, parent])

    assert [r.user_id for r in registrations] == [parent, kid]
    assert len(await saved(event_id)) == 2


async def test_registering_again_after_cancelling_makes_a_new_group(
    new_event, new_family, sign_up, saved, cancel
):
    event_id = await new_event(max_attendees=1)
    person = await new_family()
    await sign_up(event_id, person)
    await cancel(event_id, person[0])

    assert statuses(await sign_up(event_id, person)) == ["accepted"]

    cancelled, active = await saved(event_id)
    assert statuses([cancelled, active]) == ["cancelled", "accepted"]
    assert cancelled.group_id != active.group_id


async def test_adding_a_child_later_keeps_the_parents_spot(new_event, new_family, sign_up, saved):
    event_id = await new_event(max_attendees=1, max_waitlist=1)
    parent, kid = await new_family(children=1)
    await sign_up(event_id, [parent])

    assert statuses(await sign_up(event_id, [kid])) == ["waitlist"]

    parents, kids = await saved(event_id)
    assert (parents.user_id, kids.user_id) == (parent, kid)
    assert statuses([parents, kids]) == ["accepted", "waitlist"]
    assert parents.group_id != kids.group_id


async def test_window(new_event, new_family, sign_up):
    opens, closes = START - timedelta(days=7), START - timedelta(days=1)
    event_id = await new_event(registration_opens_at=opens, registration_closes_at=closes)

    with pytest.raises(SignUpRefusedError, match="hasn't opened"):
        await sign_up(event_id, await new_family(), now=opens - SECOND)
    assert statuses(await sign_up(event_id, await new_family(), now=opens)) == ["accepted"]
    last_moment = await sign_up(event_id, await new_family(), now=closes - SECOND)
    assert statuses(last_moment) == ["accepted"]
    with pytest.raises(SignUpRefusedError, match="closed"):
        await sign_up(event_id, await new_family(), now=closes)

    for now in (opens - SECOND, opens, closes):
        added = await sign_up(event_id, await new_family(), now=now, by_admin=True)
        assert statuses(added) == ["accepted"]


@pytest.mark.parametrize("by_admin", [False, True])
@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"start": NOW}, "already started"),
        ({"event_status": "cancelled"}, "isn't open"),
        ({"event_status": "draft"}, "isn't open"),
        ({"registration_type": "dropin"}, "drop-in"),
    ],
)
async def test_started_cancelled_draft_and_dropin_events_are_refused(
    new_event, new_family, sign_up, saved, fields, reason, by_admin
):
    event_id = await new_event(**fields)

    with pytest.raises(SignUpRefusedError, match=reason):
        await sign_up(event_id, await new_family(), by_admin=by_admin)

    assert await saved(event_id) == []


@pytest.mark.parametrize(
    ("mode", "parent_ok", "child_ok", "both_ok"),
    [
        ("individual", True, False, False),
        ("child_only", False, True, False),
        ("group", True, True, True),
    ],
)
async def test_sign_up_modes(
    new_event, new_family, sign_up, saved, mode, parent_ok, child_ok, both_ok
):
    event_id = await new_event(sign_up_mode=mode)
    accepted = 0

    for who, allowed in (
        (slice(0, 1), parent_ok),
        (slice(1, 2), child_ok),
        (slice(0, 2), both_ok),
    ):
        people = (await new_family(children=1))[who]
        if allowed:
            await sign_up(event_id, people)
            accepted += len(people)
        else:
            with pytest.raises(SignUpRefusedError, match="hildren can"):
                await sign_up(event_id, people)

        by_admin = (await new_family(children=1))[who]
        await sign_up(event_id, by_admin, by_admin=True)
        accepted += len(by_admin)

    assert len(await saved(event_id)) == accepted


async def test_child_limit_counts_earlier_sign_ups(new_event, new_family, sign_up, cancel):
    event_id = await new_event(max_children=2)
    parent, kid1, kid2, kid3 = await new_family(children=3)

    with pytest.raises(SignUpRefusedError, match="2"):
        await sign_up(event_id, [kid1, kid2, kid3])
    await sign_up(event_id, [kid1, kid2])
    for by_admin in (False, True):
        with pytest.raises(SignUpRefusedError, match="2"):
            await sign_up(event_id, [kid3], by_admin=by_admin)
    with pytest.raises(SignUpRefusedError, match="Already registered.*Kid1"):
        await sign_up(event_id, [kid1])

    # Parents and other families aren't counted
    await sign_up(event_id, [parent])
    await sign_up(event_id, (await new_family(children=2))[1:])

    await cancel(event_id, kid1)
    assert statuses(await sign_up(event_id, [kid3])) == ["accepted"]


async def test_child_limit_does_not_stop_a_parent(db_session, new_event, new_family, sign_up):
    event_id = await new_event(max_children=1)
    parent, kid1, kid2 = await new_family(children=2)
    # Over the limit, as when staff lower it after people have signed up
    db_session.add_all(
        Registration(
            user_id=kid, event_instance_id=event_id, status=RegistrationStatusEnum.ACCEPTED
        )
        for kid in (kid1, kid2)
    )
    await db_session.commit()

    assert statuses(await sign_up(event_id, [parent])) == ["accepted"]


async def test_two_families_in_one_request_is_refused(new_event, new_family, sign_up, saved):
    event_id = await new_event()
    _, kid = await new_family(children=1)
    _, other_kid = await new_family(children=1)

    with pytest.raises(SignUpRefusedError, match="one family"):
        await sign_up(event_id, [kid, other_kid], by_admin=True)

    assert await saved(event_id) == []


async def test_siblings_without_their_parent_are_one_family(new_event, new_family, sign_up):
    event_id = await new_event()
    _, kid1, kid2 = await new_family(children=2)

    assert statuses(await sign_up(event_id, [kid1, kid2])) == ["accepted"] * 2


async def test_existing_answers_are_linked(db_session, new_event, new_family, sign_up):
    event_id, other_event_id = await new_event(), await new_event()
    parent, kid1, kid2 = await new_family(children=2)
    parents_answers = FormSubmission(user_id=parent, event_instance_id=event_id)
    kids_answers = FormSubmission(user_id=kid1, event_instance_id=event_id)
    db_session.add_all(
        [
            parents_answers,
            kids_answers,
            # Neither of these answers this event's registration form
            FormSubmission(user_id=kid2, event_instance_id=event_id, form_id=uuid4()),
            FormSubmission(user_id=kid2, event_instance_id=other_event_id),
        ]
    )
    await db_session.commit()

    registrations = await sign_up(event_id, [parent, kid1, kid2])

    assert [r.response_id for r in registrations] == [parents_answers.id, kids_answers.id, None]


async def test_unknown_event_or_person(new_event, new_family, sign_up, saved):
    event_id = await new_event()
    person = await new_family()

    with pytest.raises(EventNotFoundError):
        await sign_up(uuid4(), person)
    with pytest.raises(UserNotFoundError, match="999"):
        await sign_up(event_id, [*person, 999], by_admin=True)

    assert await saved(event_id) == []


async def test_database_allows_one_active_registration_per_person_and_event(
    db_session, new_event, new_family, saved
):
    event_id = await new_event()
    [person] = await new_family()

    def add(status: RegistrationStatusEnum) -> None:
        db_session.add(Registration(user_id=person, event_instance_id=event_id, status=status))

    for status in ("cancelled", "cancelled", "waitlist"):
        add(RegistrationStatusEnum(status))
    await db_session.commit()
    add(RegistrationStatusEnum.ACCEPTED)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    assert statuses(await saved(event_id)) == ["cancelled", "cancelled", "waitlist"]


# --- POST /registrations/ ---


@pytest.fixture
def create_event(client):
    async def _create(**fields) -> str:
        start = toronto_now() + timedelta(days=14)
        response = await client.post(
            "/events",
            json={
                "name": "Cleanup",
                "description": "d",
                "location": "Toronto",
                "max_attendees": 10,
                "event_status": "published",
                "headline_image_key": "headline-images/cleanup.jpg",
                "start_datetime": start.isoformat(),
                "end_datetime": (start + timedelta(hours=2)).isoformat(),
                **fields,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return _create


async def create_user(client, **fields) -> int:
    response = await client.post("/users/", json=fields)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def post(client, event_id: str, user_ids: list[int], **extra):
    return await client.post(
        "/registrations/", json={"event_instance_id": event_id, "user_ids": user_ids, **extra}
    )


async def test_sign_up_returns_everyone_in_the_order_listed(client, create_event):
    event_id = await create_event()
    parent = await create_user(client, email="parent@example.com")
    child = await create_user(client, profile_type="child", guardian_id=parent)

    response = await post(client, event_id, [child, parent])

    assert response.status_code == 201
    body = response.json()
    assert [r["user_id"] for r in body] == [child, parent]
    assert [r["status"] for r in body] == ["accepted", "accepted"]
    assert body[0]["group_id"] == body[1]["group_id"]
    event = (await client.get(f"/events/{event_id}")).json()
    assert event["spots_filled"] == 2


async def test_client_cannot_set_status(client, create_event):
    event_id = await create_event(max_attendees=1, max_waitlist=1)
    first = await create_user(client, email="first@example.com")
    second = await create_user(client, email="second@example.com")
    chosen = {
        "status": "cancelled",
        "cancelled_at": "2026-01-01T00:00:00",
        "is_late_cancellation": True,
    }

    [accepted] = (await post(client, event_id, [first], **chosen)).json()
    [waitlisted] = (
        await post(client, event_id, [second], **{**chosen, "status": "accepted"})
    ).json()

    assert (accepted["status"], waitlisted["status"]) == ("accepted", "waitlist")
    for registration in (accepted, waitlisted):
        assert registration["cancelled_at"] is None
        assert registration["is_late_cancellation"] is False


async def test_unknown_event_is_404(client):
    user = await create_user(client, email="lost@example.com")

    assert (await post(client, str(uuid4()), [user])).status_code == 404


async def test_unknown_person_is_404_for_admins(client, create_event):
    assert (await post(client, await create_event(), [999])).status_code == 404


async def test_dropin_is_409(client, create_event):
    event_id = await create_event(registration_type="dropin")
    user = await create_user(client, email="dropin@example.com")

    response = await post(client, event_id, [user])

    assert response.status_code == 409
    assert "drop-in" in response.json()["detail"]


async def test_empty_list_is_422(client, create_event):
    assert (await post(client, await create_event(), [])).status_code == 422


async def test_only_admins_skip_the_window(app, client, create_event):
    opens = (toronto_now() + timedelta(days=1)).isoformat()
    event_id = await create_event(registration_opens_at=opens)
    user = await create_user(client, email="early@example.com")
    admin_login = app.dependency_overrides[get_current_user]

    attendee = User(id=user, role=UserRole.ATTENDEE)
    app.dependency_overrides[get_current_user] = lambda: attendee
    assert (await post(client, event_id, [user])).status_code == 409

    app.dependency_overrides[get_current_user] = admin_login
    assert (await post(client, event_id, [user])).status_code == 201


async def test_someone_elses_child_is_403(app, client, create_event):
    event_id = await create_event()
    caller = await create_user(client, email="caller@example.com")
    stranger = await create_user(client, email="stranger@example.com")
    strangers_child = await create_user(client, profile_type="child", guardian_id=stranger)
    admin_login = app.dependency_overrides[get_current_user]

    attendee = User(id=caller, role=UserRole.ATTENDEE)
    app.dependency_overrides[get_current_user] = lambda: attendee
    response = await post(client, event_id, [caller, strangers_child])
    app.dependency_overrides[get_current_user] = admin_login

    assert response.status_code == 403
    assert (await client.get("/registrations/")).json() == []
