from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.services import get_confirmation_service
from app.models import get_session
from app.models.confirmation import ConfirmationRead
from app.services.implementations.check_in_service import toronto_now
from app.services.implementations.confirmation_service import (
    AnswerRefusedError,
    ConfirmationNotFoundError,
    ConfirmationService,
)

# Public: whoever has the emailed link may answer, so the random group id is the only key
router = APIRouter(prefix="/confirmations", tags=["confirmations"])


@router.get("/{group_id}", response_model=ConfirmationRead)
async def get_confirmation(
    group_id: UUID,
    session: AsyncSession = Depends(get_session),
    confirmation_service: ConfirmationService = Depends(get_confirmation_service),
) -> ConfirmationRead:
    """What a group is asked to confirm. Never answers, because email scanners open links"""
    try:
        return await confirmation_service.get_confirmation(session, group_id, toronto_now())
    except ConfirmationNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@router.post("/{group_id}/confirm", response_model=ConfirmationRead)
async def confirm(
    group_id: UUID,
    session: AsyncSession = Depends(get_session),
    confirmation_service: ConfirmationService = Depends(get_confirmation_service),
) -> ConfirmationRead:
    """Keep the spots of the whole group"""
    try:
        return await confirmation_service.confirm(session, group_id, toronto_now())
    except ConfirmationNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except AnswerRefusedError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e


@router.post("/{group_id}/decline", response_model=ConfirmationRead)
async def decline(
    group_id: UUID,
    session: AsyncSession = Depends(get_session),
    confirmation_service: ConfirmationService = Depends(get_confirmation_service),
) -> ConfirmationRead:
    """Give up the spots of the whole group, without a strike"""
    try:
        return await confirmation_service.decline(session, group_id, toronto_now())
    except ConfirmationNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except AnswerRefusedError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
