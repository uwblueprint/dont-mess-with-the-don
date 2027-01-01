import uuid
from datetime import timedelta

from app.services.implementations.check_in_service import toronto_now

BASE = "/form_submissions/"
START = toronto_now() + timedelta(days=14)


def make_response(tshirt_size: str) -> dict:
    return {
        "formId": "frm_beach_cleanup",
        "formVersion": 1,
        "answers": {"q_tshirt_size": tshirt_size},
    }


async def create_form_submission(client, email: str) -> dict:
    user_response = await client.post("/users/", json={"email": email})
    assert user_response.status_code == 201

    response = await client.post(
        BASE,
        json={
            "user_id": user_response.json()["id"],
            "event_instance_id": str(uuid.uuid4()),
            "response_json": make_response("opt_m"),
        },
    )
    assert response.status_code == 201
    return response.json()


async def test_update_form_submission_returns_200(client):
    submission = await create_form_submission(client, "form_update@example.com")

    response = await client.patch(
        f"{BASE}{submission['id']}", json={"response_json": make_response("opt_l")}
    )

    assert response.status_code == 200
    assert response.json()["response_json"]["answers"] == {"q_tshirt_size": "opt_l"}


async def test_update_form_submission_with_empty_body_keeps_response(client):
    submission = await create_form_submission(client, "form_empty_patch@example.com")

    response = await client.patch(f"{BASE}{submission['id']}", json={})

    assert response.status_code == 200
    assert response.json()["response_json"]["answers"] == {"q_tshirt_size": "opt_m"}


async def test_create_form_submission_normalizes_response_json(client):
    submission = await create_form_submission(client, "form_normalize@example.com")

    assert submission["response_json"] == {**make_response("opt_m"), "responseVersion": 1}


async def test_create_form_submission_malformed_response_json_returns_422(client):
    user_response = await client.post("/users/", json={"email": "form_bad@example.com"})
    assert user_response.status_code == 201

    for bad_response in (
        {"tshirt_size": "M"},  # not shaped like a response
        {**make_response("opt_m"), "path": ["sec_intro"]},  # sections were removed
        {**make_response("opt_m"), "answers": {"q_tshirt_size": 5}},  # non-string answer
    ):
        response = await client.post(
            BASE,
            json={
                "user_id": user_response.json()["id"],
                "event_instance_id": str(uuid.uuid4()),
                "response_json": bad_response,
            },
        )
        assert response.status_code == 422


async def test_update_form_submission_malformed_response_json_returns_422(client):
    submission = await create_form_submission(client, "form_bad_patch@example.com")

    response = await client.patch(
        f"{BASE}{submission['id']}", json={"response_json": {"tshirt_size": "L"}}
    )

    assert response.status_code == 422


# --- Responses are checked against the event's form ---

TSHIRT_FORM = {
    "formId": "frm_beach_cleanup",
    "version": 1,
    "title": "Beach Cleanup Registration",
    "questions": [
        {
            "id": "q_tshirt_size",
            "type": "multiple_choice",
            "label": "T-shirt size",
            "required": True,
            "options": [{"id": "opt_m", "label": "M"}, {"id": "opt_l", "label": "L"}],
        },
        {"id": "q_notes", "type": "paragraph", "label": "Anything else?"},
    ],
}


async def create_event_with_form(client, name: str, *, on_event_type: bool = False) -> str:
    """Create an event whose form is set on the event itself or on its event type"""
    event_type_response = await client.post(
        "/event-types/",
        json={
            "name": name,
            "headline_image_key": "headline-images/beach.png",
            "description": "Clean up the beach",
            "location": "Toronto",
            "max_attendees": 20,
            "form_json": TSHIRT_FORM if on_event_type else {},
        },
    )
    assert event_type_response.status_code == 201

    event_response = await client.post(
        "/events",
        json={
            "name": name,
            "description": "Clean up the beach",
            "location": "Toronto",
            "max_attendees": 20,
            "event_status": "published",
            "event_type_id": event_type_response.json()["id"],
            "headline_image_key": "headline-images/beach.png",
            "start_datetime": START.isoformat(),
            "end_datetime": (START + timedelta(hours=2)).isoformat(),
            "form_json": None if on_event_type else TSHIRT_FORM,
        },
    )
    assert event_response.status_code == 201
    return event_response.json()["id"]


async def post_submission(client, email: str, event_id: str, response_json: dict | None):
    user_response = await client.post("/users/", json={"email": email})
    assert user_response.status_code == 201
    return await client.post(
        BASE,
        json={
            "user_id": user_response.json()["id"],
            "event_instance_id": event_id,
            "response_json": response_json,
        },
    )


async def test_create_form_submission_matching_event_form_returns_201(client):
    event_id = await create_event_with_form(client, "Matching Form")

    response = await post_submission(client, "match@example.com", event_id, make_response("opt_m"))

    assert response.status_code == 201


async def test_create_form_submission_uses_event_type_form_as_fallback(client):
    event_id = await create_event_with_form(client, "Type Form", on_event_type=True)

    valid = await post_submission(client, "type_ok@example.com", event_id, make_response("opt_l"))
    invalid = await post_submission(
        client, "type_bad@example.com", event_id, make_response("opt_xxl")
    )

    assert valid.status_code == 201
    assert invalid.status_code == 422


async def test_create_form_submission_not_matching_event_form_returns_422(client):
    event_id = await create_event_with_form(client, "Mismatched Form")
    unanswered = {**make_response("opt_m"), "answers": {"q_notes": "hello"}}
    bad_cases = {
        "invalid selection 'opt_xxl'": make_response("opt_xxl"),
        "'q_tshirt_size' is required": unanswered,
        "unknown questions": {**make_response("opt_m"), "answers": {"q_shoe_size": "9"}},
        "frm_other": {**make_response("opt_m"), "formId": "frm_other"},
        "version 2": {**make_response("opt_m"), "formVersion": 2},
        "response is required": None,
    }

    for index, (message, response_json) in enumerate(bad_cases.items()):
        response = await post_submission(
            client, f"mismatch_{index}@example.com", event_id, response_json
        )
        assert response.status_code == 422
        assert message in response.json()["detail"]

    stored = await client.get(BASE, params={"event_instance_id": event_id})
    assert stored.json() == []


async def test_update_form_submission_is_checked_against_event_form(client):
    event_id = await create_event_with_form(client, "Updated Form")
    created = await post_submission(client, "update@example.com", event_id, make_response("opt_m"))
    assert created.status_code == 201
    url = f"{BASE}{created.json()['id']}"

    invalid = await client.patch(url, json={"response_json": make_response("opt_xxl")})
    cleared = await client.patch(url, json={"response_json": None})
    untouched = await client.patch(url, json={})
    valid = await client.patch(url, json={"response_json": make_response("opt_l")})

    assert invalid.status_code == 422
    assert "invalid selection 'opt_xxl'" in invalid.json()["detail"]
    assert cleared.status_code == 422
    assert untouched.status_code == 200
    assert untouched.json()["response_json"]["answers"] == {"q_tshirt_size": "opt_m"}
    assert valid.status_code == 200
    assert valid.json()["response_json"]["answers"] == {"q_tshirt_size": "opt_l"}


async def test_form_submission_for_event_without_form_is_not_checked(client):
    event_type_response = await client.post(
        "/event-types/",
        json={
            "name": "No Form",
            "headline_image_key": "headline-images/beach.png",
            "description": "Clean up the beach",
            "location": "Toronto",
            "max_attendees": 20,
        },
    )
    event_response = await client.post(
        "/events",
        json={
            "name": "No Form",
            "description": "Clean up the beach",
            "location": "Toronto",
            "max_attendees": 20,
            "event_status": "published",
            "event_type_id": event_type_response.json()["id"],
            "headline_image_key": "headline-images/beach.png",
            "start_datetime": START.isoformat(),
            "end_datetime": (START + timedelta(hours=2)).isoformat(),
        },
    )
    assert event_response.status_code == 201

    response = await post_submission(
        client, "no_form@example.com", event_response.json()["id"], make_response("opt_m")
    )

    assert response.status_code == 201


# --- One submission per user per form per event, linked from the registration ---

FEEDBACK_FORM = {
    "formId": "frm_feedback",
    "version": 1,
    "title": "Feedback",
    "questions": [{"id": "q_comments", "type": "paragraph", "label": "Comments"}],
}


def make_feedback(comments: str) -> dict:
    return {"formId": "frm_feedback", "formVersion": 1, "answers": {"q_comments": comments}}


async def register(client, email: str, event_id: str) -> tuple[int, int]:
    """Create a user registered for the event; returns (user id, registration id)"""
    user_response = await client.post("/users/", json={"email": email})
    assert user_response.status_code == 201
    user_id = user_response.json()["id"]
    registration = await client.post(
        "/registrations/", json={"user_ids": [user_id], "event_instance_id": event_id}
    )
    assert registration.status_code == 201
    return user_id, registration.json()[0]["id"]


async def submit(client, user_id: int, event_id: str, response_json: dict, form_id=None):
    payload = {"user_id": user_id, "event_instance_id": event_id, "response_json": response_json}
    if form_id is not None:
        payload["form_id"] = form_id
    return await client.post(BASE, json=payload)


async def test_submitting_twice_updates_the_one_submission(client):
    event_id = await create_event_with_form(client, "Submit Twice")
    user_id, _ = await register(client, "twice@example.com", event_id)

    first = await submit(client, user_id, event_id, make_response("opt_m"))
    second = await submit(client, user_id, event_id, make_response("opt_l"))
    stored = await client.get(BASE, params={"user_id": user_id, "event_instance_id": event_id})

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert [row["id"] for row in stored.json()] == [first.json()["id"]]
    assert stored.json()[0]["response_json"]["answers"] == {"q_tshirt_size": "opt_l"}


async def test_feedback_and_registration_submissions_coexist(client):
    event_id = await create_event_with_form(client, "Coexist")
    user_id, _ = await register(client, "coexist@example.com", event_id)
    form = await client.post("/forms/", json={"form_json": FEEDBACK_FORM})
    form_id = form.json()["id"]

    registration = await submit(client, user_id, event_id, make_response("opt_m"))
    feedback = await submit(client, user_id, event_id, make_feedback("Fun"), form_id)
    feedback_again = await submit(client, user_id, event_id, make_feedback("Great"), form_id)
    stored = await client.get(BASE, params={"user_id": user_id, "event_instance_id": event_id})

    assert registration.status_code == 201
    assert feedback.status_code == 201
    assert feedback_again.status_code == 200
    assert feedback_again.json()["id"] == feedback.json()["id"]
    by_form = {row["form_id"]: row["response_json"]["answers"] for row in stored.json()}
    assert by_form == {None: {"q_tshirt_size": "opt_m"}, form_id: {"q_comments": "Great"}}


async def test_registration_form_submission_is_linked_from_registration(client):
    event_id = await create_event_with_form(client, "Linked")
    user_id, registration_id = await register(client, "linked@example.com", event_id)
    _, other_registration_id = await register(client, "other@example.com", event_id)
    form = await client.post("/forms/", json={"form_json": FEEDBACK_FORM})

    # Feedback answers a different form, so it is not the registration's response
    await submit(client, user_id, event_id, make_feedback("Fun"), form.json()["id"])
    unlinked = await client.get(f"/registrations/{registration_id}")
    submission = await submit(client, user_id, event_id, make_response("opt_m"))
    linked = await client.get(f"/registrations/{registration_id}")
    other = await client.get(f"/registrations/{other_registration_id}")

    assert unlinked.json()["response_id"] is None
    assert linked.json()["response_id"] == submission.json()["id"]
    assert other.json()["response_id"] is None


async def test_deleting_submission_clears_registration_link(client):
    event_id = await create_event_with_form(client, "Unlinked")
    user_id, registration_id = await register(client, "unlinked@example.com", event_id)
    submission = await submit(client, user_id, event_id, make_response("opt_m"))
    assert (await client.get(f"/registrations/{registration_id}")).json()["response_id"] == (
        submission.json()["id"]
    )

    deleted = await client.delete(f"{BASE}{submission.json()['id']}")
    registration = await client.get(f"/registrations/{registration_id}")

    assert deleted.status_code == 204
    assert registration.status_code == 200
    assert registration.json()["response_id"] is None
