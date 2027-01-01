"""Upload endpoints: check a file, store it in R2 and return its key and URL.

These don't change any rows. Clients send the returned key in the matching create or
update body (e.g. `headline_image_key`, `profile_pic_key`). Save the key, not the URL.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import ensure_can_act_for, get_current_user, require_admin
from app.dependencies.services import get_storage_service
from app.models import get_session
from app.models.event import Event
from app.models.upload import UploadResult
from app.models.user import User
from app.services.interfaces.storage_service import IStorageService
from app.utilities.uploads import (
    HEADLINE_IMAGE,
    POST_EVENT_PHOTO,
    PROFILE_PIC,
    WAIVER_TEMPLATE,
    CheckedUpload,
    check_upload,
    remove_metadata,
    request_body_limit,
    store_checked_batch,
    store_upload,
)

MAX_PHOTOS_PER_REQUEST = 20

router = APIRouter(prefix="/uploads", tags=["uploads"])


@router.post(
    "/headline-image",
    max_body_size=request_body_limit(HEADLINE_IMAGE),
    response_model=UploadResult,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
async def upload_headline_image(
    file: UploadFile = File(...),
    storage: IStorageService = Depends(get_storage_service),
) -> UploadResult:
    """Headline image for an event, event type or series (public)"""
    return await store_upload(file, HEADLINE_IMAGE, "headline-images", storage)


@router.post(
    "/waiver-template",
    max_body_size=request_body_limit(WAIVER_TEMPLATE),
    response_model=UploadResult,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
async def upload_waiver_template(
    file: UploadFile = File(...),
    storage: IStorageService = Depends(get_storage_service),
) -> UploadResult:
    """Blank waiver template PDF (public)"""
    return await store_upload(file, WAIVER_TEMPLATE, "waiver-templates", storage)


@router.post(
    "/events/{event_id}/photos",
    max_body_size=request_body_limit(POST_EVENT_PHOTO, files=MAX_PHOTOS_PER_REQUEST),
    response_model=list[UploadResult],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
async def upload_post_event_photos(
    event_id: UUID,
    files: list[UploadFile] = File(...),
    session: AsyncSession = Depends(get_session),
    storage: IStorageService = Depends(get_storage_service),
) -> list[UploadResult]:
    """Post-event photos for one event (private).

    Every file is checked and has its metadata removed before any is stored, so one bad
    file means nothing is stored.
    This doesn't attach the photos: clients PATCH the event's `post_event_photo_keys`,
    which is where the per-event limit (MAX_PHOTOS_PER_EVENT) is enforced. Counting here
    would block uploading a replacement for a full event before swapping it in.
    """
    if len(files) > MAX_PHOTOS_PER_REQUEST:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Upload at most {MAX_PHOTOS_PER_REQUEST} photos at a time",
        )
    event = await session.get(Event, event_id)
    if event is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Event with id {event_id} not found",
        )
    checked: list[CheckedUpload] = [await check_upload(f, POST_EVENT_PHOTO) for f in files]
    for upload in checked:
        await remove_metadata(upload, POST_EVENT_PHOTO)

    return await store_checked_batch(
        checked, POST_EVENT_PHOTO, f"events/{event_id}/photos", storage
    )


@router.post(
    "/users/{user_id}/profile-pic",
    max_body_size=request_body_limit(PROFILE_PIC),
    response_model=UploadResult,
    status_code=status.HTTP_201_CREATED,
)
async def upload_profile_pic(
    user_id: int,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
    storage: IStorageService = Depends(get_storage_service),
) -> UploadResult:
    """Profile picture for a user (private). The user, their guardian or an admin"""
    await ensure_can_act_for(session, current_user, user_id)
    if await session.get(User, user_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User with id {user_id} not found",
        )
    return await store_upload(file, PROFILE_PIC, f"users/{user_id}/profile-pic", storage)
