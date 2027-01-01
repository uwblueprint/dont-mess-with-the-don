from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import require_admin
from app.dependencies.services import get_roster_service
from app.models import get_session
from app.models.roster import RosterRead
from app.services.implementations.check_in_service import EventNotFoundError
from app.services.implementations.roster_service import RosterService

router = APIRouter(prefix="/events", tags=["roster"], dependencies=[Depends(require_admin)])


@router.get("/{event_id}/roster", response_model=RosterRead)
async def get_roster(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    roster_service: RosterService = Depends(get_roster_service),
) -> RosterRead:
    """Everyone registered for an event, everyone who came, and the totals (admin)"""
    try:
        return await roster_service.get_roster(session, event_id)
    except EventNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
