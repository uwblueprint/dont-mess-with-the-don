import logging
from datetime import datetime, timedelta
from uuid import UUID

from dateutil.relativedelta import relativedelta
from sqlalchemy import and_, exists, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.config import settings
from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import EventRegistrationTypeEnum, RegistrationStatusEnum, StrikeReasonEnum
from app.models.event import Event
from app.models.registration import Registration
from app.models.strike import Strike, StrikeCreate
from app.models.user import User
from app.services.implementations.check_in_service import toronto_now
from app.services.implementations.confirmation_request_service import unanswered

# People with this many active strikes must confirm before each event (the 72-hour rule)
STRIKES_REQUIRING_CONFIRMATION = 2

# Revoke reason when an admin records attendance for someone who got a no-show strike
ATTENDANCE_CORRECTED = "attendance corrected"


class StrikeTargetNotFoundError(ValueError):
    """The user or event a manual strike refers to does not exist."""


class StrikeNotFoundError(LookupError):
    """The strike does not exist."""


class StrikeAlreadyRevokedError(ValueError):
    """The strike was already revoked."""


def strike_expires_at(given_at: datetime) -> datetime:
    """When a strike expires: a set number of months after it was given.

    Month ends clamp (Aug 31 + 6 months is Feb 28).
    """
    return given_at + relativedelta(months=settings.strike_expiry_months)


class StrikeService:
    """Strikes for missed events: giving, counting, listing and revoking them"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger

    async def account_holder_id(self, session: AsyncSession, user_id: int) -> int:
        """Who this person's strikes go to: a child's guardian, or the person themselves."""
        result = await session.execute(select(User.guardian_id).where(User.id == user_id))
        return result.scalar_one_or_none() or user_id

    async def add_registration_strike(
        self,
        session: AsyncSession,
        registration: Registration,
        event: Event,
        reason: StrikeReasonEnum,
        now: datetime,
    ) -> Strike | None:
        """Stage a system strike for a registration; the caller commits.

        Returns None, without error, if the registration already has a strike.
        """
        assert registration.id is not None
        return await self._stage_registration_strike(
            session,
            registration_id=registration.id,
            user_id=await self.account_holder_id(session, registration.user_id),
            event_id=event.id,
            reason=reason,
            now=now,
        )

    async def _stage_registration_strike(
        self,
        session: AsyncSession,
        *,
        registration_id: int,
        user_id: int,
        event_id: UUID,
        reason: StrikeReasonEnum,
        now: datetime,
    ) -> Strike | None:
        # Takes plain values, not ORM rows, so callers can keep going after a rollback
        existing = await session.execute(
            select(Strike.id).where(Strike.registration_id == registration_id)
        )
        if existing.first() is not None:
            return None

        strike = Strike(
            user_id=user_id,
            event_id=event_id,
            registration_id=registration_id,
            reason=reason,
            created_at=now,
            expires_at=strike_expires_at(now),
        )
        session.add(strike)
        return strike

    async def count_active_strikes(
        self, session: AsyncSession, user_id: int, now: datetime | None = None
    ) -> int:
        """This person's strikes (the guardian's, for a child) that aren't revoked or expired."""
        return (await self.count_active_strikes_for(session, [user_id], now))[user_id]

    async def count_active_strikes_for(
        self, session: AsyncSession, user_ids: list[int], now: datetime | None = None
    ) -> dict[int, int]:
        """Like count_active_strikes, for many people in one query. Every id is in the result."""
        now = now or toronto_now()
        statement = (
            select(col(User.id), func.count(col(Strike.id)))
            .join(
                Strike,
                and_(
                    col(Strike.user_id) == func.coalesce(col(User.guardian_id), col(User.id)),
                    col(Strike.revoked_at).is_(None),
                    col(Strike.expires_at) > now,
                ),
            )
            .where(col(User.id).in_(user_ids))
            .group_by(col(User.id))
        )
        counts = {user_id: count for user_id, count in (await session.execute(statement)).all()}
        return {user_id: counts.get(user_id, 0) for user_id in user_ids}

    async def requires_confirmation(
        self, session: AsyncSession, user_id: int, now: datetime | None = None
    ) -> bool:
        """Whether this person must confirm their spot before events (2+ active strikes)."""
        active = await self.count_active_strikes(session, user_id, now)
        return active >= STRIKES_REQUIRING_CONFIRMATION

    async def issue_no_show_strikes(
        self, session: AsyncSession, now: datetime | None = None
    ) -> int:
        """Give a no-show strike for each accepted registration nobody checked in for.

        People who were asked to confirm their spot and never did don't get one.
        Counts events that ended at least the grace period ago, and only those ending at
        or after strike_no_show_start (attendance wasn't recorded before check-in existed).
        Returns how many strikes were given.
        """
        cutoff = settings.strike_no_show_start
        if cutoff is None:
            self.logger.info("strike_no_show_start is unset; not giving no-show strikes")
            return 0
        now = now or toronto_now()
        ended_by = now - timedelta(minutes=settings.strike_no_show_grace_minutes)

        checked_in = exists().where(
            col(Attendance.user_id) == col(Registration.user_id),
            col(Attendance.event_instance_id) == col(Registration.event_instance_id),
            col(Attendance.attended_at).is_not(None),
        )
        never_confirmed = exists().where(
            col(ConfirmationRequest.registration_id) == col(Registration.id), unanswered()
        )
        has_strike = exists().where(col(Strike.registration_id) == col(Registration.id))
        # Plain column values, not ORM rows: a rollback after a collision expires every
        # loaded row, and reading an expired row's attributes would crash the loop
        statement = (
            select(
                col(Registration.id),
                func.coalesce(col(User.guardian_id), col(User.id)),
                col(Event.id),
            )
            .join(Event, col(Event.id) == col(Registration.event_instance_id))
            .join(User, col(User.id) == col(Registration.user_id))
            .where(
                Registration.status == RegistrationStatusEnum.ACCEPTED,
                Event.event_status != "cancelled",
                Event.registration_type != EventRegistrationTypeEnum.DROPIN,
                col(Event.end_datetime) <= ended_by,
                col(Event.end_datetime) >= cutoff,
                ~checked_in,
                ~never_confirmed,
                ~has_strike,
            )
        )
        rows = (await session.execute(statement)).all()

        issued = 0
        for registration_id, user_id, event_id in rows:
            strike = await self._stage_registration_strike(
                session,
                registration_id=registration_id,
                user_id=user_id,
                event_id=event_id,
                reason=StrikeReasonEnum.NO_SHOW,
                now=now,
            )
            if strike is None:
                continue
            try:
                await session.commit()
                issued += 1
            except IntegrityError:
                # Another run gave this registration a strike first
                await session.rollback()
        return issued

    async def create_manual_strike(
        self, session: AsyncSession, data: StrikeCreate, issued_by: int, now: datetime | None = None
    ) -> Strike:
        """Give a strike by hand, to the guardian if it's for a child.

        It isn't tied to a registration.
        """
        now = now or toronto_now()
        if await session.get(User, data.user_id) is None:
            raise StrikeTargetNotFoundError(f"User {data.user_id} does not exist")
        if data.event_id is not None and await session.get(Event, data.event_id) is None:
            raise StrikeTargetNotFoundError(f"Event {data.event_id} does not exist")

        strike = Strike(
            user_id=await self.account_holder_id(session, data.user_id),
            event_id=data.event_id,
            reason=StrikeReasonEnum.MANUAL,
            note=data.note,
            issued_by=issued_by,
            created_at=now,
            expires_at=strike_expires_at(now),
        )
        session.add(strike)
        await session.commit()
        await session.refresh(strike)
        return strike

    async def list_strikes(
        self, session: AsyncSession, user_id: int | None = None, event_id: UUID | None = None
    ) -> list[Strike]:
        """All strikes, newest first, optionally for one user and/or one event."""
        statement = select(Strike).order_by(col(Strike.created_at).desc())
        if user_id is not None:
            statement = statement.where(Strike.user_id == user_id)
        if event_id is not None:
            statement = statement.where(Strike.event_id == event_id)
        result = await session.execute(statement)
        return list(result.scalars().all())

    async def revoke_strike(
        self,
        session: AsyncSession,
        strike_id: UUID,
        reason: str,
        revoked_by: int,
        now: datetime | None = None,
    ) -> Strike:
        """Revoke a strike so it no longer counts. A strike can only be revoked once."""
        strike = await session.get(Strike, strike_id)
        if strike is None:
            raise StrikeNotFoundError(f"Strike {strike_id} not found")
        if strike.revoked_at is not None:
            raise StrikeAlreadyRevokedError(f"Strike {strike_id} is already revoked")

        now = now or toronto_now()
        strike.revoked_at = now
        strike.revoked_by = revoked_by
        strike.revoke_reason = reason
        strike.updated_at = now
        await session.commit()
        await session.refresh(strike)
        return strike

    async def revoke_no_show_strike_for_attendance(
        self,
        session: AsyncSession,
        user_id: int,
        event_instance_id: UUID,
        revoked_by: int | None,
        now: datetime | None = None,
    ) -> Strike | None:
        """Stage revoking the no-show strike for a registration now known to have attended.

        The caller commits. Returns None if there's no active no-show strike to revoke.
        """
        statement = (
            select(Strike)
            .join(Registration, col(Registration.id) == col(Strike.registration_id))
            .where(
                Registration.user_id == user_id,
                Registration.event_instance_id == event_instance_id,
                Strike.reason == StrikeReasonEnum.NO_SHOW,
                col(Strike.revoked_at).is_(None),
            )
        )
        strike = (await session.execute(statement)).scalars().first()
        if strike is None:
            return None

        now = now or toronto_now()
        strike.revoked_at = now
        strike.revoked_by = revoked_by
        strike.revoke_reason = ATTENDANCE_CORRECTED
        strike.updated_at = now
        session.add(strike)
        return strike

    async def restore_no_show_strike(
        self,
        session: AsyncSession,
        user_id: int,
        event_instance_id: UUID,
        now: datetime | None = None,
    ) -> Strike | None:
        """Stage undoing revoke_no_show_strike_for_attendance; the strike keeps its expiry date.

        The caller commits. Returns None if attendance didn't revoke a strike, such as when
        an admin revoked it by hand.
        """
        statement = (
            select(Strike)
            .join(Registration, col(Registration.id) == col(Strike.registration_id))
            .where(
                Registration.user_id == user_id,
                Registration.event_instance_id == event_instance_id,
                Strike.reason == StrikeReasonEnum.NO_SHOW,
                Strike.revoke_reason == ATTENDANCE_CORRECTED,
            )
        )
        strike = (await session.execute(statement)).scalars().first()
        if strike is None:
            return None

        strike.revoked_at = None
        strike.revoked_by = None
        strike.revoke_reason = None
        strike.updated_at = now or toronto_now()
        session.add(strike)
        return strike

    async def list_for_user(self, session: AsyncSession, user: User) -> list[tuple[Strike, User]]:
        """The user's strikes, newest first, each with the person who was registered.

        A strike that isn't tied to a registration comes with the user.
        """
        statement = (
            select(Strike, User)
            .outerjoin(Registration, col(Registration.id) == col(Strike.registration_id))
            .join(
                User, col(User.id) == func.coalesce(col(Registration.user_id), col(Strike.user_id))
            )
            .where(Strike.user_id == user.id)
            .order_by(col(Strike.created_at).desc())
        )
        result = await session.execute(statement)
        return [(strike, person) for strike, person in result.all()]
