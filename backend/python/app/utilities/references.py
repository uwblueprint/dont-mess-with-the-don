"""Checks the ids that events, event types and series point to."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.event_series import EventSeries
from app.models.event_type import EventType
from app.models.waiver_template import WaiverTemplate

REFERENCES: dict[str, tuple[type[EventType | EventSeries | WaiverTemplate], str]] = {
    "event_type_id": (EventType, "event type"),
    "event_series_id": (EventSeries, "event series"),
    "waiver_template_id": (WaiverTemplate, "waiver"),
}


class UnknownIdError(ValueError):
    """The request points to something that doesn't exist, or was deleted in the meantime."""


async def check_ids_exist(session: AsyncSession, data: dict[str, Any]) -> None:
    """Raises UnknownIdError if `data` has the id of a missing event type, series or waiver."""
    for field, (model, name) in REFERENCES.items():
        item_id = data.get(field)
        if item_id is not None and await session.get(model, item_id) is None:
            raise UnknownIdError(f"This {name} doesn't exist: {item_id}")
