from datetime import datetime

from dateutil.relativedelta import relativedelta
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.event import Event
from app.models.waiver_signed import WaiverSigned

# How long accepting a waiver covers other events that use the same template
WAIVER_VALID_FOR = relativedelta(years=1)


class WaiverService:
    """Who has accepted an event's waiver"""

    async def people_not_covered(
        self, session: AsyncSession, event: Event, user_ids: list[int]
    ) -> set[int]:
        """Who still has to accept the event's waiver. Nobody, if it doesn't have one.

        An uploaded signed waiver counts the same as accepting with the checkbox.
        """
        if event.waiver_template_id is None:
            return set()
        result = await session.execute(
            select(WaiverSigned).where(
                col(WaiverSigned.user_id).in_(user_ids),
                WaiverSigned.waiver_template_id == event.waiver_template_id,
            )
        )
        covered = {
            waiver.user_id
            for waiver in result.scalars()
            if waiver.event_id == event.id
            or waiver.signed_at + WAIVER_VALID_FOR > event.start_datetime
        }
        return set(user_ids) - covered

    async def add_acceptances(
        self,
        session: AsyncSession,
        event: Event,
        user_ids: list[int],
        signed_by: int,
        now: datetime,
    ) -> None:
        """Stage an acceptance for each person without one for this event; the caller commits.

        Does nothing if the event has no waiver.
        """
        if event.waiver_template_id is None:
            return
        result = await session.execute(
            select(WaiverSigned.user_id).where(
                col(WaiverSigned.user_id).in_(user_ids),
                WaiverSigned.event_id == event.id,
                WaiverSigned.waiver_template_id == event.waiver_template_id,
            )
        )
        already_accepted = set(result.scalars())
        session.add_all(
            WaiverSigned(
                user_id=user_id,
                signed_by_user_id=signed_by,
                event_id=event.id,
                waiver_template_id=event.waiver_template_id,
                signed_at=now,
            )
            for user_id in user_ids
            if user_id not in already_accepted
        )
