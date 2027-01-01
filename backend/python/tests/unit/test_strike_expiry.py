from datetime import datetime

import pytest

from app.config import settings
from app.services.implementations.strike_service import strike_expires_at


@pytest.fixture(autouse=True)
def _six_month_expiry(monkeypatch):
    monkeypatch.setattr(settings, "strike_expiry_months", 6)


def test_expires_six_months_after_it_is_given():
    assert strike_expires_at(datetime(2026, 12, 16, 9, 0)) == datetime(2027, 6, 16, 9, 0)


def test_expiry_clamps_to_end_of_shorter_month():
    assert strike_expires_at(datetime(2026, 8, 31, 18, 0)) == datetime(2027, 2, 28, 18, 0)


def test_expiry_uses_configured_months(monkeypatch):
    monkeypatch.setattr(settings, "strike_expiry_months", 3)

    assert strike_expires_at(datetime(2026, 12, 15, 10, 0)) == datetime(2027, 3, 15, 10, 0)
