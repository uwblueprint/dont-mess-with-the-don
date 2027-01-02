import os
from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy import URL, Engine, make_url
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


def get_sync_database_url() -> URL:
    """Get database URL based on environment, for migrations and the seed script"""
    if os.getenv("APP_ENV") == "production":
        # Some hosts write it as postgres://, which SQLAlchemy doesn't accept
        return make_url(os.getenv("DATABASE_URL", "")).set(drivername="postgresql")
    return make_url(
        "postgresql://{username}:{password}@{host}:5432/{db}".format(
            username=os.getenv("POSTGRES_USER"),
            password=os.getenv("POSTGRES_PASSWORD"),
            host=os.getenv("DB_HOST"),
            db=(
                os.getenv("POSTGRES_DB_TEST")
                if os.getenv("APP_ENV") == "testing"
                else os.getenv("POSTGRES_DB_DEV")
            ),
        )
    )


def get_database_url() -> URL:
    """The same URL for the app, with the options asyncpg also has. It calls `sslmode` `ssl`"""
    url = get_sync_database_url()
    names = {"host": "host", "port": "port", "sslmode": "ssl"}
    options = {names[name]: value for name, value in url.query.items() if name in names}
    return url.set(drivername="postgresql+asyncpg", query=options)


def init_database() -> None:
    """Initialize database engines and session makers"""
    global engine, async_engine, async_session_maker_instance

    app_env = os.getenv("APP_ENV", "development")
    echo_sql = app_env in ("development", "testing")

    # Synchronous engine for migrations
    engine = create_engine(get_sync_database_url(), echo=echo_sql)

    # Asynchronous engine for application
    async_engine = create_async_engine(
        get_database_url(),
        echo=echo_sql,
        # Errors are logged, and shouldn't include people's details in production
        hide_parameters=not echo_sql,
        # Reconnect if the database restarted or closed an idle connection
        pool_pre_ping=True,
    )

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
