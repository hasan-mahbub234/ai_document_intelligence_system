"""Celery tasks.

process_document ─┬─ (digital PDF / image / spreadsheet / small scan) ──────────────▶ finalize inline
                  └─ (large scanned PDF) chord( ocr_batch × N  [queue "ocr"] ) ──▶ finalize_document
"""

import logging
import uuid

from celery import chord, group
from sqlalchemy.exc import DBAPIError, OperationalError

from app.core.config import settings
from app.pipeline.types import DocumentProcessingError
from app.services import processing
from app.workers.celery_app import celery_app

log = logging.getLogger(__name__)

TRANSIENT = (OperationalError, DBAPIError, ConnectionError, TimeoutError)


def _batches(items: list[int], size: int) -> list[list[int]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def _handle_failure(task, doc_id: uuid.UUID, exc: Exception, stage: str, run: int | None = None):
    if isinstance(exc, processing.SupersededRun):
        log.info("Stopping superseded run: %s", exc)
        return
    if isinstance(exc, DocumentProcessingError):
        processing.mark_failed(doc_id, str(exc), stage, run)
        return
    if isinstance(exc, TRANSIENT) and task.request.retries < task.max_retries:
        processing.add_event(doc_id, stage, "retry", f"Transient error, retrying: {exc}"[:2000])
        raise task.retry(exc=exc, countdown=min(60, 5 * 2 ** task.request.retries))
    log.exception("Processing failed for %s", doc_id)
    processing.mark_failed(doc_id, f"{type(exc).__name__}: {exc}", stage, run)


@celery_app.task(bind=True, max_retries=3, name="app.workers.tasks.process_document")
def process_document(self, document_id: str) -> str:
    doc_id = uuid.UUID(document_id)
    run = None
    try:
        if not processing.should_process(doc_id):
            # at-least-once delivery: a duplicate message for a document that already finished
            log.info("Skipping duplicate delivery for %s (already finished)", doc_id)
            return "skipped"
        pending, run = processing.begin_run(doc_id)
        if len(pending) > settings.ocr_fanout_threshold:
            batches = _batches(pending, settings.ocr_batch_size)
            processing.add_event(doc_id, "ocr", "started",
                                 f"Fanning out OCR of {len(pending)} pages to {len(batches)} parallel tasks")
            body = finalize_document.si(document_id, run).on_error(on_chord_error.s(document_id, run))
            chord(group(ocr_batch.si(document_id, b, run) for b in batches))(body)
            return "ocr-fanout"
        if pending:
            processing.ocr_pages(doc_id, pending, run)
        return processing.finalize(doc_id, run).value
    except Exception as exc:
        _handle_failure(self, doc_id, exc, "pipeline", run)
        return "failed"


@celery_app.task(bind=True, max_retries=2, name="app.workers.tasks.ocr_batch")
def ocr_batch(self, document_id: str, page_numbers: list[int], run: int | None = None) -> int:
    try:
        processing.ocr_pages(uuid.UUID(document_id), page_numbers, run)
    except processing.SupersededRun:
        return 0
    except TRANSIENT as exc:
        raise self.retry(exc=exc, countdown=10)
    return len(page_numbers)


@celery_app.task(bind=True, max_retries=3, name="app.workers.tasks.finalize_document")
def finalize_document(self, document_id: str, run: int | None = None) -> str:
    doc_id = uuid.UUID(document_id)
    try:
        return processing.finalize(doc_id, run).value
    except Exception as exc:
        _handle_failure(self, doc_id, exc, "finalize", run)
        return "failed"


@celery_app.task(name="app.workers.tasks.on_chord_error")
def on_chord_error(request, exc, traceback, document_id: str, run: int | None = None):
    processing.mark_failed(uuid.UUID(document_id), f"OCR sub-task failed: {exc}", "ocr", run)


@celery_app.task(name="app.workers.tasks.recover_stale")
def recover_stale() -> dict:
    from app.services.recovery import recover_stale_documents

    return recover_stale_documents()
