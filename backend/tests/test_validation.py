import uuid
from datetime import date, timedelta
from decimal import Decimal

from app.db.session import sync_session
from app.extraction.normalize import normalize_invoice_number, normalize_name
from app.models import Document, DocumentStatus, FileType, Invoice, Severity, User
from app.services.cross_verify import cross_verify
from app.services.validation import validate_and_store, validate_fields


def inv(**kw) -> Invoice:
    base = dict(
        id=uuid.uuid4(), document_kind="invoice", invoice_number="INV-1", invoice_date=date(2024, 5, 1),
        supplier_name="Acme Ltd", customer_name="Globex", subtotal=Decimal("100.00"), tax=Decimal("10.00"),
        total=Decimal("110.00"), currency="USD",
        line_items=[{"description": "A", "quantity": 2, "unit_price": 25.0, "amount": 50.0},
                    {"description": "B", "quantity": 1, "unit_price": 50.0, "amount": 50.0}],
        field_confidence={"total": 0.99}, raw_extraction={}, invoice_number_norm="INV1", supplier_name_norm="acme",
        extraction_method="llm",
    )
    base.update(kw)
    return Invoice(**base)


def codes(issues, severity=None):
    return sorted({i.code for i in issues if severity is None or i.severity == severity})


def test_clean_invoice_has_no_review_issues():
    issues = validate_fields(inv())
    assert [i for i in issues if i.severity != Severity.info] == []


def test_missing_required_fields():
    issues = validate_fields(inv(invoice_number=None, total=None, supplier_name=None))
    missing = {i.field for i in issues if i.code == "MISSING_FIELD" and i.severity == Severity.error}
    assert missing == {"invoice_number", "total", "supplier_name"}


def test_receipt_without_number_is_only_a_warning():
    issues = validate_fields(inv(document_kind="receipt", invoice_number=None, customer_name=None))
    by_field = {i.field: i.severity for i in issues if i.code == "MISSING_FIELD"}
    assert by_field["invoice_number"] == Severity.warning
    assert by_field["customer_name"] == Severity.info


def test_total_mismatch():
    issues = validate_fields(inv(total=Decimal("125.00")))
    assert "TOTAL_MISMATCH" in codes(issues, Severity.error)
    detail = next(i for i in issues if i.code == "TOTAL_MISMATCH").details
    assert detail["difference"] == "15.00"  # exact decimal string, never a binary float


def test_discount_shipping_and_other_charges_reconcile():
    ok = inv(discount=Decimal("20.00"), shipping=Decimal("7.50"), other_charges=Decimal("2.50"),
             total=Decimal("100.00"))  # 100 + 10 + 7.50 + 2.50 − 20
    assert "TOTAL_MISMATCH" not in codes(validate_fields(ok))
    bad = inv(discount=Decimal("20.00"), shipping=Decimal("7.50"), total=Decimal("110.00"))
    issue = next(i for i in validate_fields(bad) if i.code == "TOTAL_MISMATCH")
    assert issue.severity == Severity.error
    assert "discount" in issue.message and "shipping" in issue.message
    assert issue.details["expected_total"] == "97.50"


def test_negative_printed_discount_is_still_subtracted():
    assert "TOTAL_MISMATCH" not in codes(validate_fields(inv(discount=Decimal("-10.00"), total=Decimal("100.00"))))


def test_tax_inclusive_invoice_is_info_not_error():
    # Subtotal (incl. VAT) 115 / of which VAT 15 / Total 115
    items = [{"description": "A", "quantity": 1, "unit_price": 115.0, "amount": 115.0}]
    issues = validate_fields(inv(subtotal=Decimal("115.00"), tax=Decimal("15.00"), total=Decimal("115.00"),
                                 line_items=items))
    assert "TOTAL_MISMATCH" not in codes(issues)
    assert "TAX_INCLUSIVE" in codes(issues, Severity.info)
    assert "TAX_RATE_UNUSUAL" not in codes(issues)


def test_discount_already_netted_into_subtotal_is_info():
    items = [{"description": "A", "quantity": 1, "unit_price": 100.0, "amount": 100.0}]
    issues = validate_fields(inv(subtotal=Decimal("90.00"), discount=Decimal("10.00"), tax=Decimal("9.00"),
                                 total=Decimal("99.00"), line_items=items))
    assert "TOTAL_MISMATCH" not in codes(issues)
    assert "LINE_ITEMS_SUBTOTAL_MISMATCH" not in codes(issues)
    assert "DISCOUNT_IN_SUBTOTAL" in codes(issues, Severity.info)


def test_money_quantizes_half_up_without_float_error():
    from app.extraction.normalize import money
    assert money(0.1) == Decimal("0.10")
    assert money(2.675) == Decimal("2.68")  # float(2.675) is 2.67499…; str() keeps the printed value
    assert money("1.005") == Decimal("1.01")
    assert money(float("nan")) is None and money(None) is None


def test_rounding_within_tolerance_is_accepted():
    assert "TOTAL_MISMATCH" not in codes(validate_fields(inv(total=Decimal("110.01"))))


def test_line_items_vs_subtotal_and_line_math():
    items = [{"description": "A", "quantity": 2, "unit_price": 25.0, "amount": 60.0},
             {"description": "B", "quantity": 1, "unit_price": 50.0, "amount": 50.0}]
    issues = validate_fields(inv(line_items=items))
    assert {"LINE_ITEM_MATH", "LINE_ITEMS_SUBTOTAL_MISMATCH"} <= set(codes(issues, Severity.error))


def test_line_items_vs_total_when_no_subtotal():
    issues = validate_fields(inv(subtotal=None, tax=None, total=Decimal("90.00")))
    assert "LINE_ITEMS_SUBTOTAL_MISMATCH" in codes(issues)
    # sum of lines + tax == total is a valid reconciliation
    assert "LINE_ITEMS_SUBTOTAL_MISMATCH" not in codes(validate_fields(inv(subtotal=None)))


def test_numeric_date_currency_rules():
    issues = validate_fields(inv(subtotal=Decimal("-5"), total=Decimal("-5"), tax=None, line_items=[],
                                 invoice_date=date.today() + timedelta(days=30), currency="XYZ"))
    c = codes(issues, Severity.error)
    assert {"INVALID_NUMBER", "INVALID_DATE", "INVALID_CURRENCY"} <= set(c)
    # credit notes may be negative
    cn = validate_fields(inv(document_kind="credit_note", subtotal=Decimal("-100"), tax=Decimal("-10"),
                             total=Decimal("-110"), line_items=[]))
    assert "INVALID_NUMBER" not in codes(cn)


def test_unusual_tax_rate():
    issues = validate_fields(inv(tax=Decimal("80.00"), total=Decimal("180.00")))
    assert "TAX_RATE_UNUSUAL" in codes(issues, Severity.warning)


def test_low_confidence_and_ungrounded():
    issues = validate_fields(inv(field_confidence={"supplier_name": 0.4, "total": 0.99},
                                 raw_extraction={"ungrounded_fields": ["total"]}))
    assert codes(issues, Severity.warning) == ["LOW_CONFIDENCE", "UNGROUNDED_VALUE"]


def _persist_invoice(s, owner, **kw):
    doc = Document(owner_id=owner.id, original_filename=f"{uuid.uuid4().hex}.pdf", stored_path="/tmp/x",
                   file_type=FileType.pdf, mime_type="application/pdf", size_bytes=1, sha256="0" * 64,
                   status=DocumentStatus.completed)
    s.add(doc)
    s.flush()
    i = inv(document_id=doc.id, owner_id=owner.id, **kw)
    i.invoice_number_norm = normalize_invoice_number(i.invoice_number)
    i.supplier_name_norm = normalize_name(i.supplier_name)
    s.add(i)
    s.flush()
    return i


def test_duplicate_detection_against_database():
    with sync_session() as s:
        owner = User(email="d@x.com", hashed_password="x")
        other = User(email="o@x.com", hashed_password="x")
        s.add_all([owner, other])
        s.flush()
        first = _persist_invoice(s, owner, invoice_number="INV-77")
        assert "DUPLICATE_INVOICE" not in codes(validate_and_store(s, first))
        dup = _persist_invoice(s, owner, invoice_number="inv 77")  # same number, different formatting
        issues = validate_and_store(s, dup)
        assert "DUPLICATE_INVOICE" in codes(issues)
        assert dup.needs_review
        near = _persist_invoice(s, owner, invoice_number="INV-78")  # same supplier/date/total
        assert "POSSIBLE_DUPLICATE" in codes(validate_and_store(s, near))
        # another user's identical invoice is not a duplicate (tenant isolation)
        theirs = _persist_invoice(s, other, invoice_number="INV-77")
        assert "DUPLICATE_INVOICE" not in codes(validate_and_store(s, theirs))


# ------------------------------------------------------------------ cross verification
def test_cross_verify_pdf_vs_excel():
    a = [inv(invoice_number="INV-1", invoice_number_norm="INV1"),
         inv(invoice_number="INV-2", invoice_number_norm="INV2", total=Decimal("200.00")),
         inv(invoice_number="INV-3", invoice_number_norm="INV3")]
    b = [inv(invoice_number="inv 1", invoice_number_norm="INV1", supplier_name="ACME Limited"),
         inv(invoice_number="INV-2", invoice_number_norm="INV2", total=Decimal("210.00")),
         inv(invoice_number="INV-9", invoice_number_norm="INV9")]
    summary, result = cross_verify(a, b)
    assert summary["matched"] == 2 and summary["fully_consistent"] == 1
    assert summary["only_in_a"] == 1 and summary["only_in_b"] == 1
    mismatch = next(m for m in result["matched"] if m["status"] == "mismatch")
    assert mismatch["differences"][0]["field"] == "total"
    assert mismatch["differences"][0]["a"] == 200.0 and mismatch["differences"][0]["b"] == 210.0


def test_cross_verify_fallback_match_by_supplier_date_total():
    a = [inv(invoice_number=None, invoice_number_norm=None)]
    b = [inv(invoice_number="INV-1", invoice_number_norm="INV1")]
    summary, result = cross_verify(a, b)
    assert summary["matched"] == 1
    assert result["matched"][0]["matched_by"] == "supplier_date_total"


def test_forced_segment_split_is_flagged():
    from app.extraction.segmentation import segment_pages
    from app.pipeline.types import PageText

    pages = [PageText(i + 1, f"continued text page {i + 1}\nlorem ipsum", "digital") for i in range(30)]
    segs = segment_pages(pages)  # no invoice headings: only the page limit can cut
    assert len(segs) >= 2 and all(s.forced_split for s in segs)
    issues = validate_fields(inv(raw_extraction={"forced_split": True}, page_start=1, page_end=12))
    assert "SEGMENTATION_UNCERTAIN" in codes(issues, Severity.warning)
    issues = validate_fields(inv(raw_extraction={"llm_error": "timeout"}))
    assert "EXTRACTION_FALLBACK" in codes(issues, Severity.warning)
