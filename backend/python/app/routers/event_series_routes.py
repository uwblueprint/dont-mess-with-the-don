from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import require_admin
from app.dependencies.services import get_event_series_service, get_storage_service
from app.models import get_session
from app.models.enum import EventSeriesStatusEnum
from app.models.event_series import EventSeriesCreate, EventSeriesRead, EventSeriesUpdate
from app.serializers.event_series import event_series_read
from app.services.implementations.event_series_service import EventSeriesService
from app.services.interfaces.storage_service import IStorageService
from app.services.jobs.event_generation_jobs import generate_recurring_events
from app.utilities.references import UnknownIdError
from app.utilities.registration_window import RegistrationWindowError

router = APIRouter(
    prefix="/event-series", tags=["event-series"], dependencies=[Depends(require_admin)]
)


@router.get("/", response_model=list[EventSeriesRead])
async def get_event_series_list(
    session: AsyncSession = Depends(get_session),
    event_series_service: EventSeriesService = Depends(get_event_series_service),
    storage: IStorageService = Depends(get_storage_service),
) -> list[EventSeriesRead]:
    try:
        event_series_list = await event_series_service.get_event_series_list(session)
        return [event_series_read(s, storage) for s in event_series_list]
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e


@router.get("/{event_series_id}", response_model=EventSeriesRead)
async def get_event_series(
    event_series_id: UUID,
    session: AsyncSession = Depends(get_session),
    event_series_service: EventSeriesService = Depends(get_event_series_service),
    storage: IStorageService = Depends(get_storage_service),
) -> EventSeriesRead:
    try:
        event_series = await event_series_service.get_event_series(session, event_series_id)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e
    if not event_series:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Event series with id {event_series_id} not found",
        )
    return event_series_read(event_series, storage)


@router.post("/", response_model=EventSeriesRead, status_code=status.HTTP_201_CREATED)
async def create_event_series(
    event_series: EventSeriesCreate,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    event_series_service: EventSeriesService = Depends(get_event_series_service),
    storage: IStorageService = Depends(get_storage_service),
) -> EventSeriesRead:
    try:
        created_event_series = await event_series_service.create_event_series(session, event_series)
        if event_series.event_status == EventSeriesStatusEnum.PUBLISHED:
            background_tasks.add_task(generate_recurring_events)
        return event_series_read(created_event_series, storage)
    except UnknownIdError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e


@router.patch("/{event_series_id}", response_model=EventSeriesRead)
async def update_event_series(
    event_series_id: UUID,
    event_series: EventSeriesUpdate,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
    event_series_service: EventSeriesService = Depends(get_event_series_service),
    storage: IStorageService = Depends(get_storage_service),
) -> EventSeriesRead:
    try:
        updated_event_series = await event_series_service.update_event_series(
            session, event_series_id, event_series
        )
    except (RegistrationWindowError, UnknownIdError) as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e
    if not updated_event_series:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Event series with id {event_series_id} not found",
        )
    if event_series.event_status == EventSeriesStatusEnum.PUBLISHED:
        background_tasks.add_task(generate_recurring_events)
    return event_series_read(updated_event_series, storage)


@router.delete("/{event_series_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_event_series(
    event_series_id: UUID,
    session: AsyncSession = Depends(get_session),
    event_series_service: EventSeriesService = Depends(get_event_series_service),
) -> None:
    try:
        success = await event_series_service.delete_event_series(session, event_series_id)
    except IntegrityError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This series has events, so it can't be deleted. Turn it off instead",
        ) from e
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Event series with id {event_series_id} not found",
        )
