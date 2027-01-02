from datetime import datetime
from typing import Annotated, Optional
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, EmailStr, field_validator
from sqlalchemy import Column, Index, String, text
from sqlalchemy import Enum as SAEnum
from sqlmodel import Field, Relationship, SQLModel

from .base import BaseModel
from .enum import UserProfileType, UserProvider, UserRole
from .object_key import ObjectKey

# Younger people are registered by a parent or guardian instead
MIN_SELF_SIGNUP_AGE = 16
ADULT_AGE = 18


def age_today(born: datetime) -> int:
    today = datetime.now(ZoneInfo("America/Toronto")).date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def check_child_age(born: datetime) -> datetime:
    if not 0 <= age_today(born) < ADULT_AGE:
        raise ValueError(f"must be the birth date of a child under {ADULT_AGE}")
    return born


# A birth date is a calendar day, so a timezone is dropped without shifting the time
BirthDate = Annotated[datetime, AfterValidator(lambda born: born.replace(tzinfo=None))]
ChildBirthDate = Annotated[BirthDate, AfterValidator(check_child_age)]


class UserBase(SQLModel):
    """Shared fields between table and API models"""

    email: EmailStr | None = Field(default=None, sa_column=Column(String, nullable=True))
    provider: UserProvider | None = Field(
        default=None,
        sa_column=Column(
            SAEnum(
                UserProvider,
                values_callable=lambda obj: [e.value for e in obj],
                name="userprovider",
                create_type=True,
            ),
            nullable=True,
        ),
    )
    profile_pic_key: ObjectKey | None = Field(default=None, max_length=500)
    first_name: str | None = Field(default=None, min_length=1, max_length=255)
    last_name: str | None = Field(default=None, min_length=1, max_length=255)
    phone_number: str | None = Field(default=None, max_length=255)
    date_of_birth: BirthDate | None = Field(default=None)
    gender: str | None = Field(default=None, max_length=255)
    address: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=255)
    province: str | None = Field(default=None, max_length=255)
    zip_code: str | None = Field(default=None, max_length=255)

    profile_type: UserProfileType = Field(
        default=UserProfileType.DEFAULT,
        sa_column=Column(
            SAEnum(
                UserProfileType,
                values_callable=lambda obj: [e.value for e in obj],
                name="userprofiletype",
                create_type=True,
            ),
            nullable=False,
        ),
    )
    region: str | None = Field(default=None, max_length=255)
    guardian_id: int | None = Field(default=None, foreign_key="users.id")
    guardian_relationship: str | None = Field(default=None, max_length=255)


class User(UserBase, BaseModel, table=True):
    """User model"""

    __tablename__ = "users"
    __table_args__ = (
        Index(
            "uq_users_email_default",
            "email",
            unique=True,
            postgresql_where=text("profile_type = 'default'"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    # Set by POST /auth/register; children and guests don't log in, so theirs stay empty
    firebase_uid: str | None = Field(default=None, max_length=255, unique=True)
    # Never settable through the API; a TL makes someone an admin directly in the database
    role: UserRole = Field(
        default=UserRole.ATTENDEE,
        sa_column=Column(
            SAEnum(
                UserRole,
                values_callable=lambda obj: [e.value for e in obj],
                name="userrole",
                create_type=True,
            ),
            nullable=False,
        ),
    )
    # Set when they delete their account. Only what analytics counts is left on the row
    deleted_at: datetime | None = Field(default=None)

    guardian: Optional["User"] = Relationship(
        back_populates="children",
        sa_relationship_kwargs={"remote_side": "User.id"},
    )
    children: list["User"] = Relationship(back_populates="guardian")


class UserCreate(UserBase):
    """User creation request"""

    pass


class UserRead(UserBase):
    """User response model"""

    profile_pic_key: str | None = Field(default=None, exclude=True)
    profile_pic_url: str | None = None
    id: int
    role: UserRole


class UserUpdate(SQLModel):
    """User update request - all fields optional"""

    email: EmailStr | None = Field(default=None)
    provider: UserProvider | None = Field(default=None)
    profile_pic_key: ObjectKey | None = Field(default=None, max_length=500)
    profile_type: UserProfileType | None = Field(default=None)
    region: str | None = Field(default=None, max_length=255)
    guardian_id: int | None = Field(default=None)
    guardian_relationship: str | None = Field(default=None, max_length=255)
    first_name: str | None = Field(default=None, min_length=1, max_length=255)
    last_name: str | None = Field(default=None, min_length=1, max_length=255)
    phone_number: str | None = Field(default=None, max_length=255)
    date_of_birth: BirthDate | None = Field(default=None)
    gender: str | None = Field(default=None, max_length=255)
    address: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=255)
    province: str | None = Field(default=None, max_length=255)
    zip_code: str | None = Field(default=None, max_length=255)


class UserRegister(SQLModel):
    """Sign-up request for POST /auth/register. Email and firebase_uid come from the token"""

    first_name: str = Field(min_length=1, max_length=255)
    last_name: str = Field(min_length=1, max_length=255)
    date_of_birth: BirthDate
    phone_number: str | None = Field(default=None, max_length=255)
    gender: str | None = Field(default=None, max_length=255)
    address: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=255)
    province: str | None = Field(default=None, max_length=255)
    zip_code: str | None = Field(default=None, max_length=255)
    region: str | None = Field(default=None, max_length=255)

    @field_validator("date_of_birth")
    @classmethod
    def validate_old_enough(cls, v: datetime) -> datetime:
        if age_today(v) < MIN_SELF_SIGNUP_AGE:
            raise ValueError(
                f"must be {MIN_SELF_SIGNUP_AGE} or older to sign up; "
                "a parent or guardian has to register you"
            )
        return v


class ProfileFields(SQLModel):
    """The profile fields people fill in for themselves and their children"""

    first_name: str | None = Field(default=None, min_length=1, max_length=255)
    last_name: str | None = Field(default=None, min_length=1, max_length=255)
    phone_number: str | None = Field(default=None, max_length=255)
    date_of_birth: BirthDate | None = Field(default=None)
    gender: str | None = Field(default=None, max_length=255)
    address: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=255)
    province: str | None = Field(default=None, max_length=255)
    zip_code: str | None = Field(default=None, max_length=255)
    region: str | None = Field(default=None, max_length=255)


class UserSelfUpdate(ProfileFields):
    """PATCH /users/me request: the fields people can change on their own profile"""

    profile_pic_key: ObjectKey | None = Field(default=None, max_length=500)

    @field_validator("first_name", "last_name", "date_of_birth", mode="before")
    @classmethod
    def reject_null_required_fields(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class ChildCreate(ProfileFields):
    """POST /users/me/children request"""

    first_name: str = Field(min_length=1, max_length=255)
    last_name: str = Field(min_length=1, max_length=255)
    date_of_birth: ChildBirthDate
    guardian_relationship: str = Field(min_length=1, max_length=255)


class ChildUpdate(UserSelfUpdate):
    """PATCH /users/me/children/{child_id} request - all fields optional"""

    date_of_birth: ChildBirthDate | None = Field(default=None)
    guardian_relationship: str | None = Field(default=None, min_length=1, max_length=255)

    @field_validator(
        "first_name", "last_name", "date_of_birth", "guardian_relationship", mode="before"
    )
    @classmethod
    def reject_null_required_fields(cls, value: object) -> object:
        if value is None:
            raise ValueError("Field cannot be null")
        return value
