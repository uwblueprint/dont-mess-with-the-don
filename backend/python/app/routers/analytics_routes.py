from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import require_admin
from app.dependencies.services import get_analytics_service
from app.models import get_session
from app.models.analytics import (
    AnalyticsSummary,
    PastEventRead,
    PeopleFilters,
    PersonDetailRead,
    PersonRead,
)
from app.services.implementations.analytics_service import (
    AnalyticsService,
    PastEventNotFoundError,
    PersonNotFoundError,
)
from app.services.implementations.check_in_service import toronto_now
from app.utilities.csv_response import CSVResponse, csv_response

router = APIRouter(prefix="/analytics", tags=["analytics"], dependencies=[Depends(require_admin)])


@router.get("/summary", response_model=AnalyticsSummary)
async def get_summary(
    session: AsyncSession = Depends(get_session),
    analytics_service: AnalyticsService = Depends(get_analytics_service),
) -> AnalyticsSummary:
    """Totals for all past events and all people (admin)"""
    return await analytics_service.get_summary(session, toronto_now())


@router.get("/events", response_model=list[PastEventRead])
async def get_past_events(
    session: AsyncSession = Depends(get_session),
    analytics_service: AnalyticsService = Depends(get_analytics_service),
) -> list[PastEventRead]:
    """Past events and how many people came, newest first (admin)"""
    return await analytics_service.get_past_events(session, toronto_now())


@router.get("/events/export", response_class=CSVResponse)
async def export_past_events(
    session: AsyncSession = Depends(get_session),
    analytics_service: AnalyticsService = Depends(get_analytics_service),
) -> CSVResponse:
    """The list of past events as a CSV file (admin)"""
    return csv_response(
        "events.csv",
        {
            "Event": lambda event: event.name,
            "Start": lambda event: event.start_datetime,
            "Location": lambda event: event.location,
            "Capacity": lambda event: event.capacity,
            "Registered": lambda event: event.registered,
            "Attended": lambda event: event.attended,
            "No-shows": lambda event: event.no_shows,
        },
        await analytics_service.get_past_events(session, toronto_now()),
    )


@router.get("/events/{event_id}", response_model=PastEventRead)
async def get_past_event(
    event_id: UUID,
    session: AsyncSession = Depends(get_session),
    analytics_service: AnalyticsService = Depends(get_analytics_service),
) -> PastEventRead:
    """One past event. Its people are in the roster, and its answers in the feedback (admin)"""
    try:
        return await analytics_service.get_past_event(session, toronto_now(), event_id)
    except PastEventNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@router.get("/people", response_model=list[PersonRead])
async def get_people(
    filters: Annotated[PeopleFilters, Query()],
    session: AsyncSession = Depends(get_session),
    analytics_service: AnalyticsService = Depends(get_analytics_service),
) -> list[PersonRead]:
    """Everyone with a profile, by last name (admin)"""
    return await analytics_service.get_people(session, toronto_now(), filters)


@router.get("/people/export", response_class=CSVResponse)
async def export_people(
    filters: Annotated[PeopleFilters, Query()],
    session: AsyncSession = Depends(get_session),
    analytics_service: AnalyticsService = Depends(get_analytics_service),
) -> CSVResponse:
    """The list of people as a CSV file, with the same filters (admin)"""
    return csv_response(
        "people.csv",
        {
            "First name": lambda person: person.first_name,
            "Last name": lambda person: person.last_name,
            "Guardian": lambda person: person.guardian_name,
            "Email": lambda person: person.email,
            "Phone number": lambda person: person.phone_number,
            "Age": lambda person: person.age,
            "Gender": lambda person: person.gender,
            "City": lambda person: person.city,
            "Events attended": lambda person: person.events_attended,
            "No-shows": lambda person: person.no_shows,
            "Active strikes": lambda person: person.active_strikes,
        },
        await analytics_service.get_people(session, toronto_now(), filters),
    )


@router.get("/people/{user_id}", response_model=PersonDetailRead)
async def get_person(
    user_id: int,
    session: AsyncSession = Depends(get_session),
    analytics_service: AnalyticsService = Depends(get_analytics_service),
) -> PersonDetailRead:
    """One person and their past events (admin)"""
    try:
        return await analytics_service.get_person(session, toronto_now(), user_id)
    except PersonNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
