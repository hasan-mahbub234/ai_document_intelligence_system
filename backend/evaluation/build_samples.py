"""Build a hands-on sample pack for manually testing every feature in the UI / API.

    cd backend && uv run python -m evaluation.build_samples

Writes ../sample_data/ (repo root), organised by what each folder tests, plus
expected_values.csv / expected_values.json with the ground truth of every invoice.
Uses a different seed than the evaluation dataset so the eval set stays unseen.
"""

import copy
import csv
import json
import random
import shutil
from pathlib import Path

from evaluation import synth

ROOT = Path(__file__).resolve().parents[2] / "sample_data"
SEED = 7777


def main() -> None:
    rng = random.Random(SEED)
    if ROOT.exists():
        shutil.rmtree(ROOT)
    expected: list[dict] = []

    def folder(name: str) -> Path:
        p = ROOT / name
        p.mkdir(parents=True, exist_ok=True)
        return p

    def record(path: Path, specs, note: str = "", line_items: bool = True):
        rel = path.relative_to(ROOT).as_posix()
        if not specs:
            expected.append({"file": rel, "note": note})
        for s in specs:
            lab = s.label()
            if not line_items:
                lab["line_items"] = []
            expected.append({"file": rel, **lab, "note": note})

    layouts = ["classic", "modern", "receipt"]

    # 01 — digital PDFs: one invoice each, every layout & currency
    d = folder("01_pdf_digital")
    for i, cur in enumerate(["USD", "EUR", "GBP", "BDT", "CAD", "USD"]):
        s = synth.make_invoice(rng, layout=layouts[i % 3], currency=cur)
        p = d / f"invoice_{i + 1:02d}_{s.layout}_{cur.lower()}.pdf"
        synth.render_pdf([s], p)
        record(p, [s], "receipt layout: customer is absent -> must come back null" if s.layout == "receipt" else "")

    # 02 — multi-invoice PDFs (segmentation)
    d = folder("02_pdf_multi_invoice")
    batch = [synth.make_invoice(rng, layout=layouts[i % 3]) for i in range(5)]
    p = d / "batch_5_invoices_7_pages.pdf"
    synth.render_pdf(batch, p, extra_pages={0: "TERMS AND CONDITIONS\nGoods remain the property of the seller until paid in full.\nPage 2 of 2",
                                            2: "DELIVERY NOTES\nDeliver to loading bay 3.\nPage 2 of 2"})
    record(p, batch, "5 invoices; 2 of them have a continuation page")

    # 03 — scanned PDFs (OCR)
    d = folder("03_pdf_scanned")
    for i, level in enumerate(["light", "medium", "heavy"]):
        s = synth.make_invoice(rng, layout=layouts[i % 3])
        p = d / f"scanned_{level}.pdf"
        synth.scanned_pdf([s], rng, level, p)
        record(p, [s], f"scan quality: {level}")
    scan3 = [synth.make_invoice(rng, layout="classic") for _ in range(3)]
    p = d / "scanned_3_invoices.pdf"
    synth.scanned_pdf(scan3, rng, "medium", p)
    record(p, scan3, "3 scanned invoices in one PDF")

    # 04 — images
    d = folder("04_images")
    for i, (ext, level, scale) in enumerate([("png", "none", 1.0), ("png", "medium", 1.0), ("jpg", "light", 1.0),
                                             ("jpg", "heavy", 1.0), ("jpg", "medium", 0.55), ("tiff", "light", 1.0)]):
        s = synth.make_invoice(rng, layout=layouts[i % 3])
        tag = f"{level}{'_lowres' if scale < 1 else ''}"
        p = d / f"photo_{i + 1:02d}_{tag}.{ext}"
        synth.invoice_image(s, rng, p, level=level, scale=scale)
        record(p, [s], f"image quality: {tag}")
    tif = [synth.make_invoice(rng) for _ in range(2)]
    p = d / "multipage_2_invoices.tiff"
    synth.multipage_tiff(tif, rng, p)
    record(p, tif, "multi-frame TIFF, one invoice per frame")

    # 05 — spreadsheets
    d = folder("05_spreadsheets")
    sheets = {"January": [synth.make_invoice(rng) for _ in range(3)], "February": [synth.make_invoice(rng) for _ in range(3)]}
    p = d / "ap_register_2_sheets.xlsx"
    synth.write_xlsx_register(sheets, p, line_level=True)
    record(p, sheets["January"] + sheets["February"], "line-level register over 2 sheets, with title rows")
    hdr = [synth.make_invoice(rng) for _ in range(4)]
    p = d / "invoice_summary_export.xlsx"
    synth.write_xlsx_register({"Export": hdr}, p, line_level=False)
    record(p, hdr, "header-level register (no line items)", line_items=False)
    s = synth.make_invoice(rng, layout="classic")
    p = d / "invoice_form_layout.xlsx"
    synth.write_form_xlsx(s, p)
    record(p, [s], "invoice laid out as a form in cells -> goes to the LLM")
    xls = [synth.make_invoice(rng) for _ in range(3)]
    p = d / "legacy_register.xls"
    synth.write_xls_register(xls, p)
    record(p, xls, "legacy Excel 97 .xls", line_items=False)
    us = [synth.make_invoice(rng) for _ in range(4)]
    p = d / "register_comma_utf8.csv"
    synth.write_csv_register(us, p)
    record(p, us, "CSV, comma, UTF-8")
    eu = [synth.make_invoice(rng, currency="EUR", supplier_idx=3) for _ in range(3)]
    p = d / "register_semicolon_latin1.csv"
    synth.write_csv_register(eu, p, eu=True, encoding="latin-1")
    record(p, eu, "CSV, semicolon, decimal comma, latin-1 encoding")

    # 06 — validation errors & duplicates
    d = folder("06_validation_errors")
    for err, why in [("total_mismatch", "subtotal + tax != total"),
                     ("line_items_mismatch", "sum of line items != subtotal"),
                     ("missing_invoice_number", "no invoice number printed")]:
        s = synth.make_invoice(rng, layout="classic", errors=[err])
        p = d / f"error_{err}.pdf"
        synth.render_pdf([s], p)
        record(p, [s], f"should be flagged for review: {why}")
    orig = synth.make_invoice(rng, layout="classic")
    p = d / "dup_original.pdf"
    synth.render_pdf([orig], p)
    record(p, [orig], "upload first")
    reissue = copy.deepcopy(orig)
    reissue.layout = "modern"
    reissue.planted_errors = ["duplicate_invoice"]
    p = d / "dup_same_invoice_reissued.pdf"
    synth.render_pdf([reissue], p)
    record(p, [reissue], "same invoice number+supplier as dup_original.pdf -> DUPLICATE_INVOICE")
    p = d / "dup_exact_copy_of_original.pdf"
    shutil.copyfile(d / "dup_original.pdf", p)
    record(p, [orig], "byte-identical copy of dup_original.pdf -> DUPLICATE_FILE warning")

    # 07 — cross verification
    d = folder("07_cross_verification")
    base = [synth.make_invoice(rng, layout="classic") for _ in range(5)]
    pa = d / "pdf_vs_pdf_A_our_invoices.pdf"
    synth.render_pdf(base, pa)
    record(pa, base, "side A")
    side_b = [copy.deepcopy(x) for x in base[:4]]  # base[4] missing on side B
    side_b[1].tax = float(synth._q(side_b[1].subtotal * 0.25))
    side_b[1].tax_rate = 0.25
    side_b[1].total = float(synth._q(side_b[1].subtotal) + synth._q(side_b[1].tax))
    side_b[2].customer_name = "Completely Different Buyer Ltd"
    extra = synth.make_invoice(rng, layout="classic")
    side_b.append(extra)
    pb = d / "pdf_vs_pdf_B_supplier_statement.pdf"
    synth.render_pdf(side_b, pb)
    record(pb, side_b, "side B")

    inv = [synth.make_invoice(rng, layout=layouts[i % 2]) for i in range(5)]
    pa = d / "pdf_vs_excel_A_invoices.pdf"
    synth.render_pdf(inv, pa)
    record(pa, inv, "side A")
    ledger = [copy.deepcopy(x) for x in inv[1:]]  # inv[0] missing in the ledger
    ledger[0].total = float(synth._q(ledger[0].total + 100))
    ledger[0].subtotal = float(synth._q(ledger[0].subtotal + 100))
    ledger_extra = synth.make_invoice(rng)
    ledger.append(ledger_extra)
    pb = d / "pdf_vs_excel_B_accounting_ledger.xlsx"
    synth.write_xlsx_register({"Ledger": ledger}, pb, line_level=False)
    record(pb, ledger, "side B", line_items=False)
    (d / "EXPECTED_DIFFERENCES.md").write_text(f"""# Expected cross-verification results

## pdf_vs_pdf_A_our_invoices.pdf  vs  pdf_vs_pdf_B_supplier_statement.pdf
- matched & identical: {base[0].invoice_number}, {base[3].invoice_number}
- mismatch on tax and total: {base[1].invoice_number}  (A tax {base[1].tax:.2f} / total {base[1].total:.2f}; B tax {side_b[1].tax:.2f} / total {side_b[1].total:.2f})
- mismatch on customer_name: {base[2].invoice_number}  (A "{base[2].customer_name}"; B "{side_b[2].customer_name}")
- only in A: {base[4].invoice_number}
- only in B: {extra.invoice_number}

## pdf_vs_excel_A_invoices.pdf  vs  pdf_vs_excel_B_accounting_ledger.xlsx
- matched & identical: {", ".join(x.invoice_number for x in inv[2:])}
- mismatch on subtotal and total: {inv[1].invoice_number}  (PDF {inv[1].subtotal:.2f} / {inv[1].total:.2f}; ledger {ledger[0].subtotal:.2f} / {ledger[0].total:.2f})
- only in the PDF: {inv[0].invoice_number}
- only in the ledger: {ledger_extra.invoice_number}
""")

    # 08 — large documents (stress / scalability)
    d = folder("08_large_documents")
    scan_big = [synth.make_invoice(rng, layout="classic") for _ in range(25)]
    pages = []
    for img in synth.pdf_to_images(synth.render_pdf(scan_big, extra_pages={i: "CONTINUATION\nSee previous page for totals.\nPage 2 of 2" for i in range(25)}), dpi=120):
        pages.append(synth.degrade(img, rng, "light"))
    p = d / "scanned_50_pages_25_invoices.pdf"
    synth.images_to_pdf(pages, p)
    record(p, scan_big, "50 scanned pages -> OCR fans out to parallel batches (>40 pages)")
    big = [synth.make_invoice(rng, layout=layouts[i % 3]) for i in range(250)]
    terms = "TERMS AND CONDITIONS\n" + "\n".join(f"{k}. Standard clause {k}: payment due within 30 days of the invoice date." for k in range(1, 25))
    p = d / "digital_1000_pages_250_invoices.pdf"
    synth.render_pdf(big, p, extra_pages={i: terms for i in range(250)})
    # render_pdf adds one extra page per invoice; add two more per invoice to reach 1000 pages
    import pymupdf
    doc = pymupdf.open(p)
    out = pymupdf.open()
    for i in range(250):
        out.insert_pdf(doc, from_page=2 * i, to_page=2 * i + 1)
        for _ in range(2):
            out.insert_pdf(doc, from_page=2 * i + 1, to_page=2 * i + 1)
    tmp = p.with_suffix(".tmp.pdf")
    out.save(tmp, garbage=3, deflate=True)
    out.close()
    doc.close()
    tmp.replace(p)
    record(p, big, "1000 pages: 250 invoices x (1 invoice page + 3 T&C pages). Makes ~250 LLM calls (exceeds most free daily quotas)")

    # 09 — corrupted / invalid
    d = folder("09_corrupted_invalid")
    synth.corrupted_pdf(d / "truncated.pdf", rng)
    record(d / "truncated.pdf", [], "truncated PDF -> fails with a clear error, can be reprocessed")
    synth.garbage_pdf(d / "garbage_bytes.pdf")
    record(d / "garbage_bytes.pdf", [], "PDF header + random bytes -> fails")
    synth.corrupted_image(d / "broken_image.png", rng)
    record(d / "broken_image.png", [], "broken PNG -> fails")
    synth.corrupted_xlsx(d / "fake_workbook.xlsx")
    record(d / "fake_workbook.xlsx", [], "not a real workbook -> rejected at upload")
    (d / "empty.csv").write_bytes(b"")
    record(d / "empty.csv", [], "empty file -> rejected at upload")
    synth.render_pdf([synth.make_invoice(rng)], d / "pdf_disguised_as.png")
    record(d / "pdf_disguised_as.png", [], "PDF bytes with a .png name -> rejected (magic-byte check)")
    (d / "notes.txt").write_text("not an invoice")
    record(d / "notes.txt", [], "unsupported type -> rejected at upload")

    # ground truth
    (ROOT / "expected_values.json").write_text(json.dumps(expected, indent=2, default=str, ensure_ascii=False))
    cols = ["file", "invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total",
            "currency", "line_item_count", "planted_errors", "note"]
    with open(ROOT / "expected_values.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for e in expected:
            row = {k: e.get(k) for k in cols}
            row["line_item_count"] = len(e.get("line_items") or []) if "line_items" in e else None
            row["planted_errors"] = ";".join(e.get("planted_errors") or [])
            w.writerow(row)
    files = [p for p in ROOT.rglob("*") if p.is_file()]
    print(f"Wrote {len(files)} files, {sum(1 for e in expected if e.get('total') is not None)} invoices to {ROOT}")


if __name__ == "__main__":
    main()
