"""Cross verification between two processed documents (PDF↔PDF, PDF↔Excel, Excel↔CSV, ...).

Typical uses: an invoice PDF vs. the supplier's statement, or a batch of invoice PDFs vs. the
accounting system's Excel export. Invoices are matched by normalized invoice number, falling back
to (supplier, date, total); matched pairs are compared field by field.
"""

from decimal import Decimal
from difflib import SequenceMatcher

from app.extraction.normalize import normalize_name
from app.models import Invoice

AMOUNT_FIELDS = ("subtotal", "tax", "total")
# compared only when both sides carry them: a register without a discount column is not a mismatch
OPTIONAL_AMOUNT_FIELDS = ("discount", "shipping", "other_charges")
TEXT_FIELDS = ("supplier_name", "customer_name")
NAME_SIMILARITY = 0.85


def _inv_summary(inv: Invoice) -> dict:
    return {
        "invoice_id": str(inv.id),
        "invoice_number": inv.invoice_number,
        "invoice_date": inv.invoice_date.isoformat() if inv.invoice_date else None,
        "supplier_name": inv.supplier_name,
        "customer_name": inv.customer_name,
        "total": float(inv.total) if inv.total is not None else None,
        "currency": inv.currency,
        "source_ref": inv.source_ref,
    }


def _similar(a: str | None, b: str | None) -> float:
    na, nb = normalize_name(a) or "", normalize_name(b) or ""
    if not na or not nb:
        return 0.0
    if na == nb or na in nb or nb in na:
        return 1.0
    return SequenceMatcher(None, na, nb).ratio()


def compare_pair(a: Invoice, b: Invoice) -> list[dict]:
    diffs: list[dict] = []

    def add(field, va, vb, kind, detail=None):
        diffs.append({"field": field, "a": va, "b": vb, "kind": kind, **({"detail": detail} if detail else {})})

    for f in AMOUNT_FIELDS:
        va, vb = getattr(a, f), getattr(b, f)
        if va is None and vb is None:
            continue
        if va is None or vb is None:
            add(f, float(va) if va is not None else None, float(vb) if vb is not None else None, "missing")
        elif abs(Decimal(va) - Decimal(vb)) > Decimal("0.01"):
            add(f, float(va), float(vb), "mismatch", f"difference {float(Decimal(va) - Decimal(vb)):+,.2f}")
    for f in OPTIONAL_AMOUNT_FIELDS:
        va, vb = getattr(a, f, None), getattr(b, f, None)
        if va is not None and vb is not None and abs(Decimal(va) - Decimal(vb)) > Decimal("0.01"):
            add(f, float(va), float(vb), "mismatch", f"difference {float(Decimal(va) - Decimal(vb)):+,.2f}")
    if a.invoice_date != b.invoice_date:
        add("invoice_date", a.invoice_date.isoformat() if a.invoice_date else None,
            b.invoice_date.isoformat() if b.invoice_date else None,
            "missing" if not (a.invoice_date and b.invoice_date) else "mismatch")
    if (a.currency or None) != (b.currency or None):
        add("currency", a.currency, b.currency, "missing" if not (a.currency and b.currency) else "mismatch")
    for f in TEXT_FIELDS:
        va, vb = getattr(a, f), getattr(b, f)
        if not va and not vb:
            continue
        if not va or not vb:
            add(f, va, vb, "missing")
            continue
        sim = _similar(va, vb)
        if sim < NAME_SIMILARITY:
            add(f, va, vb, "mismatch", f"similarity {sim:.0%}")
    la, lb = a.line_items or [], b.line_items or []
    if la and lb:
        if len(la) != len(lb):
            add("line_items", len(la), len(lb), "mismatch", "different number of line items")
        sa = sum(Decimal(str(x.get("amount") or 0)) for x in la)
        sb = sum(Decimal(str(x.get("amount") or 0)) for x in lb)
        if abs(sa - sb) > Decimal("0.02"):
            add("line_items_sum", float(sa), float(sb), "mismatch", f"difference {float(sa - sb):+,.2f}")
    return diffs


def cross_verify(invoices_a: list[Invoice], invoices_b: list[Invoice]) -> tuple[dict, dict]:
    remaining_b = list(invoices_b)
    pairs: list[tuple[Invoice, Invoice, str]] = []
    only_a: list[Invoice] = []

    by_num: dict[str, Invoice] = {}
    for b in remaining_b:
        if b.invoice_number_norm and b.invoice_number_norm not in by_num:
            by_num[b.invoice_number_norm] = b
    for a in invoices_a:
        match, how = None, None
        if a.invoice_number_norm and a.invoice_number_norm in by_num:
            match, how = by_num.pop(a.invoice_number_norm), "invoice_number"
        else:
            for b in remaining_b:
                # fallback only when a number is missing on one side; two different numbers = two invoices
                if a.invoice_number_norm and b.invoice_number_norm:
                    continue
                if (b.invoice_date and b.invoice_date == a.invoice_date and b.total is not None
                        and a.total is not None and abs(Decimal(b.total) - Decimal(a.total)) <= Decimal("0.01")
                        and _similar(a.supplier_name, b.supplier_name) >= NAME_SIMILARITY):
                    match, how = b, "supplier_date_total"
                    break
        if match is not None:
            remaining_b.remove(match)
            if match.invoice_number_norm:
                by_num.pop(match.invoice_number_norm, None)
            pairs.append((a, match, how))
        else:
            only_a.append(a)

    matched = []
    for a, b, how in pairs:
        diffs = compare_pair(a, b)
        matched.append({"a": _inv_summary(a), "b": _inv_summary(b), "matched_by": how,
                        "status": "match" if not diffs else "mismatch", "differences": diffs})
    summary = {
        "invoices_a": len(invoices_a),
        "invoices_b": len(invoices_b),
        "matched": len(pairs),
        "fully_consistent": sum(1 for m in matched if m["status"] == "match"),
        "with_differences": sum(1 for m in matched if m["status"] == "mismatch"),
        "only_in_a": len(only_a),
        "only_in_b": len(remaining_b),
    }
    total = summary["matched"] + summary["only_in_a"] + summary["only_in_b"]
    summary["consistency_rate"] = round(summary["fully_consistent"] / total, 4) if total else None
    result = {
        "matched": matched,
        "only_in_a": [_inv_summary(i) for i in only_a],
        "only_in_b": [_inv_summary(i) for i in remaining_b],
    }
    return summary, result
