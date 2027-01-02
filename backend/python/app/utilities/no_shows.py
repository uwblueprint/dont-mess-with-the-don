from sqlalchemy import ColumnElement, and_, exists
from sqlmodel import col

from app.models.attendance import Attendance
from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import EventRegistrationTypeEnum, RegistrationStatusEnum
from app.models.event import Event
from app.models.registration import Registration
from app.services.implementations.confirmation_request_service import unanswered


def is_no_show() -> ColumnElement[bool]:
    """Registrations of people who had a spot and didn't come, if their event is over.

    People who were asked to confirm their spot and never did don't count. For queries on
    Registration joined with Event.
    """
    checked_in = exists().where(
        col(Attendance.user_id) == col(Registration.user_id),
        col(Attendance.event_instance_id) == col(Registration.event_instance_id),
        col(Attendance.attended_at).is_not(None),
    )
    never_confirmed = exists().where(
        col(ConfirmationRequest.registration_id) == col(Registration.id), unanswered()
    )
    return and_(
        col(Registration.status) == RegistrationStatusEnum.ACCEPTED,
        col(Event.event_status) != "cancelled",
        col(Event.registration_type) != EventRegistrationTypeEnum.DROPIN,
        ~checked_in,
        ~never_confirmed,
    )
