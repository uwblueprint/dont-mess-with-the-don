from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import get_current_user
from app.dependencies.services import get_my_events_service, get_storage_service
from app.models import get_session
from app.models.my_events import MyEventsRead
from app.models.user import User
from app.services.implementations.check_in_service import toronto_now
from app.services.implementations.my_events_service import MyEventsService
from app.services.interfaces.storage_service import IStorageService

router = APIRouter(prefix="/users/me/events", tags=["my events"])


@router.get("", response_model=MyEventsRead)
async def get_my_events(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    my_events_service: MyEventsService = Depends(get_my_events_service),
    storage: IStorageService = Depends(get_storage_service),
) -> MyEventsRead:
    """Upcoming and attended events of the caller and their children"""
    return await my_events_service.get_my_events(session, current_user, storage, toronto_now())
