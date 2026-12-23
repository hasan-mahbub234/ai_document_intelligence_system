import openai
import pytest

from app.core.config import settings
from app.extraction import llm
from app.extraction.grounding import apply_grounding
from app.extraction.heuristic import heuristic_extract
from app.extraction.schemas import (
    ExtractedInvoice,
    LLMExtraction,
    LLMFieldConfidence,
    LLMInvoice,
    LLMLineItem,
)
from app.extraction.segmentation import Segment, detect_invoice_number, segment_pages, truncate_for_llm
from app.pipeline import pdf as pdf_pipeline
from app.pipeline.types import PageText
from evaluation import synth


def _conf(v=0.95):
    return LLMFieldConfidence(invoice_number=v, invoice_date=v, supplier_name=v, customer_name=v, subtotal=v,
                              tax=v, total=v, currency=v, line_items=v)


SAMPLE = """INVOICE                         Acme Industrial Supplies Ltd
Invoice No: INV-2024-0042
Invoice Date: 2024-03-15                Bill To: Globex Corporation
Description         Qty   Unit Price   Amount
Steel bolts         10    12.50        125.00
Safety gloves        5     8.75         43.75
Subtotal                               168.75
Tax (10.0%)                             16.88
Total                               $185.63
All amounts in USD."""


# ------------------------------------------------------------------ segmentation
def test_detect_invoice_number():
    assert detect_invoice_number("Invoice No: INV-2024-0042") == "INV-2024-0042"
    assert detect_invoice_number("TAX INVOICE\nInvoice # SI-2025-1234") == "SI-2025-1234"
    assert detect_invoice_number("Receipt No: 778812") == "778812"
    assert detect_invoice_number("Invoice Date: 2024") is None


def test_segmentation_splits_multi_invoice_pdf(tmp, rng):
    specs = [synth.make_invoice(rng, layout=lay) for lay in ("classic", "modern", "classic", "receipt")]
    p = tmp / "batch.pdf"
    # invoice #2 has a continuation page (terms) without its own invoice number
    synth.render_pdf(specs, p, extra_pages={1: "Terms and conditions\nGoods remain property of the seller."})
    pages, _ = pdf_pipeline.extract_digital_text(p)
    assert len(pages) == 5
    segs = segment_pages(pages)
    assert [(s.page_start, s.page_end) for s in segs] == [(1, 1), (2, 3), (4, 4), (5, 5)]
    assert [s.invoice_number for s in segs] == [s.invoice_number for s in specs]


def test_segmentation_skips_blank_pages_and_caps_length(monkeypatch):
    monkeypatch.setattr(settings, "max_pages_per_invoice_segment", 3)
    pages = [PageText(i, "continued text" if i % 2 else "", "digital") for i in range(1, 11)]
    segs = segment_pages(pages)
    assert sum(len(s.pages) for s in segs) == 5
    assert all(len(s.pages) <= 3 for s in segs)


def test_truncation_keeps_head_and_tail():
    text = "HEAD " + "x" * 50_000 + " TOTAL 99.00"
    out, truncated = truncate_for_llm(text, 1000)
    assert truncated and out.startswith("HEAD") and out.endswith("TOTAL 99.00") and len(out) < 1100


# ------------------------------------------------------------------ LLM extraction (OpenAI mocked)
def test_llm_extraction_maps_structured_output(monkeypatch):
    out = LLMExtraction(invoices=[LLMInvoice(
        document_kind="invoice", invoice_number="INV-2024-0042", invoice_date="2024-03-15",
        supplier_name="Acme Industrial Supplies Ltd", customer_name="Globex Corporation",
        subtotal=168.75, tax=16.88, total=185.63, currency="usd",
        line_items=[LLMLineItem(description="Steel bolts", quantity=10, unit_price=12.5, amount=125.0),
                    LLMLineItem(description="Safety gloves", quantity=5, unit_price=8.75, amount=43.75)],
        confidence=_conf(), uncertain_fields=[], evidence="Invoice No: INV-2024-0042 ... Total $185.63")],
        notes=None)
    sent = []
    monkeypatch.setattr(llm, "_call_llm", lambda content: (sent.append(content), (out, {"total_tokens": 10}))[1])
    seg = Segment(pages=[PageText(1, SAMPLE, "digital")])
    [rec] = llm.extract_segment(seg, "sample.pdf")
    assert rec.invoice_number == "INV-2024-0042" and rec.total == 185.63 and rec.currency == "USD"
    assert rec.invoice_date == "2024-03-15" and len(rec.line_items) == 2
    assert rec.method == "llm" and rec.raw["ungrounded_fields"] == []
    assert "sample.pdf" in sent[0] and "Acme Industrial" in sent[0]


def test_llm_hallucinated_values_are_flagged(monkeypatch):
    out = LLMExtraction(invoices=[LLMInvoice(
        document_kind="invoice", invoice_number="INV-9999", invoice_date="2024-03-15",
        supplier_name="Totally Made Up Corp", customer_name=None, subtotal=168.75, tax=16.88, total=999.99,
        currency="USD", line_items=[], confidence=_conf(0.99), uncertain_fields=[], evidence=None)], notes=None)
    monkeypatch.setattr(llm, "_call_llm", lambda content: (out, {}))
    [rec] = llm.extract_segment(Segment(pages=[PageText(1, SAMPLE, "digital")]), "s.pdf")
    assert set(rec.raw["ungrounded_fields"]) == {"invoice_number", "supplier_name", "total"}
    assert rec.field_confidence["total"] <= 0.4
    assert "total" in rec.uncertain_fields


def test_ocr_confidence_caps_field_confidence(monkeypatch):
    out = LLMExtraction(invoices=[LLMInvoice(
        document_kind="invoice", invoice_number="INV-2024-0042", invoice_date=None, supplier_name=None,
        customer_name=None, subtotal=None, tax=None, total=185.63, currency=None, line_items=[],
        confidence=_conf(0.99), uncertain_fields=[], evidence=None)], notes=None)
    monkeypatch.setattr(llm, "_call_llm", lambda content: (out, {}))
    [rec] = llm.extract_segment(Segment(pages=[PageText(1, SAMPLE, "ocr", ocr_confidence=0.6)]), "s.png")
    assert rec.field_confidence["total"] == pytest.approx(0.65)


def test_llm_failure_falls_back_to_heuristic(monkeypatch):
    def boom(_):
        raise openai.APIConnectionError(request=None)

    monkeypatch.setattr(llm._call_llm, "retry", llm._call_llm.retry.copy(stop=lambda rs: True))
    monkeypatch.setattr(llm, "_call_llm", boom)
    recs = llm.extract_segments([Segment(pages=[PageText(1, SAMPLE, "digital")])], "s.pdf")
    assert len(recs) == 1 and recs[0].method == "heuristic"
    assert recs[0].invoice_number == "INV-2024-0042" and recs[0].total == 185.63
    assert "llm_error" in recs[0].raw


def test_no_invoice_returns_empty(monkeypatch):
    monkeypatch.setattr(llm, "_call_llm", lambda c: (LLMExtraction(invoices=[], notes="a menu"), {}))
    assert llm.extract_segment(Segment(pages=[PageText(1, "Lunch menu", "digital")]), "m.pdf") == []


# ------------------------------------------------------------------ heuristic + grounding
def test_heuristic_extractor_reads_labelled_fields():
    [rec] = heuristic_extract(Segment(pages=[PageText(1, SAMPLE, "digital")]))
    assert rec.invoice_number == "INV-2024-0042"
    assert rec.invoice_date == "2024-03-15"
    assert (rec.subtotal, rec.tax, rec.total) == (168.75, 16.88, 185.63)
    assert rec.currency == "USD"
    assert rec.customer_name.startswith("Globex")
    assert all(c <= 0.55 or c == 1.0 for c in rec.field_confidence.values())


def test_grounding_accepts_reformatted_amounts():
    rec = ExtractedInvoice(invoice_number="SI-2025-77", total=12345.6, supplier_name="Müller Maschinenbau")
    ungrounded = apply_grounding(rec, "Rechnung SI-2025-77\nMüller Maschinenbau GmbH\nGesamt: 12.345,60 €")
    assert ungrounded == []
