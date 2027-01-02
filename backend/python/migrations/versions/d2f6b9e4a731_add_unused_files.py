"""add unused files

Revision ID: d2f6b9e4a731
Revises: d8e4a1c6b935
Create Date: 2027-01-01

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "d2f6b9e4a731"
down_revision = "d8e4a1c6b935"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "unused_files",
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade():
    op.drop_table("unused_files")
