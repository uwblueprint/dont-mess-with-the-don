"""Finding stored files that nothing uses anymore.

Whatever stops using a file calls `note_unused_files` in the same transaction. The
`delete_unused_files` job then deletes the file, unless something else still uses it.
"""

import re
from uuid import UUID

from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.enum import BucketVisibility
from app.models.event import Event
from app.models.event_series import EventSeries
from app.models.event_type import EventType
from app.models.unused_file import UnusedFile
from app.models.user import User

# The keys the upload routes create
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_FILE = rf"{_UUID}\.[a-z]+"
_HEADLINE_IMAGE = re.compile(rf"headline-images/{_FILE}")
_EVENT_PHOTO = re.compile(rf"events/({_UUID})/photos/{_FILE}")
_PROFILE_PIC = re.compile(rf"users/[0-9]+/profile-pic/{_FILE}")


def note_unused_files(session: AsyncSession, keys: set[str]) -> None:
    """Stage files for deletion; the caller commits."""
    session.add_all(UnusedFile(key=key) for key in keys)


async def bucket_to_delete_from(session: AsyncSession, key: str) -> BucketVisibility | None:
    """The file's bucket. None if it's still used, or isn't a kind of file we delete.

    Going by the key, not by what noted it, means a signed waiver can never be deleted.
    """
    if _HEADLINE_IMAGE.fullmatch(key):
        # One query, so an image being copied from a series to its events is always seen
        used = await session.scalar(
            select(
                or_(
                    *(
                        select(model.id).where(col(model.headline_image_key) == key).exists()
                        for model in (Event, EventSeries, EventType)
                    )
                )
            )
        )
        return None if used else BucketVisibility.PUBLIC
    if photo := _EVENT_PHOTO.fullmatch(key):
        photos = await session.scalar(
            select(Event.post_event_photo_keys).where(Event.id == UUID(photo[1]))
        )
        return None if key in (photos or []) else BucketVisibility.PRIVATE
    if _PROFILE_PIC.fullmatch(key):
        used = await session.scalar(
            select(select(User.id).where(User.profile_pic_key == key).exists())
        )
        return None if used else BucketVisibility.PRIVATE
    return None
