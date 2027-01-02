"""Scheduled jobs - follows same pattern as routers"""

from app.services.implementations.scheduler_service import SchedulerService


def init_jobs(scheduler_service: SchedulerService) -> None:
    """Initialize all scheduled jobs - add new jobs here

    This function follows the same pattern as app.routers.init_app().
    To add a new scheduled job:
    1. Create a new file in this directory (e.g., email_jobs.py)
    2. Define your job function
    3. Import and register it here
    """
    from .email_jobs import send_due_emails
    from .event_generation_jobs import generate_recurring_events
    from .file_cleanup_jobs import delete_unused_files
    from .publishing_jobs import publish_scheduled_events
    from .strike_jobs import issue_no_show_strikes

    scheduler_service.add_cron_job(
        generate_recurring_events,
        job_id="generate_recurring_events",
        hour=0,
        minute=5,
    )
    scheduler_service.add_cron_job(
        issue_no_show_strikes,
        job_id="issue_no_show_strikes",
        minute="*/15",
    )
    scheduler_service.add_cron_job(
        publish_scheduled_events,
        job_id="publish_scheduled_events",
        minute="*/5",
    )
    scheduler_service.add_cron_job(
        send_due_emails,
        job_id="send_due_emails",
        minute="*/5",
    )
    scheduler_service.add_cron_job(
        delete_unused_files,
        job_id="delete_unused_files",
        minute="*/5",
    )
