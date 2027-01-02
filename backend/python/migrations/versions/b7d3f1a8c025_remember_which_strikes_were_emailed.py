"""remember what the last email about each strike said

Revision ID: b7d3f1a8c025
Revises: a6c2e9d4b713
Create Date: 2027-01-01

Existing strikes count as already emailed about, so nobody hears about an old one. Revoking one
later still sends an email.
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "b7d3f1a8c025"
down_revision = "a6c2e9d4b713"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("strikes", sa.Column("emailed_active", sa.Boolean(), nullable=True))
    op.execute("UPDATE strikes SET emailed_active = (revoked_at IS NULL)")


def downgrade():
    op.drop_column("strikes", "emailed_active")
