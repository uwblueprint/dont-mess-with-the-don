"""Email people about their registrations."""

from datetime import datetime

from app import models
from app.dependencies.services import get_logger, get_notification_service


async def send_due_emails(now: datetime | None = None) -> int:
    """Send every status email and reminder that is due."""
    logger = get_logger()

    if models.async_session_maker_instance is None:
        logger.error("Database session maker not initialized")
        return 0

    try:
        async with models.async_session_maker_instance() as session:
            sent = await get_notification_service().send_due_emails(session, now)
            logger.info(f"Sent {sent} email(s)")
            return sent
    except Exception as e:
        logger.error(f"Error sending emails: {e}", exc_info=True)
        raise
