"""remember which day of its series each event is for

Revision ID: c7d3f1a8e524
Revises: b7d3f1a8c025
Create Date: 2027-01-01

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "c7d3f1a8e524"
down_revision = "b7d3f1a8c025"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("events", sa.Column("series_date", sa.Date(), nullable=True))
    # If a series already has two events on one day, only the older one gets the date
    op.execute(
        """
        UPDATE events SET series_date = start_datetime::date
        WHERE id IN (
            SELECT DISTINCT ON (event_series_id, start_datetime::date) id
            FROM events
            WHERE event_series_id IS NOT NULL
            ORDER BY event_series_id, start_datetime::date, created_at, id
        )
        """
    )
    op.drop_constraint("uq_events_event_series_start_datetime", "events", type_="unique")
    op.create_unique_constraint(
        "uq_events_event_series_series_date", "events", ["event_series_id", "series_date"]
    )


def downgrade():
    op.drop_constraint("uq_events_event_series_series_date", "events", type_="unique")
    op.create_unique_constraint(
        "uq_events_event_series_start_datetime", "events", ["event_series_id", "start_datetime"]
    )
    op.drop_column("events", "series_date")
