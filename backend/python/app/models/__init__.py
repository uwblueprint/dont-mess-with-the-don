import os
from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import SQLModel, create_engine

# Database engines
engine: Engine | None = None
async_engine: AsyncEngine | None = None
async_session_maker_instance: async_sessionmaker[AsyncSession] | None = None


def get_database_url() -> str:
    """Get database URL based on environment"""
    if os.getenv("APP_ENV") == "production":
        return os.getenv("DATABASE_URL", "").replace("postgresql://", "postgresql+asyncpg://")
    else:
        return "postgresql+asyncpg://{username}:{password}@{host}:5432/{db}".format(
            username=os.getenv("POSTGRES_USER"),
            password=os.getenv("POSTGRES_PASSWORD"),
            host=os.getenv("DB_HOST"),
            db=(
                os.getenv("POSTGRES_DB_TEST")
                if os.getenv("APP_ENV") == "testing"
                else os.getenv("POSTGRES_DB_DEV")
            ),
        )


def init_database() -> None:
    """Initialize database engines and session makers"""
    global engine, async_engine, async_session_maker_instance

    database_url = get_database_url()
    sync_database_url = database_url.replace("postgresql+asyncpg://", "postgresql://")

    app_env = os.getenv("APP_ENV", "development")
    echo_sql = app_env in ("development", "testing")

    # Synchronous engine for migrations
    engine = create_engine(sync_database_url, echo=echo_sql)

    # Asynchronous engine for application
    async_engine = create_async_engine(database_url, echo=echo_sql)

    # Async session maker
    async_session_maker_instance = async_sessionmaker(async_engine, expire_on_commit=False)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency to get database session"""
    if async_session_maker_instance is None:
        raise RuntimeError("Database not initialized. Call init_database() first.")
    async with async_session_maker_instance() as session:
        try:
            yield session
        finally:
            await session.close()


def create_db_and_tables() -> None:
    """Create database tables - used in testing"""
    if engine is None:
        raise RuntimeError("Database not initialized. Call init_database() first.")
    SQLModel.metadata.create_all(engine)


def register_models() -> None:
    """Import every model so it is registered on SQLModel.metadata.

    Kept separate from init_app so tests can populate the metadata without
    opening a database connection.
    """
    from .attendance import Attendance  # noqa: F401
    from .confirmation_requests import ConfirmationRequest  # noqa: F401
    from .entity import Entity  # noqa: F401
    from .event import Event  # noqa: F401
    from .event_series import EventSeries  # noqa: F401
    from .event_type import EventType  # noqa: F401
    from .form_submission import FormSubmission  # noqa: F401
    from .form_template import FormTemplate  # noqa: F401
    from .registration import Registration  # noqa: F401
    from .simple_entity import SimpleEntity  # noqa: F401
    from .strike import Strike  # noqa: F401
    from .unused_file import UnusedFile  # noqa: F401
    from .user import User  # noqa: F401
    from .waiver_signed import WaiverSigned  # noqa: F401
    from .waiver_template import WaiverTemplate  # noqa: F401


def init_app(_app: Any | None = None) -> None:
    """Initialize database for the application"""
    register_models()

    init_database()

    # Create tables if in testing mode
    if os.getenv("APP_ENV") == "testing":
        create_db_and_tables()
