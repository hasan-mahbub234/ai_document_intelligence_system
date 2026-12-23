"""OCR tests — run the real PaddleOCR engine (marker: ocr)."""

import cv2
import numpy as np
import pytest

from app.extraction.normalize import normalize_invoice_number
from app.pipeline import image as image_pipeline
from app.pipeline import pdf as pdf_pipeline
from app.pipeline.ocr import _reconstruct_lines, ocr_image
from app.pipeline.preprocess import assess_quality, deskew, enhance_for_ocr, estimate_skew
from app.pipeline.types import DocumentProcessingError
from evaluation import synth

pytestmark = pytest.mark.ocr


def _contains_number(text: str, number: str) -> bool:
    return normalize_invoice_number(number) in normalize_invoice_number(text.replace("\n", " "))


def test_line_reconstruction_orders_boxes_into_rows():
    polys = [np.array([[300, 10], [400, 10], [400, 30], [300, 30]]),   # right column, row 1
             np.array([[10, 12], [120, 12], [120, 32], [10, 32]]),     # left column, row 1
             np.array([[10, 60], [90, 60], [90, 80], [10, 80]])]       # row 2
    text, conf, n = _reconstruct_lines(polys, ["Total:", "Invoice", "Date"], [0.9, 0.99, 0.95])
    assert text.splitlines() == ["Invoice    Total:", "Date"]
    assert n == 2 and 0.9 < conf < 1


def test_quality_and_deskew(rng):
    img = synth.pdf_to_images(synth.render_pdf([synth.make_invoice(rng)]), dpi=100)[0]
    h, w = img.shape[:2]
    rot = cv2.warpAffine(img, cv2.getRotationMatrix2D((w / 2, h / 2), 4, 1.0), (w, h), borderValue=(255, 255, 255))
    angle = estimate_skew(cv2.cvtColor(rot, cv2.COLOR_RGB2GRAY))
    assert 2.5 < abs(angle) < 5.5
    straight = deskew(rot, angle)
    assert abs(estimate_skew(cv2.cvtColor(straight, cv2.COLOR_RGB2GRAY))) < 1.5
    blurry = cv2.GaussianBlur(img, (9, 9), 0)
    q = assess_quality(blurry)
    assert q["is_blurry"]
    _, prep = enhance_for_ocr(blurry, q)
    assert "denoise+sharpen" in prep["steps"]


def test_ocr_clean_image(rng):
    spec = synth.make_invoice(rng, layout="classic", currency="USD")
    img = synth.pdf_to_images(synth.render_pdf([spec]), dpi=150)[0]
    res = ocr_image(img)
    assert res.confidence > 0.9
    assert _contains_number(res.text, spec.invoice_number)
    assert f"{spec.total:,.2f}" in res.text
    assert spec.supplier_name.split()[0] in res.text


def test_ocr_poor_quality_scan(rng):
    spec = synth.make_invoice(rng, layout="modern", currency="GBP")
    img = synth.pdf_to_images(synth.render_pdf([spec]), dpi=110)[0]
    bad = synth.degrade(img, rng, "heavy")
    res = ocr_image(bad)
    assert res.text.strip()
    assert res.quality["sharpness"] >= 0 and "preprocessing" in res.quality
    assert _contains_number(res.text, spec.invoice_number)


def test_scanned_pdf_ocr_pages(tmp, rng):
    specs = [synth.make_invoice(rng, layout="classic") for _ in range(2)]
    p = tmp / "scan.pdf"
    synth.scanned_pdf(specs, rng, level="light", path=p)
    _, needed = pdf_pipeline.extract_digital_text(p)
    pages = pdf_pipeline.ocr_pages(p, needed)
    assert [pg.method for pg in pages] == ["ocr", "ocr"]
    for pg, spec in zip(pages, specs):
        assert _contains_number(pg.text, spec.invoice_number)
        assert pg.ocr_confidence > 0.8


def test_multipage_tiff_and_jpg(tmp, rng):
    specs = [synth.make_invoice(rng) for _ in range(2)]
    tif = tmp / "batch.tiff"
    synth.multipage_tiff(specs, rng, tif)
    pages = image_pipeline.ocr_image_file(tif)
    assert len(pages) == 2 and all(p.method == "ocr" for p in pages)
    jpg = tmp / "photo.jpg"
    synth.invoice_image(specs[0], rng, jpg, level="medium")
    [page] = image_pipeline.ocr_image_file(jpg)
    assert _contains_number(page.text, specs[0].invoice_number)


def test_corrupted_image_raises(tmp, rng):
    p = tmp / "broken.png"
    synth.corrupted_image(p, rng)
    with pytest.raises(DocumentProcessingError):
        image_pipeline.ocr_image_file(p)
