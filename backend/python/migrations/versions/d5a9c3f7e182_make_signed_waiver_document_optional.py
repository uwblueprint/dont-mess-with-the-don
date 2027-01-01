"""make the signed waiver document optional

Revision ID: d5a9c3f7e182
Revises: d2b7e5f0c394
Create Date: 2027-01-01

A waiver accepted with the checkbox at sign-up has no signed file. Downgrading stores an
empty key for those rows, and upgrading again turns empty keys back into NULL.
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = "d5a9c3f7e182"
down_revision = "d2b7e5f0c394"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("waiver_signed", "document_key", nullable=True)
    op.execute("UPDATE waiver_signed SET document_key = NULL WHERE document_key = ''")


def downgrade():
    op.execute("UPDATE waiver_signed SET document_key = '' WHERE document_key IS NULL")
    op.alter_column("waiver_signed", "document_key", nullable=False)
