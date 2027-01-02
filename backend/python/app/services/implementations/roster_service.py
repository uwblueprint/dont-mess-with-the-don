import logging
from collections import Counter
from uuid import UUID

from sqlalchemy import and_, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from sqlmodel import col, select

from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import ShownStatusEnum
from app.models.event import Event
from app.models.registration import Registration
from app.models.roster import RosterPersonRead, RosterRead, RosterTotals
from app.models.user import User
from app.services.implementations.check_in_service import EventNotFoundError
from app.services.implementations.strike_service import StrikeService
from app.utilities.shown_status import shown_status


class RosterService:
    """Who is registered for an event and who came"""

    def __init__(self, logger: logging.Logger):
        self.strike_service = StrikeService(logger)

    async def get_roster(self, session: AsyncSession, event_id: UUID) -> RosterRead:
        """Each person once: registered people in sign-up order, then drop-ins by attended_at.

        People who deleted their account only count in the totals.
        """
        event = await session.get(Event, event_id)
        if event is None:
            raise EventNotFoundError(f"Event with id {event_id} not found")

        statement = (
            select(User, Registration, ConfirmationRequest, Attendance)
            .outerjoin(
                Registration,
                and_(
                    col(Registration.user_id) == col(User.id),
                    col(Registration.event_instance_id) == event_id,
                ),
            )
            .outerjoin(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .outerjoin(
                Attendance,
                and_(
                    col(Attendance.user_id) == col(User.id),
                    col(Attendance.event_instance_id) == event_id,
                ),
            )
            .where(or_(col(Registration.id).is_not(None), col(Attendance.id).is_not(None)))
            .order_by(
                col(Registration.registered_at).nulls_last(),
                col(Registration.id),
                col(Attendance.attended_at).nulls_last(),
            )
            .options(joinedload(User.guardian))  # type: ignore[arg-type]
        )
        rows: dict[
            int, tuple[User, Registration | None, ConfirmationRequest | None, Attendance | None]
        ] = {}
        for user, registration, request, attendance in await session.execute(statement):
            # Someone who cancelled and signed up again has several rows; the newest comes last
            rows.pop(user.id, None)
            rows[user.id] = (user, registration, request, attendance)
        strikes = await self.strike_service.count_active_strikes_for(session, list(rows))

        people = []
        for user_id, (user, registration, request, attendance) in rows.items():
            status = shown_status(registration, event, request) if registration else None
            needs_confirmation = status == ShownStatusEnum.NEEDS_CONFIRMATION
            attended_at = attendance.attended_at if attendance else None
            people.append(
                RosterPersonRead(
                    user_id=user_id,
                    first_name=user.first_name,
                    last_name=user.last_name,
                    profile_type=user.profile_type,
                    guardian_name=full_name(user.guardian) if user.guardian else None,
                    registration_id=registration.id if registration else None,
                    group_id=registration.group_id if registration else None,
                    status=status,
                    active_strikes=strikes[user_id],
                    confirm_by=request.deadline if request and needs_confirmation else None,
                    checked_in=attended_at is not None,
                    attended_at=attended_at,
                    attendance_id=attendance.id if attendance else None,
                )
            )

        by_status = Counter(person.status for person in people)
        return RosterRead(
            event_id=event.id,
            totals=RosterTotals(
                **{status.value: by_status[status] for status in ShownStatusEnum},
                checked_in=sum(person.checked_in for person in people),
                capacity=event.max_attendees,
            ),
            people=[person for person in people if rows[person.user_id][0].deleted_at is None],
        )

    async def get_contacts(self, session: AsyncSession, roster: RosterRead) -> dict[int, User]:
        """Who to contact about each person, by their user id. That's the guardian for a child."""
        result = await session.execute(
            select(User)
            .where(col(User.id).in_([person.user_id for person in roster.people]))
            .options(joinedload(User.guardian))  # type: ignore[arg-type]
        )
        return {user.id: user.guardian or user for user in result.scalars() if user.id is not None}


def full_name(user: User) -> str | None:
    return " ".join(filter(None, [user.first_name, user.last_name])) or None
