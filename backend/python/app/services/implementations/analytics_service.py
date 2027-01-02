import logging
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, and_, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload
from sqlmodel import col, select

from app.models.analytics import (
    AnalyticsSummary,
    EventTotals,
    PastEventRead,
    PeopleCount,
    PeopleFilters,
    PeopleTotals,
    PersonDetailRead,
    PersonPastEvent,
    PersonRead,
)
from app.models.attendance import Attendance
from app.models.enum import (
    EventRegistrationTypeEnum,
    EventStatusEnum,
    RegistrationStatusEnum,
    UserRole,
)
from app.models.event import Event
from app.models.registration import Registration
from app.models.user import User, age_today
from app.services.implementations.roster_service import full_name
from app.services.implementations.strike_service import StrikeService
from app.utilities.no_shows import is_no_show

# The oldest age in each group
AGE_GROUPS = {"0-12": 12, "13-17": 17, "18-24": 24, "25-34": 34, "35-49": 49, "50-64": 64}
OLDEST_GROUP = "65+"

# A person and an event
Outcome = tuple[int, UUID]


class PastEventNotFoundError(LookupError):
    """The event doesn't exist, isn't over, or was cancelled."""


class PersonNotFoundError(LookupError):
    """Nobody has this id."""


class AnalyticsService:
    """Numbers about past events and the people who come to them"""

    def __init__(self, logger: logging.Logger):
        self.strike_service = StrikeService(logger)

    async def get_summary(self, session: AsyncSession, now: datetime) -> AnalyticsSummary:
        events = await self.get_past_events(session, now)
        people = await self.get_people(session, now, PeopleFilters(), include_deleted=True)
        with_sign_up = [
            event for event in events if event.registration_type != EventRegistrationTypeEnum.DROPIN
        ]
        came = sum(event.attended for event in with_sign_up)
        expected = came + sum(event.no_shows for event in with_sign_up)
        ages = Counter(_age_group(person.age) for person in people)
        return AnalyticsSummary(
            events=EventTotals(
                past_events=len(events),
                registered=sum(event.registered for event in events),
                attended=sum(event.attended for event in events),
                no_shows=sum(event.no_shows for event in events),
                attendance_rate=came / expected if expected else None,
            ),
            people=PeopleTotals(
                total=len(people),
                attended=sum(person.events_attended > 0 for person in people),
                came_back=sum(person.events_attended > 1 for person in people),
                by_age_group=[
                    PeopleCount(label=label, count=ages[label])
                    for label in [*AGE_GROUPS, OLDEST_GROUP, None]
                ],
                by_gender=_count_by(person.gender for person in people),
                by_city=_count_by(person.city for person in people),
            ),
        )

    async def get_past_events(
        self, session: AsyncSession, now: datetime, event_id: UUID | None = None
    ) -> list[PastEventRead]:
        """Newest first. Cancelled events and drafts are left out."""
        statement = (
            select(Event)
            .where(_is_past(now))
            .order_by(col(Event.start_datetime).desc(), col(Event.id))
        )
        if event_id is not None:
            statement = statement.where(Event.id == event_id)
        events = (await session.execute(statement)).scalars().all()

        rows = await session.execute(
            select(Registration.event_instance_id, func.count())
            .where(Registration.status == RegistrationStatusEnum.ACCEPTED)
            .group_by(col(Registration.event_instance_id))
        )
        registered = {event_id: count for event_id, count in rows}
        attended, missed = await self._get_outcomes(session, now)
        attended_by_event = Counter(event_id for _, event_id in attended)
        missed_by_event = Counter(event_id for _, event_id in missed)
        return [
            PastEventRead(
                **event.model_dump(include=set(PastEventRead.model_fields)),
                capacity=event.max_attendees,
                registered=registered.get(event.id, 0),
                attended=attended_by_event[event.id],
                no_shows=missed_by_event[event.id],
            )
            for event in events
        ]

    async def get_past_event(
        self, session: AsyncSession, now: datetime, event_id: UUID
    ) -> PastEventRead:
        events = await self.get_past_events(session, now, event_id)
        if not events:
            raise PastEventNotFoundError(f"There is no past event with id {event_id}")
        return events[0]

    async def get_people(
        self,
        session: AsyncSession,
        now: datetime,
        filters: PeopleFilters,
        *,
        include_deleted: bool = False,
    ) -> list[PersonRead]:
        """Everyone with a profile except staff, by last name."""
        statement = (
            select(User).where(User.role != UserRole.ADMIN).options(joinedload(User.guardian))  # type: ignore[arg-type]
        )
        if not include_deleted:
            statement = statement.where(col(User.deleted_at).is_(None))
        result = await session.execute(statement)
        attended, missed = await self._get_outcomes(session, now)
        people = await self._read_people(session, now, result.scalars(), attended, missed)
        return sorted(
            (person for person in people if _matches(person, filters)),
            key=lambda person: (
                not person.last_name,
                _plain(person.last_name),
                _plain(person.first_name),
                person.user_id,
            ),
        )

    async def get_person(
        self, session: AsyncSession, now: datetime, user_id: int
    ) -> PersonDetailRead:
        """One person, and every past event they came to or missed, newest first."""
        user = await session.get(User, user_id, options=[joinedload(User.guardian)])  # type: ignore[arg-type]
        if user is None or user.deleted_at is not None:
            raise PersonNotFoundError(f"User with id {user_id} not found")
        attended, missed = await self._get_outcomes(session, now, user_id)
        [person] = await self._read_people(session, now, [user], attended, missed)
        attended_ids = {event_id for _, event_id in attended}
        result = await session.execute(
            select(Event)
            .where(col(Event.id).in_([event_id for _, event_id in [*attended, *missed]]))
            .order_by(col(Event.start_datetime).desc(), col(Event.id))
        )
        return PersonDetailRead(
            **person.model_dump(),
            past_events=[
                PersonPastEvent(
                    event_id=event.id,
                    name=event.name,
                    start_datetime=event.start_datetime,
                    attended=event.id in attended_ids,
                )
                for event in result.scalars()
            ],
        )

    async def _read_people(
        self,
        session: AsyncSession,
        now: datetime,
        users: Iterable[User],
        attended: list[Outcome],
        missed: list[Outcome],
    ) -> list[PersonRead]:
        attended_by_person = Counter(user_id for user_id, _ in attended)
        missed_by_person = Counter(user_id for user_id, _ in missed)
        strikes = await self.strike_service.count_all_active_strikes(session, now)
        people = []
        for user in users:
            account_holder = user.guardian or user
            assert user.id is not None and account_holder.id is not None
            people.append(
                PersonRead(
                    user_id=user.id,
                    first_name=user.first_name,
                    last_name=user.last_name,
                    profile_type=user.profile_type,
                    guardian_name=full_name(user.guardian) if user.guardian else None,
                    email=account_holder.email,
                    phone_number=account_holder.phone_number,
                    age=age_today(user.date_of_birth) if user.date_of_birth else None,
                    gender=user.gender,
                    city=user.city,
                    events_attended=attended_by_person[user.id],
                    no_shows=missed_by_person[user.id],
                    active_strikes=strikes[account_holder.id],
                )
            )
        return people

    async def _get_outcomes(
        self, session: AsyncSession, now: datetime, user_id: int | None = None
    ) -> tuple[list[Outcome], list[Outcome]]:
        """Who came to each past event, and who had a spot and didn't."""
        attended = (
            select(Attendance.user_id, Attendance.event_instance_id)
            .join(Event, col(Event.id) == col(Attendance.event_instance_id))
            .where(_is_past(now), col(Attendance.attended_at).is_not(None))
        )
        missed = (
            select(Registration.user_id, Registration.event_instance_id)
            .join(Event, col(Event.id) == col(Registration.event_instance_id))
            .where(_is_past(now), is_no_show())
        )
        if user_id is not None:
            attended = attended.where(Attendance.user_id == user_id)
            missed = missed.where(Registration.user_id == user_id)
        return (
            [(person, event) for person, event in await session.execute(attended)],
            [(person, event) for person, event in await session.execute(missed)],
        )


def _is_past(now: datetime) -> ColumnElement[bool]:
    return and_(
        col(Event.end_datetime) < now,
        col(Event.event_status).in_([EventStatusEnum.PUBLISHED, EventStatusEnum.COMPLETED]),
    )


def _age_group(age: int | None) -> str | None:
    if age is None:
        return None
    return next((label for label, oldest in AGE_GROUPS.items() if age <= oldest), OLDEST_GROUP)


def _plain(value: str | None) -> str:
    """Text to compare, because people type their own city and gender."""
    return " ".join((value or "").split()).casefold()


def _count_by(values: Iterable[str | None]) -> list[PeopleCount]:
    """The biggest group first. Each is labelled with its most common spelling."""
    spellings: dict[str, Counter[str]] = {}
    for value in values:
        spellings.setdefault(_plain(value), Counter())[(value or "").strip()] += 1
    counts = [
        PeopleCount(label=spelling.most_common(1)[0][0] or None, count=spelling.total())
        for spelling in spellings.values()
    ]
    return sorted(counts, key=lambda group: (-group.count, _plain(group.label)))


def _matches(person: PersonRead, filters: PeopleFilters) -> bool:
    if filters.min_age is not None and (person.age is None or person.age < filters.min_age):
        return False
    if filters.max_age is not None and (person.age is None or person.age > filters.max_age):
        return False
    if filters.city is not None and _plain(person.city) != _plain(filters.city):
        return False
    if filters.gender is not None and _plain(person.gender) != _plain(filters.gender):
        return False
    name = f"{person.first_name or ''} {person.last_name or ''}"
    return filters.name is None or _plain(filters.name) in _plain(name)
