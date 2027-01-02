import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import BucketVisibility, ShownStatusEnum
from app.models.event import Event
from app.models.form_submission import FormSubmission
from app.models.my_events import (
    MyAttendedEventRead,
    MyEventsRead,
    MyEventSummary,
    MyUpcomingEventRead,
)
from app.models.registration import Registration
from app.models.user import User
from app.services.interfaces.storage_service import IStorageService
from app.utilities.publishing import UNPUBLISHED
from app.utilities.shown_status import shown_status


class MyEventsService:
    """The events someone and their children are signed up for or attended"""

    def __init__(self, logger: logging.Logger):
        self.logger = logger

    async def get_my_events(
        self, session: AsyncSession, caller: User, storage: IStorageService, now: datetime
    ) -> MyEventsRead:
        """One row per person per event, in `upcoming` or `attended` but never both."""
        return MyEventsRead(
            upcoming=await self._get_upcoming(session, caller, storage, now),
            attended=await self._get_attended(session, caller, storage),
        )

    async def _get_upcoming(
        self, session: AsyncSession, caller: User, storage: IStorageService, now: datetime
    ) -> list[MyUpcomingEventRead]:
        statement = (
            select(User, Event, Registration, ConfirmationRequest)
            .join(Registration, col(Registration.user_id) == col(User.id))
            .join(Event, col(Event.id) == col(Registration.event_instance_id))
            .outerjoin(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .outerjoin(
                Attendance,
                and_(
                    col(Attendance.user_id) == col(User.id),
                    col(Attendance.event_instance_id) == col(Event.id),
                ),
            )
            .where(
                or_(col(User.id) == caller.id, col(User.guardian_id) == caller.id),
                col(User.deleted_at).is_(None),
                col(Event.end_datetime) >= now,
                col(Event.event_status).not_in(UNPUBLISHED),
                col(Attendance.attended_at).is_(None),
            )
            .order_by(
                col(Event.start_datetime),
                col(Event.id),
                col(User.id) != caller.id,
                col(User.id),
                col(Registration.registered_at),
                col(Registration.id),
            )
        )
        rows: dict[tuple[int, UUID], MyUpcomingEventRead] = {}
        for user, event, registration, request in await session.execute(statement):
            status = shown_status(registration, event, request)
            needs_confirmation = status == ShownStatusEnum.NEEDS_CONFIRMATION
            # Someone who cancelled and signed up again has several rows; the newest comes last
            rows[user.id, event.id] = MyUpcomingEventRead(
                **_person_and_event(user, event, caller, storage),
                registration_id=registration.id,
                group_id=registration.group_id,
                status=status,
                confirm_by=request.deadline if request and needs_confirmation else None,
            )
        return list(rows.values())

    async def _get_attended(
        self, session: AsyncSession, caller: User, storage: IStorageService
    ) -> list[MyAttendedEventRead]:
        feedback_given = (
            select(FormSubmission.id)
            .where(
                col(FormSubmission.user_id) == col(User.id),
                col(FormSubmission.event_instance_id) == col(Event.id),
                # Without a form_id it answers the event's own registration form
                col(FormSubmission.form_id).is_not(None),
            )
            .exists()
        )
        statement = (
            select(User, Event, Attendance.attended_at, feedback_given)
            .join(Attendance, col(Attendance.user_id) == col(User.id))
            .join(Event, col(Event.id) == col(Attendance.event_instance_id))
            .where(
                or_(col(User.id) == caller.id, col(User.guardian_id) == caller.id),
                col(User.deleted_at).is_(None),
                col(Attendance.attended_at).is_not(None),
            )
            .order_by(
                col(Event.start_datetime).desc(),
                col(Event.id),
                col(User.id) != caller.id,
                col(User.id),
            )
        )
        return [
            MyAttendedEventRead(
                **_person_and_event(user, event, caller, storage),
                attended_at=attended_at,
                feedback_given=given,
            )
            for user, event, attended_at, given in await session.execute(statement)
        ]


def _person_and_event(
    user: User, event: Event, caller: User, storage: IStorageService
) -> dict[str, Any]:
    """The fields both kinds of row have"""
    return {
        "user_id": user.id,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "is_self": user.id == caller.id,
        "event": MyEventSummary(
            id=event.id,
            name=event.name,
            location=event.location,
            start_datetime=event.start_datetime,
            end_datetime=event.end_datetime,
            event_status=event.event_status,
            headline_image_url=storage.url_for(event.headline_image_key, BucketVisibility.PUBLIC),
        ),
    }
