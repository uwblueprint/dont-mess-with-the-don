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
