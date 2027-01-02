"""Email people about their registrations, and release the spots nobody confirmed."""

from datetime import datetime

from app import models
from app.dependencies.services import (
    get_confirmation_service,
    get_logger,
    get_notification_service,
)
from app.services.implementations.check_in_service import toronto_now


async def send_due_emails(now: datetime | None = None) -> int:
    """Release overdue spots, ask people with strikes to confirm, then send every due email.

    In that order, so whoever gets a spot or has to confirm is emailed in the same run.
    """
    logger = get_logger()

    if models.async_session_maker_instance is None:
        logger.error("Database session maker not initialized")
        return 0

    try:
        async with models.async_session_maker_instance() as session:
            confirmation_service = get_confirmation_service()
            started_at = now or toronto_now()
            released = await confirmation_service.release_unconfirmed(session, started_at)
            await confirmation_service.ask_people_with_strikes(session, started_at)
            sent = await get_notification_service().send_due_emails(session, now)
            logger.info(f"Released {released} spot(s) and sent {sent} email(s)")
            return sent
    except Exception as e:
        logger.error(f"Error sending emails: {e}", exc_info=True)
        raise
