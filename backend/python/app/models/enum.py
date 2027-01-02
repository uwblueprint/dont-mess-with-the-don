from enum import Enum


class UserProfileType(str, Enum):
    CHILD = "child"
    GUEST = "guest"
    DEFAULT = "default"


class UserProvider(str, Enum):
    MICROSOFT = "microsoft"
    GOOGLE = "google"


class UserRole(str, Enum):
    ATTENDEE = "attendee"
    ADMIN = "admin"


class EntityEnum(str, Enum):
    A = "A"
    B = "B"
    C = "C"
    D = "D"


class SimpleEntityEnum(str, Enum):
    A = "A"
    B = "B"
    C = "C"
    D = "D"


class StrikeReasonEnum(str, Enum):
    NO_SHOW = "no_show"
    LATE_CANCELLATION = "late_cancellation"
    MANUAL = "manual"


class RegistrationStatusEnum(str, Enum):
    ACCEPTED = "accepted"
    CANCELLED = "cancelled"
    WAITLIST = "waitlist"


class ShownStatusEnum(str, Enum):
    PENDING = "pending"
    WAITLISTED = "waitlisted"
    NEEDS_CONFIRMATION = "needs_confirmation"
    CONFIRMED = "confirmed"
    ACCEPTED = "accepted"
    CANCELLED = "cancelled"


class RegistrationStateEnum(str, Enum):
    NOT_OPEN = "not_open"
    OPEN = "open"
    WAITLIST = "waitlist"
    FULL = "full"
    CLOSED = "closed"
    DROP_IN = "drop_in"


class ConfirmationRequestStatusEnum(str, Enum):
    PENDING = "pending"
    FAILED = "failed"
    SENT = "sent"
    CONFIRMED = "confirmed"
    DECLINED = "declined"
    RELEASED = "released"


class ConfirmationStateEnum(str, Enum):
    NEEDS_CONFIRMATION = "needs_confirmation"
    CONFIRMED = "confirmed"
    DECLINED = "declined"
    EXPIRED = "expired"
    CLOSED = "closed"


class EventRegistrationTypeEnum(str, Enum):
    LOTTERY = "lottery"
    AUTO_APPROVE = "auto_approve"
    DROPIN = "dropin"


class EventStatusEnum(str, Enum):
    DRAFT = "draft"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class EventSeriesStatusEnum(str, Enum):
    DRAFT = "draft"
    PUBLISHED = "published"


class SignUpModeEnum(str, Enum):
    INDIVIDUAL = "individual"
    CHILD_ONLY = "child_only"
    GROUP = "group"


class QuestionTypeEnum(str, Enum):
    SHORT_ANSWER = "short_answer"
    PARAGRAPH = "paragraph"
    MULTIPLE_CHOICE = "multiple_choice"
    CHECKBOXES = "checkboxes"
    DATE = "date"
    TIME = "time"
    EMAIL = "email"


class BucketVisibility(str, Enum):
    PUBLIC = "public"
    PRIVATE = "private"
