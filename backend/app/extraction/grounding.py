"""Hallucination guard: every extracted value must be traceable to the source text.

Values that cannot be found in the text are kept (so a reviewer can see them) but are marked as
ungrounded, their confidence is capped and validation raises an UNGROUNDED_VALUE warning, which
puts the record into the manual review queue.
"""

import re
from decimal import Decimal

from app.extraction.normalize import parse_amount
from app.extraction.schemas import ExtractedInvoice

UNGROUNDED_CONFIDENCE_CAP = 0.4
_NUM_RE = re.compile(r"\(?-?\d[\d.,' ]*\d\)?|\d")


def _alnum(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def amounts_in_text(text: str) -> set[Decimal]:
    found: set[Decimal] = set()
    for m in _NUM_RE.finditer(text):
        tok = m.group(0)
        for candidate in {tok, tok.strip(), tok.replace(" ", "")}:
            v = parse_amount(candidate)
            if v is not None:
                found.add(abs(v))
        # tokens like "1 250.00" may also be two numbers
        for part in tok.split():
            v = parse_amount(part)
            if v is not None:
                found.add(abs(v))
    return found


def is_amount_grounded(value: float, amounts: set[Decimal]) -> bool:
    target = abs(Decimal(str(value))).quantize(Decimal("0.01"))
    return any(abs(a - target) <= Decimal("0.01") for a in amounts)


def is_text_grounded(value: str, text_alnum: str, text_lower: str) -> bool:
    v = _alnum(value)
    if not v:
        return True
    if v in text_alnum:
        return True
    tokens = [t for t in re.findall(r"[a-z0-9]+", value.lower()) if len(t) > 2]
    if not tokens:
        return False
    hits = sum(1 for t in tokens if t in text_lower)
    return hits / len(tokens) >= 0.6


def apply_grounding(rec: ExtractedInvoice, source_text: str) -> list[str]:
    text_lower = source_text.lower()
    text_alnum = _alnum(source_text)
    amounts = amounts_in_text(source_text)
    ungrounded: list[str] = []

    if rec.invoice_number and _alnum(rec.invoice_number) not in text_alnum:
        ungrounded.append("invoice_number")
    for f in ("supplier_name", "customer_name"):
        val = getattr(rec, f)
        if val and not is_text_grounded(val, text_alnum, text_lower):
            ungrounded.append(f)
    for f in ("subtotal", "tax", "discount", "shipping", "other_charges", "total"):
        val = getattr(rec, f)
        if val is not None and val != 0 and not is_amount_grounded(val, amounts):
            ungrounded.append(f)
    if rec.invoice_date and rec.invoice_date[:4] not in source_text and rec.invoice_date[2:4] not in source_text:
        ungrounded.append("invoice_date")

    for f in ungrounded:
        rec.field_confidence[f] = min(rec.field_confidence.get(f, 1.0), UNGROUNDED_CONFIDENCE_CAP)
        if f not in rec.uncertain_fields:
            rec.uncertain_fields.append(f)
    rec.raw["ungrounded_fields"] = ungrounded
    return ungrounded
