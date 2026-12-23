"""Validation rules for extracted invoices.

Each rule yields IssueDraft objects with a stable `code`. Any `error` or `warning` puts the
invoice into the manual-review queue; `info` issues are advisory only.

Rules
-----
MISSING_FIELD                 required field absent (error) / recommended field absent (warning)
INVALID_NUMBER                negative / absurd / non-finite amounts
INVALID_DATE                  unparseable, in the future, or implausibly old
INVALID_CURRENCY              not an ISO-4217 code
LINE_ITEM_MATH                quantity × unit_price ≠ line amount
LINE_ITEMS_SUBTOTAL_MISMATCH  Σ line amounts ≠ subtotal (or ≠ total when no subtotal/tax)
TOTAL_MISMATCH                subtotal + tax ≠ total
TAX_RATE_UNUSUAL              tax / subtotal outside 0-50%
LOW_CONFIDENCE                model confidence below threshold for a field
UNGROUNDED_VALUE              value not found in the source text (possible hallucination)
DUPLICATE_INVOICE             same supplier + invoice number already stored
POSSIBLE_DUPLICATE            same supplier + date + total under a different number
NOT_AN_INVOICE                the document does not look like an invoice
"""

from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, delete, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.extraction.normalize import ISO_CURRENCIES
from app.models import Document, Invoice, InvoiceStatus, Severity, ValidationIssue

REQUIRED = ("invoice_number", "invoice_date", "supplier_name", "total")
RECOMMENDED = ("currency", "customer_name", "subtotal", "tax")
MAX_AMOUNT = Decimal("1000000000000")  # 1e12


@dataclass
class IssueDraft:
    code: str
    severity: Severity
    message: str
    field: str | None = None
    details: dict = dc_field(default_factory=dict)


def _dec(v) -> Decimal | None:
    if v is None:
        return None
    return v if isinstance(v, Decimal) else Decimal(str(v))


def _tol(*values: Decimal | None, n_terms: int = 1) -> Decimal:
    base = Decimal(str(settings.amount_tolerance))
    # rounding can legitimately accumulate one cent per term
    return max(base, Decimal("0.01") * n_terms)


def _fmt(d: Decimal | None) -> str:
    return "—" if d is None else f"{d:,.2f}"


def validate_fields(inv: Invoice) -> list[IssueDraft]:
    issues: list[IssueDraft] = []
    kind = (inv.document_kind or "invoice").lower()
    is_receipt = kind == "receipt"
    is_credit = kind == "credit_note"

    if kind == "other":
        issues.append(IssueDraft("NOT_AN_INVOICE", Severity.warning,
                                 "Document does not appear to be an invoice or receipt"))

    # --- missing fields ---
    for f in REQUIRED:
        if getattr(inv, f) in (None, ""):
            sev = Severity.warning if (is_receipt and f == "invoice_number") else Severity.error
            issues.append(IssueDraft("MISSING_FIELD", sev, f"Required field '{f}' is missing", f))
    for f in RECOMMENDED:
        if getattr(inv, f) in (None, ""):
            sev = Severity.info if (f == "customer_name" and is_receipt) or f == "subtotal" else Severity.warning
            if f == "tax":
                sev = Severity.info  # many invoices are tax-exempt; absence is advisory
            issues.append(IssueDraft("MISSING_FIELD", sev, f"Field '{f}' is missing", f))
    if not inv.line_items:
        issues.append(IssueDraft("MISSING_FIELD", Severity.info, "No line items were extracted", "line_items"))

    # --- numeric sanity ---
    subtotal, tax, total = _dec(inv.subtotal), _dec(inv.tax), _dec(inv.total)
    for f, v in (("subtotal", subtotal), ("tax", tax), ("total", total)):
        if v is None:
            continue
        if v < 0 and not is_credit:
            issues.append(IssueDraft("INVALID_NUMBER", Severity.error, f"'{f}' is negative ({_fmt(v)})", f))
        if abs(v) >= MAX_AMOUNT:
            issues.append(IssueDraft("INVALID_NUMBER", Severity.error, f"'{f}' is implausibly large", f))
    if total is not None and total == 0 and not is_credit:
        issues.append(IssueDraft("INVALID_NUMBER", Severity.warning, "Total amount is zero", "total"))

    # --- date ---
    if inv.invoice_date:
        if inv.invoice_date > date.today() + timedelta(days=1):
            issues.append(IssueDraft("INVALID_DATE", Severity.error,
                                     f"Invoice date {inv.invoice_date} is in the future", "invoice_date"))
        elif inv.invoice_date.year < 1990:
            issues.append(IssueDraft("INVALID_DATE", Severity.error,
                                     f"Invoice date {inv.invoice_date} is implausibly old", "invoice_date"))

    # --- currency ---
    if inv.currency and inv.currency.upper() not in ISO_CURRENCIES:
        issues.append(IssueDraft("INVALID_CURRENCY", Severity.error,
                                 f"Currency '{inv.currency}' is not a recognised ISO-4217 code", "currency"))

    # --- line item arithmetic ---
    items = inv.line_items or []
    for i, li in enumerate(items):
        q, up, amt = _dec(li.get("quantity")), _dec(li.get("unit_price")), _dec(li.get("amount"))
        if amt is not None and amt < 0 and not is_credit and "discount" not in (li.get("description") or "").lower():
            issues.append(IssueDraft("INVALID_NUMBER", Severity.warning,
                                     f"Line {i + 1} has a negative amount ({_fmt(amt)})", "line_items",
                                     {"line": i + 1}))
        if q is not None and up is not None and amt is not None:
            expected = (q * up).quantize(Decimal("0.01"))
            if abs(expected - amt) > _tol(n_terms=2):
                issues.append(IssueDraft(
                    "LINE_ITEM_MATH", Severity.error,
                    f"Line {i + 1}: {q} × {_fmt(up)} = {_fmt(expected)} but amount is {_fmt(amt)}",
                    "line_items", {"line": i + 1, "expected": float(expected), "actual": float(amt)}))

    amounts = [_dec(li.get("amount")) for li in items]
    if items and all(a is not None for a in amounts):
        s = sum(amounts, Decimal("0"))
        tol = _tol(n_terms=len(amounts))
        if subtotal is not None:
            if abs(s - subtotal) > tol:
                issues.append(IssueDraft(
                    "LINE_ITEMS_SUBTOTAL_MISMATCH", Severity.error,
                    f"Line items sum to {_fmt(s)} but subtotal is {_fmt(subtotal)}", "subtotal",
                    {"line_items_sum": float(s), "subtotal": float(subtotal), "difference": float(s - subtotal)}))
        elif total is not None and abs(s - total) > tol and not (tax is not None and abs(s + tax - total) <= tol):
            issues.append(IssueDraft(
                "LINE_ITEMS_SUBTOTAL_MISMATCH", Severity.error,
                f"Line items sum to {_fmt(s)}, which does not reconcile with total {_fmt(total)}", "total",
                {"line_items_sum": float(s), "total": float(total)}))

    # --- subtotal + tax = total ---
    if subtotal is not None and total is not None:
        expected = subtotal + (tax or Decimal("0"))
        if abs(expected - total) > _tol(n_terms=2):
            issues.append(IssueDraft(
                "TOTAL_MISMATCH", Severity.error,
                f"Subtotal {_fmt(subtotal)} + tax {_fmt(tax or Decimal('0'))} = {_fmt(expected)} "
                f"but total is {_fmt(total)}", "total",
                {"expected_total": float(expected), "total": float(total), "difference": float(total - expected)}))
    if subtotal is not None and tax is not None and subtotal > 0:
        rate = tax / subtotal
        if rate < 0 or rate > Decimal("0.5"):
            issues.append(IssueDraft("TAX_RATE_UNUSUAL", Severity.warning,
                                     f"Tax rate {float(rate):.1%} is outside the expected 0–50% range", "tax",
                                     {"rate": float(rate)}))

    # --- confidence & grounding ---
    ungrounded = set((inv.raw_extraction or {}).get("ungrounded_fields", []))
    for f in ungrounded:
        if getattr(inv, f, None) not in (None, ""):
            issues.append(IssueDraft("UNGROUNDED_VALUE", Severity.warning,
                                     f"Value of '{f}' could not be found in the source text — verify it", f))
    thr = settings.low_confidence_threshold
    for f, c in (inv.field_confidence or {}).items():
        if f in ungrounded:
            continue
        has_value = getattr(inv, f, None) not in (None, "", [])
        if has_value and c is not None and c < thr:
            issues.append(IssueDraft("LOW_CONFIDENCE", Severity.warning,
                                     f"Low extraction confidence for '{f}' ({c:.0%})", f, {"confidence": c}))
    return issues


def find_duplicates(session: Session, inv: Invoice) -> list[IssueDraft]:
    issues: list[IssueDraft] = []
    base = (
        select(Invoice.id, Invoice.document_id, Invoice.invoice_number, Document.original_filename)
        .join(Document, Document.id == Invoice.document_id)
        .where(Invoice.owner_id == inv.owner_id, Invoice.id != inv.id)
    )
    if inv.invoice_number_norm:
        conds = [Invoice.invoice_number_norm == inv.invoice_number_norm]
        if inv.supplier_name_norm:
            conds.append(Invoice.supplier_name_norm == inv.supplier_name_norm)
        rows = session.execute(base.where(and_(*conds)).limit(5)).all()
        if rows:
            issues.append(IssueDraft(
                "DUPLICATE_INVOICE", Severity.error,
                f"Invoice number '{inv.invoice_number}' from this supplier already exists "
                f"({len(rows)} match{'es' if len(rows) > 1 else ''}, e.g. in '{rows[0].original_filename}')",
                "invoice_number",
                {"matches": [{"invoice_id": str(r.id), "document_id": str(r.document_id),
                              "filename": r.original_filename} for r in rows]}))
            return issues
    if inv.supplier_name_norm and inv.invoice_date and inv.total is not None:
        rows = session.execute(base.where(
            Invoice.supplier_name_norm == inv.supplier_name_norm,
            Invoice.invoice_date == inv.invoice_date,
            Invoice.total == inv.total,
        ).limit(5)).all()
        if rows:
            issues.append(IssueDraft(
                "POSSIBLE_DUPLICATE", Severity.warning,
                f"Another invoice from this supplier has the same date and total "
                f"(number '{rows[0].invoice_number}' in '{rows[0].original_filename}')", None,
                {"matches": [{"invoice_id": str(r.id), "document_id": str(r.document_id),
                              "filename": r.original_filename} for r in rows]}))
    return issues


def validate_and_store(session: Session, inv: Invoice) -> list[ValidationIssue]:
    """(Re)run all rules for an invoice, replace its open issues and update its review status."""
    drafts = validate_fields(inv) + find_duplicates(session, inv)
    session.execute(delete(ValidationIssue).where(ValidationIssue.invoice_id == inv.id))
    stored = []
    for d in drafts:
        vi = ValidationIssue(document_id=inv.document_id, invoice_id=inv.id, code=d.code, field=d.field,
                             severity=d.severity, message=d.message, details=d.details)
        session.add(vi)
        stored.append(vi)
    if inv.status != InvoiceStatus.approved:
        inv.needs_review = any(d.severity in (Severity.error, Severity.warning) for d in drafts)
        inv.status = InvoiceStatus.needs_review if inv.needs_review else InvoiceStatus.extracted
    session.flush()
    session.expire(inv, ["issues"])
    return stored
