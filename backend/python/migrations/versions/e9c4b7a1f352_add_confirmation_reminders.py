"""add confirmation reminders

Revision ID: e9c4b7a1f352
Revises: d2f6b9e4a731
Create Date: 2027-01-01

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "e9c4b7a1f352"
down_revision = "d2f6b9e4a731"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "confirmation_requests", sa.Column("reminder_requested_at", sa.DateTime(), nullable=True)
    )
    op.add_column(
        "confirmation_requests", sa.Column("reminder_sent_at", sa.DateTime(), nullable=True)
    )


def downgrade():
    op.drop_column("confirmation_requests", "reminder_sent_at")
    op.drop_column("confirmation_requests", "reminder_requested_at")
