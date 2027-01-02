from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.confirmation_requests import ConfirmationRequestCreate
from app.services.implementations.confirmation_request_service import (
    ConfirmationRequestAlreadyExistsError,
    ConfirmationRequestService,
    RegistrationNotFoundError,
    calculate_confirmation_deadline,
)


async def test_create_confirmation_request_rejects_unknown_registration():
    session = AsyncMock(spec=AsyncSession)
    result = Mock()
    result.scalar_one_or_none.return_value = None
    session.execute.return_value = result
    service = ConfirmationRequestService(Mock())
    data = ConfirmationRequestCreate(
        registration_id=999,
        email_status="pending",
        deadline=datetime(2026, 1, 7),
    )

    with pytest.raises(RegistrationNotFoundError, match="Registration 999 does not exist"):
        await service.create_confirmation_request(session, data)

    session.rollback.assert_awaited_once()
    session.commit.assert_not_awaited()


async def test_create_confirmation_request_preserves_other_integrity_errors():
    session = AsyncMock(spec=AsyncSession)
    registration = Mock()
    registration.scalar_one_or_none.return_value = 42
    no_request = Mock()
    no_request.scalar_one_or_none.return_value = None
    session.execute.side_effect = [registration, no_request, registration]
    session.commit.side_effect = IntegrityError("statement", {}, Exception("another constraint"))
    service = ConfirmationRequestService(Mock())
    data = ConfirmationRequestCreate(
        registration_id=42,
        email_status="pending",
        deadline=datetime(2026, 1, 7),
    )

    with pytest.raises(IntegrityError):
        await service.create_confirmation_request(session, data)

    session.rollback.assert_awaited_once()


async def test_create_confirmation_request_reports_duplicate_after_integrity_error():
    session = AsyncMock(spec=AsyncSession)
    registration = Mock()
    registration.scalar_one_or_none.return_value = 42
    existing_request = Mock()
    existing_request.scalar_one_or_none.return_value = "request-id"
    session.execute.side_effect = [registration, existing_request]
    session.commit.side_effect = IntegrityError("statement", {}, Exception("unique constraint"))
    service = ConfirmationRequestService(Mock())
    data = ConfirmationRequestCreate(
        registration_id=42,
        email_status="pending",
        deadline=datetime(2026, 1, 7),
    )

    with pytest.raises(
        ConfirmationRequestAlreadyExistsError,
        match="Registration 42 already has a confirmation request",
    ):
        await service.create_confirmation_request(session, data)

    session.rollback.assert_awaited_once()


EVENT_START = datetime(2026, 12, 15, 10, 0, 0)


@pytest.mark.parametrize(
    ("sent_before_event", "time_to_reply"),
    [
        (timedelta(days=14), timedelta(hours=48)),
        # The last moment with the full 48h, which ends 24h before the event
        (timedelta(hours=72), timedelta(hours=48)),
        # Still due 24h before the event
        (timedelta(hours=60), timedelta(hours=36)),
        # 24h before the event is also half the time that's left
        (timedelta(hours=48), timedelta(hours=24)),
        # Half the time that's left
        (timedelta(hours=47), timedelta(hours=23.5)),
        (timedelta(hours=1), timedelta(minutes=30)),
    ],
)
def test_calculate_confirmation_deadline(sent_before_event: timedelta, time_to_reply: timedelta):
    sent_at = EVENT_START - sent_before_event

    deadline = calculate_confirmation_deadline(event_start=EVENT_START, sent_at=sent_at)

    assert deadline == sent_at + time_to_reply


@pytest.mark.parametrize("hours_before_event", [24 * 30, 100, 73, 48, 25, 24, 12, 1])
def test_confirmation_deadline_is_never_passed_or_after_event_start(hours_before_event: int):
    sent_at = EVENT_START - timedelta(hours=hours_before_event)

    deadline = calculate_confirmation_deadline(event_start=EVENT_START, sent_at=sent_at)

    assert sent_at < deadline <= EVENT_START
