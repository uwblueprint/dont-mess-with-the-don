import pytest
from fastapi import FastAPI

import app as app_module
from app import models
from app.config import Settings
from app.models import get_database_url, get_sync_database_url

REQUIRED = {
    "FIREBASE_PROJECT_ID": "dmwtd",
    "FRONTEND_URL": "https://example.org",
    "CORS_ORIGINS": '["https://example.org"]',
}


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    for name, value in REQUIRED.items():
        monkeypatch.setenv(name, value)


def load_settings() -> Settings:
    # _env_file=None so a developer's local .env never leaks into these tests
    return Settings(_env_file=None)  # type: ignore[call-arg]


def test_production_starts_with_every_setting(production):
    settings = load_settings()

    settings.check_production_settings()

    assert settings.cors_origins == ["https://example.org"]


@pytest.mark.parametrize("name", REQUIRED)
@pytest.mark.parametrize("empty", [True, False])
def test_production_needs_each_setting(production, monkeypatch, name, empty):
    if empty:
        monkeypatch.setenv(name, "[]" if name == "CORS_ORIGINS" else "")
    else:
        monkeypatch.delenv(name)

    with pytest.raises(ValueError, match=f"^Missing in production: {name}$"):
        load_settings().check_production_settings()


async def test_they_are_checked_when_the_app_starts(monkeypatch):
    monkeypatch.setattr(app_module, "init_models", lambda: None)
    monkeypatch.setattr(app_module.settings, "app_env", "production")
    monkeypatch.setattr(app_module.settings, "firebase_project_id", "")

    with pytest.raises(ValueError, match="^Missing in production: FIREBASE_PROJECT_ID"):
        async with app_module.lifespan(FastAPI()):
            pass


@pytest.mark.parametrize(
    ("given", "for_migrations", "for_the_app"),
    [
        (
            "postgresql://don:pw@db.example.org:5432/don",
            "postgresql://don:pw@db.example.org:5432/don",
            "postgresql+asyncpg://don:pw@db.example.org:5432/don",
        ),
        (
            "postgres://don:p%40w@db.example.org/don",
            "postgresql://don:p%40w@db.example.org/don",
            "postgresql+asyncpg://don:p%40w@db.example.org/don",
        ),
        (
            "postgres://don:pw@db.example.org/don?channel_binding=require&sslmode=require",
            "postgresql://don:pw@db.example.org/don?channel_binding=require&sslmode=require",
            "postgresql+asyncpg://don:pw@db.example.org/don?ssl=require",
        ),
        (
            "postgresql://don:pw@/don?host=/cloudsql/dmwtd:region:db",
            "postgresql://don:pw@/don?host=%2Fcloudsql%2Fdmwtd%3Aregion%3Adb",
            "postgresql+asyncpg://don:pw@/don?host=%2Fcloudsql%2Fdmwtd%3Aregion%3Adb",
        ),
    ],
)
def test_database_addresses_as_hosts_write_them(
    production, monkeypatch, given, for_migrations, for_the_app
):
    monkeypatch.setenv("DATABASE_URL", given)

    assert get_sync_database_url().render_as_string(hide_password=False) == for_migrations
    assert get_database_url().render_as_string(hide_password=False) == for_the_app


def test_database_errors_leave_out_what_was_being_saved(production, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://don:pw@db.example.org/don")
    for name in ("engine", "async_engine", "async_session_maker_instance"):
        monkeypatch.setattr(models, name, None)

    models.init_database()

    assert models.async_engine is not None
    assert models.async_engine.sync_engine.hide_parameters
