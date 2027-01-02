from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import is_admin, require_admin
from app.dependencies.services import get_event_type_service, get_storage_service
from app.models import get_session
from app.models.event_type import EventTypeCreate, EventTypeRead, EventTypeUpdate
from app.serializers.event_type import event_type_read
from app.services.implementations.event_type_service import EventTypeService
from app.services.interfaces.storage_service import IStorageService
from app.utilities.references import UnknownIdError
from app.utilities.registration_window import RegistrationWindowError

router = APIRouter(prefix="/event-types", tags=["event-types"])


@router.get("/", response_model=list[EventTypeRead])
async def get_event_types(
    session: AsyncSession = Depends(get_session),
    event_type_service: EventTypeService = Depends(get_event_type_service),
    storage: IStorageService = Depends(get_storage_service),
    include_keys: bool = Depends(is_admin),
) -> list[EventTypeRead]:
    """Retrieve all event types"""
    event_types = await event_type_service.get_event_types(session)
    return [event_type_read(t, storage, include_keys=include_keys) for t in event_types]


@router.get("/{event_type_id}", response_model=EventTypeRead)
async def get_event_type(
    event_type_id: UUID,
    session: AsyncSession = Depends(get_session),
    event_type_service: EventTypeService = Depends(get_event_type_service),
    storage: IStorageService = Depends(get_storage_service),
    include_keys: bool = Depends(is_admin),
) -> EventTypeRead:
    """Get a single event type by ID"""
    event_type = await event_type_service.get_event_type(session, event_type_id)
    if not event_type:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"EventType with id {event_type_id} not found",
        )
    return event_type_read(event_type, storage, include_keys=include_keys)


@router.post(
    "/",
    response_model=EventTypeRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
async def create_event_type(
    event_type_data: EventTypeCreate,
    session: AsyncSession = Depends(get_session),
    event_type_service: EventTypeService = Depends(get_event_type_service),
    storage: IStorageService = Depends(get_storage_service),
) -> EventTypeRead:
    """Create a new event type"""
    try:
        created_event_type = await event_type_service.create_event_type(session, event_type_data)
        return event_type_read(created_event_type, storage, include_keys=True)
    except UnknownIdError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create event type",
        ) from e


@router.patch(
    "/{event_type_id}", response_model=EventTypeRead, dependencies=[Depends(require_admin)]
)
async def update_event_type(
    event_type_id: UUID,
    event_type_data: EventTypeUpdate,
    session: AsyncSession = Depends(get_session),
    event_type_service: EventTypeService = Depends(get_event_type_service),
    storage: IStorageService = Depends(get_storage_service),
) -> EventTypeRead:
    """Update an existing event type"""
    try:
        updated_event_type = await event_type_service.update_event_type(
            session, event_type_id, event_type_data
        )
    except (RegistrationWindowError, UnknownIdError) as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update event type",
        ) from e

    if not updated_event_type:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"EventType with id {event_type_id} not found",
        )
    return event_type_read(updated_event_type, storage, include_keys=True)


@router.delete(
    "/{event_type_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_admin)],
)
async def delete_event_type(
    event_type_id: UUID,
    session: AsyncSession = Depends(get_session),
    event_type_service: EventTypeService = Depends(get_event_type_service),
) -> None:
    """Delete an event type by ID"""
    try:
        deleted = await event_type_service.delete_event_type(session, event_type_id)
    except IntegrityError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This event type has events or series, so it can't be deleted",
        ) from e
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete event type",
        ) from e

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"EventType with id {event_type_id} not found",
        )
