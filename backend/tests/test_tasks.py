"""Background task tests: Celery task orchestration, OCR fan-out, failure handling."""

import uuid

import pytest

from app.core.config import settings
from app.db.session import sync_session
from app.models import Document, DocumentStatus, FileType, ProcessingEvent, User
from app.pipeline.filetypes import detect_file_type
from app.services import processing
from app.workers import tasks
from evaluation import synth


def _make_doc(path, filename=None) -> uuid.UUID:
    import hashlib
    import shutil

    target = settings.storage_dir / "uploads" / "t" / f"{uuid.uuid4().hex}{path.suffix}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(path, target)
    det = detect_file_type(target, filename or path.name)
    with sync_session() as s:
        u = s.query(User).first() or User(email=f"{uuid.uuid4().hex}@t.com", hashed_password="x")
        s.add(u)
        s.flush()
        d = Document(owner_id=u.id, original_filename=filename or path.name, stored_path=str(target),
                     file_type=det.file_type, mime_type=det.mime_type, size_bytes=target.stat().st_size,
                     sha256=hashlib.sha256(target.read_bytes()).hexdigest())
        s.add(d)
        s.flush()
        return d.id


def _doc(doc_id) -> Document:
    with sync_session() as s:
        d = s.get(Document, doc_id)
        s.expunge(d)
        return d


def _events(doc_id) -> list[tuple[str, str]]:
    with sync_session() as s:
        return [(e.stage, e.status) for e in s.query(ProcessingEvent).filter_by(document_id=doc_id)
                .order_by(ProcessingEvent.created_at)]


def test_process_document_task_digital(tmp, rng):
    p = tmp / "x.pdf"
    synth.render_pdf([synth.make_invoice(rng, layout="classic")], p)
    doc_id = _make_doc(p)
    assert tasks.process_document.apply(args=[str(doc_id)]).get() in ("completed", "needs_review")
    d = _doc(doc_id)
    assert d.progress == 100 and d.invoice_count == 1 and d.attempts == 1


@pytest.mark.ocr
def test_ocr_fanout_via_chord(tmp, rng, monkeypatch):
    """Large scanned PDFs are OCR'd by parallel sub-tasks (chord) then finalized."""
    monkeypatch.setattr(settings, "ocr_fanout_threshold", 1)
    monkeypatch.setattr(settings, "ocr_batch_size", 1)
    specs = [synth.make_invoice(rng, layout="classic") for _ in range(3)]
    p = tmp / "scan.pdf"
    synth.scanned_pdf(specs, rng, level="light", path=p)
    doc_id = _make_doc(p)
    assert tasks.process_document.apply(args=[str(doc_id)]).get() == "ocr-fanout"
    d = _doc(doc_id)
    assert d.status in (DocumentStatus.completed, DocumentStatus.needs_review), d.error_message
    assert d.invoice_count == 3
    ev = _events(doc_id)
    assert ev.count(("ocr", "completed")) == 3  # one per batch
    assert ("pipeline", "completed") in ev


@pytest.mark.ocr
def test_image_document_pipeline(tmp, rng):
    spec = synth.make_invoice(rng, layout="receipt")
    p = tmp / "receipt.jpg"
    synth.invoice_image(spec, rng, p, level="medium")
    doc_id = _make_doc(p)
    status = processing.run_inline(doc_id)
    assert status in (DocumentStatus.completed, DocumentStatus.needs_review)
    with sync_session() as s:
        d = s.get(Document, doc_id)
        assert d.pages[0].method == "ocr" and d.pages[0].ocr_confidence > 0.7
        assert d.invoices and d.invoices[0].total is not None


def test_unrecoverable_error_marks_failed_without_retry(tmp, rng):
    p = tmp / "garbage.pdf"
    synth.garbage_pdf(p)
    doc_id = _make_doc(p)
    assert tasks.process_document.apply(args=[str(doc_id)]).get() == "failed"
    d = _doc(doc_id)
    assert d.status == DocumentStatus.failed and "PDF" in d.error_message
    assert ("pipeline", "failed") in _events(doc_id) or ("parse", "failed") in _events(doc_id)


def test_transient_error_is_retried(tmp, rng, monkeypatch):
    from sqlalchemy.exc import OperationalError

    p = tmp / "x.pdf"
    synth.render_pdf([synth.make_invoice(rng)], p)
    doc_id = _make_doc(p)
    real = processing.finalize
    calls = {"n": 0}

    def flaky(doc_id_, run=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("SELECT 1", {}, Exception("connection reset"))
        return real(doc_id_, run)

    monkeypatch.setattr(processing, "finalize", flaky)
    tasks.process_document.apply(args=[str(doc_id)])
    assert calls["n"] == 2
    assert ("pipeline", "retry") in _events(doc_id)
    assert _doc(doc_id).status in (DocumentStatus.completed, DocumentStatus.needs_review)


def test_unexpected_exception_marks_failed(tmp, rng, monkeypatch):
    p = tmp / "x.csv"
    synth.write_csv_register([synth.make_invoice(rng)], p)
    doc_id = _make_doc(p)
    monkeypatch.setattr(processing, "finalize", lambda _id, run=None: (_ for _ in ()).throw(RuntimeError("kaboom")))
    assert tasks.process_document.apply(args=[str(doc_id)]).get() == "failed"
    d = _doc(doc_id)
    assert d.status == DocumentStatus.failed and "kaboom" in d.error_message


def test_reprocessing_is_idempotent(tmp, rng):
    p = tmp / "x.csv"
    synth.write_csv_register([synth.make_invoice(rng) for _ in range(2)], p)
    doc_id = _make_doc(p)
    processing.run_inline(doc_id)
    processing.run_inline(doc_id)
    with sync_session() as s:
        d = s.get(Document, doc_id)
        assert d.attempts == 2 and len(d.invoices) == 2 and len(d.pages) == 1
        assert d.file_type == FileType.csv
