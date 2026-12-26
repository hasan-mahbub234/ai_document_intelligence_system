"""Split a long multi-page document (e.g. a 1000-page PDF batch of invoices) into invoice segments.

Heuristics (cheap, deterministic, no LLM calls):
  * a page whose detected invoice number differs from the current segment's starts a new one;
  * a page with an invoice/receipt heading after a page that already showed a grand total
    starts a new one;
  * otherwise the page continues the current invoice (multi-page invoices, terms pages...).
The LLM is still allowed to return several invoices per segment, so mis-splits degrade gracefully.
"""

import re
from dataclasses import dataclass, field

from app.core.config import settings
from app.extraction.normalize import normalize_invoice_number
from app.pipeline.types import PageText

INVOICE_NO_RE = re.compile(
    r"\b(?:invoice|inv|bill|receipt|credit[ \t]+note)[ \t]*(?:no\.?|number|num|#|id|ref)?[ \t]*[:#.\-]?[ \t]*"
    r"([A-Z0-9][A-Z0-9\-/_.]{2,30})",
    re.IGNORECASE,
)
HEADING_RE = re.compile(r"^\s*(tax\s+)?(invoice|receipt|bill|credit\s+note)\b", re.IGNORECASE | re.MULTILINE)
TOTAL_RE = re.compile(
    r"\b(grand\s+total|total\s+due|amount\s+due|balance\s+due|total\s+amount|invoice\s+total|total)\b"
    r"[^\n\d]{0,25}[\d.,]+",
    re.IGNORECASE,
)
_STOP = {"DATE", "NUMBER", "NO", "TO", "FROM", "DETAILS", "TOTAL", "INVOICE"}


def detect_invoice_number(text: str) -> str | None:
    for m in INVOICE_NO_RE.finditer(text[:3000]):
        val = m.group(1).strip(".-/")
        if val.upper() in _STOP or not re.search(r"\d", val):
            continue
        return val
    return None


@dataclass
class Segment:
    pages: list[PageText] = field(default_factory=list)
    invoice_number: str | None = None
    has_total: bool = False
    forced_split: bool = False  # cut at MAX_PAGES_PER_INVOICE_SEGMENT, not at a detected boundary

    @property
    def page_start(self) -> int:
        return self.pages[0].page_number

    @property
    def page_end(self) -> int:
        return self.pages[-1].page_number

    @property
    def text(self) -> str:
        parts = []
        for p in self.pages:
            label = f"--- Page {p.page_number}" + (f" (sheet {p.sheet_name})" if p.sheet_name else "") + " ---"
            parts.append(f"{label}\n{p.text}")
        return "\n\n".join(parts)

    @property
    def source_ref(self) -> str:
        sheet = self.pages[0].sheet_name
        if sheet:
            return f"sheet '{sheet}'"
        return f"page {self.page_start}" if self.page_start == self.page_end else f"pages {self.page_start}-{self.page_end}"

    @property
    def min_confidence(self) -> float | None:
        confs = [p.ocr_confidence for p in self.pages if p.ocr_confidence is not None]
        return min(confs) if confs else None


def segment_pages(pages: list[PageText]) -> list[Segment]:
    segments: list[Segment] = []
    cur: Segment | None = None
    max_pages = settings.max_pages_per_invoice_segment
    for p in pages:
        if not p.text.strip():
            continue
        num = detect_invoice_number(p.text)
        num_n = normalize_invoice_number(num)
        heading = bool(HEADING_RE.search("\n".join(p.text.splitlines()[:12])))
        start_new = cur is None
        forced = False
        if cur is not None:
            cur_n = normalize_invoice_number(cur.invoice_number)
            if num_n and cur_n and num_n != cur_n:
                start_new = True
            elif num_n and not cur_n and cur.has_total:
                start_new = True
            elif not num_n and cur.has_total and heading:
                start_new = True
            elif len(cur.pages) >= max_pages:
                start_new = True
                forced = True
        if start_new:
            cur = Segment(forced_split=forced)
            if segments and forced:
                segments[-1].forced_split = True  # both sides of an arbitrary cut are uncertain
            segments.append(cur)
        cur.pages.append(p)
        if num and not cur.invoice_number:
            cur.invoice_number = num
        if TOTAL_RE.search(p.text):
            cur.has_total = True
    return segments


def truncate_for_llm(text: str, max_chars: int | None = None) -> tuple[str, bool]:
    """Keep the head (header, line items) and the tail (totals) of very long segments."""
    max_chars = max_chars or settings.llm_max_input_chars
    if len(text) <= max_chars:
        return text, False
    head = int(max_chars * 0.6)
    tail = max_chars - head
    return text[:head] + "\n\n[... content truncated ...]\n\n" + text[-tail:], True
