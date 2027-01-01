from datetime import UTC, datetime, timedelta

import pytest

from app.models.toronto_datetime import to_toronto_naive
from app.utilities.registration_window import (
    RegistrationWindowError,
    check_default_window,
    check_event_window,
)

START = datetime(2027, 6, 1, 10)
HOUR = timedelta(hours=1)


def test_z_is_converted_to_toronto_time():
    assert to_toronto_naive(datetime(2027, 6, 1, 14, tzinfo=UTC)) == datetime(2027, 6, 1, 10)
    assert to_toronto_naive(datetime(2027, 1, 1, 15, tzinfo=UTC)) == datetime(2027, 1, 1, 10)


def test_time_without_a_timezone_is_unchanged():
    assert to_toronto_naive(START) == START


@pytest.mark.parametrize(
    ("kind", "opens", "closes", "ok"),
    [
        ("auto_approve", None, None, True),
        ("auto_approve", None, START, True),
        ("auto_approve", None, START + HOUR, False),
        ("auto_approve", START - HOUR, START - 2 * HOUR, False),
        ("auto_approve", START - HOUR, START - HOUR, False),
        ("auto_approve", START - 2 * HOUR, START - HOUR, True),
        # No closing time means registration closes when the event starts
        ("auto_approve", START - HOUR, None, True),
        ("auto_approve", START, None, False),
        ("lottery", None, None, False),
        ("lottery", None, START, False),
        ("lottery", None, START - HOUR, True),
    ],
)
def test_event_window(kind, opens, closes, ok):
    if ok:
        check_event_window(kind, opens, closes, START)
    else:
        with pytest.raises(RegistrationWindowError):
            check_event_window(kind, opens, closes, START)


@pytest.mark.parametrize(
    ("kind", "opens_before", "closes_before", "ok"),
    [
        ("auto_approve", None, None, True),
        ("auto_approve", None, 0, True),
        ("auto_approve", 1, 2, False),
        ("auto_approve", 1, 1, False),
        ("auto_approve", 2, 1, True),
        ("auto_approve", 1, None, True),
        ("auto_approve", 0, None, False),
        ("lottery", None, None, False),
        ("lottery", None, 0, False),
        ("lottery", None, 1, True),
    ],
)
def test_default_window(kind, opens_before, closes_before, ok):
    if ok:
        check_default_window(kind, opens_before, closes_before)
    else:
        with pytest.raises(RegistrationWindowError):
            check_default_window(kind, opens_before, closes_before)
