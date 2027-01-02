import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Update, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import (
    BucketVisibility,
    EventStatusEnum,
    RegistrationStatusEnum,
    ShownStatusEnum,
)
from app.models.event import Event
from app.models.registration import Registration
from app.models.user import User
from app.models.waiver_template import WaiverTemplate
from app.services.implementations.check_in_service import toronto_now
from app.services.interfaces.email_service import EmailSendError, IEmailService
from app.services.interfaces.storage_service import IStorageService
from app.utilities import email_texts
from app.utilities.email_texts import EmailText, EventDetails
from app.utilities.shown_status import shown_status

REMINDER_WITHIN = timedelta(hours=48)
# Resend allows 10 requests a second
PAUSE_BETWEEN_SENDS = 0.15

# What to send, by their status now and what the last email said
STATUS_EMAILS: dict[
    tuple[ShownStatusEnum, ShownStatusEnum | None], Callable[[EventDetails], EmailText]
] = {
    (ShownStatusEnum.PENDING, None): email_texts.lottery_entry,
    (ShownStatusEnum.WAITLISTED, None): email_texts.waitlisted,
    (ShownStatusEnum.WAITLISTED, ShownStatusEnum.PENDING): email_texts.not_drawn,
    (ShownStatusEnum.ACCEPTED, None): email_texts.signed_up,
    (ShownStatusEnum.ACCEPTED, ShownStatusEnum.PENDING): email_texts.got_a_spot,
    (ShownStatusEnum.ACCEPTED, ShownStatusEnum.WAITLISTED): email_texts.got_a_spot,
}

Member = tuple[Registration, Event, ConfirmationRequest | None, User]


@dataclass(frozen=True)
class DueEmail:
    """An email to send. Nothing is sent twice for the same `key` within 24 hours."""

    to: str
    text: EmailText
    key: str
    mark_sent: Update


class NotificationService:
    """Emails people when their registration changes, and before the event"""

    def __init__(
        self, logger: logging.Logger, email_service: IEmailService, storage: IStorageService
    ):
        self.logger = logger
        self.email_service = email_service
        self.storage = storage

    async def send_due_emails(self, session: AsyncSession, now: datetime | None = None) -> int:
        """Send whatever is due, and remember what was sent. Returns how many emails went out.

        One failure doesn't stop the rest. It's tried again in the next run, with the same key
        in case the first try did arrive.
        """
        started_at = now or toronto_now()
        due_ids = [
            group_id
            for group_id, members in (await self._get_groups(session, started_at)).items()
            if _due_email(members, started_at)
        ]
        sent = 0
        for group_id in due_ids:
            try:
                due = await self._build_email(session, group_id, now or toronto_now())
                # Sending can be slow, so don't leave a transaction open meanwhile
                await session.commit()
                if due is None:
                    continue
                await self._send(due)
                await session.execute(due.mark_sent)
                await session.commit()
                sent += 1
            except EmailSendError as error:
                if error.status_code == 429:
                    self.logger.warning(f"Email limit reached after {sent} email(s)")
                    break
                self.logger.error(
                    f"Couldn't email group {group_id}: {error.status_code} {error.name}"
                )
            except Exception as error:
                self.logger.error(f"Couldn't email group {group_id}: {error!s}")
                await session.rollback()
            await asyncio.sleep(PAUSE_BETWEEN_SENDS)
        return sent

    async def _send(self, due: DueEmail) -> None:
        try:
            await self.email_service.send_email(
                due.to,
                due.text.subject,
                due.text.html,
                text=due.text.text,
                idempotency_key=due.key,
            )
        except EmailSendError as error:
            # An earlier run sent it but stopped before saving, and the event changed since
            if error.name != "invalid_idempotent_request":
                raise

    async def _get_groups(
        self, session: AsyncSession, now: datetime, group_id: UUID | None = None
    ) -> dict[UUID, list[Member]]:
        """Everyone still signed up for an upcoming event, by group, soonest event first."""
        statement = (
            select(Registration, Event, ConfirmationRequest, User)
            .join(Event, col(Event.id) == col(Registration.event_instance_id))
            .join(User, col(User.id) == col(Registration.user_id))
            .outerjoin(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .where(
                Registration.status != RegistrationStatusEnum.CANCELLED,
                Event.event_status == EventStatusEnum.PUBLISHED,
                Event.start_datetime > now,
            )
            .order_by(col(Event.start_datetime), col(Registration.id))
            # Without this, rows that are already loaded would keep their old values
            .execution_options(populate_existing=True)
        )
        if group_id is not None:
            statement = statement.where(Registration.group_id == group_id)
        groups: dict[UUID, list[Member]] = {}
        for registration, event, request, user in await session.execute(statement):
            groups.setdefault(registration.group_id, []).append(
                (registration, event, request, user)
            )
        return groups

    async def _build_email(
        self, session: AsyncSession, group_id: UUID, now: datetime
    ) -> DueEmail | None:
        """The group's email as things are now, or None if nothing is due or nobody has an email"""
        members = (await self._get_groups(session, now, group_id)).get(group_id, [])
        due = _due_email(members, now)
        if due is None:
            return None
        write, key, marks = due
        registration, event, _, person = members[0]
        account_holder = await session.get_one(
            User, person.guardian_id or person.id, populate_existing=True
        )
        if account_holder.email is None:
            return None
        waiver_url = None
        if event.waiver_template_id is not None:
            template = await session.get_one(WaiverTemplate, event.waiver_template_id)
            waiver_url = self.storage.url_for(template.document_key, BucketVisibility.PUBLIC)
        first_names = [user.first_name for *_, user in members if user.first_name]
        # Locked in the order that other changes save them in, so they can't deadlock
        unchanged = (
            select(Registration.id)
            .where(
                col(Registration.id).in_([member.id for member, *_ in members]),
                col(Registration.emailed_status).is_not_distinct_from(registration.emailed_status),
            )
            .order_by(col(Registration.id))
            .with_for_update()
        )
        return DueEmail(
            to=account_holder.email,
            text=write(EventDetails(event, first_names, waiver_url)),
            key=key,
            mark_sent=update(Registration)
            .where(col(Registration.id).in_(unchanged))
            .values(**marks)
            .execution_options(synchronize_session=False),
        )


def _due_email(
    members: list[Member], now: datetime
) -> tuple[Callable[[EventDetails], EmailText], str, dict[str, Any]] | None:
    """Which email a group is due, its key, and what to save once it's sent."""
    if not members:
        return None
    registration, event, *_ = members[0]
    statuses = {shown_status(member, event, request) for member, _, request, _ in members}
    if ShownStatusEnum.NEEDS_CONFIRMATION in statuses:
        return None
    status = statuses.pop()
    if status == ShownStatusEnum.CONFIRMED:
        status = ShownStatusEnum.ACCEPTED
    has_spot_soon = (
        status == ShownStatusEnum.ACCEPTED and event.start_datetime - now <= REMINDER_WITHIN
    )
    write = STATUS_EMAILS.get((status, registration.emailed_status))
    if write is not None:
        marks: dict[str, Any] = {"emailed_status": status}
        if has_spot_soon:
            # It says the same as the reminder, so they don't need both
            marks["reminder_sent_at"] = now
        return write, f"registration/{registration.group_id}/{status.value}", marks
    if has_spot_soon and registration.reminder_sent_at is None:
        return email_texts.reminder, f"reminder/{registration.group_id}", {"reminder_sent_at": now}
    return None
