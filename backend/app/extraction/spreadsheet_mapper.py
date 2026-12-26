"""Deterministic extraction for tabular invoice data (invoice registers, ledger exports, line lists).

Headers are matched against synonym lists; rows are grouped by invoice number. Sheets that don't
look like invoice tables (e.g. a form-style invoice laid out in cells) are returned as unmapped and
handled by the LLM instead. Values are copied from cells only — nothing is computed or invented.
"""

import re
from dataclasses import dataclass

import pandas as pd

from app.extraction.normalize import (
    detect_currency,
    normalize_currency,
    normalize_invoice_number,
    parse_amount,
    parse_date,
    to_float,
)
from app.extraction.schemas import ExtractedInvoice
from app.pipeline.spreadsheet import SheetTable

SPREADSHEET_CONFIDENCE = 0.95

SYNONYMS: dict[str, list[str]] = {
    "invoice_number": ["invoice number", "invoice no", "invoice num", "invoice", "inv no", "inv number",
                       "invoice id", "invoice ref", "bill no", "bill number", "document number", "doc no",
                       "receipt no", "receipt number"],
    "invoice_date": ["invoice date", "date", "bill date", "issue date", "document date", "inv date",
                     "receipt date", "date issued"],
    "supplier_name": ["supplier", "supplier name", "vendor", "vendor name", "seller", "issuer", "from",
                      "company", "merchant"],
    "customer_name": ["customer", "customer name", "client", "client name", "buyer", "bill to",
                      "billed to", "sold to"],
    "description": ["description", "item", "item description", "product", "service", "details",
                    "particulars", "item name", "product name"],
    "quantity": ["quantity", "qty", "units", "no of units", "pcs"],
    "unit_price": ["unit price", "price", "rate", "unit cost", "price per unit", "unit rate"],
    "amount": ["amount", "line total", "line amount", "total price", "extended price", "line value",
               "item total", "net amount"],
    "subtotal": ["subtotal", "sub total", "net total", "total before tax", "total excl tax"],
    "tax": ["tax", "vat", "gst", "tax amount", "vat amount", "sales tax", "total tax"],
    "discount": ["discount", "discount amount", "total discount", "rebate"],
    "shipping": ["shipping", "freight", "delivery charge", "shipping cost", "postage"],
    "due_date": ["due date", "payment due", "due"],
    "payment_terms": ["payment terms", "terms"],
    "total": ["total", "grand total", "invoice total", "total amount", "amount due", "total due",
              "gross total", "total incl tax"],
    "currency": ["currency", "ccy", "curr", "currency code"],
}
_HEADER_FIELDS = ("invoice_number", "invoice_date", "supplier_name", "customer_name",
                  "subtotal", "tax", "discount", "shipping", "total", "currency", "due_date", "payment_terms")


def _norm_header(h: str) -> str:
    h = re.sub(r"\(.*?\)", " ", str(h).lower())  # "Amount (USD)" -> "amount"
    h = h.replace("#", " no ").replace("_", " ")
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", h).split())


def map_columns(columns: list[str]) -> dict[str, str]:
    """field -> column name. Exact synonym matches first, then 'contains' matches."""
    normed = {c: _norm_header(c) for c in columns}
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for exact in (True, False):
        for field, syns in SYNONYMS.items():
            if field in mapping:
                continue
            for syn in syns:
                hit = None
                for col, n in normed.items():
                    if col in used:
                        continue
                    if (n == syn) if exact else (len(syn) > 3 and re.search(rf"\b{re.escape(syn)}\b", n)):
                        if field == "invoice_number" and "date" in n:
                            continue
                        if field == "discount" and ("%" in col or re.search(r"\b(rate|pct|percent)\b", n)):
                            continue  # a discount rate column, not an amount
                        hit = col
                        break
                if hit:
                    mapping[field] = hit
                    used.add(hit)
                    break
    return mapping


@dataclass
class MappingResult:
    records: list[ExtractedInvoice]
    unmapped_sheets: list[str]


def _first(values):
    for v in values:
        if v is not None and str(v).strip() != "":
            return v
    return None


def _is_tabular_invoice_sheet(mapping: dict[str, str]) -> bool:
    if "invoice_number" in mapping and ({"total", "amount", "subtotal"} & mapping.keys()):
        return True
    return {"supplier_name", "total", "invoice_date"} <= mapping.keys()


def map_sheet(table: SheetTable) -> list[ExtractedInvoice] | None:
    if table.header_row is None or table.df.empty:
        return None
    mapping = map_columns(list(table.df.columns))
    if not _is_tabular_invoice_sheet(mapping):
        return None
    df = table.df.copy()
    header_currency = next(
        (detect_currency(c) for c in df.columns if re.search(r"\(([A-Z]{3}|[^\w\s])\)", str(c))), None
    )

    if "invoice_number" in mapping:
        col = mapping["invoice_number"]
        # continuation rows (blank invoice number) belong to the invoice above
        df[col] = df[col].ffill()
        keys = df[col].map(lambda v: normalize_invoice_number(str(v)) if v is not None else None)
        df = df.assign(_key=keys).dropna(subset=["_key"])
        groups = list(df.groupby("_key", sort=False))
    else:
        groups = [(i, df.iloc[[i]]) for i in range(len(df))]

    records: list[ExtractedInvoice] = []
    for _, g in groups:
        rows = g.reset_index(drop=True)
        get = lambda f: _first(rows[mapping[f]].tolist()) if f in mapping else None  # noqa: E731
        line_total_col = mapping.get("amount")
        total_vals = rows[mapping["total"]].tolist() if "total" in mapping else []
        total_is_per_line = (not line_total_col and len(rows) > 1
                             and len({str(v) for v in total_vals if v is not None}) > 1)

        items = []
        if {"description", "quantity", "unit_price", "amount"} & mapping.keys() or total_is_per_line:
            for _, r in rows.iterrows():
                desc = r.get(mapping["description"]) if "description" in mapping else None
                amt_src = r.get(line_total_col) if line_total_col else (
                    r.get(mapping["total"]) if total_is_per_line else None)
                qty = parse_amount(r.get(mapping["quantity"])) if "quantity" in mapping else None
                up = parse_amount(r.get(mapping["unit_price"])) if "unit_price" in mapping else None
                amt = parse_amount(amt_src)
                if desc is None and amt is None and up is None:
                    continue
                items.append({
                    "description": str(desc).strip() if desc is not None else None,
                    "quantity": to_float(qty),
                    "unit_price": to_float(up),
                    "amount": to_float(amt),
                })

        d = parse_date(get("invoice_date"))
        currency = normalize_currency(get("currency")) or header_currency
        if currency is None:
            for f in ("total", "amount", "subtotal"):
                if f in mapping:
                    currency = detect_currency(" ".join(str(v) for v in rows[mapping[f]].tolist() if v))
                    if currency:
                        break
        first_row = int(g.index[0]) + (table.header_row or 0) + 2
        last_row = int(g.index[-1]) + (table.header_row or 0) + 2
        rec = ExtractedInvoice(
            document_kind="invoice",
            invoice_number=str(get("invoice_number")).strip() if get("invoice_number") is not None else None,
            invoice_date=d.isoformat() if d else None,
            supplier_name=str(get("supplier_name")).strip() if get("supplier_name") is not None else None,
            customer_name=str(get("customer_name")).strip() if get("customer_name") is not None else None,
            subtotal=to_float(parse_amount(get("subtotal"))),
            tax=to_float(parse_amount(get("tax"))),
            discount=(abs(v) if (v := to_float(parse_amount(get("discount")))) is not None else None),
            shipping=to_float(parse_amount(get("shipping"))),
            due_date=(dd.isoformat() if (dd := parse_date(get("due_date"))) else None),
            payment_terms=str(get("payment_terms")).strip() if get("payment_terms") is not None else None,
            total=None if total_is_per_line else to_float(parse_amount(get("total"))),
            currency=currency,
            line_items=items,
            method="spreadsheet",
            source_ref=f"sheet '{table.name}' rows {first_row}-{last_row}",
            raw={"column_mapping": mapping, "rows": [
                {str(k): (None if is_empty_value(v) else str(v)) for k, v in row.items()}
                for row in rows.drop(columns=["_key"], errors="ignore").head(200).to_dict(orient="records")]},
        )
        conf = {f: (SPREADSHEET_CONFIDENCE if getattr(rec, f) is not None else 1.0) for f in _HEADER_FIELDS}
        if rec.invoice_date is None and get("invoice_date") is not None:
            conf["invoice_date"] = 0.0
            rec.uncertain_fields.append("invoice_date")
        if currency and "currency" not in mapping:
            conf["currency"] = 0.8
        conf["line_items"] = SPREADSHEET_CONFIDENCE if items else 1.0
        rec.field_confidence = conf
        records.append(rec)
    return records


def map_spreadsheet(tables: list[SheetTable]) -> MappingResult:
    records: list[ExtractedInvoice] = []
    unmapped: list[str] = []
    for t in tables:
        out = map_sheet(t)
        if out is None:
            unmapped.append(t.name)
        else:
            records.extend(out)
    return MappingResult(records=records, unmapped_sheets=unmapped)


def is_empty_value(v) -> bool:
    return v is None or (isinstance(v, float) and pd.isna(v))
