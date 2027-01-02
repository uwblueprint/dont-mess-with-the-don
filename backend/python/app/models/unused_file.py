from sqlmodel import Field

from .base import BaseModel


class UnusedFile(BaseModel, table=True):
    """A stored file that something stopped using. The `delete_unused_files` job deletes it.

    The same key can be here more than once: each thing that stops using a file adds a row.
    """

    __tablename__ = "unused_files"

    id: int | None = Field(default=None, primary_key=True)
    # Not an ObjectKey: old rows can still have a URL here, and the job skips those
    key: str
