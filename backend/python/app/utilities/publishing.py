"""Who sees an event, and when a scheduled one is published."""

from datetime import datetime

from app.models.enum import EventStatusEnum, UserRole
from app.models.event import Event
from app.models.user import User

UNPUBLISHED = (EventStatusEnum.DRAFT, EventStatusEnum.SCHEDULED)


class PublishAtError(ValueError):
    """The event can't be published at this time."""


def can_see_event(user: User | None, event: Event) -> bool:
    """Drafts and scheduled events are only for admins."""
    return event.event_status not in UNPUBLISHED or (
        user is not None and user.role == UserRole.ADMIN
    )


def check_publish_at(event: Event, now: datetime, *, rescheduled: bool) -> None:
    """Check a scheduled event's `publish_at`, and clear it for any other status.

    It only has to be in the future when it is `rescheduled`, so an event that is due but not
    published yet can still be edited.
    """
    if event.event_status != EventStatusEnum.SCHEDULED:
        event.publish_at = None
        return
    if event.publish_at is None:
        raise PublishAtError("A scheduled event needs a publish_at time")
    if event.publish_at >= event.start_datetime:
        raise PublishAtError("publish_at must be before the event starts")
    if rescheduled and event.publish_at <= now:
        raise PublishAtError("publish_at must be in the future")
