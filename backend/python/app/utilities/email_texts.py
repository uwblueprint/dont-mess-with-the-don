"""The wording of every email. Change the sentences here; the HTML is made from them."""

from dataclasses import dataclass
from datetime import datetime
from html import escape

from app.config import settings
from app.models.event import Event


@dataclass(frozen=True)
class EmailText:
    """One email. `links` are pairs of a label and a URL."""

    subject: str
    paragraphs: list[str]
    links: list[tuple[str, str]]

    @property
    def text(self) -> str:
        links = "\n".join(f"{label}: {url}" for label, url in self.links)
        return "\n\n".join([*self.paragraphs, links])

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
        """On one line, so it can go in a subject"""
        return " ".join(self.event.name.split())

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


def _when(start: datetime, end: datetime) -> str:
    until = _time(end) if end.date() == start.date() else f"{_day(end)}, {_time(end)}"
    return f"{_day(start)}, {_time(start)} to {until}"


def _day(value: datetime) -> str:
    return f"{value:%A, %B} {value.day}, {value.year}"


def _time(value: datetime) -> str:
    return f"{value:%I:%M %p}".lstrip("0")
