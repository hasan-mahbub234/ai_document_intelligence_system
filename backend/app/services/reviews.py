"""Human review carry-over across re-processing.

Re-processing a document deletes and re-creates its invoices. Without this module, every manual
correction and approval would silently be replaced by the new AI output. Instead:

1. `snapshot_reviews` (called in `begin_run`, in the same transaction that deletes the old invoices)
   records, per reviewed invoice: the human value of every corrected field, the value the AI had
   originally produced for it, the correction ids, and (if approved) the full set of approved values.
   The snapshot lives in `documents.meta["carried_reviews"]` until a run consumes it, so a run that
   crashes before `finalize` does not lose it.
2. `reapply_reviews` (called in `finalize` right after the new invoices are saved, before validation)
   matches each snapshot to a new invoice (invoice number, then position), writes the human values
   back, re-links the correction audit rows, and records conflicts in
   `invoices.raw_extraction["carried_review"]`, which `validation.validate_fields` turns into issues:

   CORRECTION_CONFLICT     the new AI value differs from the human value; the human value is kept.
                           warning if the AI now reads something new, info if it repeated its old value.
   APPROVAL_INVALIDATED    the invoice was approved, but its values changed → approval removed (warning).
   CORRECTION_NOT_REAPPLIED (document-level) no new invoice matched a reviewed one (warning).

Human values are never overwritten by AI output here; the newest AI reading is kept in the conflict
record so a reviewer can adopt it explicitly.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.extraction.normalize import money, normalize_invoice_number, normalize_name, parse_date
from app.models import Correction, Invoice, InvoiceStatus, Severity, ValidationIssue

# fields a reviewer can change (kept in sync with api/routes/invoices.EDITABLE)
REVIEWABLE = ("invoice_number", "invoice_date", "due_date", "supplier_name", "customer_name", "subtotal", "tax",
              "discount", "shipping", "other_charges", "total", "currency", "payment_terms", "line_items",
              "document_kind")
MONEY_FIELDS = {"subtotal", "tax", "discount", "shipping", "other_charges", "total"}
DATE_FIELDS = {"invoice_date", "due_date"}


def to_json(v):
    """Canonical JSON form used for comparisons and snapshots (money as 2-dp strings, dates ISO)."""
    if isinstance(v, Decimal):
        return str(money(v))
    if isinstance(v, float):
        return str(money(v))
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, list):
        return [x.model_dump() if hasattr(x, "model_dump") else x for x in v]
    return v


def from_json(field: str, v):
    if v is None:
        return None
    if field in MONEY_FIELDS:
        return money(v)
    if field in DATE_FIELDS:
        return parse_date(v) if isinstance(v, str) else v
    return v


def _same(field: str, a, b) -> bool:
    if field in MONEY_FIELDS:
        return money(a) == money(b)
    return to_json(a) == to_json(b)


def _ai_number_norm(inv: Invoice) -> str | None:
    extracted = (inv.raw_extraction or {}).get("extracted") or {}
    return normalize_invoice_number(extracted.get("invoice_number"))


def snapshot_reviews(s: Session, document_id: uuid.UUID) -> list[dict]:
    invoices = s.scalars(select(Invoice).where(
        Invoice.document_id == document_id,
        (Invoice.is_corrected.is_(True)) | (Invoice.status == InvoiceStatus.approved))).all()
    out = []
    for inv in invoices:
        corrections = s.scalars(select(Correction).where(Correction.invoice_id == inv.id)
                                .order_by(Correction.created_at)).all()
        fields: dict[str, dict] = {}
        for c in corrections:
            if c.field not in REVIEWABLE:
                continue
            f = fields.setdefault(c.field, {"ai_value": c.old_value, "correction_ids": []})
            f["correction_ids"].append(str(c.id))
        for name, f in fields.items():
            f["value"] = to_json(getattr(inv, name))
        approved = inv.status == InvoiceStatus.approved
        out.append({
            "sequence": inv.sequence,
            "number_norm": inv.invoice_number_norm,
            "ai_number_norm": _ai_number_norm(inv),
            "invoice_number": inv.invoice_number,
            "approved": approved,
            "reviewed_by": str(inv.reviewed_by) if inv.reviewed_by else None,
            "reviewed_at": inv.reviewed_at.isoformat() if inv.reviewed_at else None,
            "fields": fields,
            "approved_values": {f: to_json(getattr(inv, f)) for f in REVIEWABLE} if approved else None,
        })
    return out


def _match(reviews: list[dict], invoices: list[Invoice]) -> list[tuple[dict, Invoice | None]]:
    free = list(invoices)
    pairs: list[tuple[dict, Invoice | None]] = []
    pending = []
    for rv in reviews:  # pass 1: invoice number (human or original AI reading)
        keys = {k for k in (rv.get("number_norm"), rv.get("ai_number_norm")) if k}
        hit = next((i for i in free if keys and (i.invoice_number_norm in keys or _ai_number_norm(i) in keys)), None)
        if hit:
            free.remove(hit)
            pairs.append((rv, hit))
        else:
            pending.append(rv)
    for rv in pending:  # pass 2: same position, only if that invoice has no conflicting number
        hit = next((i for i in free if i.sequence == rv.get("sequence")), None)
        if hit and len(invoices) > 1 and hit.invoice_number_norm and \
                hit.invoice_number_norm not in {rv.get("number_norm"), rv.get("ai_number_norm")}:
            hit = None  # a different invoice now sits at this position
        if hit:
            free.remove(hit)
        pairs.append((rv, hit))
    return pairs


def reapply_reviews(s: Session, document_id: uuid.UUID, reviews: list[dict], invoice_ids: list[uuid.UUID]) -> dict:
    """Re-apply human reviews to freshly extracted invoices. Returns a summary for the ExtractionRun row."""
    summary = {"carried": len(reviews), "reapplied_fields": 0, "conflicts": 0, "approvals_kept": 0,
               "approvals_invalidated": 0, "not_reapplied": 0}
    if not reviews:
        return summary
    invoices = [s.get(Invoice, i) for i in invoice_ids]
    for rv, inv in _match(reviews, invoices):
        if inv is None:
            summary["not_reapplied"] += 1
            label = rv.get("invoice_number") or f"#{(rv.get('sequence') or 0) + 1}"
            s.add(ValidationIssue(
                document_id=document_id, code="CORRECTION_NOT_REAPPLIED", severity=Severity.warning,
                message=f"Reviewed invoice {label} was not found in the new extraction; its corrections "
                        "were not re-applied (they remain in the correction history)",
                details={"review": rv}))
            continue
        conflicts = []
        for field, f in (rv.get("fields") or {}).items():
            new_ai = getattr(inv, field)
            human = f.get("value")
            if not _same(field, new_ai, human):
                conflicts.append({
                    "field": field, "human_value": human, "new_ai_value": to_json(new_ai),
                    "previous_ai_value": f.get("ai_value"),
                    "ai_changed": not _same(field, new_ai, f.get("ai_value")),
                })
            setattr(inv, field, from_json(field, human))
            inv.field_confidence = {**(inv.field_confidence or {}), field: 1.0}
            inv.uncertain_fields = [x for x in (inv.uncertain_fields or []) if x != field]
            summary["reapplied_fields"] += 1
            ids = [uuid.UUID(c) for c in f.get("correction_ids") or []]
            if ids:
                s.execute(update(Correction).where(Correction.id.in_(ids), Correction.document_id == document_id)
                          .values(invoice_id=inv.id))
        raw = dict(inv.raw_extraction or {})
        corrected = set((rv.get("fields") or {}).keys())
        raw["ungrounded_fields"] = [x for x in raw.get("ungrounded_fields", []) if x not in corrected]
        carried: dict = {"conflicts": conflicts}
        if corrected:
            inv.is_corrected = True
            inv.invoice_number_norm = normalize_invoice_number(inv.invoice_number)
            inv.supplier_name_norm = normalize_name(inv.supplier_name)
        summary["conflicts"] += len(conflicts)
        if rv.get("approved"):
            changed = [f for f, v in (rv.get("approved_values") or {}).items() if not _same(f, getattr(inv, f), v)]
            if changed:
                carried["approval_invalidated"] = {"fields": changed, "reviewed_by": rv.get("reviewed_by"),
                                                   "reviewed_at": rv.get("reviewed_at")}
                summary["approvals_invalidated"] += 1
            else:
                inv.status = InvoiceStatus.approved
                inv.needs_review = False
                inv.reviewed_by = uuid.UUID(rv["reviewed_by"]) if rv.get("reviewed_by") else None
                inv.reviewed_at = datetime.fromisoformat(rv["reviewed_at"]) if rv.get("reviewed_at") else None
                summary["approvals_kept"] += 1
        raw["carried_review"] = carried
        inv.raw_extraction = raw
    s.flush()
    return summary


def carried_review_issues(inv: Invoice) -> list[tuple[str, Severity, str, str | None, dict]]:
    """Issues derived from a carried review (consumed by validation.validate_fields)."""
    carried = (inv.raw_extraction or {}).get("carried_review") or {}
    out = []
    for c in carried.get("conflicts", []):
        sev = Severity.warning if c.get("ai_changed") else Severity.info
        what = "now reads" if c.get("ai_changed") else "again read"
        out.append(("CORRECTION_CONFLICT", sev,
                    f"Re-extraction {what} '{c.get('field')}' as {c.get('new_ai_value')!r}; your correction "
                    f"{c.get('human_value')!r} was kept", c.get("field"), c))
    inv_ = carried.get("approval_invalidated")
    if inv_:
        out.append(("APPROVAL_INVALIDATED", Severity.warning,
                    "This invoice was approved, but re-processing changed "
                    f"{', '.join(inv_.get('fields', []))}; please review and approve again", None, inv_))
    return out


def drop_conflict(inv: Invoice, field: str) -> None:
    """A reviewer edited `field` again: its carried conflict is settled."""
    raw = dict(inv.raw_extraction or {})
    carried = dict(raw.get("carried_review") or {})
    if not carried:
        return
    carried["conflicts"] = [c for c in carried.get("conflicts", []) if c.get("field") != field]
    raw["carried_review"] = carried
    inv.raw_extraction = raw
