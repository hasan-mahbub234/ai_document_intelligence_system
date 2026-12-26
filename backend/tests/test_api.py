"""API endpoint tests. Celery runs eagerly, so uploads go through the whole pipeline."""

from decimal import Decimal
import io

import pytest

from app.core.config import settings
from evaluation import synth
from tests.conftest import register

API = "/api/v1"


async def upload(client, auth, *paths, expect=202):
    files = [("files", (p.name, p.read_bytes(), "application/octet-stream")) for p in paths]
    r = await client.post(f"{API}/documents", files=files, headers=auth)
    assert r.status_code == expect, r.text
    return r.json()


# ------------------------------------------------------------------ auth
async def test_register_login_me(client):
    r = await client.post(f"{API}/auth/register", json={"email": "Bob@Example.com", "password": "Passw0rd!"})
    assert r.status_code == 201
    assert r.json()["user"]["role"] == "admin"  # first user becomes admin
    assert "docintel_session" in r.cookies
    assert (await client.post(f"{API}/auth/register", json={"email": "bob@example.com", "password": "Passw0rd!"})).status_code == 409
    bad = await client.post(f"{API}/auth/login", json={"email": "bob@example.com", "password": "wrong-pass1"})
    assert bad.status_code == 401
    ok = await client.post(f"{API}/auth/login", json={"email": "BOB@example.com", "password": "Passw0rd!"})
    assert ok.status_code == 200
    me = await client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {ok.json()['access_token']}"})
    assert me.json()["email"] == "bob@example.com"


async def test_weak_password_and_invalid_email_rejected(client):
    assert (await client.post(f"{API}/auth/register", json={"email": "x@y.com", "password": "short"})).status_code == 422
    assert (await client.post(f"{API}/auth/register", json={"email": "x@y.com", "password": "onlyletters"})).status_code == 422
    assert (await client.post(f"{API}/auth/register", json={"email": "nope", "password": "Passw0rd!"})).status_code == 422


async def test_requires_auth_and_rejects_bad_tokens(client):
    assert (await client.get(f"{API}/documents")).status_code == 401
    assert (await client.get(f"{API}/documents", headers={"Authorization": "Bearer garbage"})).status_code == 401


async def test_cookie_auth_requires_csrf_header_for_writes(client, tmp, rng):
    r = await client.post(f"{API}/auth/register", json={"email": "c@x.com", "password": "Passw0rd!"})
    assert r.status_code == 201
    assert (await client.get(f"{API}/auth/me")).status_code == 200  # cookie works for reads
    p = tmp / "a.csv"
    synth.write_csv_register([synth.make_invoice(rng)], p)
    files = [("files", ("a.csv", p.read_bytes(), "text/csv"))]
    assert (await client.post(f"{API}/documents", files=files)).status_code == 403
    r = await client.post(f"{API}/documents", files=files, headers={"X-Requested-With": "docintel"})
    assert r.status_code == 202


async def test_login_rate_limit(client, monkeypatch):
    monkeypatch.setattr(settings, "login_rate_limit_per_minute", 3)
    codes = [(await client.post(f"{API}/auth/login", json={"email": "z@z.com", "password": "Passw0rd!"})).status_code
             for _ in range(5)]
    assert codes[:3] == [401, 401, 401] and codes[3:] == [429, 429]


# ------------------------------------------------------------------ upload + processing
async def test_upload_digital_pdf_end_to_end(client, auth, make_files):
    path, specs = make_files.digital_pdf(n=2)
    body = await upload(client, auth, path)
    assert body["rejected"] == []
    doc_id = body["accepted"][0]["id"]

    st = (await client.get(f"{API}/documents/{doc_id}/status", headers=auth)).json()
    assert st["status"] in ("completed", "needs_review") and st["progress"] == 100
    assert st["invoice_count"] == 2

    detail = (await client.get(f"{API}/documents/{doc_id}", headers=auth)).json()
    assert detail["page_count"] == 2 and detail["processing_ms"] is not None
    got = {i["invoice_number"]: i for i in detail["invoices"]}
    for s in specs:
        inv = got[s.invoice_number]
        assert float(inv["total"]) == s.total
        assert inv["extraction_method"] == "heuristic"  # no LLM API key in tests
        assert inv["needs_review"]  # heuristic results always go to review (low confidence)

    results = (await client.get(f"{API}/documents/{doc_id}/results", headers=auth)).json()
    assert len(results) == 2 and "line_items" in results[0]

    pages = (await client.get(f"{API}/documents/{doc_id}/pages", headers=auth)).json()
    assert pages["total"] == 2 and pages["items"][0]["method"] == "digital"

    events = (await client.get(f"{API}/documents/{doc_id}/events", headers=auth)).json()
    stages = [(e["stage"], e["status"]) for e in events]
    for expected in [("upload", "completed"), ("parse", "completed"), ("extract", "completed"),
                     ("validate", "completed"), ("pipeline", "completed")]:
        assert expected in stages

    f = await client.get(f"{API}/documents/{doc_id}/file", headers=auth)
    assert f.status_code == 200 and f.content[:5] == b"%PDF-"


async def test_upload_multiple_mixed_files_with_llm_and_embeddings(client, auth, make_files, fake_llm, fake_embeddings):
    pdf, _ = make_files.digital_pdf()
    csv, csv_specs = make_files.csv(n=3)
    xlsx, sheets = make_files.xlsx()
    body = await upload(client, auth, pdf, csv, xlsx)
    assert len(body["accepted"]) == 3
    docs = (await client.get(f"{API}/documents", headers=auth)).json()
    assert docs["total"] == 3
    by_name = {d["original_filename"]: d for d in docs["items"]}
    assert by_name[csv.name]["invoice_count"] == 3
    assert by_name[xlsx.name]["invoice_count"] == 4
    assert len(fake_llm) == 1  # only the PDF needed the LLM; spreadsheets were column-mapped
    pdf_detail = (await client.get(f"{API}/documents/{by_name[pdf.name]['id']}", headers=auth)).json()
    assert pdf_detail["invoices"][0]["extraction_method"] == "llm"

    stats = (await client.get(f"{API}/documents/stats", headers=auth)).json()
    assert stats["documents_total"] == 3 and stats["invoices_total"] == 8


async def test_rejected_files(client, auth, tmp, rng):
    exe = tmp / "virus.exe"
    exe.write_bytes(b"MZ\x90\x00")
    fake = tmp / "fake.png"
    synth.render_pdf([synth.make_invoice(rng)], fake)  # PDF disguised as PNG
    r = await client.post(f"{API}/documents", headers=auth,
                          files=[("files", (p.name, p.read_bytes(), "image/png")) for p in (exe, fake)])
    assert r.status_code == 415
    reasons = {x["filename"]: x["reason"] for x in r.json()["detail"]["rejected"]}
    assert "Unsupported" in reasons["virus.exe"] and "looks like PDF" in reasons["fake.png"]


async def test_partial_accept_and_size_limit(client, auth, tmp, rng, make_files):
    big = tmp / "huge.csv"
    big.write_bytes(b"a,b\n" + b"1,2\n" * (2 * 1024 * 1024))  # ~8 MB > 5 MB test limit
    ok, _ = make_files.csv(n=1)
    body = await upload(client, auth, big, ok)
    assert len(body["accepted"]) == 1
    assert "exceeds" in body["rejected"][0]["reason"]


# ------------------------------------------------------------------ failure scenarios
@pytest.mark.parametrize("maker,name", [
    (lambda p, rng: synth.garbage_pdf(p), "garbage.pdf"),
    (lambda p, rng: synth.corrupted_image(p, rng), "broken.png"),
])
async def test_corrupted_files_fail_gracefully_and_can_be_reprocessed(client, auth, tmp, rng, maker, name):
    p = tmp / name
    maker(p, rng)
    body = await upload(client, auth, p)
    doc_id = body["accepted"][0]["id"]
    d = (await client.get(f"{API}/documents/{doc_id}", headers=auth)).json()
    assert d["status"] == "failed"
    assert "Corrupted" in d["error_message"] or "unreadable" in d["error_message"]
    events = (await client.get(f"{API}/documents/{doc_id}/events", headers=auth)).json()
    assert any(e["status"] == "failed" for e in events)

    r = await client.post(f"{API}/documents/{doc_id}/reprocess", headers=auth)
    assert r.status_code == 200
    d = (await client.get(f"{API}/documents/{doc_id}", headers=auth)).json()
    assert d["status"] == "failed" and d["attempts"] == 2

    bulk = await client.post(f"{API}/documents/reprocess-failed", headers=auth)
    assert bulk.status_code == 200 and len(bulk.json()) == 1


async def test_blank_pdf_fails_with_clear_message(client, auth, tmp):
    import pymupdf

    doc = pymupdf.open()
    doc.new_page()
    p = tmp / "blank.pdf"
    doc.save(p)
    body = await upload(client, auth, p)
    d = (await client.get(f"{API}/documents/{body['accepted'][0]['id']}", headers=auth)).json()
    assert d["status"] == "failed" and "No text" in d["error_message"]


async def test_reprocess_conflict_while_queued(client, auth, make_files, monkeypatch):
    from app.api.routes import documents as docs_route

    async def no_enqueue(db, doc):  # leave the document queued
        await db.commit()

    monkeypatch.setattr(docs_route, "enqueue", no_enqueue)
    path, _ = make_files.csv(n=1)
    body = await upload(client, auth, path)
    doc_id = body["accepted"][0]["id"]
    assert (await client.post(f"{API}/documents/{doc_id}/reprocess", headers=auth)).status_code == 409


async def test_broker_down_marks_document_failed(client, auth, make_files, monkeypatch):
    from app.workers import tasks

    def down(*a, **k):
        raise ConnectionError("redis down")

    monkeypatch.setattr(tasks.process_document, "delay", down)
    path, _ = make_files.csv(n=1)
    body = await upload(client, auth, path)
    assert body["accepted"][0]["status"] == "failed"
    assert "queue unavailable" in body["accepted"][0]["error_message"]


# ------------------------------------------------------------------ review, corrections, search
async def test_corrections_revalidate_and_approve(client, auth, tmp, rng, fake_llm):
    spec = synth.make_invoice(rng, layout="classic", errors=["total_mismatch"])
    p = tmp / "bad_total.pdf"
    synth.render_pdf([spec], p)
    body = await upload(client, auth, p)
    doc_id = body["accepted"][0]["id"]
    d = (await client.get(f"{API}/documents/{doc_id}", headers=auth)).json()
    assert d["status"] == "needs_review"
    inv = d["invoices"][0]
    assert "TOTAL_MISMATCH" in {i["code"] for i in inv["issues"]}

    queue = (await client.get(f"{API}/invoices", params={"needs_review": True}, headers=auth)).json()
    assert queue["total"] == 1 and queue["items"][0]["error_count"] >= 1

    correct_total = round(spec.subtotal + spec.tax, 2)
    r = await client.patch(f"{API}/invoices/{inv['id']}", headers=auth,
                           json={"total": correct_total, "line_items": [], "comment": "Fixed after checking the PDF"})
    assert r.status_code == 200, r.text
    fixed = r.json()
    assert fixed["is_corrected"] and float(fixed["total"]) == correct_total
    assert "TOTAL_MISMATCH" not in {i["code"] for i in fixed["issues"]}
    assert fixed["field_confidence"]["total"] == 1.0

    hist = (await client.get(f"{API}/invoices/{inv['id']}/corrections", headers=auth)).json()
    assert {h["field"] for h in hist} == {"total", "line_items"}
    t = next(h for h in hist if h["field"] == "total")
    assert Decimal(t["old_value"]) == Decimal(str(spec.total)) and t["comment"].startswith("Fixed")

    r = await client.post(f"{API}/invoices/{inv['id']}/approve", headers=auth)
    assert r.json()["status"] == "approved" and not r.json()["needs_review"]
    d = (await client.get(f"{API}/documents/{doc_id}", headers=auth)).json()
    assert d["status"] == "completed"


async def test_duplicate_invoice_across_uploads(client, auth, tmp, rng, fake_llm):
    spec = synth.make_invoice(rng, layout="classic")
    a, b = tmp / "a.pdf", tmp / "b.pdf"
    synth.render_pdf([spec], a)
    b.write_bytes(a.read_bytes())  # byte-identical re-upload
    await upload(client, auth, a)
    body = await upload(client, auth, b)
    d = (await client.get(f"{API}/documents/{body['accepted'][0]['id']}", headers=auth)).json()
    assert "DUPLICATE_INVOICE" in {i["code"] for i in d["invoices"][0]["issues"]}
    assert "DUPLICATE_FILE" in {i["code"] for i in d["document_issues"]}


async def test_duplicate_file_within_one_upload(client, auth, tmp, rng, fake_llm):
    """Identical files in the same request share created_at: exactly one must be flagged."""
    spec = synth.make_invoice(rng, layout="classic")
    a, b = tmp / "first.pdf", tmp / "second.pdf"
    synth.render_pdf([spec], a)
    b.write_bytes(a.read_bytes())
    body = await upload(client, auth, a, b)
    flagged = 0
    for doc in body["accepted"]:
        d = (await client.get(f"{API}/documents/{doc['id']}", headers=auth)).json()
        flagged += "DUPLICATE_FILE" in {i["code"] for i in d["document_issues"]}
    assert flagged == 1


async def test_invoice_filters(client, auth, make_files):
    path, specs = make_files.csv(n=4)
    await upload(client, auth, path)
    target = specs[0]
    r = (await client.get(f"{API}/invoices", params={"supplier": target.supplier_name[:6]}, headers=auth)).json()
    assert any(i["invoice_number"] == target.invoice_number for i in r["items"])
    r = (await client.get(f"{API}/invoices", params={"invoice_number": target.invoice_number.lower()}, headers=auth)).json()
    assert r["total"] == 1
    r = (await client.get(f"{API}/invoices", params={"min_total": target.total, "max_total": target.total,
                                                     "currency": target.currency}, headers=auth)).json()
    assert target.invoice_number in {i["invoice_number"] for i in r["items"]}
    r = (await client.get(f"{API}/invoices", params={"date_from": "2030-01-01"}, headers=auth)).json()
    assert r["total"] == 0


async def test_keyword_and_semantic_search(client, auth, tmp, rng, fake_llm, fake_embeddings):
    s1 = synth.make_invoice(rng, layout="classic", supplier_idx=2)  # Bengal Textiles
    s2 = synth.make_invoice(rng, layout="classic", supplier_idx=6)  # Greenleaf Organic Foods
    p1, p2 = tmp / "one.pdf", tmp / "two.pdf"
    synth.render_pdf([s1], p1)
    synth.render_pdf([s2], p2)
    await upload(client, auth, p1, p2)

    kw = (await client.post(f"{API}/search", headers=auth, json={"query": s1.invoice_number, "mode": "keyword"})).json()
    assert kw["hits"][0]["invoice_number"] == s1.invoice_number

    fuzzy = (await client.post(f"{API}/search", headers=auth, json={"query": "Bengal Textile", "mode": "keyword"})).json()
    assert fuzzy["hits"][0]["supplier_name"] == s1.supplier_name

    ft = (await client.post(f"{API}/search", headers=auth,
                            json={"query": s2.line_items[0].description.split()[0], "mode": "keyword"})).json()
    assert any(h["filename"] == "two.pdf" for h in ft["hits"])

    sem = (await client.post(f"{API}/search", headers=auth,
                             json={"query": "organic foods greenleaf", "mode": "semantic"})).json()
    assert sem["semantic_available"] and sem["hits"][0]["filename"] == "two.pdf"

    hyb = (await client.post(f"{API}/search", headers=auth, json={
        "query": "invoice", "mode": "hybrid", "filters": {"supplier": "Bengal"}})).json()
    assert hyb["hits"] and all(h["filename"] == "one.pdf" for h in hyb["hits"])

    only_filters = (await client.post(f"{API}/search", headers=auth, json={
        "query": "", "filters": {"min_total": s2.total, "max_total": s2.total}})).json()
    assert [h["filename"] for h in only_filters["hits"]] == ["two.pdf"]


async def test_cross_verification_pdf_vs_excel(client, auth, tmp, rng, fake_llm):
    specs = [synth.make_invoice(rng, layout="classic") for _ in range(3)]
    pdf = tmp / "invoices.pdf"
    synth.render_pdf(specs, pdf)
    ledger_specs = [specs[0], specs[1]]
    import copy

    altered = copy.deepcopy(specs[2])
    altered.total = round(altered.total + 50, 2)  # ledger has a different total for invoice 3
    xlsx = tmp / "ledger.xlsx"
    synth.write_xlsx_register({"Ledger": ledger_specs + [altered]}, xlsx, line_level=False)
    body = await upload(client, auth, pdf, xlsx)
    a, b = (d["id"] for d in body["accepted"])
    r = await client.post(f"{API}/verify", headers=auth, json={"document_a_id": a, "document_b_id": b})
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["summary"]["matched"] == 3
    assert v["summary"]["with_differences"] >= 1
    diff_fields = {d["field"] for m in v["result"]["matched"] for d in m["differences"]}
    assert "total" in diff_fields
    runs = (await client.get(f"{API}/verify", headers=auth)).json()
    assert runs[0]["id"] == v["id"] and runs[0]["document_b_filename"] == "ledger.xlsx"


async def test_tenant_isolation_and_delete(client, auth, make_files):
    path, _ = make_files.csv(n=1)
    body = await upload(client, auth, path)
    doc_id = body["accepted"][0]["id"]
    other = await register(client, "mallory@example.com")
    assert (await client.get(f"{API}/documents/{doc_id}", headers=other)).status_code == 404
    assert (await client.get(f"{API}/documents/{doc_id}/file", headers=other)).status_code == 404
    assert (await client.delete(f"{API}/documents/{doc_id}", headers=other)).status_code == 404
    assert (await client.get(f"{API}/invoices", headers=other)).json()["total"] == 0
    assert (await client.delete(f"{API}/documents/{doc_id}", headers=auth)).status_code == 204
    assert (await client.get(f"{API}/documents/{doc_id}", headers=auth)).status_code == 404


async def test_health(client):
    r = await client.get(f"{API}/health")
    assert r.status_code == 200 and r.json()["database"] == "ok"
