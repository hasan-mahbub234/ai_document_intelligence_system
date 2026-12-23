"""Synthetic invoice generator with ground-truth labels.

Used by the automated tests and to build the labeled evaluation dataset. Produces:
digital PDFs (3 layouts), multi-invoice PDFs, scanned PDFs (rasterised + noise/blur/skew),
photos/scans as PNG/JPG/TIFF (incl. multi-page TIFF and low-quality variants),
XLSX/XLS/CSV invoice registers, a form-style XLSX invoice and corrupted files.
"""

from __future__ import annotations

import io
import random
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from PIL import Image
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

SUPPLIERS = [
    ("Acme Industrial Supplies Ltd", "12 Harbour Road, Bristol BS1 4XE, UK"),
    ("Northwind Traders Inc", "500 Market Street, Seattle, WA 98101, USA"),
    ("Bengal Textiles Pvt Ltd", "House 22, Road 11, Gulshan-1, Dhaka 1212, Bangladesh"),
    ("Müller Maschinenbau GmbH", "Industriestraße 7, 70565 Stuttgart, Germany"),
    ("Sunrise Office Solutions LLC", "88 Park Avenue, New York, NY 10016, USA"),
    ("Pacific Coast Logistics Co", "17 Wharf St, Vancouver, BC V6B 1A1, Canada"),
    ("Greenleaf Organic Foods", "3 Orchard Lane, Cork T12 X8Y2, Ireland"),
    ("TechNova Components Ltd", "Unit 9, Science Park, Cambridge CB4 0WS, UK"),
    ("Delta Engineering Services", "Plot 45, Tejgaon I/A, Dhaka 1208, Bangladesh"),
    ("Blue Ocean Seafood Exports", "Port Road, Chattogram 4100, Bangladesh"),
]
CUSTOMERS = [
    "Globex Corporation", "Initech Systems Ltd", "Umbrella Retail Group", "Stark Manufacturing",
    "Wayne Enterprises", "Hooli Cloud Services", "Soylent Foods Inc", "Vandelay Industries",
    "Prime Mart Bangladesh Ltd", "Contoso Pharmaceuticals",
]
ITEMS = [
    ("Steel bolts M8 x 40 (box of 100)", 12.5), ("Industrial safety gloves", 8.75), ("A4 copy paper (ream)", 4.2),
    ("Laser printer toner cartridge", 89.0), ("Network switch 24-port", 245.0), ("Cotton fabric roll 50m", 310.0),
    ("Hydraulic pump service", 450.0), ("Freight charges - pallet", 120.0), ("Consulting hours", 95.0),
    ("LED panel light 60x60", 32.4), ("Organic coffee beans 1kg", 18.9), ("Frozen shrimp 10kg carton", 142.0),
    ("Software license (annual)", 1200.0), ("Ergonomic office chair", 189.99), ("Packaging boxes (bundle)", 23.5),
    ("CNC machining - part A12", 76.25), ("Cleaning supplies kit", 41.3), ("Diesel generator rental (day)", 260.0),
]
CURRENCY_INFO = {
    "USD": ("$", "us"), "GBP": ("£", "us"), "EUR": ("€", "eu"), "BDT": ("Tk", "us"), "CAD": ("CAD", "us"),
}


def _q(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), ROUND_HALF_UP)


@dataclass
class LineItem:
    description: str
    quantity: float
    unit_price: float
    amount: float


@dataclass
class InvoiceSpec:
    invoice_number: str | None
    invoice_date: date
    supplier_name: str
    supplier_address: str
    customer_name: str | None
    currency: str
    line_items: list[LineItem]
    tax_rate: float
    subtotal: float
    tax: float
    total: float
    kind: str = "invoice"  # invoice | receipt
    layout: str = "classic"  # classic | modern | receipt
    date_style: str = "iso"  # iso | us | eu | long
    print_currency_code: bool = True
    planted_errors: list[str] = field(default_factory=list)

    def label(self) -> dict:
        return {
            "invoice_number": self.invoice_number,
            "invoice_date": self.invoice_date.isoformat(),
            "supplier_name": self.supplier_name,
            "customer_name": self.customer_name,
            "subtotal": self.subtotal,
            "tax": self.tax,
            "total": self.total,
            "currency": self.currency,
            "line_items": [asdict(li) for li in self.line_items],
            "planted_errors": self.planted_errors,
        }


def make_invoice(rng: random.Random, *, n_items: int | None = None, currency: str | None = None,
                 layout: str | None = None, number: str | None = None, errors: list[str] | None = None,
                 supplier_idx: int | None = None) -> InvoiceSpec:
    sup = SUPPLIERS[supplier_idx if supplier_idx is not None else rng.randrange(len(SUPPLIERS))]
    currency = currency or rng.choice(list(CURRENCY_INFO))
    layout = layout or rng.choice(["classic", "modern", "receipt"])
    n_items = n_items or rng.randint(1, 7)
    items = []
    for desc, price in rng.sample(ITEMS, n_items):
        qty = rng.choice([1, 1, 2, 3, 4, 5, 10, 12, 25])
        up = float(_q(price * rng.uniform(0.8, 1.3)))
        items.append(LineItem(desc, qty, up, float(_q(qty * up))))
    subtotal = float(sum(_q(li.amount) for li in items))
    tax_rate = rng.choice([0.05, 0.075, 0.1, 0.15, 0.2])
    tax = float(_q(subtotal * tax_rate))
    total = float(_q(subtotal) + _q(tax))
    d = date(2024, 1, 1) + timedelta(days=rng.randint(0, 690))
    spec = InvoiceSpec(
        invoice_number=number or f"{rng.choice(['INV', 'IN', 'BILL', 'SI'])}-{rng.randint(2024, 2025)}-{rng.randint(1000, 99999)}",
        invoice_date=d, supplier_name=sup[0], supplier_address=sup[1],
        customer_name=rng.choice(CUSTOMERS) if layout != "receipt" else None,
        currency=currency, line_items=items, tax_rate=tax_rate, subtotal=subtotal, tax=tax, total=total,
        kind="receipt" if layout == "receipt" else "invoice", layout=layout,
        date_style=rng.choice(["iso", "long", "eu"]) if currency in ("EUR", "GBP", "BDT") else rng.choice(["iso", "long", "us"]),
        planted_errors=list(errors or []),
    )
    for e in spec.planted_errors:
        if e == "total_mismatch":
            spec.total = float(_q(spec.total + rng.choice([10, 25, 100, 0.5])))
        elif e == "line_items_mismatch":
            spec.subtotal = float(_q(spec.subtotal + rng.choice([15, 40])))
            spec.total = float(_q(spec.subtotal) + _q(spec.tax))
        elif e == "missing_invoice_number":
            spec.invoice_number = None
    return spec


# ------------------------------------------------------------------ formatting
def fmt_money(v: float, spec: InvoiceSpec, symbol: bool = True) -> str:
    sym, style = CURRENCY_INFO[spec.currency]
    s = f"{v:,.2f}"
    if style == "eu":
        s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    if not symbol:
        return s
    return f"{sym} {s}" if len(sym) > 1 else f"{sym}{s}"


def fmt_date(spec: InvoiceSpec) -> str:
    d = spec.invoice_date
    return {
        "iso": d.isoformat(),
        "us": d.strftime("%m/%d/%Y"),
        "eu": d.strftime("%d.%m.%Y") if spec.currency == "EUR" else d.strftime("%d/%m/%Y"),
        "long": d.strftime("%B %d, %Y"),
    }[spec.date_style]


# ------------------------------------------------------------------ PDF rendering
def _draw_invoice(c: canvas.Canvas, spec: InvoiceSpec) -> None:
    W, H = A4
    y = H - 25 * mm
    m = 20 * mm
    if spec.layout == "classic":
        c.setFont("Helvetica-Bold", 20)
        c.drawString(m, y, "INVOICE")
        c.setFont("Helvetica-Bold", 11)
        c.drawRightString(W - m, y, spec.supplier_name)
        c.setFont("Helvetica", 9)
        c.drawRightString(W - m, y - 13, spec.supplier_address)
        y -= 40
        c.setFont("Helvetica", 10)
        if spec.invoice_number:
            c.drawString(m, y, f"Invoice No: {spec.invoice_number}")
        c.drawString(m, y - 14, f"Invoice Date: {fmt_date(spec)}")
        c.drawString(m, y - 28, f"Due Date: {(spec.invoice_date + timedelta(days=30)).isoformat()}")
        if spec.customer_name:
            c.setFont("Helvetica-Bold", 10)
            c.drawString(W / 2 + 10, y, "Bill To:")
            c.setFont("Helvetica", 10)
            c.drawString(W / 2 + 10, y - 14, spec.customer_name)
        y -= 60
        cols = [("Description", m), ("Qty", m + 95 * mm), ("Unit Price", m + 115 * mm), ("Amount", W - m)]
    elif spec.layout == "modern":
        c.setFillColor(colors.HexColor("#1f3a5f"))
        c.rect(0, H - 40 * mm, W, 40 * mm, fill=1, stroke=0)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 18)
        c.drawString(m, H - 20 * mm, spec.supplier_name)
        c.setFont("Helvetica", 9)
        c.drawString(m, H - 27 * mm, spec.supplier_address)
        c.setFont("Helvetica-Bold", 14)
        c.drawRightString(W - m, H - 20 * mm, "TAX INVOICE")
        c.setFillColor(colors.black)
        y = H - 55 * mm
        c.setFont("Helvetica", 10)
        if spec.invoice_number:
            c.drawString(m, y, f"Invoice # {spec.invoice_number}")
        c.drawString(m, y - 14, f"Issue Date: {fmt_date(spec)}")
        if spec.customer_name:
            c.drawString(W / 2 + 10, y, f"Customer: {spec.customer_name}")
        y -= 45
        cols = [("Item", m), ("Qty", m + 95 * mm), ("Rate", m + 115 * mm), ("Line Total", W - m)]
    else:  # receipt
        c.setFont("Helvetica-Bold", 16)
        c.drawCentredString(W / 2, y, spec.supplier_name)
        c.setFont("Helvetica", 9)
        c.drawCentredString(W / 2, y - 13, spec.supplier_address)
        c.setFont("Helvetica-Bold", 13)
        c.drawCentredString(W / 2, y - 35, "SALES RECEIPT")
        y -= 60
        c.setFont("Helvetica", 10)
        if spec.invoice_number:
            c.drawString(m + 20 * mm, y, f"Receipt No: {spec.invoice_number}")
        c.drawString(m + 20 * mm, y - 14, f"Date: {fmt_date(spec)}")
        y -= 40
        cols = [("Item", m + 20 * mm), ("Qty", m + 100 * mm), ("Price", m + 118 * mm), ("Amount", W - m - 20 * mm)]

    c.setFont("Helvetica-Bold", 10)
    for i, (title, x) in enumerate(cols):
        (c.drawRightString if i == 3 else c.drawString)(x, y, title)
    c.line(cols[0][1], y - 4, cols[3][1], y - 4)
    y -= 18
    c.setFont("Helvetica", 10)
    for li in spec.line_items:
        c.drawString(cols[0][1], y, li.description[:48])
        c.drawString(cols[1][1], y, f"{li.quantity:g}")
        c.drawString(cols[2][1], y, fmt_money(li.unit_price, spec, symbol=False))
        c.drawRightString(cols[3][1], y, fmt_money(li.amount, spec, symbol=False))
        y -= 15
    c.line(cols[0][1], y + 6, cols[3][1], y + 6)
    y -= 12
    labels = {
        "classic": ("Subtotal", f"Tax ({spec.tax_rate:.1%})", "Total"),
        "modern": ("Net Amount", f"VAT {spec.tax_rate * 100:g}%", "Amount Due"),
        "receipt": ("Subtotal", "Sales Tax", "TOTAL"),
    }[spec.layout]
    xl = cols[2][1] - 15 * mm
    for lab, val, bold in ((labels[0], spec.subtotal, False), (labels[1], spec.tax, False), (labels[2], spec.total, True)):
        c.setFont("Helvetica-Bold" if bold else "Helvetica", 11 if bold else 10)
        c.drawString(xl, y, lab)
        c.drawRightString(cols[3][1], y, fmt_money(val, spec))
        y -= 16
    c.setFont("Helvetica", 9)
    c.drawString(cols[0][1], y - 10, f"All amounts in {spec.currency}." if spec.print_currency_code else "")
    c.drawString(cols[0][1], y - 24, "Payment terms: 30 days. Thank you for your business!")


def render_pdf(specs: list[InvoiceSpec], path: Path | None = None, extra_pages: dict[int, str] | None = None) -> bytes:
    """Render invoices into one PDF. extra_pages: {index_after_invoice: text} continuation pages."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle("Invoices")
    for i, spec in enumerate(specs):
        _draw_invoice(c, spec)
        c.showPage()
        if extra_pages and i in extra_pages:
            c.setFont("Helvetica", 10)
            yy = A4[1] - 30 * mm
            for line in extra_pages[i].splitlines():
                c.drawString(20 * mm, yy, line)
                yy -= 14
            c.showPage()
    c.save()
    data = buf.getvalue()
    if path:
        path.write_bytes(data)
    return data


# ------------------------------------------------------------------ scans / images
def degrade(rgb: np.ndarray, rng: random.Random, level: str = "medium") -> np.ndarray:
    """Simulate a scanner/phone capture: skew, blur, noise, uneven lighting, JPEG artifacts."""
    img = rgb.copy()
    h, w = img.shape[:2]
    p = {"light": (0.8, 0, 6), "medium": (1.8, 1, 12), "heavy": (3.0, 2, 22)}[level]
    angle = rng.uniform(-p[0], p[0])
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    img = cv2.warpAffine(img, M, (w, h), borderValue=(250, 250, 250))
    if p[1]:
        k = 2 * p[1] + 1
        img = cv2.GaussianBlur(img, (k, k), 0)
    noise = np.random.default_rng(rng.randint(0, 10_000)).normal(0, p[2], img.shape)
    img = np.clip(img.astype(np.float32) + noise, 0, 255)
    grad = np.linspace(1.0, rng.uniform(0.75, 0.95), w, dtype=np.float32)[None, :, None]
    img = np.clip(img * grad, 0, 255).astype(np.uint8)
    ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, {"light": 85, "medium": 60, "heavy": 35}[level]])
    return cv2.imdecode(enc, cv2.IMREAD_COLOR)


def pdf_to_images(pdf_bytes: bytes, dpi: int = 150) -> list[np.ndarray]:
    out = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for page in doc:
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
            out.append(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).copy())
    return out


def images_to_pdf(images: list[np.ndarray], path: Path | None = None) -> bytes:
    doc = pymupdf.open()
    for img in images:
        ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        page = doc.new_page(width=A4[0], height=A4[1])
        page.insert_image(page.rect, stream=enc.tobytes())
    data = doc.tobytes()
    doc.close()
    if path:
        path.write_bytes(data)
    return data


def scanned_pdf(specs: list[InvoiceSpec], rng: random.Random, level: str = "medium", path: Path | None = None) -> bytes:
    pages = [degrade(img, rng, level) for img in pdf_to_images(render_pdf(specs), dpi=150)]
    return images_to_pdf(pages, path)


def invoice_image(spec: InvoiceSpec, rng: random.Random, path: Path, level: str = "light", dpi: int = 150,
                  scale: float = 1.0) -> None:
    img = pdf_to_images(render_pdf([spec]), dpi=dpi)[0]
    img = degrade(img, rng, level) if level != "none" else img
    if scale != 1.0:
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    Image.fromarray(img).save(path, **({"quality": 70} if path.suffix.lower() in (".jpg", ".jpeg") else {}))


def multipage_tiff(specs: list[InvoiceSpec], rng: random.Random, path: Path) -> None:
    frames = [Image.fromarray(degrade(img, rng, "light")) for img in pdf_to_images(render_pdf(specs), dpi=150)]
    frames[0].save(path, save_all=True, append_images=frames[1:], compression="tiff_deflate")


# ------------------------------------------------------------------ spreadsheets
def register_rows(specs: list[InvoiceSpec], line_level: bool = True) -> list[dict]:
    rows = []
    for s in specs:
        if line_level:
            for li in s.line_items:
                rows.append({
                    "Invoice Number": s.invoice_number, "Invoice Date": s.invoice_date.isoformat(),
                    "Supplier": s.supplier_name, "Customer": s.customer_name, "Description": li.description,
                    "Qty": li.quantity, "Unit Price": li.unit_price, "Amount": li.amount,
                    "Subtotal": s.subtotal, "Tax": s.tax, "Total": s.total, "Currency": s.currency,
                })
        else:
            rows.append({
                "Invoice No": s.invoice_number, "Date": s.invoice_date.isoformat(), "Vendor": s.supplier_name,
                "Client": s.customer_name, "Net Total": s.subtotal, "VAT": s.tax, "Grand Total": s.total,
                "Currency": s.currency,
            })
    return rows


def write_xlsx_register(sheets: dict[str, list[InvoiceSpec]], path: Path, line_level: bool = True,
                        title_rows: bool = True) -> None:
    import pandas as pd

    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        for name, specs in sheets.items():
            df = pd.DataFrame(register_rows(specs, line_level))
            start = 2 if title_rows else 0
            df.to_excel(xw, sheet_name=name, index=False, startrow=start)
            if title_rows:
                ws = xw.sheets[name]
                ws.cell(row=1, column=1, value=f"Accounts payable export — {name}")


def write_xls_register(specs: list[InvoiceSpec], path: Path) -> None:
    import xlwt

    wb = xlwt.Workbook()
    ws = wb.add_sheet("Register")
    rows = register_rows(specs, line_level=False)
    for j, k in enumerate(rows[0]):
        ws.write(0, j, k)
    for i, r in enumerate(rows, start=1):
        for j, v in enumerate(r.values()):
            ws.write(i, j, v)
    wb.save(str(path))


def write_csv_register(specs: list[InvoiceSpec], path: Path, eu: bool = False, encoding: str = "utf-8") -> None:
    import csv

    rows = register_rows(specs, line_level=True)
    sep = ";" if eu else ","
    with open(path, "w", newline="", encoding=encoding) as fh:
        w = csv.writer(fh, delimiter=sep)
        w.writerow(rows[0].keys())
        for r in rows:
            vals = []
            for v in r.values():
                if isinstance(v, float) and eu:
                    vals.append(f"{v:.2f}".replace(".", ","))
                else:
                    vals.append(v)
            w.writerow(vals)


def write_form_xlsx(spec: InvoiceSpec, path: Path) -> None:
    """An invoice laid out as a form in cells (no tabular register) → needs the LLM."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Invoice"
    ws["A1"] = spec.supplier_name
    ws["A2"] = spec.supplier_address
    ws["E1"] = "INVOICE"
    ws["D3"], ws["E3"] = "Invoice No:", spec.invoice_number
    ws["D4"], ws["E4"] = "Date:", spec.invoice_date.isoformat()
    ws["A4"], ws["B4"] = "Bill To:", spec.customer_name
    ws.append([])
    ws.append(["Description", "Qty", "Unit Price", "Amount"])
    for li in spec.line_items:
        ws.append([li.description, li.quantity, li.unit_price, li.amount])
    ws.append([])
    ws.append([None, None, "Subtotal", spec.subtotal])
    ws.append([None, None, f"Tax {spec.tax_rate:.0%}", spec.tax])
    ws.append([None, None, f"Total ({spec.currency})", spec.total])
    wb.save(path)


# ------------------------------------------------------------------ corrupted files
def corrupted_pdf(path: Path, rng: random.Random) -> None:
    data = render_pdf([make_invoice(rng)])
    path.write_bytes(data[: len(data) // 3])  # truncated: header ok, body/xref gone


def garbage_pdf(path: Path) -> None:
    path.write_bytes(b"%PDF-1.7\n" + bytes(random.Random(1).getrandbits(8) for _ in range(4000)))


def corrupted_image(path: Path, rng: random.Random) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), "white").save(buf, format="PNG")
    data = buf.getvalue()
    path.write_bytes(data[:60] + bytes(rng.getrandbits(8) for _ in range(500)))


def corrupted_xlsx(path: Path) -> None:
    path.write_bytes(b"PK\x03\x04" + b"\x00" * 200 + b"xl/not-really-a-workbook")
