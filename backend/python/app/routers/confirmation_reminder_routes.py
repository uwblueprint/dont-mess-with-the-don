from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import require_admin
from app.dependencies.services import get_confirmation_service
from app.models import get_session
from app.models.confirmation import ConfirmationRemindersRead
from app.services.implementations.check_in_service import EventNotFoundError, toronto_now
from app.services.implementations.confirmation_service import (
    ConfirmationService,
    RemindersRefusedError,
)

router = APIRouter(prefix="/events", tags=["confirmations"], dependencies=[Depends(require_admin)])


@router.post(
    "/{event_id}/confirmation-reminders",
    response_model=ConfirmationRemindersRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def request_reminders(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    confirmation_service: ConfirmationService = Depends(get_confirmation_service),
) -> ConfirmationRemindersRead:
    """Have the next email run remind everyone who hasn't confirmed, once an hour at most (admin)"""
    try:
        people = await confirmation_service.request_reminders(session, event_id, toronto_now())
    except EventNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except RemindersRefusedError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    return ConfirmationRemindersRead(people=people)
