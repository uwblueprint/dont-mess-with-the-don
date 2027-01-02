from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import ensure_can_act_for, get_current_user, require_admin
from app.dependencies.services import get_registration_service
from app.models import get_session
from app.models.enum import RegistrationStatusEnum, UserRole
from app.models.registration import RegistrationCreate, RegistrationRead, RegistrationUpdate
from app.models.user import User
from app.services.implementations.check_in_service import EventNotFoundError
from app.services.implementations.registration_service import (
    RegistrationChangeRefusedError,
    RegistrationService,
    SignUpRefusedError,
    UserNotFoundError,
)

router = APIRouter(prefix="/registrations", tags=["registrations"])


@router.get("/", response_model=list[RegistrationRead], dependencies=[Depends(require_admin)])
async def get_registrations(
    user_id: int | None = None,
    event_instance_id: UUID | None = None,
    status: RegistrationStatusEnum | None = None,
    session: AsyncSession = Depends(get_session),
    registration_service: RegistrationService = Depends(get_registration_service),
) -> list[RegistrationRead]:
    """Retrieve all registrations, optionally filtered
    by user_id, event_instance_id, and/or status
    """
    try:
        registrations = await registration_service.get_registrations(
            session,
            user_id=user_id,
            event_instance_id=event_instance_id,
            status=status,
        )
        return [RegistrationRead.model_validate(reg) for reg in registrations]
    except Exception as e:
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e


@router.get(
    "/{registration_id}", response_model=RegistrationRead, dependencies=[Depends(require_admin)]
)
async def get_registration(
    registration_id: int,
    session: AsyncSession = Depends(get_session),
    registration_service: RegistrationService = Depends(get_registration_service),
) -> RegistrationRead:
    """Get a single registration by ID"""
    try:
        registration = await registration_service.get_registration(session, registration_id)
    except Exception as e:
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e

    if not registration:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Registration with id {registration_id} not found",
        )
    return RegistrationRead.model_validate(registration)


@router.post("/", response_model=list[RegistrationRead], status_code=http_status.HTTP_201_CREATED)
async def create_registrations(
    registration: RegistrationCreate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    registration_service: RegistrationService = Depends(get_registration_service),
) -> list[RegistrationRead]:
    """Sign up yourself and/or your children (admins: any one family), all or nobody"""
    assert current_user.id is not None
    for user_id in registration.user_ids:
        await ensure_can_act_for(session, current_user, user_id)
    try:
        registrations = await registration_service.create_registrations(
            session,
            registration,
            by_admin=current_user.role == UserRole.ADMIN,
            signed_by=current_user.id,
        )
        return [RegistrationRead.model_validate(reg) for reg in registrations]
    except (EventNotFoundError, UserNotFoundError) as e:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except SignUpRefusedError as e:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e


@router.post("/{registration_id}/cancel", response_model=RegistrationRead)
async def cancel_registration(
    registration_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    registration_service: RegistrationService = Depends(get_registration_service),
) -> RegistrationRead:
    """Cancel your own or your child's registration (admins: anyone's) before the event starts"""
    registration = await registration_service.get_registration(session, registration_id)
    if registration:
        await ensure_can_act_for(session, current_user, registration.user_id)
        try:
            registration = await registration_service.cancel_registration(session, registration_id)
        except RegistrationChangeRefusedError as e:
            raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(e)) from e
        except Exception as e:
            raise HTTPException(
                status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="An unexpected error occurred",
            ) from e

    if not registration:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Registration with id {registration_id} not found",
        )
    return RegistrationRead.model_validate(registration)


@router.patch(
    "/{registration_id}", response_model=RegistrationRead, dependencies=[Depends(require_admin)]
)
async def update_registration(
    registration_id: int,
    registration: RegistrationUpdate,
    session: AsyncSession = Depends(get_session),
    registration_service: RegistrationService = Depends(get_registration_service),
) -> RegistrationRead:
    """Update an existing registration"""
    try:
        updated_registration = await registration_service.update_registration(
            session, registration_id, registration
        )
    except RegistrationChangeRefusedError as e:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(
            status_code=http_status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        ) from e
    except Exception as e:
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e

    if not updated_registration:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Registration with id {registration_id} not found",
        )
    return RegistrationRead.model_validate(updated_registration)


@router.delete(
    "/{registration_id}",
    status_code=http_status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_admin)],
)
async def delete_registration(
    registration_id: int,
    session: AsyncSession = Depends(get_session),
    registration_service: RegistrationService = Depends(get_registration_service),
) -> None:
    """Delete an existing registration"""
    try:
        success = await registration_service.delete_registration(session, registration_id)
    except RegistrationChangeRefusedError as e:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(e)) from e
    except Exception as e:
        raise HTTPException(
            status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred",
        ) from e

    if not success:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Registration with id {registration_id} not found",
        )
