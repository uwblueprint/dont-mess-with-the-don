from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any, TypeVar

from fastapi import Response

from app.utilities.csv_utils import generate_csv_from_list

Row = TypeVar("Row")


class CSVResponse(Response):
    media_type = "text/csv"


def csv_response(
    filename: str, columns: dict[str, Callable[[Row], Any]], rows: Iterable[Row]
) -> CSVResponse:
    """A file to open in Excel. `columns` has each column's title and how to get its value."""
    content = generate_csv_from_list(
        [{title: _cell(value(row)) for title, value in columns.items()} for row in rows],
        header=True,
        field=list(columns),
    )
    return CSVResponse(
        # Excel needs the mark at the start to show accents
        f"\ufeff{content}",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _cell(value: Any) -> Any:
    if isinstance(value, datetime):
        return f"{value:%Y-%m-%d %H:%M}"
    # Excel would run this as a formula, and people choose their own names
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value
