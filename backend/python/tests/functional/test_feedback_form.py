import pytest

from app.dependencies.auth import get_current_user
from app.models.enum import QuestionTypeEnum, UserRole
from app.models.form import CHOICE_QUESTION_TYPES, FormQuestion
from app.models.user import User

URL = "/feedback-form"

BEST = {"id": "q_best", "type": "short_answer", "label": "What went well?", "required": True}
WORST = {"id": "q_worst", "type": "short_answer", "label": "What could be better?"}


async def save_form(client, *questions: dict, **fields) -> dict:
    response = await client.put(
        URL, json={"title": "Event feedback", "questions": questions or [BEST], **fields}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def create_user(client, **fields) -> int:
    response = await client.post("/users/", json=fields)
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def act_as(app):
    """Log in as an attendee, or back in as the admin with None"""
    admin_login = app.dependency_overrides[get_current_user]

    def _act_as(user_id: int | None) -> None:
        attendee = User(id=user_id, role=UserRole.ATTENDEE)
        app.dependency_overrides[get_current_user] = (
            admin_login if user_id is None else lambda: attendee
        )

    return _act_as


# --- The form ---


async def test_no_feedback_form_yet_is_404(client):
    response = await client.get(URL)

    assert response.status_code == 404
    assert response.json()["detail"] == "No feedback form yet"


async def test_saving_the_form_adds_a_new_version(client):
    # The server picks the form id and version, whatever is sent
    first = await save_form(client, BEST, formId="mine", version=7)
    second = await save_form(client, BEST, WORST, title="Tell us more")

    assert (first["form_json"]["formId"], first["form_json"]["version"]) == ("event_feedback", 1)
    assert (second["form_json"]["formId"], second["form_json"]["version"]) == ("event_feedback", 2)
    assert first["id"] != second["id"]
    assert second["form_json"]["title"] == "Tell us more"
    assert [question["id"] for question in second["form_json"]["questions"]] == [
        "q_best",
        "q_worst",
    ]
    assert (await client.get(URL)).json() == second
    assert (await client.get(f"/forms/{first['id']}")).json() == first


@pytest.mark.parametrize(
    "question_type", [t for t in QuestionTypeEnum if t != QuestionTypeEnum.SHORT_ANSWER]
)
async def test_only_short_answer_questions(client, question_type):
    question = {**WORST, "type": question_type.value}
    if question_type in CHOICE_QUESTION_TYPES:
        question["options"] = [{"id": "opt_a", "label": "A"}]
    FormQuestion.model_validate(question)  # so only the feedback form can be refusing it

    response = await client.put(URL, json={"title": "Feedback", "questions": [BEST, question]})

    assert response.status_code == 422
    assert (await client.get(URL)).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"title": "Feedback", "questions": []},
        {"title": "Feedback"},
        {"title": "Feedback", "questions": [BEST, {**WORST, "id": BEST["id"]}]},
        {"questions": [BEST]},
        {"title": "", "questions": [BEST]},
    ],
    ids=["no questions", "questions missing", "duplicate ids", "title missing", "empty title"],
)
async def test_invalid_forms_are_422(client, body):
    response = await client.put(URL, json=body)

    assert response.status_code == 422
    assert (await client.get(URL)).status_code == 404


async def test_attendee_can_read_but_not_save(app, client, act_as):
    form = await save_form(client)
    body = {"title": "Mine now", "questions": [BEST]}

    act_as(await create_user(client, email="reader@example.com"))
    read = await client.get(URL)
    saved = await client.put(URL, json=body)
    app.dependency_overrides.pop(get_current_user)
    read_without_login = await client.get(URL)
    saved_without_login = await client.put(URL, json=body)
    act_as(None)

    assert read.status_code == 200
    assert read.json() == form
    assert saved.status_code == 403
    assert read_without_login.status_code == 401
    assert saved_without_login.status_code == 401
    assert (await client.get(URL)).json() == form


# --- Giving feedback ---

SIGN_UP_FORM = {
    "formId": "frm_sign_up",
    "title": "Sign up",
    "questions": [{"id": "q_size", "type": "short_answer", "label": "T-shirt size"}],
}


async def create_event(client, **fields) -> str:
    response = await client.post(
        "/events",
        json={
            "name": "Hockey Night",
            "description": "Pick-up hockey",
            "location": "Toronto",
            "max_attendees": 20,
            "event_status": "completed",
            "headline_image_key": "headline-images/hockey.jpg",
            "start_datetime": "2026-12-15T10:00:00",
            "end_datetime": "2026-12-15T12:00:00",
            **fields,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def attend(client, user_id: int, event_id: str, at: str | None = "2026-12-15T10:05:00"):
    response = await client.post(
        "/attendance/", json={"user_id": user_id, "event_instance_id": event_id, "attended_at": at}
    )
    assert response.status_code == 201, response.text


async def give_feedback(client, user_id: int, event_id: str, form: dict, best: str = "The ice"):
    return await client.post(
        "/form_submissions/",
        json={
            "user_id": user_id,
            "event_instance_id": event_id,
            "form_id": form["id"],
            "response_json": {
                "formId": form["form_json"]["formId"],
                "formVersion": form["form_json"]["version"],
                "answers": {"q_best": best},
            },
        },
    )


async def saved_feedback(client, event_id: str) -> list[tuple[int, str, str]]:
    """(user id, form id, answer) for each piece of the event's feedback"""
    response = await client.get(f"/events/{event_id}/feedback")
    assert response.status_code == 200, response.text
    return [
        (row["user_id"], row["form_id"], row["response_json"]["answers"]["q_best"])
        for row in response.json()
    ]


async def test_attendee_gives_feedback(client, act_as):
    form = await save_form(client)
    event = await create_event(client)
    user = await create_user(client, email="fan@example.com")
    await attend(client, user, event)

    act_as(user)
    response = await give_feedback(client, user, event, form)
    act_as(None)

    assert response.status_code == 201
    assert await saved_feedback(client, event) == [(user, form["id"], "The ice")]


async def test_feedback_needs_attendance(client, act_as):
    form = await save_form(client)
    event, other_event = await create_event(client), await create_event(client)
    absent = await create_user(client, email="absent@example.com")
    not_checked_in = await create_user(client, email="not_checked_in@example.com")
    went_elsewhere = await create_user(client, email="elsewhere@example.com")
    await attend(client, await create_user(client, email="present@example.com"), event)
    await attend(client, not_checked_in, event, at=None)
    await attend(client, went_elsewhere, other_event)

    for user in (absent, not_checked_in, went_elsewhere):
        act_as(user)
        response = await give_feedback(client, user, event, form)
        assert response.status_code == 409
        assert response.json()["detail"] == "You can only give feedback for events you attended"

    act_as(None)
    assert await saved_feedback(client, event) == []


async def test_feedback_once_per_event(client, act_as):
    form = await save_form(client)
    event, other_event = await create_event(client), await create_event(client)
    user = await create_user(client, email="once@example.com")
    await attend(client, user, event)
    await attend(client, user, other_event)

    act_as(user)
    first = await give_feedback(client, user, event, form, "First")
    again = await give_feedback(client, user, event, form, "Second")
    act_as(None)
    edited_form = await save_form(client, BEST, WORST)
    act_as(user)
    after_edit = await give_feedback(client, user, event, edited_form, "Third")
    elsewhere = await give_feedback(client, user, other_event, edited_form, "Fourth")
    act_as(None)

    assert first.status_code == 201
    for refused in (again, after_edit):
        assert refused.status_code == 409
        assert refused.json()["detail"] == "You already gave feedback for this event"
    assert elsewhere.status_code == 201
    assert await saved_feedback(client, event) == [(user, form["id"], "First")]
    assert await saved_feedback(client, other_event) == [(user, edited_form["id"], "Fourth")]


async def test_parent_gives_feedback_for_a_child(client, act_as):
    form = await save_form(client)
    event = await create_event(client)
    parent = await create_user(client, email="parent@example.com")
    stranger = await create_user(client, email="stranger@example.com")
    child = await create_user(client, profile_type="child", guardian_id=parent)
    strangers_child = await create_user(client, profile_type="child", guardian_id=stranger)
    for user in (parent, child, strangers_child):
        await attend(client, user, event)

    act_as(parent)
    own = await give_feedback(client, parent, event, form, "Mine")
    for_child = await give_feedback(client, child, event, form, "Theirs")
    for_strangers_child = await give_feedback(client, strangers_child, event, form)
    act_as(None)

    assert own.status_code == 201
    assert for_child.status_code == 201
    assert for_strangers_child.status_code == 403
    assert sorted(await saved_feedback(client, event)) == [
        (parent, form["id"], "Mine"),
        (child, form["id"], "Theirs"),
    ]


async def test_feedback_on_the_version_they_opened(client, act_as):
    opened = await save_form(client)
    event = await create_event(client)
    user = await create_user(client, email="slow@example.com")
    await attend(client, user, event)
    await save_form(client, WORST)

    act_as(user)
    response = await give_feedback(client, user, event, opened)
    act_as(None)

    assert response.status_code == 201
    assert await saved_feedback(client, event) == [(user, opened["id"], "The ice")]


async def test_registration_answers_need_no_attendance(client, act_as):
    form = await save_form(client)
    event = await create_event(client, form_json=SIGN_UP_FORM)
    user = await create_user(client, email="signing_up@example.com")

    async def submit(size: str):
        answers = {"formId": "frm_sign_up", "formVersion": 1, "answers": {"q_size": size}}
        return await client.post(
            "/form_submissions/",
            json={"user_id": user, "event_instance_id": event, "response_json": answers},
        )

    act_as(user)
    first = await submit("M")
    second = await submit("L")
    act_as(None)
    await attend(client, user, event)
    act_as(user)
    feedback = await give_feedback(client, user, event, form)
    third = await submit("S")

    assert first.status_code == 201
    assert second.status_code == 200
    assert feedback.status_code == 201
    assert third.status_code == 200
    assert third.json()["id"] == second.json()["id"] == first.json()["id"]
    assert third.json()["response_json"]["answers"] == {"q_size": "S"}


async def test_staff_can_enter_and_correct_anyones_feedback(client):
    form = await save_form(client)
    event = await create_event(client)
    user = await create_user(client, email="on_paper@example.com")

    first = await give_feedback(client, user, event, form, "Frist")
    corrected = await give_feedback(client, user, event, form, "First")

    assert first.status_code == 201
    assert corrected.status_code == 200
    assert await saved_feedback(client, event) == [(user, form["id"], "First")]
