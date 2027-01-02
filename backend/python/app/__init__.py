from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.cors import CORSMiddleware

from app.dependencies.services import (
    get_email_service,
    get_logger,
    get_scheduler_service,
    get_storage_service,
)
from app.services.jobs import init_jobs

from .config import settings
from .models import init_app as init_models
from .routers import init_app as init_routers

# Largest request body for any route without its own limit (JSON bodies are far
# smaller). Upload routes set larger limits; see request_body_limit.
DEFAULT_MAX_BODY_SIZE = 1024 * 1024


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan management"""
    init_models()

    # In production, a missing setting fails the deploy instead of the first request.
    # Dev/test stay lazy and fall back to placeholder URLs and logged emails.
    if settings.is_production:
        settings.check_production_settings()
        get_storage_service()
        get_email_service()

    # Initialize scheduler
    scheduler_service = get_scheduler_service()
    scheduler_service.start()

    try:
        init_jobs(scheduler_service)
        yield
    finally:
        # Shutdown scheduler
        scheduler_service.stop()


async def log_server_error(request: Request, error: HTTPException) -> Response:
    """Routes answer "An unexpected error occurred", so the log has to say what it was."""
    if error.status_code >= 500:
        get_logger().error(
            f"{request.method} {request.url.path} failed", exc_info=error.__cause__ or error
        )
    return await http_exception_handler(request, error)


def create_app() -> FastAPI:
    """Create and configure FastAPI application"""

    app = FastAPI(
        title="Don't Mess With The Don API",
        description="Backend API for the DMWTD event management platform",
        version="1.0.0",
        lifespan=lifespan,
        # Counted as the body arrives, so oversized requests are cut off before parsing
        max_body_size=DEFAULT_MAX_BODY_SIZE,
        docs_url="/docs" if settings.is_development else None,
        redoc_url="/redoc" if settings.is_development else None,
    )

    # Configure CORS
    cors_origins = settings.cors_origins.copy()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_origin_regex=r"^https://dmwtd--pr.*\.web\.app$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.add_exception_handler(HTTPException, log_server_error)  # type: ignore[arg-type]

    init_routers(app)

    return app
