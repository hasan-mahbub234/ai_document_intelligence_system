"""Image documents (JPG/PNG/TIFF, incl. multi-page TIFF) → OCR text per frame."""

from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageSequence, UnidentifiedImageError

from app.pipeline.preprocess import pil_to_rgb_array
from app.pipeline.types import DocumentProcessingError, PageText

MAX_FRAMES = 500


def count_frames(path: Path) -> int:
    try:
        with Image.open(path) as img:
            return min(getattr(img, "n_frames", 1), MAX_FRAMES)
    except (UnidentifiedImageError, OSError) as exc:
        raise DocumentProcessingError(f"Corrupted or unreadable image: {exc}") from exc


def ocr_image_file(path: Path, on_page: Callable[[PageText], None] | None = None) -> list[PageText]:
    from app.pipeline.ocr import ocr_image

    pages: list[PageText] = []
    try:
        with Image.open(path) as img:
            img.verify()  # detects truncated / corrupted files early
        with Image.open(path) as img:
            for idx, frame in enumerate(ImageSequence.Iterator(img)):
                if idx >= MAX_FRAMES:
                    break
                n = idx + 1
                try:
                    frame.load()
                    rgb = pil_to_rgb_array(frame.copy())
                    res = ocr_image(rgb)
                    pt = PageText(n, res.text, "ocr", res.confidence, quality=res.quality)
                except (OSError, ValueError) as exc:
                    pt = PageText(n, "", "failed", error=f"frame unreadable: {exc}")
                pages.append(pt)
                if on_page:
                    on_page(pt)
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise DocumentProcessingError(f"Corrupted or unreadable image: {exc}") from exc
    except Image.DecompressionBombError as exc:
        raise DocumentProcessingError(f"Image too large: {exc}") from exc
    if not pages:
        raise DocumentProcessingError("Image contains no frames")
    return pages
