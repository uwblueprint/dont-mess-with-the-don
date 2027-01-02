"""make the confirmation deadline optional

Revision ID: f4b8d1c6a290
Revises: d5a9c3f7e182
Create Date: 2027-01-01

The deadline is empty until the confirmation email is first sent. Downgrading sets empty
deadlines to the event's start.
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = "f4b8d1c6a290"
down_revision = "d5a9c3f7e182"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("confirmation_requests", "deadline", nullable=True)


def downgrade():
    op.execute(
        """
        UPDATE confirmation_requests SET deadline = events.start_datetime
        FROM registrations JOIN events ON events.id = registrations.event_instance_id
        WHERE registrations.id = confirmation_requests.registration_id
          AND confirmation_requests.deadline IS NULL
        """
    )
    op.alter_column("confirmation_requests", "deadline", nullable=False)
