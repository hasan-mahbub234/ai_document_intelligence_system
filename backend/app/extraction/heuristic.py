"""Rule-based extractor: offline fallback when the LLM is disabled/unavailable or a call fails.

Deliberately conservative: it only fills a field when a labelled value is found, and gives
every value a modest confidence so the record goes to manual review.
"""

import re

from app.extraction.grounding import apply_grounding
from app.extraction.normalize import detect_currency, parse_amount, parse_date, to_float
from app.extraction.schemas import ExtractedInvoice
from app.extraction.segmentation import Segment, detect_invoice_number

HEURISTIC_CONFIDENCE = 0.55

_LABELS = {
    "subtotal": r"(?:sub[\s-]?total|net\s+amount|amount\s+before\s+tax|total\s+excl\.?\s*(?:vat|tax))",
    "tax": r"(?:total\s+tax|tax\s+amount|vat|gst|sales\s+tax|tax)(?:\s*\(?[\d.]+\s*%\)?)?",
    "discount": r"(?:discount|less\s+discount|rebate)(?:\s*\(?[\d.]+\s*%\)?)?",
    "shipping": r"(?:shipping(?:\s*(?:&|and)\s*handling)?|freight|delivery\s+(?:charges?|fees?)|postage)",
    "total": r"(?:grand\s+total|total\s+due|amount\s+due|balance\s+due|total\s+amount|invoice\s+total|total)",
}
_DATE_LABEL = re.compile(
    r"(?:invoice\s+date|date\s+of\s+issue|issue\s+date|bill\s+date|date)\s*[:\-]?\s*"
    r"([0-9]{1,4}[/.\-][0-9]{1,2}[/.\-][0-9]{1,4}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Za-z]{3,9}\.?\s+\d{4})",
    re.IGNORECASE,
)
_PARTY = {
    "supplier_name": re.compile(r"(?:supplier|vendor|seller|from|issued\s+by)\s*[:\-]\s*(.+)", re.IGNORECASE),
    "customer_name": re.compile(r"(?:bill(?:ed)?\s+to|sold\s+to|customer|client|buyer)\s*[:\-]?\s*(.+)", re.IGNORECASE),
}


_LINE_AMT = re.compile(r"\(?-?\d[\d.,']*\d\)?|\d")


def _labelled_amount(text: str, label: str) -> float | None:
    """Value = last number on the last line carrying the label (totals sit at the bottom)."""
    pat = re.compile(rf"\b{label}", re.IGNORECASE)
    for line in reversed(text.splitlines()):
        m = pat.search(line)
        if not m:
            continue
        if label != _LABELS["subtotal"] and re.search(r"sub[\s-]?total", line, re.IGNORECASE):
            continue
        tail = line[m.end():]
        nums = [m2.group(0) for m2 in _LINE_AMT.finditer(tail)
                if not tail[m2.end():].lstrip().startswith("%")]  # skip tax rates like "15%"
        if not nums:
            continue
        v = parse_amount(nums[-1])
        if v is not None:
            return to_float(v)
    return None


def heuristic_extract(seg: Segment) -> list[ExtractedInvoice]:
    text = seg.text
    rec = ExtractedInvoice(method="heuristic", source_ref=seg.source_ref,
                           page_start=seg.page_start, page_end=seg.page_end)
    rec.invoice_number = detect_invoice_number(text)
    m = _DATE_LABEL.search(text)
    if m:
        d = parse_date(m.group(1))
        rec.invoice_date = d.isoformat() if d else None
    for field, pat in _PARTY.items():
        m = pat.search(text)
        if m:
            val = re.split(r"\s{3,}|\|", m.group(1).strip())[0].strip(" :-")
            setattr(rec, field, val[:200] or None)
    if not rec.supplier_name:
        # first non-empty line that is not the document title is often the issuer
        for line in text.splitlines():
            s = line.strip()
            if s and not s.startswith("---") and not re.match(r"(?i)^(tax\s+)?(invoice|receipt)\b", s):
                if re.search(r"[A-Za-z]{3}", s) and not re.search(r"\d{3,}", s):
                    rec.supplier_name = s[:200]
                    rec.uncertain_fields.append("supplier_name")
                break
    for field in ("subtotal", "tax", "total"):
        setattr(rec, field, _labelled_amount(text, _LABELS[field]))
    for field in ("discount", "shipping"):
        v = _labelled_amount(text, _LABELS[field])
        setattr(rec, field, abs(v) if v is not None else None)
    if seg.forced_split:
        rec.raw["forced_split"] = True
    rec.currency = detect_currency(text)
    rec.field_confidence = {
        f: (HEURISTIC_CONFIDENCE if getattr(rec, f) not in (None, []) else 1.0)
        for f in ("invoice_number", "invoice_date", "supplier_name", "customer_name",
                  "subtotal", "tax", "total", "currency")
    }
    rec.field_confidence["line_items"] = 0.0
    rec.uncertain_fields.append("line_items")
    rec.raw = {"heuristic": True}
    apply_grounding(rec, text)
    if not any([rec.invoice_number, rec.total, rec.subtotal]):
        return []
    return [rec]
