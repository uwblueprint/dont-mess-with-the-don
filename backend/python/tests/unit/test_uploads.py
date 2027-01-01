import asyncio
import contextlib
import io
import struct
import threading
import time
import zlib

import pytest
from fastapi import HTTPException, UploadFile
from PIL import ExifTags, Image, ImageCms, ImageFile, PngImagePlugin

from app.models.enum import BucketVisibility
from app.models.object_key import validate_object_key
from app.services.implementations.storage_service import build_object_key
from app.utilities.uploads import (
    HEADLINE_IMAGE,
    JPEG,
    MB,
    PDF,
    POST_EVENT_PHOTO,
    WAIVER_TEMPLATE,
    CheckedUpload,
    UploadRule,
    detect_content_type,
    store_checked_batch,
    store_upload,
)


def encode(image: Image.Image, image_format: str, **options) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, image_format, **options)
    return buffer.getvalue()


def decode(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def half_white() -> Image.Image:
    """Black on the left, white on the right. Simple enough that JPEG keeps it exactly"""
    image = Image.new("RGB", (16, 8))
    image.paste("white", (8, 0, 16, 8))
    return image


JPEG_BYTES = encode(half_white(), "JPEG")
PNG_BYTES = encode(half_white(), "PNG")
WEBP_BYTES = encode(half_white(), "WEBP")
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
    data, *stored_as = storage.uploaded[result.key]
    assert stored_as == [BucketVisibility.PUBLIC, "image/png"]
    assert decode(data).format == "PNG"
    assert decode(data).tobytes() == half_white().tobytes()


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
    assert decode(storage.uploaded[result.key][0]).tobytes() == half_white().tobytes()


# Image metadata


async def store_image(data, rule=HEADLINE_IMAGE):
    """The bytes and content type that end up in storage"""
    storage = RecordingStorage()
    result = await store_upload(make_file(data), rule, "x", storage)
    stored, _, content_type = storage.uploaded[result.key]
    return stored, content_type


XMP = b'<x:xmpmeta xmlns:x="adobe:ns:meta/">PRIVATE</x:xmpmeta>'


def private_exif() -> Image.Exif:
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "PRIVATE"
    exif[ExifTags.IFD.GPSInfo] = {
        ExifTags.GPS.GPSLatitudeRef: "N",
        ExifTags.GPS.GPSLatitude: (43.0, 39.0, 12.0),
    }
    return exif


def png_text() -> PngImagePlugin.PngInfo:
    info = PngImagePlugin.PngInfo()
    info.add_text("Author", "PRIVATE")
    info.add_itxt("XML:com.adobe.xmp", XMP.decode())
    return info


@pytest.mark.parametrize(
    ("image_format", "options"),
    [
        ("JPEG", {"xmp": XMP, "comment": "PRIVATE"}),
        ("PNG", {"pnginfo": png_text()}),
        ("WEBP", {"xmp": XMP}),
    ],
)
async def test_metadata_is_removed(image_format, options):
    sent = encode(half_white(), image_format, exif=private_exif(), **options)
    assert decode(sent).getexif().get_ifd(ExifTags.IFD.GPSInfo)
    assert sent.count(b"PRIVATE") == 1 + len(options) + (image_format == "PNG")

    stored, _ = await store_image(sent)

    image = decode(stored)
    assert image.format == image_format
    assert dict(image.getexif()) == {}
    assert not {"exif", "xmp", "comment", "Author", "XML:com.adobe.xmp"} & image.info.keys()
    assert b"PRIVATE" not in stored


async def test_sideways_photo_is_stored_upright():
    photo = Image.new("RGB", (32, 16))
    photo.paste("white", (0, 0, 8, 8))  # top left, which is the top right once upright
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6

    stored, _ = await store_image(encode(photo, "JPEG", exif=exif))

    upright = Image.new("RGB", (16, 32))
    upright.paste("white", (8, 0, 16, 8))
    image = decode(stored)
    assert image.size == (16, 32)
    assert image.convert("1").tobytes() == upright.convert("1").tobytes()
    assert ExifTags.Base.Orientation not in image.getexif()


@pytest.mark.parametrize("image_format", ["JPEG", "PNG", "WEBP"])
async def test_color_profile_is_kept(image_format):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()

    stored, _ = await store_image(encode(half_white(), image_format, icc_profile=profile))

    assert decode(stored).info["icc_profile"] == profile


async def test_multi_picture_jpeg_is_stored_as_jpeg():
    sent = encode(half_white(), "MPO", save_all=True, append_images=[half_white()])
    assert decode(sent).format == "MPO"

    stored, content_type = await store_image(sent)

    assert content_type == JPEG
    assert decode(stored).format == "JPEG"
    assert decode(stored).tobytes() == half_white().tobytes()


def png_claiming_size(width: int, height: int) -> bytes:
    """A small PNG whose header says it is much bigger"""
    header = b"IHDR" + struct.pack(">II", width, height) + PNG_BYTES[24:29]
    return PNG_BYTES[:12] + header + struct.pack(">I", zlib.crc32(header)) + PNG_BYTES[33:]


def png_without_palette() -> bytes:
    """Pillow can open this but not save it"""
    data = encode(half_white().convert("P"), "PNG")
    start = data.index(b"PLTE") - 4
    (length,) = struct.unpack(">I", data[start : start + 4])
    return data[:start] + data[start + length + 12 :]


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xd8\xff\xe0" + b"\x00" * 100,
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 100,
        b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 100,
        JPEG_BYTES[:-20],
        PNG_BYTES[:-30],
        WEBP_BYTES[:-10],
        png_claiming_size(100_000, 100_000),
        png_without_palette(),
    ],
    ids=[
        "fake jpeg",
        "fake png",
        "fake webp",
        "cut jpeg",
        "cut png",
        "cut webp",
        "gigantic",
        "no palette",
    ],
)
async def test_rejects_unreadable_image(data):
    assert detect_content_type(data[:12]) in HEADLINE_IMAGE.allowed_types
    storage = RecordingStorage()
    with pytest.raises(HTTPException) as exc:
        await store_upload(make_file(data), HEADLINE_IMAGE, "x", storage)
    assert exc.value.status_code == 415
    assert storage.uploaded == {}


async def test_rejects_too_many_pixels_before_decoding(monkeypatch, mocker):
    monkeypatch.setattr("app.utilities.uploads.MAX_IMAGE_PIXELS", 16 * 8)
    await store_image(JPEG_BYTES)

    one_more_pixel = encode(Image.new("RGB", (129, 1)), "JPEG")
    decoder = mocker.spy(ImageFile.ImageFile, "load")
    with pytest.raises(HTTPException) as exc:
        await store_image(one_more_pixel)
    assert exc.value.status_code == 415
    decoder.assert_not_called()


async def test_rejects_image_over_the_size_limit_once_saved_again():
    sent = encode(Image.effect_noise((200, 200), 80), "JPEG", quality=10)
    rule = UploadRule(HEADLINE_IMAGE.allowed_types, len(sent), BucketVisibility.PUBLIC)
    with pytest.raises(HTTPException) as exc:
        await store_image(sent, rule)
    assert exc.value.status_code == 413


@pytest.mark.parametrize("data", [JPEG_BYTES, PNG_BYTES, WEBP_BYTES, PNG_BYTES[:-30]])
async def test_image_memory_is_freed_right_away(mocker, data):
    opened = mocker.spy(Image, "open")
    with contextlib.suppress(HTTPException):  # the last one is cut off
        await store_image(data)
    with pytest.raises(ValueError, match="closed image"):
        opened.spy_return.getpixel((0, 0))


async def test_processes_two_images_at_a_time(monkeypatch):
    lock = threading.Lock()
    running = most_running = 0

    def save(data, image_format):
        nonlocal running, most_running
        with lock:
            running += 1
            most_running = max(most_running, running)
        time.sleep(0.02)
        with lock:
            running -= 1

    monkeypatch.setattr("app.utilities.uploads._save_without_metadata", save)
    await asyncio.gather(*(store_image(JPEG_BYTES) for _ in range(6)))

    assert most_running == 2


async def test_cancelled_request_waits_for_its_image(monkeypatch):
    started, finish = threading.Event(), threading.Event()

    def save(data, image_format):
        started.set()
        finish.wait(5)

    monkeypatch.setattr("app.utilities.uploads._save_without_metadata", save)
    request = asyncio.ensure_future(store_image(JPEG_BYTES))
    await asyncio.to_thread(started.wait, 5)

    request.cancel()
    await asyncio.sleep(0.02)
    ended_while_saving = request.done()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await request

    assert not ended_while_saving


async def test_pdf_is_stored_unchanged():
    assert await store_image(PDF_BYTES, WAIVER_TEMPLATE) == (PDF_BYTES, PDF)


class ThreadedStorage(RecordingStorage):
    """Uploads in a worker thread like R2, and can hold the nth upload until released"""

    def __init__(
        self, hold: int | None = None, fail_at: int | None = None, hold_delete: bool = False
    ) -> None:
        super().__init__()
        self.hold = hold
        self.fail_at = fail_at
        self.hold_delete = hold_delete
        self.calls = 0
        self.held = threading.Event()
        self.release = threading.Event()
        self.deleted: list[str] = []

    async def upload_file(self, file_obj, key, visibility, content_type=None):
        n = self.calls
        self.calls += 1
        if n == self.fail_at:
            raise RuntimeError("R2 went away")

        def work() -> None:
            if n == self.hold:
                self.held.set()
                self.release.wait(5)
            self.uploaded[key] = (file_obj.read(), visibility, content_type)

        await asyncio.to_thread(work)
        return key

    async def delete_file(self, key, visibility):
        def work() -> None:
            if self.hold_delete and not self.deleted:
                self.held.set()
                self.release.wait(5)
            self.deleted.append(key)
            self.uploaded.pop(key, None)

        await asyncio.to_thread(work)


def photos(count: int) -> list[CheckedUpload]:
    return [CheckedUpload(data=io.BytesIO(JPEG_BYTES), content_type=JPEG) for _ in range(count)]


async def test_batch_stores_every_upload():
    storage = ThreadedStorage()
    results = await store_checked_batch(photos(3), POST_EVENT_PHOTO, "events/e/photos", storage)

    assert [r.key for r in results] == list(storage.uploaded)
    assert len(results) == 3


async def test_batch_failure_deletes_earlier_uploads():
    storage = ThreadedStorage(fail_at=2)
    with pytest.raises(HTTPException) as exc:
        await store_checked_batch(photos(3), POST_EVENT_PHOTO, "events/e/photos", storage)

    assert exc.value.status_code == 503
    assert storage.uploaded == {}
    assert len(storage.deleted) == 2


async def test_batch_cancelled_mid_upload_rolls_back_the_one_in_flight():
    storage = ThreadedStorage(hold=1)
    task = asyncio.create_task(
        store_checked_batch(photos(3), POST_EVENT_PHOTO, "events/e/photos", storage)
    )
    await asyncio.to_thread(storage.held.wait, 5)

    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()  # waits for the worker thread instead of abandoning it

    storage.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The held upload finished after the cancel; its key was rolled back with the first
    assert storage.calls == 2
    assert len(storage.deleted) == 2
    assert storage.uploaded == {}


async def test_batch_cancelled_twice_still_finishes_rollback():
    storage = ThreadedStorage(hold=1)
    task = asyncio.create_task(
        store_checked_batch(photos(3), POST_EVENT_PHOTO, "events/e/photos", storage)
    )
    await asyncio.to_thread(storage.held.wait, 5)

    task.cancel()
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.sleep(0.05)
    storage.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert storage.uploaded == {}


async def test_batch_cancelled_during_failure_rollback_still_deletes_everything():
    storage = ThreadedStorage(fail_at=3, hold_delete=True)
    task = asyncio.create_task(
        store_checked_batch(photos(4), POST_EVENT_PHOTO, "events/e/photos", storage)
    )
    await asyncio.to_thread(storage.held.wait, 5)  # the 4th upload failed; rollback started

    task.cancel()
    await asyncio.sleep(0.05)
    assert not task.done()  # finishes the rollback first

    storage.release.set()
    with pytest.raises(asyncio.CancelledError) as exc:
        await task

    assert isinstance(exc.value.__context__, HTTPException)  # the upload error isn't lost
    assert len(storage.deleted) == 3
    assert storage.uploaded == {}
