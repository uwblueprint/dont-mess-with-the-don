"""add users.deleted_at

Revision ID: f4a8d1c6b293
Revises: e9c4b7a1f352
Create Date: 2027-01-02

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "f4a8d1c6b293"
down_revision = "e9c4b7a1f352"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("deleted_at", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("users", "deleted_at")
