"""Build the labeled evaluation dataset (deterministic, seed 2024).

    uv run python -m evaluation.build_dataset

Writes evaluation/dataset/files/* and evaluation/dataset/labels.json. Each label entry:
    {file, category, expect: "success" | "failure" | "rejected", invoices: [ground truth...],
     planted_errors: [...]}
"""

import copy
import json
import random
import shutil
from pathlib import Path

from evaluation import synth

ROOT = Path(__file__).parent / "dataset"
FILES = ROOT / "files"


def main() -> None:
    rng = random.Random(2024)
    if ROOT.exists():
        shutil.rmtree(ROOT)
    FILES.mkdir(parents=True)
    labels: list[dict] = []

    def add(name, category, specs, expect="success", note=None):
        labels.append({
            "file": name, "category": category, "expect": expect,
            "invoices": [s.label() for s in specs], "note": note,
            "planted_errors": sorted({e for s in specs for e in s.planted_errors}),
        })

    # ---- digital PDFs: 12 single invoices across layouts/currencies/date formats
    layouts = ["classic", "modern", "receipt"]
    currencies = ["USD", "EUR", "GBP", "BDT", "CAD"]
    for i in range(12):
        spec = synth.make_invoice(rng, layout=layouts[i % 3], currency=currencies[i % 5])
        name = f"digital_{i + 1:02d}_{spec.layout}_{spec.currency.lower()}.pdf"
        synth.render_pdf([spec], FILES / name)
        add(name, "digital_pdf", [spec])

    # ---- digital PDFs with planted validation errors
    for err in ("total_mismatch", "line_items_mismatch", "missing_invoice_number"):
        spec = synth.make_invoice(rng, layout="classic", errors=[err])
        name = f"digital_error_{err}.pdf"
        synth.render_pdf([spec], FILES / name)
        add(name, "digital_pdf_planted_error", [spec])

    # ---- multi-invoice PDFs (batch scans of several invoices, incl. a continuation page)
    batch = [synth.make_invoice(rng, layout=layouts[i % 3]) for i in range(4)]
    synth.render_pdf(batch, FILES / "multi_4_invoices_5_pages.pdf",
                     extra_pages={1: "TERMS AND CONDITIONS\nGoods remain the property of the seller until paid.\nPage 2 of 2"})
    add("multi_4_invoices_5_pages.pdf", "multi_invoice_pdf", batch)
    batch6 = [synth.make_invoice(rng, layout="classic") for _ in range(6)]
    synth.render_pdf(batch6, FILES / "multi_6_invoices.pdf")
    add("multi_6_invoices.pdf", "multi_invoice_pdf", batch6)

    # ---- scanned PDFs (rasterised, noise/blur/skew/JPEG artifacts)
    for i, level in enumerate(["light", "light", "medium", "medium", "medium", "heavy", "heavy"]):
        spec = synth.make_invoice(rng, layout=layouts[i % 3])
        name = f"scanned_{i + 1:02d}_{level}.pdf"
        synth.scanned_pdf([spec], rng, level, FILES / name)
        add(name, f"scanned_pdf_{level}", [spec])
    scan_batch = [synth.make_invoice(rng, layout="classic") for _ in range(3)]
    synth.scanned_pdf(scan_batch, rng, "medium", FILES / "scanned_multi_3_invoices.pdf")
    add("scanned_multi_3_invoices.pdf", "scanned_pdf_medium", scan_batch)

    # ---- images: PNG / JPG / TIFF, incl. low-resolution and heavy degradation
    image_cases = [
        ("png", "none", 1.0), ("png", "light", 1.0), ("png", "medium", 1.0), ("png", "light", 0.6),
        ("jpg", "light", 1.0), ("jpg", "medium", 1.0), ("jpg", "heavy", 1.0), ("jpg", "medium", 0.55),
        ("tiff", "light", 1.0),
    ]
    for i, (ext, level, scale) in enumerate(image_cases):
        spec = synth.make_invoice(rng, layout=layouts[i % 3])
        tag = f"{level}{'_lowres' if scale < 1 else ''}"
        name = f"image_{i + 1:02d}_{tag}.{ext}"
        synth.invoice_image(spec, rng, FILES / name, level=level, scale=scale)
        add(name, f"image_{'lowres' if scale < 1 else level}", [spec])
    tif_specs = [synth.make_invoice(rng) for _ in range(2)]
    synth.multipage_tiff(tif_specs, rng, FILES / "image_multipage_2.tiff")
    add("image_multipage_2.tiff", "image_multipage_tiff", tif_specs)

    # ---- spreadsheets
    sheets = {"Q1": [synth.make_invoice(rng) for _ in range(4)], "Q2": [synth.make_invoice(rng) for _ in range(3)]}
    synth.write_xlsx_register(sheets, FILES / "register_lines_2_sheets.xlsx", line_level=True)
    add("register_lines_2_sheets.xlsx", "xlsx_register", sheets["Q1"] + sheets["Q2"])
    hdr = [synth.make_invoice(rng) for _ in range(5)]
    synth.write_xlsx_register({"AP Export": hdr}, FILES / "register_headers.xlsx", line_level=False)
    hdr_labels = [copy.deepcopy(s) for s in hdr]
    for s in hdr_labels:
        s.line_items = []  # header-level register: no line items exist in the file
    add("register_headers.xlsx", "xlsx_register", hdr_labels)
    for i in range(2):
        spec = synth.make_invoice(rng, layout="classic")
        name = f"form_invoice_{i + 1}.xlsx"
        synth.write_form_xlsx(spec, FILES / name)
        add(name, "xlsx_form", [spec])
    xls = [synth.make_invoice(rng) for _ in range(4)]
    synth.write_xls_register(xls, FILES / "legacy_register.xls")
    xls_labels = [copy.deepcopy(s) for s in xls]
    for s in xls_labels:
        s.line_items = []
    add("legacy_register.xls", "xls_register", xls_labels)
    csv_us = [synth.make_invoice(rng) for _ in range(5)]
    synth.write_csv_register(csv_us, FILES / "register_us.csv")
    add("register_us.csv", "csv", csv_us)
    csv_eu = [synth.make_invoice(rng, currency="EUR", supplier_idx=3) for _ in range(3)]
    synth.write_csv_register(csv_eu, FILES / "register_eu_semicolon_latin1.csv", eu=True, encoding="latin-1")
    add("register_eu_semicolon_latin1.csv", "csv", csv_eu)

    # ---- cross-document duplicate (same invoice as digital_01, re-issued as a new PDF)
    dup = copy.deepcopy(synth.make_invoice(random.Random(0)))
    first = labels[0]["invoices"][0]
    dup.invoice_number, dup.supplier_name = first["invoice_number"], first["supplier_name"]
    dup.layout = "modern"
    dup.planted_errors = ["duplicate_invoice"]
    synth.render_pdf([dup], FILES / "zz_duplicate_of_digital_01.pdf")
    add("zz_duplicate_of_digital_01.pdf", "duplicate", [dup])

    # ---- corrupted / invalid files
    synth.corrupted_pdf(FILES / "corrupt_truncated.pdf", rng)
    add("corrupt_truncated.pdf", "corrupted", [], expect="failure_or_partial")
    synth.garbage_pdf(FILES / "corrupt_garbage.pdf")
    add("corrupt_garbage.pdf", "corrupted", [], expect="failure")
    synth.corrupted_image(FILES / "corrupt_image.png", rng)
    add("corrupt_image.png", "corrupted", [], expect="failure")
    synth.corrupted_xlsx(FILES / "corrupt_workbook.xlsx")
    add("corrupt_workbook.xlsx", "corrupted", [], expect="rejected")
    (FILES / "empty.csv").write_bytes(b"")
    add("empty.csv", "corrupted", [], expect="rejected")
    synth.render_pdf([synth.make_invoice(rng)], FILES / "pdf_renamed_as.png")
    add("pdf_renamed_as.png", "corrupted", [], expect="rejected")

    (ROOT / "labels.json").write_text(json.dumps(labels, indent=2, default=str))
    n_inv = sum(len(x["invoices"]) for x in labels)
    print(f"Wrote {len(labels)} files with {n_inv} labelled invoices to {ROOT}")


if __name__ == "__main__":
    main()
