import logging
from functools import lru_cache

from app.config import Settings, settings
from app.services.implementations.account_deletion_service import AccountDeletionService
from app.services.implementations.analytics_service import AnalyticsService
from app.services.implementations.attendance_service import AttendanceService
from app.services.implementations.check_in_service import CheckInService
from app.services.implementations.confirmation_request_service import ConfirmationRequestService
from app.services.implementations.confirmation_service import ConfirmationService
from app.services.implementations.email_service import ResendEmailService
from app.services.implementations.entity_service import EntityService
from app.services.implementations.event_series_service import EventSeriesService
from app.services.implementations.event_service import EventService
from app.services.implementations.event_type_service import EventTypeService
from app.services.implementations.form_submission_service import FormSubmissionService
from app.services.implementations.form_template_service import FormTemplateService
from app.services.implementations.logging_email_service import LoggingEmailService
from app.services.implementations.my_events_service import MyEventsService
from app.services.implementations.notification_service import NotificationService
from app.services.implementations.registration_service import RegistrationService
from app.services.implementations.roster_service import RosterService
from app.services.implementations.scheduler_service import SchedulerService
from app.services.implementations.simple_entity_service import SimpleEntityService
from app.services.implementations.storage_service import R2StorageService
from app.services.implementations.strike_service import StrikeService
from app.services.implementations.unconfigured_storage_service import UnconfiguredStorageService
from app.services.implementations.user_service import UserService
from app.services.implementations.waiver_service import WaiverService
from app.services.interfaces.email_service import IEmailService
from app.services.interfaces.storage_service import IStorageService


@lru_cache
def get_logger() -> logging.Logger:
    """Get logger instance"""
    return logging.getLogger(__name__)


@lru_cache
def get_entity_service() -> EntityService:
    """Get entity service instance"""
    logger = get_logger()
    return EntityService(logger)


@lru_cache
def get_registration_service() -> RegistrationService:
    """Get registration service instance"""
    logger = get_logger()
    return RegistrationService(logger)


@lru_cache
def get_simple_entity_service() -> SimpleEntityService:
    """Get simple entity service instance"""
    logger = get_logger()
    return SimpleEntityService(logger)


@lru_cache
def get_event_service() -> EventService:
    """Get event service instance"""
    logger = get_logger()
    return EventService(logger)


@lru_cache
def get_user_service() -> UserService:
    """Get user service instance"""
    logger = get_logger()
    return UserService(logger)


@lru_cache
def get_account_deletion_service() -> AccountDeletionService:
    """Get account deletion service instance"""
    logger = get_logger()
    return AccountDeletionService(logger)


@lru_cache
def get_confirmation_request_service() -> ConfirmationRequestService:
    """Get confirmation request service instance"""
    logger = get_logger()
    return ConfirmationRequestService(logger)


@lru_cache
def get_confirmation_service() -> ConfirmationService:
    """Get confirmation service instance"""
    logger = get_logger()
    return ConfirmationService(logger)


@lru_cache
def get_form_submission_service() -> FormSubmissionService:
    """Get form submission service instance"""
    logger = get_logger()
    return FormSubmissionService(logger)


@lru_cache
def get_form_template_service() -> FormTemplateService:
    """Get form template service instance"""
    logger = get_logger()
    return FormTemplateService(logger)


@lru_cache
def get_attendance_service() -> AttendanceService:
    """Get attendance service instance"""
    logger = get_logger()
    return AttendanceService(logger)


@lru_cache
def get_check_in_service() -> CheckInService:
    """Get check-in service instance"""
    logger = get_logger()
    return CheckInService(logger)


@lru_cache
def get_strike_service() -> StrikeService:
    """Get strike service instance"""
    logger = get_logger()
    return StrikeService(logger)


@lru_cache
def get_roster_service() -> RosterService:
    """Get roster service instance"""
    logger = get_logger()
    return RosterService(logger)


@lru_cache
def get_analytics_service() -> AnalyticsService:
    """Get analytics service instance"""
    logger = get_logger()
    return AnalyticsService(logger)


@lru_cache
def get_my_events_service() -> MyEventsService:
    """Get My Events service instance"""
    logger = get_logger()
    return MyEventsService(logger)


@lru_cache
def get_event_series_service() -> EventSeriesService:
    """Get event series service instance"""
    logger = get_logger()
    return EventSeriesService(logger)


@lru_cache
def get_event_type_service() -> EventTypeService:
    """Get event type service instance"""
    logger = get_logger()
    return EventTypeService(logger)


@lru_cache
def get_waiver_service() -> WaiverService:
    """Get waiver service instance"""
    return WaiverService()


R2_REQUIRED_SETTINGS = (
    "r2_access_key_id",
    "r2_secret_access_key",
    "r2_public_bucket_name",
    "r2_private_bucket_name",
    "r2_public_base_url",
    "r2_endpoint_url",
)


def build_storage_service(logger: logging.Logger, app_settings: Settings) -> IStorageService:
    """R2 when configured. Outside production, no R2 settings at all gives a stub.

    Production always builds R2, so missing settings fail there. A partial R2
    config also fails in every environment, since it's most likely a typo.
    """
    unconfigured = not any(getattr(app_settings, name) for name in R2_REQUIRED_SETTINGS)
    if unconfigured and not app_settings.is_production:
        logger.warning("R2 is not configured; using placeholder storage URLs")
        return UnconfiguredStorageService()
    return R2StorageService(logger, app_settings)


@lru_cache
def get_storage_service() -> IStorageService:
    """Get storage service instance (bucket/credentials come from settings)"""
    return build_storage_service(get_logger(), settings)


def build_email_service(logger: logging.Logger, app_settings: Settings) -> IEmailService:
    """Resend when RESEND_API_KEY is set. Outside production, no key logs emails instead.

    Production always builds Resend, so a missing key or sender fails there.
    """
    if not app_settings.resend_api_key and not app_settings.is_production:
        logger.warning("RESEND_API_KEY is not set; emails will be logged, not sent")
        # Uvicorn's logger, because the app's own doesn't show info messages
        return LoggingEmailService(logging.getLogger("uvicorn.error"))
    return ResendEmailService(logger, app_settings.resend_api_key, app_settings.email_from)


@lru_cache
def get_email_service() -> IEmailService:
    """Get email service instance (API key and sender come from settings)"""
    return build_email_service(get_logger(), settings)


@lru_cache
def get_notification_service() -> NotificationService:
    """Get notification service instance"""
    return NotificationService(get_logger(), get_email_service(), get_storage_service())


@lru_cache
def get_scheduler_service() -> SchedulerService:
    """Get scheduler service instance"""
    logger = get_logger()
    return SchedulerService(logger)
