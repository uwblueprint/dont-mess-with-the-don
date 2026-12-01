from sqlmodel import SQLModel


class UploadResult(SQLModel):
    """A stored upload. Save `key` on the row; `url` is only for previewing it now.

    For private uploads `url` is a short-lived signed URL, so it must never be stored.
    """

    key: str
    url: str
