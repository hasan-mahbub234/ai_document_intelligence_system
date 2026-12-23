from dataclasses import dataclass, field


@dataclass
class PageText:
    """Text extracted from one page/frame/sheet block."""

    page_number: int
    text: str
    method: str  # digital | ocr | spreadsheet | failed | pending
    ocr_confidence: float | None = None
    sheet_name: str | None = None
    quality: dict = field(default_factory=dict)
    error: str | None = None


class DocumentProcessingError(Exception):
    """Unrecoverable problem with the input document (corrupted, encrypted, empty...)."""
