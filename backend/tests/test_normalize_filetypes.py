from datetime import date
from decimal import Decimal

import pytest

from app.extraction.normalize import (
    detect_currency,
    normalize_invoice_number,
    normalize_name,
    parse_amount,
    parse_date,
)
from app.models import FileType
from app.pipeline.filetypes import UnsupportedFileError, detect_file_type
from evaluation import synth


@pytest.mark.parametrize("raw,expected", [
    ("1,234.56", "1234.56"), ("1.234,56", "1234.56"), ("$ 99", "99.00"), ("(120.00)", "-120.00"),
    ("€1.250,00", "1250.00"), ("1 250.75", "1250.75"), ("12,5", "12.50"), ("1,234", "1234.00"),
    (1234.5, "1234.50"), ("USD 3,000,000.10", "3000000.10"), ("abc", None), ("", None), (None, None),
    (float("nan"), None), ("Tk 45,600.00", "45600.00"), ("-15.20", "-15.20"),
])
def test_parse_amount(raw, expected):
    v = parse_amount(raw)
    assert (str(v) if v is not None else None) == expected


@pytest.mark.parametrize("raw,expected", [
    ("2024-03-15", date(2024, 3, 15)), ("March 5, 2024", date(2024, 3, 5)), ("15/03/2024", date(2024, 3, 15)),
    ("03/25/2024", date(2024, 3, 25)), ("05.04.2024", date(2024, 4, 5)), ("not a date", None), ("nan", None),
])
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


def test_currency_and_normalizers():
    assert detect_currency("Total: € 100") == "EUR"
    assert detect_currency("All amounts in GBP") == "GBP"
    assert detect_currency("Tk 500") == "BDT"
    assert detect_currency("no money here") is None
    assert normalize_invoice_number("INV-2024/0042") == normalize_invoice_number("inv 2024 0042") == "INV20240042"
    assert normalize_name("Acme Industrial Supplies Ltd.") == normalize_name("ACME Industrial Supplies Limited")


def test_detect_types(tmp, rng):
    pdf = tmp / "a.pdf"
    synth.render_pdf([synth.make_invoice(rng)], pdf)
    assert detect_file_type(pdf, "a.pdf").file_type == FileType.pdf
    png = tmp / "a.png"
    synth.invoice_image(synth.make_invoice(rng), rng, png, level="none")
    assert detect_file_type(png, "a.png").kind == "png"
    tif = tmp / "a.tiff"
    synth.multipage_tiff([synth.make_invoice(rng)], rng, tif)
    assert detect_file_type(tif, "a.tiff").kind == "tiff"
    xlsx = tmp / "a.xlsx"
    synth.write_xlsx_register({"S": [synth.make_invoice(rng)]}, xlsx)
    assert detect_file_type(xlsx, "a.xlsx").file_type == FileType.xlsx
    xls = tmp / "a.xls"
    synth.write_xls_register([synth.make_invoice(rng)], xls)
    assert detect_file_type(xls, "a.xls").file_type == FileType.xls
    csv = tmp / "a.csv"
    synth.write_csv_register([synth.make_invoice(rng)], csv)
    assert detect_file_type(csv, "a.csv").file_type == FileType.csv


def test_detect_rejects_bad_files(tmp, rng):
    pdf = tmp / "a.pdf"
    synth.render_pdf([synth.make_invoice(rng)], pdf)
    with pytest.raises(UnsupportedFileError, match="extension"):
        detect_file_type(pdf, "renamed.png")  # PDF content disguised as PNG
    with pytest.raises(UnsupportedFileError, match="Unsupported"):
        detect_file_type(pdf, "malware.exe")
    empty = tmp / "e.csv"
    empty.write_bytes(b"")
    with pytest.raises(UnsupportedFileError, match="empty"):
        detect_file_type(empty, "e.csv")
    bad = tmp / "bad.xlsx"
    synth.corrupted_xlsx(bad)
    with pytest.raises(UnsupportedFileError):
        detect_file_type(bad, "bad.xlsx")
    binary = tmp / "x.csv"
    binary.write_bytes(b"\x00\x01\x02" * 100)
    with pytest.raises(UnsupportedFileError):
        detect_file_type(binary, "x.csv")
