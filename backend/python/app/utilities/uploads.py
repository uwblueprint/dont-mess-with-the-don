"""Shared checks and storage for file uploads.

Each upload route picks an `UploadRule` (allowed types, size limit, bucket) and calls
`store_upload`. The file type is detected from the file's first bytes; the client's
Content-Type header and filename are never trusted, and keys are UUID-based.

Files are checked and stored straight from the temporary file Starlette already saved
the upload to; they are never copied. Its disk work runs in a thread pool, so a large
upload doesn't block the event loop.
"""

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import BinaryIO

from fastapi import HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool

from app.models.enum import BucketVisibility
from app.models.object_key import validate_object_key
from app.models.upload import UploadResult
from app.services.interfaces.storage_service import IStorageService

logger = logging.getLogger(__name__)

MB = 1024 * 1024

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

# Multipart wraps each file in a boundary and part headers (field name, filename,
# content type). This allowance covers them, with room for long filenames.
MULTIPART_OVERHEAD_PER_FILE = 64 * 1024


def request_body_limit(rule: UploadRule, files: int = 1) -> int:
    """Largest request body an upload route accepts, for its route's `max_body_size`.

    The body is counted as it arrives, before the form is parsed or the caller is
    authenticated, so an oversized request is cut off without filling temporary disk.
    """
    return files * (rule.max_bytes + MULTIPART_OVERHEAD_PER_FILE)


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
    """An upload that passed its rule's checks, rewound and ready to store.

    `data` is the upload's own file, not a copy. FastAPI closes it after the request.
    """

    data: BinaryIO
    content_type: str


def _file_size(data: BinaryIO) -> int:
    """Size of `data` in bytes, found by seeking to the end (no data is read)"""
    data.seek(0, os.SEEK_END)
    return data.tell()


async def check_upload(file: UploadFile, rule: UploadRule) -> CheckedUpload:
    """
    Check `file` against `rule` without copying it

    The size comes from the file itself (not the client), and the type from its
    first bytes. Seeks and reads run in a thread pool, as the file may be on disk.

    :raises HTTPException: 400 if the file is empty, 413 if it is over the size limit,
        415 if its type isn't allowed
    """
    size = await run_in_threadpool(_file_size, file.file)
    if size == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File is empty")
    if size > rule.max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File must be at most {rule.max_bytes // MB} MB",
        )

    await file.seek(0)
    content_type = detect_content_type(await file.read(SIGNATURE_LENGTH))
    if content_type not in rule.allowed_types:
        allowed = ", ".join(sorted(EXTENSIONS[t] for t in rule.allowed_types))
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"File must be one of: {allowed}",
        )

    # Rewind so the upload to R2 sends the whole file
    await file.seek(0)
    return CheckedUpload(data=file.file, content_type=content_type)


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
    return UploadResult(key=stored_key, url=storage.url_for(stored_key, rule.visibility))


async def store_upload(
    file: UploadFile, rule: UploadRule, prefix: str, storage: IStorageService
) -> UploadResult:
    """Check `file` against `rule`, then store it under `prefix` (see the two steps above)"""
    upload = await check_upload(file, rule)
    return await store_checked_upload(upload, rule, prefix, storage)


async def store_checked_batch(
    uploads: list[CheckedUpload], rule: UploadRule, prefix: str, storage: IStorageService
) -> list[UploadResult]:
    """
    Store checked uploads one by one; all or nothing.

    If one fails, or the request is cancelled part way, every file already stored is
    deleted again before the error is re-raised. A storage upload runs in a worker thread
    that cancellation can't stop, so the one in progress is shielded: on cancellation we
    wait for it to finish and roll it back too if it stored its file. The rollback is
    shielded as well, so a cancellation during it can't leave files behind; that
    cancellation is raised once the rollback is done.
    """
    results: list[UploadResult] = []
    for upload in uploads:
        task = asyncio.ensure_future(store_checked_upload(upload, rule, prefix, storage))
        try:
            results.append(await asyncio.shield(task))
        except asyncio.CancelledError:
            await _settle(task)
            if not task.cancelled() and task.exception() is None:
                results.append(task.result())
            await _settle(asyncio.ensure_future(_rollback(storage, rule, results)))
            raise
        except Exception:
            if await _settle(asyncio.ensure_future(_rollback(storage, rule, results))):
                raise asyncio.CancelledError()  # the original error stays as its context
            raise
    return results


async def _settle(task: asyncio.Future) -> bool:
    """
    Wait for `task` to finish even if the caller is cancelled meanwhile.

    :returns: whether the caller was cancelled while waiting; it must then re-raise
    """
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            cancelled = True
    return cancelled


async def _rollback(
    storage: IStorageService, rule: UploadRule, results: list[UploadResult]
) -> None:
    """Best effort: delete what this batch already stored"""
    for key in (r.key for r in results):
        try:
            await storage.delete_file(key, rule.visibility)
        except Exception as e:
            logger.warning(f"Could not delete orphaned upload {key}. Reason = {e}")
