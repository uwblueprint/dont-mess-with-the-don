from app.models.enum import BucketVisibility
from app.models.event_type import EventType, EventTypeRead
from app.services.interfaces.storage_service import IStorageService


def event_type_read(
    event_type: EventType, storage: IStorageService, *, include_keys: bool = False
) -> EventTypeRead:
    """`include_keys`: True only for admins."""
    return EventTypeRead.model_validate(
        {
            **event_type.model_dump(),
            "headline_image_key": event_type.headline_image_key if include_keys else None,
            "notification_body": event_type.notification_body if include_keys else None,
            "headline_image_url": storage.url_for(
                event_type.headline_image_key, BucketVisibility.PUBLIC
            ),
        }
    )
