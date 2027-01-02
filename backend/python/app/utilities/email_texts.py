"""The wording of every email. Change the sentences here; the HTML is made from them."""

from dataclasses import dataclass
from datetime import datetime
from html import escape
from uuid import UUID

from app.config import settings
from app.models.enum import StrikeReasonEnum
from app.models.event import Event
from app.models.strike import Strike
from app.models.user import User
from app.services.implementations.strike_service import STRIKES_REQUIRING_CONFIRMATION


@dataclass(frozen=True)
class EmailText:
    """One email. `links` are pairs of a label and a URL."""

    subject: str
    paragraphs: list[str]
    links: list[tuple[str, str]]

    @property
    def text(self) -> str:
        links = "\n".join(f"{label}: {url}" for label, url in self.links)
        return "\n\n".join(filter(None, [*self.paragraphs, links]))

    @property
    def html(self) -> str:
        paragraphs = [escape(paragraph).replace("\n", "<br>") for paragraph in self.paragraphs]
        links = [f'<a href="{escape(url)}">{escape(label)}</a>' for label, url in self.links]
        return "".join(f"<p>{content}</p>" for content in [*paragraphs, *links])


@dataclass(frozen=True)
class EventDetails:
    """An event, and who in the family the email is about."""

    event: Event
    first_names: list[str]
    waiver_url: str | None

    @property
    def name(self) -> str:
        return _one_line(self.event.name)

    @property
    def summary(self) -> str:
        lines = [
            f"Event: {self.name}",
            f"When: {_when(self.event.start_datetime, self.event.end_datetime)}",
            f"Where: {self.event.location}",
        ]
        if self.first_names:
            lines.append(f"Who: {', '.join(self.first_names)}")
        return "\n".join(lines)

    @property
    def staff_message(self) -> list[str]:
        return [self.event.notification_body] if self.event.notification_body else []

    @property
    def event_link(self) -> tuple[str, str]:
        return "See the event", f"{settings.frontend_url.rstrip('/')}/events/{self.event.id}"

    @property
    def links(self) -> list[tuple[str, str]]:
        waiver = [("Read the waiver", self.waiver_url)] if self.waiver_url else []
        return [self.event_link, *waiver]


@dataclass(frozen=True)
class StrikeDetails:
    """A strike, and how many active ones the account holder has."""

    strike: Strike
    event: Event | None
    # Only if the strike was for their child
    child: User | None
    active_count: int

    @property
    def for_event(self) -> str:
        return f" for {_one_line(self.event.name)}" if self.event else ""

    @property
    def event_and_day(self) -> str:
        if self.event is None:
            return ""
        return f"{_one_line(self.event.name)} on {_day(self.event.start_datetime)}"

    @property
    def whose(self) -> str:
        if self.child is None:
            return "your"
        return f"{self.child.first_name or 'your child'}'s"


def lottery_entry(details: EventDetails) -> EmailText:
    return EmailText(
        subject=f"We got your entry for {details.name}",
        paragraphs=[
            f"Thanks for entering the lottery for {details.name}. "
            "We'll email you once the spots have been drawn.",
            details.summary,
        ],
        links=[details.event_link],
    )


def waitlisted(details: EventDetails) -> EmailText:
    return _on_the_waitlist(details, f"There aren't enough open spots at {details.name} right now.")


def not_drawn(details: EventDetails) -> EmailText:
    return _on_the_waitlist(
        details,
        f"The lottery for {details.name} has been drawn, and you didn't get a spot this time.",
    )


def _on_the_waitlist(details: EventDetails, reason: str) -> EmailText:
    return EmailText(
        subject=f"You're on the waitlist for {details.name}",
        paragraphs=[
            f"{reason} You're on the waitlist, and we'll email you if a spot opens up.",
            details.summary,
        ],
        links=[details.event_link],
    )


def signed_up(details: EventDetails) -> EmailText:
    return _has_a_spot(details, f"You're in: {details.name}", "You're signed up!")


def got_a_spot(details: EventDetails) -> EmailText:
    return _has_a_spot(
        details,
        f"You got a spot at {details.name}",
        "Good news, you got a spot!",
    )


def _has_a_spot(details: EventDetails, subject: str, opening: str) -> EmailText:
    return EmailText(
        subject=subject,
        paragraphs=[
            opening,
            details.summary,
            *details.staff_message,
            "Can't make it? Please cancel as early as you can, so someone else can come.",
        ],
        links=details.links,
    )


def reminder(details: EventDetails) -> EmailText:
    return EmailText(
        subject=f"Reminder: {details.name} is coming up",
        paragraphs=["See you soon!", details.summary, *details.staff_message],
        links=details.links,
    )


def confirm_your_spot(details: EventDetails, group_id: UUID, deadline: datetime) -> EmailText:
    """For people with strikes, who were already told they're in"""
    return _please_confirm(
        details,
        group_id,
        deadline,
        f"Please confirm your spot at {details.name}",
        f"{details.name} is coming up. People with {STRIKES_REQUIRING_CONFIRMATION} or more "
        "active strikes need to confirm their spot before each event.",
    )


def confirm_new_spot(details: EventDetails, group_id: UUID, deadline: datetime) -> EmailText:
    return _please_confirm(
        details,
        group_id,
        deadline,
        f"You got a spot at {details.name}. Please confirm it",
        "Good news, you got a spot! Please tell us if you're coming.",
    )


def confirm_reminder(details: EventDetails, group_id: UUID, deadline: datetime) -> EmailText:
    return _please_confirm(
        details,
        group_id,
        deadline,
        f"Reminder: please confirm your spot at {details.name}",
        f"You haven't told us yet if you're coming to {details.name}.",
    )


def _please_confirm(
    details: EventDetails, group_id: UUID, deadline: datetime, subject: str, opening: str
) -> EmailText:
    return EmailText(
        subject=subject,
        paragraphs=[
            opening,
            f"Confirm by {_day(deadline)}, {_time(deadline)}, or you'll lose the spot.",
            details.summary,
            "Can't make it? Say so on the same page, and someone else can come. "
            "You won't get a strike.",
        ],
        links=[
            (
                "Confirm or give up your spot",
                f"{settings.frontend_url.rstrip('/')}/confirm/{group_id}",
            )
        ],
    )


def spot_released(details: EventDetails) -> EmailText:
    return EmailText(
        subject=f"You lost your spot at {details.name}",
        paragraphs=[
            "You didn't confirm your spot in time, so it's no longer yours. "
            "You didn't get a strike for this.",
            details.summary,
            "Still want to come? Check if you can sign up again.",
        ],
        links=[details.event_link],
    )


def strike_given(details: StrikeDetails) -> EmailText:
    limit = STRIKES_REQUIRING_CONFIRMATION
    rule = "you'll need to confirm your spot before each event, or you'll lose it."
    if details.active_count < limit:
        what_happens = f"At {limit} active strikes, {rule}"
    else:
        what_happens = (
            f"With {limit} or more active strikes, {rule} We'll email you when it's time."
        )
    return EmailText(
        subject=f"You got a strike{details.for_event}",
        paragraphs=[
            *_why(details),
            f"You now have {_active_strikes(details.active_count)}. "
            f"This one expires on {_day(details.strike.expires_at)}.",
            what_happens,
        ],
        links=[],
    )


def _why(details: StrikeDetails) -> list[str]:
    strike, child = details.strike, details.child
    if strike.reason == StrikeReasonEnum.NO_SHOW:
        if child is None:
            return [f"You had a spot at {details.event_and_day} but weren't checked in."]
        name = child.first_name or "Your child"
        return [f"{name} had a spot at {details.event_and_day} but wasn't checked in."]
    if strike.reason == StrikeReasonEnum.LATE_CANCELLATION:
        # Staff can cancel for them, so don't say "you cancelled"
        return [
            f"This strike is because {details.whose} spot at {details.event_and_day} "
            "was cancelled too close to the start."
        ]
    event = f" for {details.event_and_day}" if details.event else ""
    return [f"Our staff gave you a strike{event}.", f"Note from staff: {strike.note}"]


def strike_removed(details: StrikeDetails) -> EmailText:
    if details.child is not None:
        which = f"for {details.whose} spot at {details.event_and_day}"
    elif details.event is not None:
        which = f"for {details.event_and_day}"
    else:
        assert details.strike.created_at is not None
        which = f"from {_day(details.strike.created_at)}"
    return EmailText(
        subject=f"Your strike{details.for_event} was removed",
        paragraphs=[
            f"Your strike {which} was removed, so it no longer counts.",
            f"You have {_active_strikes(details.active_count)} left.",
        ],
        links=[],
    )


def _active_strikes(count: int) -> str:
    return f"{count or 'no'} active strike{'' if count == 1 else 's'}"


def _one_line(name: str) -> str:
    """So an event's name can go in a subject"""
    return " ".join(name.split())


def _when(start: datetime, end: datetime) -> str:
    until = _time(end) if end.date() == start.date() else f"{_day(end)}, {_time(end)}"
    return f"{_day(start)}, {_time(start)} to {until}"


def _day(value: datetime) -> str:
    return f"{value:%A, %B} {value.day}, {value.year}"


def _time(value: datetime) -> str:
    return f"{value:%I:%M %p}".lstrip("0")
