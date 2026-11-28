"""Content extraction for text, PDFs, and image thumbnails."""

import logging
from pathlib import Path

import cv2

from ekko.worker import ocr

MAX_TEXT_BYTES = 1024 * 1024
MAX_PDF_PAGES = 300
MAX_LINES = 20_000


def plain_line(content: str) -> ocr.Line:
    """Build an ocr.Line with zeroed box coordinates for non-image text."""
    return ocr.Line(content, 0.0, 0.0, 0.0, 0.0, 1.0)


def read_text(path: Path) -> list[ocr.Line]:
    """Read up to 1 MB of UTF-8 text and return up to 20 000 non-blank lines."""
    try:
        with path.open("rb") as f:
            raw = f.read(MAX_TEXT_BYTES)
    except OSError:
        logging.exception(f"text read failed for {path}")
        return []
    content = raw.decode("utf-8", errors="replace").removeprefix("\ufeff")
    lines = [
        plain_line(line)
        for line in content.splitlines()
        if line.strip()
    ]
    return lines[:MAX_LINES]


def read_pdf(path: Path) -> tuple[int, list[ocr.Line]]:
    """Extract text from up to 300 pages of a PDF; returns (page count, lines)."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            logging.warning(f"encrypted PDF skipped: {path}")
            return 0, []
        pages = len(reader.pages)
        lines: list[ocr.Line] = []
        for i in range(min(pages, MAX_PDF_PAGES)):
            extracted = reader.pages[i].extract_text() or ""
            for line in extracted.splitlines():
                if line.strip():
                    lines.append(plain_line(line))
                    if len(lines) >= MAX_LINES:
                        return pages, lines
        return pages, lines
    except Exception:
        logging.exception(f"PDF read failed for {path}")
        return 0, []


def thumbnail(image):
    """Generate a thumbnail copy scaled to at most 360 px wide and 800 px high."""
    h, w = image.shape[:2]
    if w > 360:
        new_w = 360
        new_h = max(1, round(h * 360 / w))
        image = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_AREA)
    else:
        image = image.copy()
    if image.shape[0] > 800:
        image = image[:800]
    return image
