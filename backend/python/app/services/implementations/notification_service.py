import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Update, and_, func, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.confirmation_requests import ConfirmationRequest
from app.models.enum import (
    BucketVisibility,
    ConfirmationRequestStatusEnum,
    EventStatusEnum,
    RegistrationStatusEnum,
    ShownStatusEnum,
)
from app.models.event import Event
from app.models.registration import Registration
from app.models.strike import Strike
from app.models.user import User
from app.models.waiver_template import WaiverTemplate
from app.services.implementations.check_in_service import toronto_now
from app.services.implementations.confirmation_request_service import (
    calculate_confirmation_deadline,
    unanswered,
)
from app.services.implementations.strike_service import StrikeService
from app.services.interfaces.email_service import EmailSendError, IEmailService
from app.services.interfaces.storage_service import IStorageService
from app.utilities import email_texts
from app.utilities.email_texts import EmailText, EventDetails, StrikeDetails
from app.utilities.shown_status import shown_status
from app.utilities.spots import lock_event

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
    """Emails people when their registration or strikes change, and before the event"""

    def __init__(
        self, logger: logging.Logger, email_service: IEmailService, storage: IStorageService
    ):
        self.logger = logger
        self.email_service = email_service
        self.storage = storage
        self.strike_service = StrikeService(logger)

    async def send_due_emails(self, session: AsyncSession, now: datetime | None = None) -> int:
        """Send whatever is due, and remember what was sent. Returns how many emails went out.

        One failure doesn't stop the rest. It's tried again in the next run, with the same key
        in case the first try did arrive.
        """
        started_at = now or toronto_now()
        groups = await self._get_groups(session, started_at)
        # First, because people have a deadline to answer them, and a run can hit Resend's limit
        to_send: list[
            tuple[Callable[[AsyncSession, UUID, datetime], Awaitable[DueEmail | None]], UUID]
        ] = [
            (self._build_confirm_email, group_id)
            for group_id, members in groups.items()
            if _to_confirm(members)
        ]
        to_send += [
            (self._build_confirm_reminder, group_id)
            for group_id, members in groups.items()
            if _to_remind(members, started_at)
        ]
        to_send += [
            (self._build_released_email, group_id)
            for group_id in await self._get_groups(session, started_at, released=True)
        ]
        to_send += [
            (self._build_email, group_id)
            for group_id, members in groups.items()
            if _due_email(members, started_at)
        ]
        to_send += [
            (self._build_strike_email, strike.id)
            for strike, *_ in await self._get_due_strikes(session, started_at)
        ]
        sent = 0
        for build, group_or_strike_id in to_send:
            try:
                due = await build(session, group_or_strike_id, now or toronto_now())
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
                    f"Couldn't email group or strike {group_or_strike_id}: "
                    f"{error.status_code} {error.name}"
                )
            except Exception as error:
                self.logger.error(f"Couldn't email group or strike {group_or_strike_id}: {error!s}")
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
            # An earlier run sent it but stopped before saving, and the text changed since
            if error.name != "invalid_idempotent_request":
                raise

    async def _get_groups(
        self,
        session: AsyncSession,
        now: datetime,
        group_id: UUID | None = None,
        *,
        released: bool = False,
    ) -> dict[UUID, list[Member]]:
        """Everyone still signed up for an upcoming event, by group, soonest event first.

        With `released`, everyone who lost their spot there and hasn't been told yet instead.
        """
        statement = (
            select(Registration, Event, ConfirmationRequest, User)
            .join(Event, col(Event.id) == col(Registration.event_instance_id))
            .join(User, col(User.id) == col(Registration.user_id))
            .outerjoin(
                ConfirmationRequest,
                col(ConfirmationRequest.registration_id) == col(Registration.id),
            )
            .where(
                Event.event_status == EventStatusEnum.PUBLISHED,
                Event.start_datetime > now,
            )
            .order_by(col(Event.start_datetime), col(Registration.id))
            # Without this, rows that are already loaded would keep their old values
            .execution_options(populate_existing=True)
        )
        if released:
            statement = statement.where(
                ConfirmationRequest.email_status == ConfirmationRequestStatusEnum.RELEASED,
                col(Registration.emailed_status).is_distinct_from(ShownStatusEnum.CANCELLED),
            )
        else:
            statement = statement.where(Registration.status != RegistrationStatusEnum.CANCELLED)
        if group_id is not None:
            statement = statement.where(Registration.group_id == group_id)
        groups: dict[UUID, list[Member]] = {}
        for registration, event, request, user in await session.execute(statement):
            groups.setdefault(registration.group_id, []).append(
                (registration, event, request, user)
            )
        return groups

    async def _get_address(self, session: AsyncSession, person: User) -> str | None:
        """The account holder's email address, which is the guardian's for children."""
        account_holder = await session.get_one(
            User, person.guardian_id or person.id, populate_existing=True
        )
        return account_holder.email

    async def _build_confirm_email(
        self, session: AsyncSession, group_id: UUID, now: datetime
    ) -> DueEmail | None:
        """Asks a group to confirm, and sets their deadline. None if nobody has to be asked.

        A retry keeps the deadline while at least half of a fresh reply time is left.
        """
        members = (await self._get_groups(session, now, group_id)).get(group_id)
        if not members:
            return None
        # Locked and read again, so two runs at once can't set two deadlines
        await lock_event(session, members[0][1].id)
        members = (await self._get_groups(session, now, group_id)).get(group_id, [])
        to_confirm = _to_confirm(members)
        if not to_confirm:
            return None
        registration, event, _, person = members[0]
        address = await self._get_address(session, person)
        if address is None:
            return None
        requests = [request for request, _ in to_confirm]
        deadline = requests[0].deadline
        fresh_deadline = calculate_confirmation_deadline(event.start_datetime, now)
        if deadline is None or deadline - now < (fresh_deadline - now) / 2:
            deadline = fresh_deadline
        for request in requests:
            request.deadline = deadline
        write = (
            email_texts.confirm_your_spot
            if registration.emailed_status == ShownStatusEnum.ACCEPTED
            else email_texts.confirm_new_spot
        )
        first_names = [user.first_name for _, user in to_confirm if user.first_name]
        # Someone can answer while the email is being sent. Locked in the order that answers are
        # saved in, so they can't deadlock
        still_waiting = (
            select(ConfirmationRequest.id)
            .where(
                col(ConfirmationRequest.id).in_([request.id for request in requests]),
                unanswered(),
                col(ConfirmationRequest.email_status) != ConfirmationRequestStatusEnum.DECLINED,
                ConfirmationRequest.deadline == deadline,
            )
            .order_by(col(ConfirmationRequest.id))
            .with_for_update()
        )
        return DueEmail(
            to=address,
            text=write(EventDetails(event, first_names, None), group_id, deadline),
            key=f"confirm/{group_id}/{deadline.isoformat()}",
            mark_sent=update(ConfirmationRequest)
            .where(col(ConfirmationRequest.id).in_(still_waiting))
            .values(email_status=ConfirmationRequestStatusEnum.SENT)
            .execution_options(synchronize_session=False),
        )

    async def _build_confirm_reminder(
        self, session: AsyncSession, group_id: UUID, now: datetime
    ) -> DueEmail | None:
        """Staff's reminder to confirm, with the same deadline. None if they answered since"""
        members = (await self._get_groups(session, now, group_id)).get(group_id, [])
        to_remind = _to_remind(members, now)
        if not to_remind:
            return None
        _, event, _, person = members[0]
        address = await self._get_address(session, person)
        if address is None:
            return None
        requests = [request for request, _ in to_remind]
        deadline, requested_at = requests[0].deadline, requests[0].reminder_requested_at
        assert deadline is not None and requested_at is not None
        first_names = [user.first_name for _, user in to_remind if user.first_name]
        # Locked in the order that answers are saved in, so they can't deadlock
        reminded = (
            select(ConfirmationRequest.id)
            .where(col(ConfirmationRequest.id).in_([request.id for request in requests]))
            .order_by(col(ConfirmationRequest.id))
            .with_for_update()
        )
        return DueEmail(
            to=address,
            text=email_texts.confirm_reminder(
                EventDetails(event, first_names, None), group_id, deadline
            ),
            key=f"confirm/{group_id}/reminder/{requested_at.isoformat()}",
            mark_sent=update(ConfirmationRequest)
            .where(col(ConfirmationRequest.id).in_(reminded))
            .values(reminder_sent_at=now)
            .execution_options(synchronize_session=False),
        )

    async def _build_released_email(
        self, session: AsyncSession, group_id: UUID, now: datetime
    ) -> DueEmail | None:
        """Tells a group they lost their spot. None if they know, or nobody has an email"""
        members = (await self._get_groups(session, now, group_id, released=True)).get(group_id)
        if not members:
            return None
        _, event, _, person = members[0]
        address = await self._get_address(session, person)
        if address is None:
            return None
        return DueEmail(
            to=address,
            text=email_texts.spot_released(EventDetails(event, _first_names(members), None)),
            key=f"registration/{group_id}/released",
            mark_sent=_mark(members, {"emailed_status": ShownStatusEnum.CANCELLED}),
        )

    async def _build_email(
        self, session: AsyncSession, group_id: UUID, now: datetime
    ) -> DueEmail | None:
        """The group's email as things are now, or None if nothing is due or nobody has an email"""
        members = (await self._get_groups(session, now, group_id)).get(group_id, [])
        due = _due_email(members, now)
        if due is None:
            return None
        write, key, marks = due
        _, event, _, person = members[0]
        address = await self._get_address(session, person)
        if address is None:
            return None
        waiver_url = None
        if event.waiver_template_id is not None:
            template = await session.get_one(WaiverTemplate, event.waiver_template_id)
            waiver_url = self.storage.url_for(template.document_key, BucketVisibility.PUBLIC)
        return DueEmail(
            to=address,
            text=write(EventDetails(event, _first_names(members), waiver_url)),
            key=key,
            mark_sent=_mark(members, marks),
        )

    async def _get_due_strikes(
        self, session: AsyncSession, now: datetime, strike_id: UUID | None = None
    ) -> list[tuple[Strike, Event | None, User]]:
        """Strikes given or removed since the last email about them, each with who it was for.

        One that was removed before they heard about it isn't due.
        """
        statement = (
            select(Strike, Event, User)
            .outerjoin(Event, col(Event.id) == col(Strike.event_id))
            .outerjoin(Registration, col(Registration.id) == col(Strike.registration_id))
            .join(
                User, col(User.id) == func.coalesce(col(Registration.user_id), col(Strike.user_id))
            )
            .where(
                Strike.expires_at > now,
                or_(
                    and_(col(Strike.revoked_at).is_(None), col(Strike.emailed_active).is_not(True)),
                    and_(col(Strike.revoked_at).is_not(None), col(Strike.emailed_active).is_(True)),
                ),
            )
            .order_by(col(Strike.created_at), col(Strike.id))
            .execution_options(populate_existing=True)
        )
        if strike_id is not None:
            statement = statement.where(Strike.id == strike_id)
        return [
            (strike, event, person) for strike, event, person in await session.execute(statement)
        ]

    async def _build_strike_email(
        self, session: AsyncSession, strike_id: UUID, now: datetime
    ) -> DueEmail | None:
        """The strike's email as things are now, or None if nothing is due or there's no address"""
        strikes = await self._get_due_strikes(session, now, strike_id)
        if not strikes:
            return None
        strike, event, person = strikes[0]
        account_holder = await session.get_one(User, strike.user_id, populate_existing=True)
        if account_holder.email is None:
            return None
        is_active = strike.revoked_at is None
        write = email_texts.strike_given if is_active else email_texts.strike_removed
        # A strike can be given again, so its id alone isn't enough for the key
        changed_at = strike.updated_at or strike.created_at
        assert changed_at is not None
        return DueEmail(
            to=account_holder.email,
            text=write(
                StrikeDetails(
                    strike,
                    event,
                    child=person if person.id != strike.user_id else None,
                    active_count=await self.strike_service.count_active_strikes(
                        session, strike.user_id, now
                    ),
                )
            ),
            key=(
                f"strike/{strike.id}/{'given' if is_active else 'removed'}/{changed_at.isoformat()}"
            ),
            mark_sent=update(Strike)
            .where(
                col(Strike.id) == strike.id,
                col(Strike.emailed_active).is_not_distinct_from(strike.emailed_active),
            )
            .values(emailed_active=is_active)
            .execution_options(synchronize_session=False),
        )


def _first_names(members: list[Member]) -> list[str]:
    return [user.first_name for *_, user in members if user.first_name]


def _mark(members: list[Member], marks: dict[str, Any]) -> Update:
    """Saves `marks` on a group, unless it has been emailed about something else since."""
    registration, *_ = members[0]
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
    return (
        update(Registration)
        .where(col(Registration.id).in_(unchanged))
        .values(**marks)
        .execution_options(synchronize_session=False)
    )


def _unanswered(members: list[Member]) -> list[tuple[ConfirmationRequest, User]]:
    return [
        (request, user)
        for registration, event, request, user in members
        if request is not None
        and shown_status(registration, event, request) == ShownStatusEnum.NEEDS_CONFIRMATION
    ]


def _to_confirm(members: list[Member]) -> list[tuple[ConfirmationRequest, User]]:
    """Everyone in a group who has to confirm, or nobody if they have been emailed."""
    waiting = _unanswered(members)
    if all(request.email_status == ConfirmationRequestStatusEnum.SENT for request, _ in waiting):
        return []
    return waiting


def _to_remind(members: list[Member], now: datetime) -> list[tuple[ConfirmationRequest, User]]:
    """Everyone in a group who still has to confirm and wasn't reminded since staff asked."""
    return [
        (request, user)
        for request, user in _unanswered(members)
        if request.reminder_requested_at is not None
        and (
            request.reminder_sent_at is None
            or request.reminder_sent_at < request.reminder_requested_at
        )
        and request.deadline is not None
        and request.deadline > now
    ]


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
    # An earlier reminder was for an earlier date, before staff moved the event
    if has_spot_soon and (
        registration.reminder_sent_at is None
        or registration.reminder_sent_at < event.start_datetime - REMINDER_WITHIN
    ):
        key = f"reminder/{registration.group_id}/{event.start_datetime.isoformat()}"
        return email_texts.reminder, key, {"reminder_sent_at": now}
    return None
