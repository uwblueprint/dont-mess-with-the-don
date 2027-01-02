"""remember when people declined to confirm, or lost their spot for not answering

Revision ID: d8e4a1c6b935
Revises: c7d3f1a8e524
Create Date: 2027-01-01

"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "d8e4a1c6b935"
down_revision = "c7d3f1a8e524"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TYPE confirmationrequeststatusenum ADD VALUE 'declined'")
    op.execute("ALTER TYPE confirmationrequeststatusenum ADD VALUE 'released'")


def downgrade():
    # Their registrations stay cancelled
    op.execute(
        "UPDATE confirmation_requests SET email_status = 'sent' "
        "WHERE email_status IN ('declined', 'released')"
    )
    # Postgres can't remove a value from an enum, so replace it
    op.execute(
        "ALTER TYPE confirmationrequeststatusenum RENAME TO confirmationrequeststatusenum_old"
    )
    op.execute(
        "CREATE TYPE confirmationrequeststatusenum AS ENUM "
        "('pending', 'failed', 'sent', 'confirmed')"
    )
    op.execute(
        "ALTER TABLE confirmation_requests ALTER COLUMN email_status "
        "TYPE confirmationrequeststatusenum USING email_status::text::confirmationrequeststatusenum"
    )
    op.execute("DROP TYPE confirmationrequeststatusenum_old")
