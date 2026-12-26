"""Human reviews survive re-processing; optimistic locking; append-only extraction history."""

from decimal import Decimal

from app.db.session import sync_session
from app.models import Correction, ExtractionRun
from evaluation import synth
from tests.test_api import API, upload


async def _bad_total_doc(client, auth, tmp, rng):
    spec = synth.make_invoice(rng, layout="classic", errors=["total_mismatch"])
    p = tmp / "bad_total.pdf"
    synth.render_pdf([spec], p)
    body = await upload(client, auth, p)
    doc_id = body["accepted"][0]["id"]
    d = (await client.get(f"{API}/documents/{doc_id}", headers=auth)).json()
    return spec, doc_id, d["invoices"][0]


async def _reprocess(client, auth, doc_id):
    r = await client.post(f"{API}/documents/{doc_id}/reprocess", headers=auth)
    assert r.status_code == 200, r.text
    return (await client.get(f"{API}/documents/{doc_id}", headers=auth)).json()


async def test_correction_and_approval_survive_reprocessing(client, auth, tmp, rng, fake_llm):
    spec, doc_id, inv = await _bad_total_doc(client, auth, tmp, rng)
    fixed_total = str((Decimal(str(spec.subtotal)) + Decimal(str(spec.tax))).quantize(Decimal("0.01")))
    r = await client.patch(f"{API}/invoices/{inv['id']}", headers=auth, json={"total": fixed_total})
    assert r.status_code == 200, r.text
    assert (await client.post(f"{API}/invoices/{inv['id']}/approve", headers=auth)).json()["status"] == "approved"

    d = await _reprocess(client, auth, doc_id)
    new = d["invoices"][0]
    assert new["id"] != inv["id"]  # invoices are re-created ...
    assert Decimal(new["total"]) == Decimal(fixed_total)  # ... but the human value wins
    assert new["is_corrected"] and new["field_confidence"]["total"] == 1.0
    assert new["status"] == "approved" and d["status"] == "completed"  # approval kept: values unchanged
    # the AI re-read the same wrong total it read before → advisory only
    conflict = next(i for i in new["issues"] if i["code"] == "CORRECTION_CONFLICT")
    assert conflict["severity"] == "info" and conflict["field"] == "total"
    assert "TOTAL_MISMATCH" not in {i["code"] for i in new["issues"]}

    hist = (await client.get(f"{API}/invoices/{new['id']}/corrections", headers=auth)).json()
    assert [h["field"] for h in hist] == ["total"]  # audit trail re-linked to the new invoice

    runs = (await client.get(f"{API}/documents/{doc_id}/extractions", headers=auth)).json()
    assert [r["run"] for r in runs] == [2, 1]
    assert runs[0]["reviews"]["reapplied_fields"] == 1 and runs[0]["reviews"]["approvals_kept"] == 1
    assert runs[1]["reviews"] == {} or runs[1]["reviews"].get("carried", 0) == 0
    assert runs[0]["prompt_version"] and runs[0]["schema_version"]
    assert runs[0]["usage"]["total_tokens"] == 100 and runs[0]["usage"]["llm_calls"] == 1
    # history keeps the raw AI value, not the corrected one
    assert Decimal(str(runs[1]["records"][0]["total"])) == Decimal(str(spec.total))


async def test_changed_ai_value_conflicts_and_invalidates_approval(client, auth, tmp, rng, fake_llm, monkeypatch):
    from app.extraction import llm

    spec, doc_id, inv = await _bad_total_doc(client, auth, tmp, rng)
    r = await client.patch(f"{API}/invoices/{inv['id']}", headers=auth, json={"customer_name": "Human Corp"})
    assert r.status_code == 200
    await client.post(f"{API}/invoices/{inv['id']}/approve", headers=auth)

    real = llm._call_llm

    def drifted(content):
        out, usage = real(content)
        for i in out.invoices:
            i.customer_name = "Different AI Reading"
            i.tax = (i.tax or 0) + 1  # an un-reviewed field changes too
        return out, usage

    monkeypatch.setattr(llm, "_call_llm", drifted)
    d = await _reprocess(client, auth, doc_id)
    new = d["invoices"][0]
    assert new["customer_name"] == "Human Corp"
    codes = {i["code"]: i for i in new["issues"]}
    assert codes["CORRECTION_CONFLICT"]["severity"] == "warning"
    assert codes["APPROVAL_INVALIDATED"]["severity"] == "warning"
    assert new["status"] == "needs_review" and d["status"] == "needs_review"

    # editing the field again settles its conflict
    r = await client.patch(f"{API}/invoices/{new['id']}", headers=auth,
                           json={"customer_name": "Human Corp Ltd", "expected_version": new["version"]})
    assert r.status_code == 200, r.text
    assert "CORRECTION_CONFLICT" not in {i["code"] for i in r.json()["issues"]}


async def test_unmatched_review_is_reported_not_lost(client, auth, tmp, rng, fake_llm, monkeypatch):
    from app.extraction import llm

    spec, doc_id, inv = await _bad_total_doc(client, auth, tmp, rng)
    await client.patch(f"{API}/invoices/{inv['id']}", headers=auth, json={"supplier_name": "Fixed Supplier"})

    real = llm._call_llm

    def two_invoices(content):  # the new run sees two different invoices
        out, usage = real(content)
        a = out.invoices[0]
        out.invoices = [a.model_copy(update={"invoice_number": "OTHER-1"}),
                        a.model_copy(update={"invoice_number": "OTHER-2"})]
        return out, usage

    monkeypatch.setattr(llm, "_call_llm", two_invoices)
    d = await _reprocess(client, auth, doc_id)
    assert "CORRECTION_NOT_REAPPLIED" in {i["code"] for i in d["document_issues"]}
    assert d["status"] == "needs_review"
    assert all(i["supplier_name"] != "Fixed Supplier" for i in d["invoices"])
    with sync_session() as s:  # the correction audit row is kept
        assert s.query(Correction).filter_by(document_id=doc_id, field="supplier_name").count() == 1


async def test_stale_version_is_rejected_with_409(client, auth, tmp, rng, fake_llm):
    _, _, inv = await _bad_total_doc(client, auth, tmp, rng)
    v = inv["version"]
    r1 = await client.patch(f"{API}/invoices/{inv['id']}", headers=auth,
                            json={"customer_name": "First Editor", "expected_version": v})
    assert r1.status_code == 200 and r1.json()["version"] > v
    r2 = await client.patch(f"{API}/invoices/{inv['id']}", headers=auth,
                            json={"customer_name": "Second Editor", "expected_version": v})
    assert r2.status_code == 409
    r3 = await client.post(f"{API}/invoices/{inv['id']}/approve", headers=auth, json={"expected_version": v})
    assert r3.status_code == 409
    r4 = await client.post(f"{API}/invoices/{inv['id']}/approve", headers=auth,
                           json={"expected_version": r1.json()["version"]})
    assert r4.status_code == 200


async def test_extraction_history_is_append_only(client, auth, tmp, rng, fake_llm):
    _, doc_id, _ = await _bad_total_doc(client, auth, tmp, rng)
    await _reprocess(client, auth, doc_id)
    await _reprocess(client, auth, doc_id)
    with sync_session() as s:
        runs = sorted(r.run for r in s.query(ExtractionRun).filter_by(document_id=doc_id))
    assert runs == [1, 2, 3]


async def test_llm_failure_is_flagged_as_fallback(client, auth, tmp, rng, fake_llm, monkeypatch):
    from app.extraction import llm

    def broken(content):
        raise RuntimeError("provider down")

    monkeypatch.setattr(llm, "_call_llm", broken)
    monkeypatch.setattr(llm, "_RETRY_ATTEMPTS", 1, raising=False)
    spec = synth.make_invoice(rng, layout="classic")
    p = tmp / "ok.pdf"
    synth.render_pdf([spec], p)
    body = await upload(client, auth, p)
    d = (await client.get(f"{API}/documents/{body['accepted'][0]['id']}", headers=auth)).json()
    inv = d["invoices"][0]
    assert inv["extraction_method"] == "heuristic"
    assert "EXTRACTION_FALLBACK" in {i["code"] for i in inv["issues"]}
    assert d["status"] == "needs_review"


async def test_retried_finalize_does_not_duplicate_or_lose_reviews(client, auth, tmp, rng, fake_llm, monkeypatch):
    """A transient error after invoices were saved makes Celery retry finalize for the same run."""
    import uuid

    from app.models import Document, Invoice
    from app.services import processing

    spec, doc_id, inv = await _bad_total_doc(client, auth, tmp, rng)
    await client.patch(f"{API}/invoices/{inv['id']}", headers=auth, json={"customer_name": "Human Corp"})
    did = uuid.UUID(doc_id)
    _, run = processing.begin_run(did)
    real_validate, calls = processing._validate, {"n": 0}

    def flaky_validate(*a, **k):  # first attempt dies after invoices + reviews were written
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("db blip")
        return real_validate(*a, **k)

    monkeypatch.setattr(processing, "_validate", flaky_validate)
    try:
        processing.finalize(did, run)
    except ConnectionError:
        pass
    assert processing.finalize(did, run) in (processing.DocumentStatus.completed,
                                             processing.DocumentStatus.needs_review)  # the retry
    with sync_session() as s:
        invs = s.query(Invoice).filter_by(document_id=did).all()
        assert len(invs) == 1 and invs[0].customer_name == "Human Corp"
        assert "carried_reviews" not in (s.get(Document, did).meta or {})
        assert s.query(ExtractionRun).filter_by(document_id=did, run=run).count() == 1
    # a duplicate finalize message after completion changes nothing
    before = invs[0].id
    processing.finalize(did, run)
    with sync_session() as s:
        assert [i.id for i in s.query(Invoice).filter_by(document_id=did)] == [before]
