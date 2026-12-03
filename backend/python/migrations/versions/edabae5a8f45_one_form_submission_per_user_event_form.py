"""one form submission per user, event and form

Revision ID: edabae5a8f45
Revises: e5b7a2c4d813
Create Date: 2026-12-02

Makes (user_id, event_instance_id, form_id) unique on form_submissions, with
NULL form_id (the event's registration form) counted as one value. Postgres
only supports UNIQUE NULLS NOT DISTINCT from version 15, so this uses two
partial unique indexes instead, which enforce the same rule on any version.

Existing duplicates are resolved first: in each group the most recently written
submission is kept, registrations pointing at a removed duplicate are repointed
to the kept one, and the other submissions are deleted. Downgrading drops the
indexes but does not restore the deleted duplicates.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "edabae5a8f45"
down_revision = "e5b7a2c4d813"
branch_labels = None
depends_on = None


# Every submission that is not the one kept for its (user, event, form), with
# the id of the kept one. PARTITION BY groups NULL form_ids together.
DUPLICATES = """
    SELECT id, keep_id
    FROM (
        SELECT
            id,
            first_value(id) OVER (
                PARTITION BY user_id, event_instance_id, form_id
                ORDER BY COALESCE(updated_at, created_at) DESC NULLS LAST, id DESC
            ) AS keep_id
        FROM form_submissions
    ) ranked
    WHERE id <> keep_id
"""


def upgrade():
    op.execute(
        f"""
        UPDATE registrations
        SET response_id = duplicates.keep_id
        FROM ({DUPLICATES}) AS duplicates
        WHERE registrations.response_id = duplicates.id
        """
    )
    op.execute(f"DELETE FROM form_submissions WHERE id IN (SELECT id FROM ({DUPLICATES}) AS d)")

    op.create_index(
        "uq_form_submissions_user_event_form",
        "form_submissions",
        ["user_id", "event_instance_id", "form_id"],
        unique=True,
        postgresql_where=sa.text("form_id IS NOT NULL"),
    )
    op.create_index(
        "uq_form_submissions_user_event_registration",
        "form_submissions",
        ["user_id", "event_instance_id"],
        unique=True,
        postgresql_where=sa.text("form_id IS NULL"),
    )


def downgrade():
    op.drop_index("uq_form_submissions_user_event_registration", table_name="form_submissions")
    op.drop_index("uq_form_submissions_user_event_form", table_name="form_submissions")
