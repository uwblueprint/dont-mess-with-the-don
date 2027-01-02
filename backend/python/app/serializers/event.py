from app.models.enum import BucketVisibility
from app.models.event import Event, EventRead
from app.services.implementations.check_in_service import toronto_now
from app.services.interfaces.storage_service import IStorageService
from app.utilities.spots import SpotCounts, registration_state


def event_read(
    event: Event,
    storage: IStorageService,
    *,
    include_photos: bool = False,
    include_keys: bool = False,
    spots: SpotCounts = SpotCounts(),
) -> EventRead:
    """`include_photos`: True only when the caller may see post-event photos.

    `include_keys`: True only for admins.
    """
    photos = (
        [
            storage.url_for(key, BucketVisibility.PRIVATE)
            for key in event.post_event_photo_keys or []
        ]
        if include_photos
        else []
    )
    return EventRead.model_validate(
        {
            **event.model_dump(),
            "headline_image_key": event.headline_image_key if include_keys else None,
            # Other people get it by email once they have a spot
            "notification_body": event.notification_body if include_keys else None,
            # The column is nullable; treat NULL as no photos
            "post_event_photo_keys": (event.post_event_photo_keys or []) if include_keys else None,
            "headline_image_url": storage.url_for(
                event.headline_image_key, BucketVisibility.PUBLIC
            ),
            "post_event_photo_urls": photos,
            "spots_filled": spots.accepted,
            "waitlist_count": spots.waitlisted,
            "registration_state": registration_state(event, spots, toronto_now()),
        }
    )
