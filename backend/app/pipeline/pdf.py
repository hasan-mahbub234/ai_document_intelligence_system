"""PDF text extraction with PyMuPDF; pages without a usable text layer are rendered for OCR."""

import logging
from collections.abc import Callable, Iterable
from pathlib import Path

import numpy as np
import pymupdf

from app.core.config import settings
from app.pipeline.types import DocumentProcessingError, PageText

log = logging.getLogger(__name__)
pymupdf.TOOLS.mupdf_display_errors(False)


def open_pdf(path: Path) -> pymupdf.Document:
    try:
        doc = pymupdf.open(path, filetype="pdf")  # MuPDF transparently repairs broken xref tables
    except Exception as exc:  # pymupdf raises FileDataError / RuntimeError on unreadable files
        raise DocumentProcessingError(f"Corrupted or unreadable PDF: {exc}") from exc
    if doc.needs_pass and not doc.authenticate(""):
        doc.close()
        raise DocumentProcessingError("PDF is password-protected")
    if doc.page_count == 0:
        doc.close()
        raise DocumentProcessingError("PDF has no pages (file may be truncated or corrupted)")
    return doc


def page_count(path: Path) -> int:
    with open_pdf(path) as doc:
        return doc.page_count


def _page_text(page: pymupdf.Page) -> str:
    # sort=True gives natural reading order (top-left to bottom-right) per block
    return page.get_text("text", sort=True).strip()


def _needs_ocr(page: pymupdf.Page, text: str) -> bool:
    if len(text.replace(" ", "").replace("\n", "")) < settings.ocr_min_text_chars:
        return True
    # Text present but garbled (e.g. broken font encodings): mostly non-printable/replacement chars
    bad = sum(1 for c in text if c == "�" or (ord(c) < 32 and c not in "\n\t"))
    return bad / max(1, len(text)) > 0.2


def extract_digital_text(path: Path) -> tuple[list[PageText], list[int]]:
    """Extract the text layer for every page. Returns (pages, page numbers needing OCR)."""
    pages: list[PageText] = []
    ocr_needed: list[int] = []
    with open_pdf(path) as doc:
        for i in range(doc.page_count):
            n = i + 1
            try:
                page = doc.load_page(i)
                text = _page_text(page)
            except Exception as exc:  # one broken page must not sink a 1000-page document
                log.warning("Page %s unreadable: %s", n, exc)
                pages.append(PageText(n, "", "pending", error=f"text layer unreadable: {exc}"))
                ocr_needed.append(n)
                continue
            if _needs_ocr(page, text):
                pages.append(PageText(n, text, "pending"))
                ocr_needed.append(n)
            else:
                pages.append(PageText(n, text, "digital"))
    return pages, ocr_needed


def render_page(doc: pymupdf.Document, page_number: int, dpi: int | None = None) -> np.ndarray:
    page = doc.load_page(page_number - 1)
    dpi = dpi or settings.ocr_dpi
    # cap render size for very large page formats
    max_side_pts = max(page.rect.width, page.rect.height) or 1
    dpi = min(dpi, int(4000 / (max_side_pts / 72)))
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()


def ocr_pages(
    path: Path,
    page_numbers: Iterable[int],
    on_page: Callable[[PageText], None] | None = None,
) -> list[PageText]:
    """Render and OCR the given pages. Failures are recorded per page, not raised."""
    from app.pipeline.ocr import ocr_image

    out: list[PageText] = []
    with open_pdf(path) as doc:
        for n in page_numbers:
            try:
                rgb = render_page(doc, n)
                res = ocr_image(rgb)
                pt = PageText(n, res.text, "ocr", res.confidence, quality=res.quality)
            except Exception as exc:
                log.exception("OCR failed for page %s", n)
                pt = PageText(n, "", "failed", error=f"OCR failed: {exc}")
            out.append(pt)
            if on_page:
                on_page(pt)
    return out
