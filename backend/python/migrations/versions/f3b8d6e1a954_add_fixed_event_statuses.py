"""add fixed event statuses, scheduled publishing and series start dates

Revision ID: f3b8d6e1a954
Revises: f4b8d1c6a290
Create Date: 2027-01-01

Statuses outside the fixed set become draft, so nothing becomes public by guessing. That
includes scheduled events, which have no publishing date yet. Downgrading keeps the new values.

UNTIL in a series' rule now needs a time. A bare date gets the end of that day.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "f3b8d6e1a954"
down_revision = "f4b8d1c6a290"
branch_labels = None
depends_on = None


event_status = postgresql.ENUM(
    "draft",
    "scheduled",
    "published",
    "completed",
    "cancelled",
    name="eventstatusenum",
    create_type=False,
)
series_status = postgresql.ENUM(
    "draft", "published", name="eventseriesstatusenum", create_type=False
)


def _use_enum(table, type_, kept):
    """Keep the `kept` statuses, ignoring case and spaces, and turn the rest into draft"""
    op.alter_column(
        table,
        "event_status",
        type_=type_,
        postgresql_using=(
            f"(CASE WHEN lower(trim(event_status)) IN ({kept}) "
            f"THEN lower(trim(event_status)) ELSE 'draft' END)::{type_.name}"
        ),
    )


def upgrade():
    event_status.create(op.get_bind())
    series_status.create(op.get_bind())
    _use_enum("events", event_status, "'published', 'completed', 'cancelled'")
    _use_enum("event_series", series_status, "'published'")

    op.add_column("events", sa.Column("publish_at", sa.DateTime(), nullable=True))
    op.add_column("event_series", sa.Column("starts_on", sa.Date(), nullable=True))
    op.execute(
        r"UPDATE event_series SET recurrence = "
        r"regexp_replace(recurrence, '(UNTIL=\d{8})(?!\d|T)', '\1T235959', 'i')"
    )


def downgrade():
    op.drop_column("event_series", "starts_on")
    op.drop_column("events", "publish_at")

    for table, type_ in (("event_series", series_status), ("events", event_status)):
        op.alter_column(
            table,
            "event_status",
            type_=sa.String(length=255),
            postgresql_using="event_status::text",
        )
        type_.drop(op.get_bind())
