"""remember what each registration was last emailed about

Revision ID: a6c2e9d4b713
Revises: f3b8d6e1a954
Create Date: 2027-01-01

Existing registrations count as already emailed about the status they have now, so nobody hears
about an old sign-up. Cancelled ones are never emailed, so they stay empty.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "a6c2e9d4b713"
down_revision = "f3b8d6e1a954"
branch_labels = None
depends_on = None


shown_status = postgresql.ENUM(
    "pending",
    "waitlisted",
    "needs_confirmation",
    "confirmed",
    "accepted",
    "cancelled",
    name="shownstatusenum",
    create_type=False,
)


def upgrade():
    shown_status.create(op.get_bind())
    op.add_column("registrations", sa.Column("emailed_status", shown_status, nullable=True))
    op.add_column("registrations", sa.Column("reminder_sent_at", sa.DateTime(), nullable=True))
    op.execute(
        """
        UPDATE registrations SET emailed_status = (CASE
            WHEN registrations.status = 'accepted' THEN 'accepted'
            WHEN events.registration_type = 'lottery' AND events.lottery_drawn_at IS NULL
                THEN 'pending'
            ELSE 'waitlisted'
        END)::shownstatusenum
        FROM events
        WHERE events.id = registrations.event_instance_id AND registrations.status <> 'cancelled'
        """
    )
    op.execute(
        "UPDATE registrations SET reminder_sent_at = now() AT TIME ZONE 'America/Toronto' "
        "WHERE status = 'accepted'"
    )


def downgrade():
    op.drop_column("registrations", "reminder_sent_at")
    op.drop_column("registrations", "emailed_status")
    shown_status.drop(op.get_bind())
