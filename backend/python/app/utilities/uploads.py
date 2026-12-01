"""Shared checks and storage for file uploads.

Each upload route picks an `UploadRule` (allowed types, size limit, bucket) and calls
`store_upload`. The file type is detected from the file's first bytes; the client's
Content-Type header and filename are never trusted, and keys are UUID-based.
"""

import logging
from dataclasses import dataclass
from tempfile import SpooledTemporaryFile
from typing import BinaryIO, cast

from fastapi import HTTPException, UploadFile, status

from app.models.enum import BucketVisibility
from app.models.object_key import validate_object_key
from app.models.upload import UploadResult
from app.services.interfaces.storage_service import IStorageService

logger = logging.getLogger(__name__)

MB = 1024 * 1024
CHUNK_SIZE = 1 * MB
# Files up to this size stay in memory while being checked; larger ones spill to disk
SPOOL_MAX_SIZE = 5 * MB

JPEG = "image/jpeg"
PNG = "image/png"
WEBP = "image/webp"
PDF = "application/pdf"

EXTENSIONS = {JPEG: "jpg", PNG: "png", WEBP: "webp", PDF: "pdf"}

IMAGE_TYPES = frozenset({JPEG, PNG, WEBP})

# Bytes needed to recognise every supported type (WebP: "RIFF" + size + "WEBP")
SIGNATURE_LENGTH = 12


@dataclass(frozen=True)
class UploadRule:
    """What one kind of upload accepts, and which bucket it goes to"""

    allowed_types: frozenset[str]
    max_bytes: int
    visibility: BucketVisibility


HEADLINE_IMAGE = UploadRule(IMAGE_TYPES, 10 * MB, BucketVisibility.PUBLIC)
WAIVER_TEMPLATE = UploadRule(frozenset({PDF}), 20 * MB, BucketVisibility.PUBLIC)
POST_EVENT_PHOTO = UploadRule(IMAGE_TYPES, 10 * MB, BucketVisibility.PRIVATE)
PROFILE_PIC = UploadRule(IMAGE_TYPES, 5 * MB, BucketVisibility.PRIVATE)


def detect_content_type(head: bytes) -> str | None:
    """The MIME type matching a file's first bytes, or None if it isn't a supported type"""
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if len(head) >= SIGNATURE_LENGTH and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return WEBP
    if head.startswith(b"%PDF-"):
        return PDF
    return None


@dataclass
class CheckedUpload:
    """An upload that passed its rule's checks, buffered and ready to store"""

    data: BinaryIO
    content_type: str


async def check_upload(file: UploadFile, rule: UploadRule) -> CheckedUpload:
    """
    Read `file` and check it against `rule`

    :raises HTTPException: 400 if the file is empty, 413 if it is over the size limit,
        415 if its type isn't allowed
    """
    buffer: SpooledTemporaryFile = SpooledTemporaryFile(max_size=SPOOL_MAX_SIZE)
    try:
        size = 0
        while chunk := await file.read(CHUNK_SIZE):
            size += len(chunk)
            if size > rule.max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"File must be at most {rule.max_bytes // MB} MB",
                )
            buffer.write(chunk)
        if size == 0:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File is empty")

        buffer.seek(0)
        content_type = detect_content_type(buffer.read(SIGNATURE_LENGTH))
        if content_type not in rule.allowed_types:
            allowed = ", ".join(sorted(EXTENSIONS[t] for t in rule.allowed_types))
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail=f"File must be one of: {allowed}",
            )
    except BaseException:
        buffer.close()
        raise

    buffer.seek(0)
    return CheckedUpload(data=cast(BinaryIO, buffer), content_type=content_type)


async def store_checked_upload(
    upload: CheckedUpload, rule: UploadRule, prefix: str, storage: IStorageService
) -> UploadResult:
    """
    Store an upload that passed `check_upload` under a new UUID-based key in `prefix`

    :raises HTTPException: 503 if the object store fails or isn't configured
    """
    key = validate_object_key(storage.build_key(prefix, EXTENSIONS[upload.content_type]))
    try:
        stored_key = await storage.upload_file(
            upload.data, key, rule.visibility, content_type=upload.content_type
        )
    except Exception as e:
        logger.error(f"Failed to store upload {key}. Reason = {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="File storage unavailable, try again later",
        ) from e
    finally:
        upload.data.close()
    return UploadResult(key=stored_key, url=storage.url_for(stored_key, rule.visibility))


async def store_upload(
    file: UploadFile, rule: UploadRule, prefix: str, storage: IStorageService
) -> UploadResult:
    """Check `file` against `rule`, then store it under `prefix` (see the two steps above)"""
    upload = await check_upload(file, rule)
    return await store_checked_upload(upload, rule, prefix, storage)
