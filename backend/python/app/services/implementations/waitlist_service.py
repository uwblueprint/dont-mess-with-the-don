import logging
import random
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.enum import EventRegistrationTypeEnum, RegistrationStatusEnum
from app.models.event import Event
from app.models.registration import Registration
from app.models.user import User
from app.services.implementations.confirmation_request_service import ConfirmationRequestService
from app.services.implementations.strike_service import StrikeService
from app.utilities.spots import get_spot_counts, is_undrawn_lottery

# Anyone who gets a spot with less than this left before the event must confirm it
PROMOTION_CONFIRM_WITHIN = timedelta(hours=48)


class WaitlistService:
    """Gives free spots to the people waiting for them"""

    def __init__(self, logger: logging.Logger):
        self.confirmation_request_service = ConfirmationRequestService(logger)
        self.strike_service = StrikeService(logger)

    async def fill_spots(
        self, session: AsyncSession, event: Event, now: datetime
    ) -> list[Registration]:
        """Accept waiting groups while they fit. The caller has locked the event, and commits.

        A group that doesn't fit keeps its place. Returns everyone who got a spot.
        """
        if (
            event.event_status != "published"
            or event.start_datetime <= now
            or is_undrawn_lottery(event)
        ):
            return []

        result = await session.execute(
            select(Registration)
            .where(
                Registration.event_instance_id == event.id,
                Registration.status == RegistrationStatusEnum.WAITLIST,
            )
            .order_by(col(Registration.registered_at), col(Registration.id))
        )
        groups: dict[UUID, list[Registration]] = {}
        for registration in result.scalars():
            groups.setdefault(registration.group_id, []).append(registration)
        line = list(groups.values())
        if event.registration_type == EventRegistrationTypeEnum.LOTTERY:
            random.SystemRandom().shuffle(line)

        free = event.max_attendees - (await get_spot_counts(session, [event.id]))[event.id].accepted
        promoted: list[Registration] = []
        for group in line:
            if len(group) > free:
                continue
            free -= len(group)
            for registration in group:
                registration.status = RegistrationStatusEnum.ACCEPTED
                registration.updated_at = now
            await self._ask_to_confirm_if_needed(session, event, group, now)
            promoted += group
        return promoted

    async def _ask_to_confirm_if_needed(
        self, session: AsyncSession, event: Event, group: list[Registration], now: datetime
    ) -> None:
        # Strikes are the guardian's, so they're the same for the whole group
        if (
            event.start_datetime - now >= PROMOTION_CONFIRM_WITHIN
            and event.registration_type != EventRegistrationTypeEnum.LOTTERY
            and not await self.strike_service.requires_confirmation(session, group[0].user_id, now)
        ):
            return
        await self.ask_to_confirm(session, group, now)

    async def ask_to_confirm(
        self, session: AsyncSession, group: list[Registration], now: datetime
    ) -> None:
        """Make a group confirm their spots. The caller has locked the event, and commits.

        Nobody can answer without an email address, so those groups count as confirmed.
        """
        account_holder = await session.get_one(
            User, await self.strike_service.account_holder_id(session, group[0].user_id)
        )
        await self.confirmation_request_service.add_for_group(
            session, group, confirmed_at=None if account_holder.email else now
        )
