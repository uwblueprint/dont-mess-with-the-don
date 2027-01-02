from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import require_admin
from app.dependencies.services import get_roster_service
from app.models import get_session
from app.models.roster import RosterRead
from app.services.implementations.check_in_service import EventNotFoundError
from app.services.implementations.roster_service import RosterService
from app.utilities.csv_response import CSVResponse, csv_response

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


@router.get("/{event_id}/roster/export", response_class=CSVResponse)
async def export_roster(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    roster_service: RosterService = Depends(get_roster_service),
) -> CSVResponse:
    """The roster as a CSV file, with contact details (admin)"""
    try:
        roster = await roster_service.get_roster(session, event_id)
    except EventNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    contacts = await roster_service.get_contacts(session, roster)
    return csv_response(
        "roster.csv",
        {
            "First name": lambda person: person.first_name,
            "Last name": lambda person: person.last_name,
            "Guardian": lambda person: person.guardian_name,
            "Email": lambda person: contacts[person.user_id].email,
            "Phone number": lambda person: contacts[person.user_id].phone_number,
            "Status": lambda person: (
                person.status.value.replace("_", " ").capitalize()
                if person.status
                else "Not registered"
            ),
            "Checked in": lambda person: person.attended_at,
        },
        roster.people,
    )
