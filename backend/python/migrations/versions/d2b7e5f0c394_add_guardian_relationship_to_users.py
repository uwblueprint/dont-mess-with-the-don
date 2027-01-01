"""add guardian_relationship to users

Revision ID: d2b7e5f0c394
Revises: c8f1d4a6b720
Create Date: 2027-01-01

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "d2b7e5f0c394"
down_revision = "c8f1d4a6b720"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("guardian_relationship", sa.String(length=255), nullable=True))


def downgrade():
    op.drop_column("users", "guardian_relationship")
