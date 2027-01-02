from datetime import date, datetime, time
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi import status as http_status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies.auth import (
    ensure_can_act_for,
    get_current_user,
    get_optional_user,
    is_admin,
    require_admin,
)
from app.dependencies.services import (
    get_event_service,
    get_form_submission_service,
    get_storage_service,
    get_waiver_service,
)
from app.models import get_session
from app.models.enum import EventStatusEnum
from app.models.event import EventCheckInLink, EventCreate, EventRead, EventUpdate
from app.models.form_submission import FormSubmissionRead
from app.models.user import User
from app.models.waiver_signed import EventWaiverRead
from app.models.waiver_template import WaiverTemplate
from app.serializers.event import event_read
from app.serializers.waiver_template import waiver_template_read
from app.services.implementations.event_service import (
    EventService,
    LotteryDrawRefusedError,
    RegistrationTypeLockedError,
    SeriesEventDeleteRefusedError,
    UnpublishRefusedError,
)
from app.services.implementations.form_submission_service import FormSubmissionService
from app.services.implementations.waiver_service import WaiverService
from app.services.interfaces.storage_service import IStorageService
from app.utilities.photo_access import get_event_ids_with_visible_photos
from app.utilities.publishing import PublishAtError, can_see_event
from app.utilities.references import UnknownIdError
from app.utilities.registration_window import EventTimesError, RegistrationWindowError
from app.utilities.spots import get_spot_counts

router = APIRouter(prefix="/events", tags=["events"])


@router.get("", response_model=list[EventRead])
async def get_events(
    status: EventStatusEnum | None = None,
    event_type: UUID | None = None,
    location: str | None = None,
    starts_after: date | None = None,
    starts_before: date | None = None,
    session: AsyncSession = Depends(get_session),
    event_service: EventService = Depends(get_event_service),
    storage: IStorageService = Depends(get_storage_service),
    current_user: User | None = Depends(get_optional_user),
    include_keys: bool = Depends(is_admin),
) -> list[EventRead]:
    """Retrieve all events. Drafts and scheduled events are only for admins"""
    try:
        starts_after_datetime = (
            datetime.combine(starts_after, time.min) if starts_after is not None else None
        )
        starts_before_datetime = (
            datetime.combine(starts_before, time.max) if starts_before is not None else None
        )
        events = await event_service.get_events(
            session,
            status=status,
            event_type=event_type,
            location=location,
            starts_after=starts_after_datetime,
            starts_before=starts_before_datetime,
        )
        events = [e for e in events if can_see_event(current_user, e)]
        event_ids = [e.id for e in events]
        # Post-event photos only for admins and each event's attendees
        visible_photo_event_ids = await get_event_ids_with_visible_photos(
            session, current_user, event_ids
        )
        spots = await get_spot_counts(session, event_ids)
        return [
            event_read(
                e,
                storage,
                include_photos=e.id in visible_photo_event_ids,
                include_keys=include_keys,
                spots=spots[e.id],
            )
            for e in events
        ]
    except Exception as e:
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e


@router.post(
    "",
    response_model=EventRead,
    status_code=http_status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
async def create_event(
    event: EventCreate,
    session: AsyncSession = Depends(get_session),
    event_service: EventService = Depends(get_event_service),
    storage: IStorageService = Depends(get_storage_service),
) -> EventRead:
    """Create a new event"""
    try:
        created_event = await event_service.create_event(session, event)
        return event_read(created_event, storage, include_photos=True, include_keys=True)
    except (PublishAtError, UnknownIdError) as e:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)
        ) from e
    except Exception as e:
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e


@router.get("/{event_id}", response_model=EventRead)
async def get_event(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    event_service: EventService = Depends(get_event_service),
    storage: IStorageService = Depends(get_storage_service),
    current_user: User | None = Depends(get_optional_user),
    include_keys: bool = Depends(is_admin),
) -> EventRead:
    """Get a single event by ID"""
    event = await event_service.get_event(session, event_id)
    if not event or not can_see_event(current_user, event):
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Event with id {event_id} not found",
        )
    visible_photo_event_ids = await get_event_ids_with_visible_photos(
        session, current_user, [event.id]
    )
    spots = await get_spot_counts(session, [event.id])
    return event_read(
        event,
        storage,
        include_photos=event.id in visible_photo_event_ids,
        include_keys=include_keys,
        spots=spots[event.id],
    )


@router.get(
    "/{event_id}/feedback",
    response_model=list[FormSubmissionRead],
    dependencies=[Depends(require_admin)],
)
async def get_event_feedback(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    form_submission_service: FormSubmissionService = Depends(get_form_submission_service),
) -> list[FormSubmissionRead]:
    """Get all feedback submitted for an event"""
    try:
        feedback = await form_submission_service.get_event_feedback(session, event_id)
    except Exception as e:
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e
    if feedback is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Event with id {event_id} not found",
        )
    return [FormSubmissionRead.model_validate(submission) for submission in feedback]


@router.get(
    "/{event_id}/check-in-link",
    response_model=EventCheckInLink,
    dependencies=[Depends(require_admin)],
)
async def get_event_check_in_link(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    event_service: EventService = Depends(get_event_service),
) -> EventCheckInLink:
    """Get the frontend check-in link for an event (the URL its QR code encodes)"""
    event = await event_service.get_event(session, event_id)
    if not event:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Event with id {event_id} not found",
        )
    query = urlencode({"event": str(event.id), "token": event.check_in_token})
    return EventCheckInLink(url=f"{settings.frontend_url.rstrip('/')}/check-in?{query}")


@router.get("/{event_id}/waiver", response_model=EventWaiverRead)
async def get_event_waiver(
    event_id: UUID,
    user_id: int | None = None,
    session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
    event_service: EventService = Depends(get_event_service),
    waiver_service: WaiverService = Depends(get_waiver_service),
    storage: IStorageService = Depends(get_storage_service),
) -> EventWaiverRead:
    """The event's waiver, and whether you (or `user_id`) have to accept it to sign up"""
    if user_id is None:
        assert current_user.id is not None
        user_id = current_user.id
    await ensure_can_act_for(session, current_user, user_id)
    event = await event_service.get_event(session, event_id)
    if not event or not can_see_event(current_user, event):
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Event with id {event_id} not found",
        )
    if event.waiver_template_id is None:
        return EventWaiverRead(needs_acceptance=False, waiver_template_id=None, document_url=None)
    template = await session.get_one(WaiverTemplate, event.waiver_template_id)
    not_covered = await waiver_service.people_not_covered(session, event, [user_id])
    return EventWaiverRead(
        needs_acceptance=user_id in not_covered,
        waiver_template_id=template.id,
        document_url=waiver_template_read(template, storage).document_url,
    )


@router.patch("/{event_id}", response_model=EventRead, dependencies=[Depends(require_admin)])
async def update_event(
    event_id: UUID,
    event: EventUpdate,
    session: AsyncSession = Depends(get_session),
    event_service: EventService = Depends(get_event_service),
    storage: IStorageService = Depends(get_storage_service),
) -> EventRead:
    """Update an existing event"""
    try:
        updated_event = await event_service.update_event(session, event_id, event)
    except (EventTimesError, RegistrationWindowError, PublishAtError, UnknownIdError) as e:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)
        ) from e
    except (RegistrationTypeLockedError, UnpublishRefusedError) as e:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(e)) from e
    if not updated_event:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Event with id {event_id} not found",
        )
    spots = await get_spot_counts(session, [updated_event.id])
    return event_read(
        updated_event,
        storage,
        include_photos=True,
        include_keys=True,
        spots=spots[updated_event.id],
    )


@router.post(
    "/{event_id}/lottery/draw", response_model=EventRead, dependencies=[Depends(require_admin)]
)
async def draw_lottery(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    event_service: EventService = Depends(get_event_service),
    storage: IStorageService = Depends(get_storage_service),
) -> EventRead:
    """Draw a lottery once its entries have closed. It can't be undone"""
    try:
        event = await event_service.draw_lottery(session, event_id)
    except LotteryDrawRefusedError as e:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(e)) from e
    if not event:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Event with id {event_id} not found",
        )
    spots = await get_spot_counts(session, [event.id])
    return event_read(event, storage, include_photos=True, include_keys=True, spots=spots[event.id])


@router.delete(
    "/{event_id}",
    status_code=http_status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_admin)],
)
async def delete_event(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    event_service: EventService = Depends(get_event_service),
) -> None:
    """Delete an event"""
    try:
        success = await event_service.delete_event(session, event_id)
    except SeriesEventDeleteRefusedError as e:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(e)) from e
    except IntegrityError as e:
        # e.g. signed waivers (legal records) or registrations still point at this event
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="Event has records that must be kept (such as signed waivers)",
        ) from e
    if not success:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Event with id {event_id} not found",
        )
