from fastapi import FastAPI

from . import (
    analytics_routes,
    attendance_routes,
    auth_routes,
    check_in_routes,
    child_routes,
    confirmation_reminder_routes,
    confirmation_request_routes,
    confirmation_routes,
    entity_routes,
    event_routes,
    event_series_routes,
    event_type_routes,
    feedback_form_routes,
    form_submission_routes,
    form_template_routes,
    my_events_routes,
    registration_routes,
    roster_routes,
    simple_entity_routes,
    strike_routes,
    upload_routes,
    user_routes,
    waiver_signed_routes,
    waiver_template_routes,
)


def init_app(app: FastAPI) -> None:
    """Initialize all routers with the FastAPI app"""
    app.include_router(auth_routes.router)
    app.include_router(entity_routes.router)
    app.include_router(form_submission_routes.router)
    app.include_router(form_template_routes.router)
    app.include_router(feedback_form_routes.router)
    app.include_router(event_routes.router)
    app.include_router(check_in_routes.router)
    app.include_router(my_events_routes.router)
    app.include_router(roster_routes.router)
    app.include_router(analytics_routes.router)
    app.include_router(registration_routes.router)
    app.include_router(simple_entity_routes.router)
    app.include_router(child_routes.router)
    app.include_router(user_routes.router)
    app.include_router(strike_routes.router)
    app.include_router(confirmation_request_routes.router)
    app.include_router(confirmation_routes.router)
    app.include_router(confirmation_reminder_routes.router)
    app.include_router(attendance_routes.router)
    app.include_router(event_series_routes.router)
    app.include_router(event_type_routes.router)
    app.include_router(waiver_signed_routes.router)
    app.include_router(waiver_template_routes.router)
    app.include_router(upload_routes.router)
