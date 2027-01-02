"""Publish scheduled events when their time comes."""

from datetime import datetime

from app import models
from app.dependencies.services import get_event_service, get_logger
from app.services.implementations.check_in_service import toronto_now


async def publish_scheduled_events(now: datetime | None = None) -> int:
    """Publish every scheduled event whose `publish_at` has passed."""
    logger = get_logger()

    if models.async_session_maker_instance is None:
        logger.error("Database session maker not initialized")
        return 0

    try:
        async with models.async_session_maker_instance() as session:
            published = await get_event_service().publish_due_events(session, now or toronto_now())
            logger.info(f"Published {published} scheduled event(s)")
            return published
    except Exception as e:
        logger.error(f"Error publishing scheduled events: {e}", exc_info=True)
        raise
