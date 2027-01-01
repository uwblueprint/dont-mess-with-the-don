"""The registration status people see, worked out from the stored data."""

from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import (
    ConfirmationRequestStatusEnum,
    RegistrationStatusEnum,
    ShownStatusEnum,
)
from app.models.event import Event
from app.models.registration import Registration
from app.utilities.spots import is_undrawn_lottery


def shown_status(
    registration: Registration, event: Event, request: ConfirmationRequest | None
) -> ShownStatusEnum:
    """`request` is the registration's confirmation request, if it has one."""
    if registration.status == RegistrationStatusEnum.CANCELLED:
        return ShownStatusEnum.CANCELLED
    if registration.status == RegistrationStatusEnum.WAITLIST:
        return ShownStatusEnum.PENDING if is_undrawn_lottery(event) else ShownStatusEnum.WAITLISTED
    if request is None:
        return ShownStatusEnum.ACCEPTED
    if (
        request.confirmation_time is not None
        or request.email_status == ConfirmationRequestStatusEnum.CONFIRMED
    ):
        return ShownStatusEnum.CONFIRMED
    return ShownStatusEnum.NEEDS_CONFIRMATION
