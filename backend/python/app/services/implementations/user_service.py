import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlmodel import col, select
from sqlmodel.sql.expression import SelectOfScalar

from app.models.enum import UserProfileType
from app.models.user import User, UserCreate, UserRegister, UserUpdate
from app.services.interfaces.user_service import IUserService
from app.utilities.unused_files import note_unused_files


class ProfilePicKeyError(ValueError):
    """The picture isn't one that was uploaded for this person."""


class AlreadyUsedError(ValueError):
    """Someone else's profile has this email address or phone number."""


class HasChildrenError(ValueError):
    """Children's profiles still point to this person."""


class UserService(IUserService):
    """Service for managing users"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger

    async def get_users(self, session: AsyncSession) -> list[User]:
        """Get all users"""
        statement = select(User).where(col(User.deleted_at).is_(None))
        result = await session.execute(statement)
        return list(result.scalars().all())

    async def get_user(self, session: AsyncSession, user_id: int) -> User | None:
        """Get user by ID"""
        statement = select(User).where(User.id == user_id, col(User.deleted_at).is_(None))
        result = await session.execute(statement)
        user = result.scalars().first()

        if not user:
            self.logger.warning(f"User with id {user_id} not found")
            return None

        return user

    async def get_user_by_email(self, session: AsyncSession, email: str) -> User | None:
        """Get user by email"""
        statement = select(User).where(User.email == email)
        result = await session.execute(statement)
        return result.scalars().first()

    async def get_user_by_firebase_uid(
        self, session: AsyncSession, firebase_uid: str
    ) -> User | None:
        """Get the user linked to a Firebase account"""
        statement = select(User).where(User.firebase_uid == firebase_uid)
        result = await session.execute(statement)
        return result.scalars().first()

    async def get_user_children(self, session: AsyncSession, user_id: int) -> list[User] | None:
        """Get user by ID and return their children"""
        statement = (
            select(User)
            .options(selectinload(User.children))  # type: ignore[arg-type]
            .where(User.id == user_id, col(User.deleted_at).is_(None))
        )
        result = await session.execute(statement)
        user = result.scalars().first()

        if not user:
            self.logger.warning(f"User with id {user_id} not found")
            return None

        return [child for child in user.children if child.deleted_at is None]

    async def create_user(self, session: AsyncSession, user_data: UserCreate) -> User:
        """Create new user"""
        try:
            user = User(**user_data.model_dump())
            session.add(user)
            await session.commit()
            await session.refresh(user)
            return user
        except IntegrityError as error:
            await session.rollback()
            self.logger.warning(f"Duplicate email on create: {user_data.email}")
            raise ValueError(f"Email {user_data.email} is already in use") from error
        except Exception as error:
            self.logger.error(f"Failed to create user: {error!s}")
            await session.rollback()
            raise error

    async def register_user(
        self, session: AsyncSession, firebase_uid: str, email: str, user_data: UserRegister
    ) -> User:
        """Create the profile for a newly signed-up Firebase account"""
        if await self.get_user_by_firebase_uid(session, firebase_uid):
            raise ValueError("This account already has a profile")

        await self._check_not_used(session, email, user_data.phone_number)

        try:
            user = User(**user_data.model_dump(), email=email, firebase_uid=firebase_uid)
            session.add(user)
            await session.commit()
            await session.refresh(user)
            return user
        except IntegrityError as error:
            # Two sign-ups for the same account or email at the same moment
            await session.rollback()
            raise ValueError(f"Email {email} is already in use") from error
        except Exception as error:
            self.logger.error(f"Failed to register user: {error!s}")
            await session.rollback()
            raise error

    async def _check_not_used(
        self, session: AsyncSession, email: str | None, phone_number: str | None
    ) -> None:
        # Like the email index, only default profiles count: a guardian's phone
        # number can also be on their children's profiles
        default_profiles = select(User).where(User.profile_type == UserProfileType.DEFAULT)
        if email:
            result = await session.execute(default_profiles.where(User.email == email))
            if result.scalars().first():
                raise AlreadyUsedError(f"Email {email} is already in use")
        if phone_number:
            result = await session.execute(
                default_profiles.where(User.phone_number == phone_number)
            )
            if result.scalars().first():
                raise AlreadyUsedError(f"Phone number {phone_number} is already in use")

    async def update_user(
        self, session: AsyncSession, user_id: int, user_data: UserUpdate
    ) -> User | None:
        """Update existing user"""
        try:
            result = await session.execute(locked_user(user_id))
            user = result.scalars().first()

            if not user:
                self.logger.warning(f"User with id {user_id} not found")
                return None

            update_data = user_data.model_dump(exclude_unset=True)
            if user.profile_type == UserProfileType.DEFAULT:
                email, phone = update_data.get("email"), update_data.get("phone_number")
                await self._check_not_used(
                    session,
                    email if email != user.email else None,
                    phone if phone != user.phone_number else None,
                )
            old_pic = user.profile_pic_key
            new_pic = update_data.get("profile_pic_key", old_pic)
            if new_pic != old_pic:
                # Otherwise someone could save, and then open, anyone's private file
                if new_pic and not new_pic.startswith(f"users/{user_id}/profile-pic/"):
                    raise ProfilePicKeyError("Upload the picture for this person first")
                if old_pic:
                    note_unused_files(session, {old_pic})
            for field, value in update_data.items():
                setattr(user, field, value)

            user.updated_at = datetime.now(ZoneInfo("America/Toronto")).replace(tzinfo=None)

            await session.commit()
            await session.refresh(user)
            return user
        except Exception as error:
            self.logger.error(f"Failed to update user: {error!s}")
            await session.rollback()
            raise error

    async def delete_user(self, session: AsyncSession, user_id: int) -> bool:
        """Delete user by ID, unless children's profiles point to them"""
        try:
            result = await session.execute(locked_user(user_id))
            user = result.scalars().first()

            if not user:
                self.logger.warning(f"User with id {user_id} not found")
                return False

            children = await session.execute(
                select(User.id).where(User.guardian_id == user_id, col(User.deleted_at).is_(None))
            )
            if children.first() is not None:
                raise HasChildrenError("Delete this person's children first")

            if user.profile_pic_key:
                note_unused_files(session, {user.profile_pic_key})
            await session.delete(user)
            await session.commit()
            return True
        except Exception as error:
            self.logger.error(f"Failed to delete user: {error!s}")
            await session.rollback()
            raise error


def locked_user(user_id: int) -> SelectOfScalar[User]:
    """Loads the user as they are now and locks their row until the transaction ends.

    Nobody if they deleted their account.
    """
    return (
        select(User)
        .where(User.id == user_id, col(User.deleted_at).is_(None))
        .with_for_update()
        # Without this, an already loaded user would keep their values from before the lock
        .execution_options(populate_existing=True)
    )
