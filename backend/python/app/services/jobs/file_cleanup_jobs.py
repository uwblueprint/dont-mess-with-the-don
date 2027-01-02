"""Delete stored files that nothing uses anymore."""

from sqlalchemy import delete
from sqlmodel import col, select

from app import models
from app.dependencies.services import get_logger, get_storage_service
from app.models.unused_file import UnusedFile
from app.services.implementations.unconfigured_storage_service import UnconfiguredStorageService
from app.utilities.unused_files import bucket_to_delete_from


async def delete_unused_files() -> int:
    """Delete every noted file that is really unused. Returns how many."""
    logger = get_logger()

    if models.async_session_maker_instance is None:
        logger.error("Database session maker not initialized")
        return 0

    storage = get_storage_service()
    if isinstance(storage, UnconfiguredStorageService):
        return 0

    deleted = 0
    try:
        async with models.async_session_maker_instance() as session:
            notes = (await session.execute(select(UnusedFile.id, UnusedFile.key))).all()
            for note_id, key in notes:
                bucket = await bucket_to_delete_from(session, key)
                if bucket is not None:
                    try:
                        await storage.delete_file(key, bucket)
                    except Exception as e:
                        logger.warning(f"Could not delete {key}, will try again. Reason = {e}")
                        continue
                    deleted += 1
                await session.execute(delete(UnusedFile).where(col(UnusedFile.id) == note_id))
                await session.commit()
    except Exception as e:
        logger.error(f"Error deleting unused files: {e}", exc_info=True)
        raise

    logger.info(f"Deleted {deleted} unused file(s)")
    return deleted
