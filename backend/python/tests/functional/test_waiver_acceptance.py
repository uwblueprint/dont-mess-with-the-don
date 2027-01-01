from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dateutil.relativedelta import relativedelta
from sqlmodel import col, select

from app.dependencies.auth import get_current_user
from app.models.enum import UserRole
from app.models.user import User
from app.models.waiver_signed import WaiverSigned
from app.models.waiver_template import WaiverTemplate
from app.services.implementations.check_in_service import toronto_now
from app.services.implementations.waiver_service import WaiverService

# Everything but signing up is done as the conftest's fake admin
FAKE_ADMIN_ID = 0


@pytest.fixture
def new_template(client):
    async def _make(name: str = "v1") -> str:
        response = await client.post(
            "/waiver-templates", json={"document_key": f"waiver-templates/{name}.pdf"}
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return _make


@pytest.fixture
def new_event(client):
    async def _make(template_id: str | None, days_away: int = 14, **fields) -> str:
        start = toronto_now() + timedelta(days=days_away)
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
                "waiver_template_id": template_id,
                **fields,
            },
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return _make


@pytest.fixture
def new_family(client):
    """Returns the ids of a parent and their children, parent first."""

    async def _make(children: int = 0) -> list[int]:
        parent = (await client.post("/users/", json={"first_name": "Pat"})).json()["id"]
        child = {"first_name": "Kid", "profile_type": "child", "guardian_id": parent}
        return [
            parent,
            *[(await client.post("/users/", json=child)).json()["id"] for _ in range(children)],
        ]

    return _make


@pytest.fixture
def sign_up(app, client):
    """Signs people up as the first of them (or as the fake admin). Returns the response."""

    async def _sign_up(
        event_id: str,
        user_ids: list[int],
        *,
        by_admin: bool = False,
        accept_waiver: bool = False,
        **body,
    ):
        if accept_waiver:
            waiver = (await client.get(f"/events/{event_id}/waiver")).json()
            body["accepted_waiver_template_id"] = waiver["waiver_template_id"]
        admin_login = app.dependency_overrides[get_current_user]
        if not by_admin:
            attendee = User(id=user_ids[0], role=UserRole.ATTENDEE)
            app.dependency_overrides[get_current_user] = lambda: attendee
        response = await client.post(
            "/registrations/", json={"event_instance_id": event_id, "user_ids": user_ids, **body}
        )
        app.dependency_overrides[get_current_user] = admin_login
        return response

    return _sign_up


@pytest.fixture
def cancel(client):
    async def _cancel(response) -> None:
        [registration] = response.json()
        cancelled = await client.patch(
            f"/registrations/{registration['id']}", json={"status": "cancelled"}
        )
        assert cancelled.status_code == 200

    return _cancel


@pytest.fixture
def registered(client):
    async def _registered(event_id: str) -> list[int]:
        response = await client.get("/registrations/", params={"event_instance_id": event_id})
        return [registration["user_id"] for registration in response.json()]

    return _registered


@pytest.fixture
def acceptances(client_session):
    async def _acceptances() -> list[WaiverSigned]:
        result = await client_session.execute(
            select(WaiverSigned).order_by(col(WaiverSigned.signed_at), col(WaiverSigned.user_id))
        )
        return list(result.scalars())

    return _acceptances


async def test_sign_up_needs_the_waiver(
    new_template, new_event, new_family, sign_up, registered, acceptances
):
    template_id = await new_template()
    event_id = await new_event(template_id)
    person = await new_family()

    refused = await sign_up(event_id, person)
    assert refused.status_code == 409
    assert refused.json()["detail"] == "You need to accept the waiver for this event"
    assert await registered(event_id) == []
    assert await acceptances() == []

    before = toronto_now()
    assert (await sign_up(event_id, person, accept_waiver=True)).status_code == 201
    assert await registered(event_id) == person
    [acceptance] = await acceptances()
    assert acceptance.event_id == UUID(event_id)
    assert acceptance.waiver_template_id == UUID(template_id)
    assert before <= acceptance.signed_at <= toronto_now()


async def test_parent_accepts_for_the_family(
    new_template, new_event, new_family, sign_up, acceptances
):
    event_id = await new_event(await new_template())
    family = await new_family(children=2)

    assert (await sign_up(event_id, family, accept_waiver=True)).status_code == 201

    rows = await acceptances()
    assert [row.user_id for row in rows] == family
    assert [row.signed_by_user_id for row in rows] == [family[0]] * 3
    assert [row.document_key for row in rows] == [None] * 3


async def test_accepted_waiver_covers_later_events(
    new_template, new_event, new_family, sign_up, acceptances
):
    template_id = await new_template()
    person = await new_family()
    await sign_up(await new_event(template_id), person, accept_waiver=True)

    response = await sign_up(await new_event(template_id, days_away=21), person)

    assert response.status_code == 201
    assert len(await acceptances()) == 1


async def test_acceptance_must_last_until_the_event(db_session, make_event, make_user):
    start = datetime(2027, 6, 1, 10)
    template = WaiverTemplate(document_key="waiver-templates/v1.pdf")
    db_session.add(template)
    earlier = await make_event(start - relativedelta(months=6))
    event = await make_event(start, waiver_template_id=template.id)
    expired, valid = await make_user(), await make_user()
    a_year_before = start - relativedelta(years=1)
    for user, signed_at in (
        (expired, a_year_before),
        (valid, a_year_before + timedelta(seconds=1)),
    ):
        db_session.add(
            WaiverSigned(
                user_id=user.id,
                signed_by_user_id=user.id,
                event_id=earlier.id,
                waiver_template_id=template.id,
                document_key="waivers/signed.pdf",
                signed_at=signed_at,
            )
        )
    await db_session.commit()

    not_covered = await WaiverService().people_not_covered(
        db_session, event, [expired.id, valid.id]
    )

    assert not_covered == {expired.id}


@pytest.mark.parametrize("same_event", [True, False])
async def test_another_template_needs_its_own_acceptance(
    client, new_template, new_event, new_family, sign_up, cancel, acceptances, same_event
):
    first, second = await new_template("v1"), await new_template("v2")
    person = await new_family()
    event_id = await new_event(first)
    await cancel(await sign_up(event_id, person, accept_waiver=True))
    if same_event:
        await client.patch(f"/events/{event_id}", json={"waiver_template_id": second})
    else:
        event_id = await new_event(second)

    assert (await sign_up(event_id, person)).status_code == 409
    assert (await sign_up(event_id, person, accept_waiver=True)).status_code == 201

    rows = await acceptances()
    assert [row.waiver_template_id for row in rows] == [UUID(first), UUID(second)]


@pytest.mark.parametrize("by_admin", [False, True])
async def test_waiver_changed_after_it_was_shown(
    client, new_template, new_event, new_family, sign_up, registered, acceptances, by_admin
):
    shown, current = await new_template("v1"), await new_template("v2")
    event_id = await new_event(shown)
    person = await new_family()
    await client.patch(f"/events/{event_id}", json={"waiver_template_id": current})

    response = await sign_up(event_id, person, by_admin=by_admin, accepted_waiver_template_id=shown)

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "This event's waiver has changed. Please read the new one and accept it"
    )
    assert await registered(event_id) == []
    assert await acceptances() == []


async def test_one_person_not_covered_blocks_the_family(
    new_template, new_event, new_family, sign_up, registered, acceptances
):
    template_id = await new_template()
    parent, child = await new_family(children=1)
    await sign_up(await new_event(template_id), [parent], accept_waiver=True)
    event_id = await new_event(template_id)

    assert (await sign_up(event_id, [parent, child])).status_code == 409
    assert await registered(event_id) == []

    assert (await sign_up(event_id, [parent, child], accept_waiver=True)).status_code == 201
    assert [row.user_id for row in await acceptances()] == [parent, parent, child]


async def test_signing_up_again_after_cancelling(
    new_template, new_event, new_family, sign_up, cancel, registered, acceptances
):
    # Further away than an acceptance lasts, so only accepting for this event counts
    event_id = await new_event(await new_template(), days_away=500)
    person = await new_family()
    assert (await sign_up(event_id, person)).status_code == 409

    for body in ({"accept_waiver": True}, {}, {"accept_waiver": True}):
        response = await sign_up(event_id, person, **body)
        assert response.status_code == 201
        assert len(await acceptances()) == 1
        await cancel(response)

    assert await registered(event_id) == person * 3


async def test_refused_sign_up_saves_no_acceptance(
    new_template, new_event, new_family, sign_up, acceptances
):
    event_id = await new_event(await new_template(), max_attendees=1)
    registered_person, late_person = await new_family(), await new_family()
    # Staff can register someone without the waiver, so they have no acceptance
    await sign_up(event_id, registered_person, by_admin=True)

    full = await sign_up(event_id, late_person, accept_waiver=True)
    duplicate = await sign_up(event_id, registered_person, accept_waiver=True)

    assert (full.status_code, duplicate.status_code) == (409, 409)
    assert "full" in full.json()["detail"]
    assert "Already registered" in duplicate.json()["detail"]
    assert await acceptances() == []


async def test_waitlisted_sign_up_saves_the_acceptance(
    new_template, new_event, new_family, sign_up, acceptances
):
    event_id = await new_event(await new_template(), max_attendees=1, max_waitlist=1)
    await sign_up(event_id, await new_family(), accept_waiver=True)
    person = await new_family()

    assert (await sign_up(event_id, person)).status_code == 409
    response = await sign_up(event_id, person, accept_waiver=True)

    assert response.status_code == 201
    assert response.json()[0]["status"] == "waitlist"
    assert [row.user_id for row in await acceptances()][1:] == person


async def test_admin_can_skip_the_waiver(new_template, new_event, new_family, sign_up, acceptances):
    event_id = await new_event(await new_template())
    first, second = await new_family(), await new_family()

    assert (await sign_up(event_id, first, by_admin=True)).status_code == 201
    assert await acceptances() == []

    response = await sign_up(event_id, second, by_admin=True, accept_waiver=True)
    assert response.status_code == 201
    [acceptance] = await acceptances()
    assert [acceptance.user_id] == second
    assert acceptance.signed_by_user_id == FAKE_ADMIN_ID


async def test_event_without_a_waiver(new_template, new_event, new_family, sign_up, acceptances):
    event_id = await new_event(None)

    assert (await sign_up(event_id, await new_family())).status_code == 201
    # Shown a waiver that staff have since removed
    removed = await new_template()
    response = await sign_up(event_id, await new_family(), accepted_waiver_template_id=removed)
    assert response.status_code == 201
    assert await acceptances() == []


# --- GET /events/{event_id}/waiver ---


async def test_event_waiver(app, client, new_template, new_event, new_family, sign_up):
    template_id = await new_template()
    event_id = await new_event(template_id)
    person = await new_family()
    attendee = User(id=person[0], role=UserRole.ATTENDEE)
    app.dependency_overrides[get_current_user] = lambda: attendee

    before = await client.get(f"/events/{event_id}/waiver")
    await sign_up(event_id, person, accept_waiver=True)
    after = await client.get(f"/events/{event_id}/waiver")

    document_url = "https://public.test/waiver-templates/v1.pdf"
    assert (before.status_code, after.status_code) == (200, 200)
    waiver = {"waiver_template_id": template_id, "document_url": document_url}
    assert before.json() == {"needs_acceptance": True, **waiver}
    assert after.json() == {"needs_acceptance": False, **waiver}


async def test_event_without_a_waiver_needs_nothing(client, new_event):
    response = await client.get(f"/events/{await new_event(None)}/waiver")

    assert response.status_code == 200
    assert response.json() == {
        "needs_acceptance": False,
        "waiver_template_id": None,
        "document_url": None,
    }


async def test_event_waiver_unknown_event(client):
    assert (await client.get(f"/events/{uuid4()}/waiver")).status_code == 404


async def test_event_waiver_for_others(app, client, new_template, new_event, new_family, sign_up):
    event_id = await new_event(await new_template())
    parent, child = await new_family(children=1)
    [stranger] = await new_family()
    await sign_up(event_id, [parent], accept_waiver=True)

    async def waiver_for(user_id: int):
        return await client.get(f"/events/{event_id}/waiver", params={"user_id": user_id})

    attendee = User(id=parent, role=UserRole.ATTENDEE)
    app.dependency_overrides[get_current_user] = lambda: attendee
    assert (await waiver_for(parent)).json()["needs_acceptance"] is False
    assert (await waiver_for(child)).json()["needs_acceptance"] is True
    assert (await waiver_for(stranger)).status_code == 403

    app.dependency_overrides.pop(get_current_user)
    assert (await waiver_for(parent)).status_code == 401


async def test_checkbox_acceptance_has_no_file(
    client, new_template, new_event, new_family, sign_up, acceptances
):
    await sign_up(await new_event(await new_template()), await new_family(), accept_waiver=True)
    [acceptance] = await acceptances()

    response = await client.get(f"/waiver-signed/{acceptance.id}/url")

    assert response.status_code == 404
    assert response.json()["detail"] == (
        "This waiver was accepted with a checkbox, so there is no file"
    )
