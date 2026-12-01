import io

import pytest
from fastapi import HTTPException, UploadFile

from app.models.enum import BucketVisibility
from app.models.object_key import validate_object_key
from app.services.implementations.storage_service import build_object_key
from app.utilities.uploads import (
    HEADLINE_IMAGE,
    MB,
    PDF,
    WAIVER_TEMPLATE,
    UploadRule,
    detect_content_type,
    store_upload,
)

JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 100
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
WEBP_BYTES = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 100
PDF_BYTES = b"%PDF-1.7\n" + b"\x00" * 100


class RecordingStorage:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.uploaded: dict = {}

    async def upload_file(self, file_obj, key, visibility, content_type=None):
        if self.fail:
            raise RuntimeError("R2 is not configured")
        self.uploaded[key] = (file_obj.read(), visibility, content_type)
        return key

    def url_for(self, key, visibility, *, expires_in=None):
        return f"https://{visibility.value}.test/{key}"

    def build_key(self, prefix, extension):
        return build_object_key(prefix, extension)


def make_file(data: bytes, filename: str = "upload.bin") -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=filename)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (JPEG_BYTES, "image/jpeg"),
        (PNG_BYTES, "image/png"),
        (WEBP_BYTES, "image/webp"),
        (PDF_BYTES, "application/pdf"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", None),
        (b"RIFF\x24\x00\x00\x00WAVE", None),
        (b"", None),
    ],
)
def test_detect_content_type(data, expected):
    assert detect_content_type(data[:12]) == expected


async def test_stores_image_under_detected_type():
    storage = RecordingStorage()
    result = await store_upload(
        make_file(PNG_BYTES, "photo.jpg"), HEADLINE_IMAGE, "headline-images", storage
    )

    assert result.key.startswith("headline-images/")
    assert result.key.endswith(".png")  # from the bytes, not the filename
    validate_object_key(result.key)
    assert result.url == f"https://public.test/{result.key}"
    assert storage.uploaded[result.key] == (PNG_BYTES, BucketVisibility.PUBLIC, "image/png")


async def test_stores_pdf():
    storage = RecordingStorage()
    result = await store_upload(make_file(PDF_BYTES), WAIVER_TEMPLATE, "waiver-templates", storage)
    assert result.key.endswith(".pdf")
    assert storage.uploaded[result.key][2] == PDF


async def test_rejects_type_not_in_rule():
    storage = RecordingStorage()
    with pytest.raises(HTTPException) as exc:
        await store_upload(
            make_file(PDF_BYTES, "pic.jpg"), HEADLINE_IMAGE, "headline-images", storage
        )
    assert exc.value.status_code == 415
    assert storage.uploaded == {}


async def test_rejects_unknown_type():
    with pytest.raises(HTTPException) as exc:
        await store_upload(make_file(b"hello world"), HEADLINE_IMAGE, "x", RecordingStorage())
    assert exc.value.status_code == 415


async def test_rejects_empty_file():
    with pytest.raises(HTTPException) as exc:
        await store_upload(make_file(b""), HEADLINE_IMAGE, "x", RecordingStorage())
    assert exc.value.status_code == 400


async def test_rejects_oversized_file():
    rule = UploadRule(HEADLINE_IMAGE.allowed_types, 1 * MB, BucketVisibility.PUBLIC)
    storage = RecordingStorage()
    with pytest.raises(HTTPException) as exc:
        await store_upload(make_file(JPEG_BYTES + b"\x00" * MB), rule, "x", storage)
    assert exc.value.status_code == 413
    assert storage.uploaded == {}


async def test_accepts_file_exactly_at_limit():
    rule = UploadRule(HEADLINE_IMAGE.allowed_types, 1 * MB, BucketVisibility.PUBLIC)
    data = JPEG_BYTES + b"\x00" * (MB - len(JPEG_BYTES))
    result = await store_upload(make_file(data), rule, "x", RecordingStorage())
    assert result.key.endswith(".jpg")


async def test_storage_failure_is_503():
    with pytest.raises(HTTPException) as exc:
        await store_upload(make_file(JPEG_BYTES), HEADLINE_IMAGE, "x", RecordingStorage(fail=True))
    assert exc.value.status_code == 503


async def test_stores_the_upload_itself_not_a_copy():
    class IdentityStorage(RecordingStorage):
        async def upload_file(self, file_obj, key, visibility, content_type=None):
            self.file_obj = file_obj
            self.position = file_obj.tell()
            return await super().upload_file(file_obj, key, visibility, content_type)

    file = make_file(JPEG_BYTES)
    storage = IdentityStorage()
    result = await store_upload(file, HEADLINE_IMAGE, "headline-images", storage)

    assert storage.file_obj is file.file  # no second buffer
    assert storage.position == 0  # rewound after reading the type
    assert storage.uploaded[result.key][0] == JPEG_BYTES
