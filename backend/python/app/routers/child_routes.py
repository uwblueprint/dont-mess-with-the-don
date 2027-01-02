from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies.auth import get_current_user
from app.dependencies.services import (
    get_account_deletion_service,
    get_storage_service,
    get_user_service,
)
from app.models import get_session
from app.models.enum import UserProfileType
from app.models.user import ChildCreate, ChildUpdate, User, UserCreate, UserRead, UserUpdate
from app.serializers.user import user_read
from app.services.implementations.account_deletion_service import AccountDeletionService
from app.services.implementations.user_service import ProfilePicKeyError, UserService
from app.services.interfaces.storage_service import IStorageService

# Must be included before user_routes, or GET /users/me/children matches /users/{user_id}/children
router = APIRouter(prefix="/users/me/children", tags=["children"])


@router.get("", response_model=list[UserRead])
async def get_my_children(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    user_service: UserService = Depends(get_user_service),
    storage: IStorageService = Depends(get_storage_service),
) -> list[UserRead]:
    """The caller's children, in the order they were added"""
    assert current_user.id is not None
    children = await user_service.get_user_children(session, current_user.id) or []
    return sorted((user_read(child, storage) for child in children), key=lambda child: child.id)


@router.post("", response_model=UserRead, status_code=status.HTTP_201_CREATED)
async def add_child(
    child: ChildCreate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    user_service: UserService = Depends(get_user_service),
    storage: IStorageService = Depends(get_storage_service),
) -> UserRead:
    created = await user_service.create_user(
        session,
        UserCreate(
            **child.model_dump(),
            profile_type=UserProfileType.CHILD,
            guardian_id=current_user.id,
        ),
    )
    return user_read(created, storage)


@router.patch("/{child_id}", response_model=UserRead)
async def update_child(
    child_id: int,
    child: ChildUpdate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    user_service: UserService = Depends(get_user_service),
    storage: IStorageService = Depends(get_storage_service),
) -> UserRead:
    """Update one of the caller's children. Admins can only change their own here too"""
    existing = await user_service.get_user(session, child_id)
    if existing is None or existing.guardian_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Child not found")
    try:
        updated = await user_service.update_user(
            session, child_id, UserUpdate(**child.model_dump(exclude_unset=True))
        )
    except ProfilePicKeyError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Child not found")
    return user_read(updated, storage)


@router.delete("/{child_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_child(
    child_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    user_service: UserService = Depends(get_user_service),
    deletion_service: AccountDeletionService = Depends(get_account_deletion_service),
) -> None:
    """Delete one of the caller's children's profiles. This can't be undone"""
    existing = await user_service.get_user(session, child_id)
    if existing is None or existing.guardian_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Child not found")
    await deletion_service.delete_account(session, child_id)
