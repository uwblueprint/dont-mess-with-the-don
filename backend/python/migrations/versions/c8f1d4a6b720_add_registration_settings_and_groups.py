"""add registration settings and sign-up groups

Revision ID: c8f1d4a6b720
Revises: edabae5a8f45
Create Date: 2027-01-01

Adds the registration settings to events, with defaults for them on event types and
series, and registrations.group_id, shared by everyone in one sign-up. Each existing
registration gets its own group, and existing lottery series close 24 hours before each event.

Also allows only one active registration per person and event. Existing duplicates are
resolved first: the newest stays and the others are cancelled. Downgrading drops the
index but does not restore the cancelled duplicates.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "c8f1d4a6b720"
down_revision = "edabae5a8f45"
branch_labels = None
depends_on = None


registration_type = postgresql.ENUM(name="eventregistrationtypeenum", create_type=False)
sign_up_mode = postgresql.ENUM(
    "individual", "child_only", "group", name="signupmodeenum", create_type=False
)


def _add_required_column(table, name, type_, default):
    """Add a NOT NULL column, filling existing rows but leaving no default behind"""
    op.add_column(table, sa.Column(name, type_, nullable=False, server_default=default))
    op.alter_column(table, name, server_default=None)


def upgrade():
    sign_up_mode.create(op.get_bind())

    for table in ("events", "event_types"):
        _add_required_column(table, "registration_type", registration_type, "auto_approve")
        _add_required_column(table, "max_waitlist", sa.Integer(), "0")
    for table in ("events", "event_types", "event_series"):
        _add_required_column(table, "sign_up_mode", sign_up_mode, "group")
        op.add_column(table, sa.Column("max_children", sa.Integer(), nullable=True))
    for name in ("registration_opens_at", "registration_closes_at", "lottery_drawn_at"):
        op.add_column("events", sa.Column(name, sa.DateTime(), nullable=True))
    for table in ("event_types", "event_series"):
        for name in ("registration_opens_hours_before", "registration_closes_hours_before"):
            op.add_column(table, sa.Column(name, sa.Integer(), nullable=True))
    # A lottery has to close before the event starts
    op.execute(
        "UPDATE event_series SET registration_closes_hours_before = 24 "
        "WHERE registration_type = 'lottery'"
    )

    op.add_column("registrations", sa.Column("group_id", sa.Uuid(), nullable=True))
    # gen_random_uuid() is only built in from Postgres 13
    op.execute("UPDATE registrations SET group_id = md5(random()::text || id::text)::uuid")
    op.alter_column("registrations", "group_id", nullable=False)

    op.execute(
        """
        UPDATE registrations
        SET status = 'cancelled', cancelled_at = now() AT TIME ZONE 'America/Toronto'
        WHERE id IN (
            SELECT id
            FROM (
                SELECT
                    id,
                    row_number() OVER (
                        PARTITION BY user_id, event_instance_id
                        ORDER BY registered_at DESC, id DESC
                    ) AS position
                FROM registrations
                WHERE status <> 'cancelled'
            ) ranked
            WHERE position > 1
        )
        """
    )
    op.create_index(
        "uq_registrations_user_event_active",
        "registrations",
        ["user_id", "event_instance_id"],
        unique=True,
        postgresql_where=sa.text("status <> 'cancelled'"),
    )


def downgrade():
    op.drop_index("uq_registrations_user_event_active", table_name="registrations")
    op.drop_column("registrations", "group_id")

    for table in ("event_series", "event_types"):
        for name in ("registration_closes_hours_before", "registration_opens_hours_before"):
            op.drop_column(table, name)
    for name in ("lottery_drawn_at", "registration_closes_at", "registration_opens_at"):
        op.drop_column("events", name)
    for table in ("event_series", "event_types", "events"):
        op.drop_column(table, "max_children")
        op.drop_column(table, "sign_up_mode")
    for table in ("event_types", "events"):
        op.drop_column(table, "max_waitlist")
        op.drop_column(table, "registration_type")

    sign_up_mode.drop(op.get_bind())
