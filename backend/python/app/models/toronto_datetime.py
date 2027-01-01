"""Datetime field type for times stored naive in Toronto time."""

from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import AfterValidator


def to_toronto_naive(value: datetime) -> datetime:
    """Convert a time sent with a timezone (such as a trailing `Z`) to naive Toronto time."""
    if value.tzinfo is None:
        return value
    try:
        return value.astimezone(ZoneInfo("America/Toronto")).replace(tzinfo=None)
    except OverflowError as error:
        raise ValueError("must be a valid date in Toronto time") from error


# Use as a field type. Validation then runs on every model that has the field.
TorontoDatetime = Annotated[datetime, AfterValidator(to_toronto_naive)]
