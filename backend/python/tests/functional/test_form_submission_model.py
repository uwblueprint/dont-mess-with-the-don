import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.form_submission import FormSubmission
from app.models.form_template import FormTemplate

FEEDBACK_FORM = {
    "formId": "frm_feedback",
    "version": 1,
    "title": "Feedback",
    "questions": [{"id": "q_comments", "type": "paragraph", "label": "Comments"}],
}


@pytest.mark.parametrize("with_form", [False, True], ids=["registration_form", "reusable_form"])
async def test_database_rejects_second_submission_to_same_form(db_session, make_user, with_form):
    user = await make_user()
    event_id = uuid.uuid4()
    form_id = None
    if with_form:
        form = FormTemplate(form_json=FEEDBACK_FORM)
        db_session.add(form)
        await db_session.flush()
        form_id = form.id
    assert user.id is not None
    db_session.add(FormSubmission(user_id=user.id, event_instance_id=event_id, form_id=form_id))
    await db_session.flush()

    db_session.add(FormSubmission(user_id=user.id, event_instance_id=event_id, form_id=form_id))
    with pytest.raises(IntegrityError):
        await db_session.flush()
