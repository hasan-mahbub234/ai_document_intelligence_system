import pymupdf
import pytest

from app.extraction.spreadsheet_mapper import map_columns, map_spreadsheet
from app.pipeline import pdf as pdf_pipeline
from app.pipeline.spreadsheet import parse_spreadsheet
from app.pipeline.types import DocumentProcessingError
from evaluation import synth


# ------------------------------------------------------------------ PDF
def test_digital_pdf_multi_page(tmp, rng):
    specs = [synth.make_invoice(rng, layout="classic") for _ in range(3)]
    p = tmp / "multi.pdf"
    synth.render_pdf(specs, p)
    pages, ocr_needed = pdf_pipeline.extract_digital_text(p)
    assert len(pages) == 3 and ocr_needed == []
    for page, spec in zip(pages, specs):
        assert page.method == "digital"
        assert spec.invoice_number in page.text
        assert spec.supplier_name in page.text


def test_scanned_pdf_pages_are_flagged_for_ocr(tmp, rng):
    p = tmp / "scan.pdf"
    synth.scanned_pdf([synth.make_invoice(rng), synth.make_invoice(rng)], rng, path=p)
    pages, ocr_needed = pdf_pipeline.extract_digital_text(p)
    assert ocr_needed == [1, 2]
    assert all(pg.method == "pending" for pg in pages)


def test_mixed_pdf_only_image_pages_need_ocr(tmp, rng):
    digital = synth.render_pdf([synth.make_invoice(rng)])
    scanned = synth.scanned_pdf([synth.make_invoice(rng)], rng)
    out = pymupdf.open(stream=digital, filetype="pdf")
    out.insert_pdf(pymupdf.open(stream=scanned, filetype="pdf"))
    p = tmp / "mixed.pdf"
    out.save(p)
    _, ocr_needed = pdf_pipeline.extract_digital_text(p)
    assert ocr_needed == [2]


def test_corrupted_pdf_raises(tmp, rng):
    p = tmp / "broken.pdf"
    synth.garbage_pdf(p)
    with pytest.raises(DocumentProcessingError):
        pdf_pipeline.extract_digital_text(p)


def test_truncated_pdf_is_repaired_or_rejected(tmp, rng):
    p = tmp / "trunc.pdf"
    synth.corrupted_pdf(p, rng)
    try:
        pages, _ = pdf_pipeline.extract_digital_text(p)  # MuPDF may salvage pages
        assert isinstance(pages, list)
    except DocumentProcessingError as exc:
        assert "PDF" in str(exc)


def test_encrypted_pdf_raises(tmp, rng):
    doc = pymupdf.open(stream=synth.render_pdf([synth.make_invoice(rng)]), filetype="pdf")
    p = tmp / "enc.pdf"
    doc.save(p, encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="secret")
    with pytest.raises(DocumentProcessingError, match="password"):
        pdf_pipeline.extract_digital_text(p)


# ------------------------------------------------------------------ spreadsheets
def test_xlsx_multiple_sheets_with_title_rows(tmp, rng):
    sheets = {"January": [synth.make_invoice(rng) for _ in range(2)],
              "February": [synth.make_invoice(rng) for _ in range(3)]}
    p = tmp / "reg.xlsx"
    synth.write_xlsx_register(sheets, p, title_rows=True)
    tables, pages = parse_spreadsheet(p, "xlsx")
    assert [t.name for t in tables] == ["January", "February"]
    assert all(t.header_row == 1 for t in tables)  # title row + blank row skipped
    assert "Invoice Number" in tables[0].df.columns
    assert {pg.sheet_name for pg in pages} == {"January", "February"}

    res = map_spreadsheet(tables)
    assert res.unmapped_sheets == []
    assert len(res.records) == 5
    expected = {s.invoice_number: s for ss in sheets.values() for s in ss}
    for r in res.records:
        s = expected[r.invoice_number]
        assert r.total == s.total and r.subtotal == s.subtotal and r.tax == s.tax
        assert r.supplier_name == s.supplier_name and r.currency == s.currency
        assert r.invoice_date == s.invoice_date.isoformat()
        assert len(r.line_items) == len(s.line_items)
        assert r.method == "spreadsheet"


def test_csv_european_format_semicolon_latin1(tmp, rng):
    specs = [synth.make_invoice(rng, currency="EUR", supplier_idx=3) for _ in range(2)]
    p = tmp / "eu.csv"
    synth.write_csv_register(specs, p, eu=True, encoding="latin-1")
    tables, pages = parse_spreadsheet(p, "csv")
    res = map_spreadsheet(tables)
    assert len(res.records) == 2
    for r, s in zip(res.records, specs):
        assert r.total == s.total
        assert r.supplier_name == "Müller Maschinenbau GmbH"  # decoded correctly from latin-1


def test_xls_legacy_register(tmp, rng):
    specs = [synth.make_invoice(rng) for _ in range(4)]
    p = tmp / "legacy.xls"
    synth.write_xls_register(specs, p)
    tables, _ = parse_spreadsheet(p, "xls")
    res = map_spreadsheet(tables)
    assert sorted(r.invoice_number for r in res.records) == sorted(s.invoice_number for s in specs)
    assert all(r.line_items == [] for r in res.records)  # header-level register has no lines


def test_form_style_sheet_is_left_for_llm(tmp, rng):
    p = tmp / "form.xlsx"
    synth.write_form_xlsx(synth.make_invoice(rng), p)
    tables, pages = parse_spreadsheet(p, "xlsx")
    res = map_spreadsheet(tables)
    assert res.records == [] and res.unmapped_sheets == ["Invoice"]
    assert "Invoice No:" in pages[0].text


def test_column_mapping_synonyms():
    m = map_columns(["Bill No", "Inv Date", "Vendor Name", "Client", "Item", "Qty", "Rate", "Line Total",
                     "VAT", "Grand Total", "CCY"])
    assert m == {"invoice_number": "Bill No", "invoice_date": "Inv Date", "supplier_name": "Vendor Name",
                 "customer_name": "Client", "description": "Item", "quantity": "Qty", "unit_price": "Rate",
                 "amount": "Line Total", "tax": "VAT", "total": "Grand Total", "currency": "CCY"}


def test_corrupted_and_empty_spreadsheets(tmp):
    bad = tmp / "bad.xlsx"
    synth.corrupted_xlsx(bad)
    with pytest.raises(DocumentProcessingError):
        parse_spreadsheet(bad, "xlsx")
    empty = tmp / "empty.csv"
    empty.write_text("\n\n  \n")
    with pytest.raises(DocumentProcessingError):
        parse_spreadsheet(empty, "csv")


def test_large_sheet_is_paged(tmp, rng, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "spreadsheet_rows_per_page", 10)
    specs = [synth.make_invoice(rng, n_items=5) for _ in range(6)]  # 30 rows
    p = tmp / "big.csv"
    synth.write_csv_register(specs, p)
    _, pages = parse_spreadsheet(p, "csv")
    assert len(pages) == 3
    assert all("Invoice Number" in pg.text for pg in pages)  # header repeated on each page
