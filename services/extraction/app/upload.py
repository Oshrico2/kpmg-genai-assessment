"""Upload validation by content (magic bytes + parser), independent of file name or declared content type."""

from __future__ import annotations

import io

import pypdfium2 as pdfium
from PIL import Image, UnidentifiedImageError

from shared.contracts.errors import ErrorCode, ServiceError

MAX_IMAGE_PIXELS = 40_000_000


def sniff_and_validate(data: bytes, *, max_bytes: int, max_pages: int) -> tuple[str, int]:
    """Return (kind, pages) for a valid PDF/JPEG, else raise a typed ServiceError."""
    if not data:
        raise ServiceError(ErrorCode.CORRUPT_FILE, "empty file")
    if len(data) > max_bytes:
        raise ServiceError(ErrorCode.PAYLOAD_TOO_LARGE, f"max {max_bytes // (1024 * 1024)} MB")
    if data[:5] == b"%PDF-":
        try:
            pdf = pdfium.PdfDocument(data)
            pages = len(pdf)
            pdf.close()
        except pdfium.PdfiumError:
            raise ServiceError(ErrorCode.CORRUPT_FILE, "unreadable or encrypted PDF") from None
        if pages < 1:
            raise ServiceError(ErrorCode.CORRUPT_FILE, "PDF has no pages")
        if pages > max_pages:
            raise ServiceError(ErrorCode.TOO_MANY_PAGES, f"max {max_pages} pages")
        return "pdf", pages
    if data[:3] == b"\xff\xd8\xff":
        try:
            with Image.open(io.BytesIO(data)) as img:
                if img.format != "JPEG":
                    raise ServiceError(ErrorCode.UNSUPPORTED_MEDIA_TYPE, "not a JPEG")
                if img.width * img.height > MAX_IMAGE_PIXELS:
                    raise ServiceError(ErrorCode.PAYLOAD_TOO_LARGE, "image dimensions too large")
                img.verify()
        except (UnidentifiedImageError, OSError, SyntaxError):
            raise ServiceError(ErrorCode.CORRUPT_FILE, "unreadable JPEG") from None
        return "jpg", 1
    raise ServiceError(ErrorCode.UNSUPPORTED_MEDIA_TYPE, "only PDF and JPG are supported")
