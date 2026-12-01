"""remove manual_approve from eventregistrationtypeenum

Manual approval was dropped: strikes + positive confirmation replace staff vetting.
Any series still set to manual_approve becomes auto_approve.

Revision ID: e5b7a2c4d813
Revises: fd23c0ac9d6b
Create Date: 2026-11-30

"""

from alembic import op

revision = "e5b7a2c4d813"
down_revision = "fd23c0ac9d6b"
branch_labels = None
depends_on = None


def _replace_enum(values: str) -> None:
    op.execute("ALTER TYPE eventregistrationtypeenum RENAME TO eventregistrationtypeenum_old")
    op.execute(f"CREATE TYPE eventregistrationtypeenum AS ENUM ({values})")
    op.execute(
        "ALTER TABLE event_series ALTER COLUMN registration_type "
        "TYPE eventregistrationtypeenum USING registration_type::text::eventregistrationtypeenum"
    )
    op.execute("DROP TYPE eventregistrationtypeenum_old")


def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        "UPDATE event_series SET registration_type = 'auto_approve' "
        "WHERE registration_type = 'manual_approve'"
    )
    _replace_enum("'lottery', 'auto_approve', 'dropin'")


def downgrade():
    if op.get_bind().dialect.name != "postgresql":
        return
    _replace_enum("'lottery', 'auto_approve', 'manual_approve', 'dropin'")
