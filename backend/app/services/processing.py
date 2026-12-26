"""Document processing pipeline (runs inside Celery workers, synchronous SQLAlchemy).

Stages and progress ranges
    parse     0-60   digital text extraction / OCR / spreadsheet parsing (per page)
    extract  60-85   invoice segmentation + LLM extraction (concurrent) / spreadsheet mapping
    validate 85-92   validation rules + duplicate detection
    index    92-100  embeddings for semantic search
Every stage writes a ProcessingEvent so the full history is auditable.
"""

import logging
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import and_, delete, func, or_, select, update

from app.core.config import settings
from app.db.session import sync_session
from app.extraction.normalize import json_safe, normalize_invoice_number, normalize_name, parse_date
from app.extraction.schemas import ExtractedInvoice
from app.extraction.segmentation import Segment, segment_pages
from app.models import (
    Document,
    DocumentChunk,
    DocumentPage,
    DocumentStatus,
    FileType,
    Invoice,
    ProcessingEvent,
    Severity,
    ValidationIssue,
)
from app.pipeline import image as image_pipeline
from app.pipeline import pdf as pdf_pipeline
from app.pipeline.spreadsheet import parse_spreadsheet
from app.pipeline.types import DocumentProcessingError, PageText
from app.services import embeddings
from app.services.storage import resolve_stored
from app.services.validation import validate_and_store

log = logging.getLogger(__name__)

PARSE_END, EXTRACT_END, VALIDATE_END = 60, 85, 92


# ---------------------------------------------------------------- helpers
def add_event(doc_id: uuid.UUID, stage: str, status: str, message: str | None = None,
              details: dict | None = None, duration_ms: int | None = None) -> None:
    with sync_session() as s:
        attempt = s.scalar(select(Document.attempts).where(Document.id == doc_id)) or 1
        s.add(ProcessingEvent(document_id=doc_id, stage=stage, status=status, message=message,
                              details=details or {}, duration_ms=duration_ms, attempt=attempt))


def set_state(doc_id: uuid.UUID, **values) -> None:
    with sync_session() as s:
        s.execute(update(Document).where(Document.id == doc_id).values(**values))


@contextmanager
def stage(doc_id: uuid.UUID, name: str, progress: int | None = None, message: str | None = None):
    vals = {"stage": name}
    if progress is not None:
        vals["progress"] = progress
    set_state(doc_id, **vals)
    add_event(doc_id, name, "started", message)
    t0 = time.perf_counter()
    info: dict = {}
    try:
        yield info
    except Exception as exc:
        add_event(doc_id, name, "failed", str(exc)[:2000], duration_ms=int((time.perf_counter() - t0) * 1000))
        raise
    add_event(doc_id, name, "completed", info.pop("message", None), details=info,
              duration_ms=int((time.perf_counter() - t0) * 1000))


def _load(doc_id: uuid.UUID) -> Document:
    with sync_session() as s:
        doc = s.get(Document, doc_id)
        if doc is None:
            raise LookupError(f"Document {doc_id} not found")
        s.expunge(doc)
        return doc


def _store_pages(doc_id: uuid.UUID, pages: list[PageText]) -> None:
    with sync_session() as s:
        for p in pages:
            s.add(DocumentPage(document_id=doc_id, page_number=p.page_number, sheet_name=p.sheet_name,
                               text=p.text, method=p.method, ocr_confidence=p.ocr_confidence,
                               quality=p.quality, error=p.error))


def _update_page(doc_id: uuid.UUID, p: PageText) -> None:
    with sync_session() as s:
        s.execute(update(DocumentPage)
                  .where(DocumentPage.document_id == doc_id, DocumentPage.page_number == p.page_number)
                  .values(text=p.text, method=p.method, ocr_confidence=p.ocr_confidence,
                          quality=p.quality, error=p.error))
        total = s.scalar(select(func.count()).where(DocumentPage.document_id == doc_id)) or 1
        done = s.scalar(select(func.count()).where(DocumentPage.document_id == doc_id,
                                                   DocumentPage.method != "pending")) or 0
        s.execute(update(Document).where(Document.id == doc_id)
                  .values(progress=5 + int((PARSE_END - 5) * done / total)))


def mark_failed(doc_id: uuid.UUID, message: str, stage_name: str | None = None) -> None:
    now = datetime.now(UTC)
    with sync_session() as s:
        doc = s.get(Document, doc_id)
        if doc is None:
            return
        doc.status = DocumentStatus.failed
        doc.error_message = message[:4000]
        doc.completed_at = now
        if doc.started_at:
            doc.processing_ms = int((now - doc.started_at).total_seconds() * 1000)
        s.add(ProcessingEvent(document_id=doc_id, stage=stage_name or doc.stage or "pipeline",
                              status="failed", message=message[:4000], attempt=doc.attempts))


# ---------------------------------------------------------------- stage 1: parse
def start_and_parse(doc_id: uuid.UUID) -> list[int]:
    """Reset previous results, extract text. Returns PDF page numbers still needing OCR."""
    now = datetime.now(UTC)
    with sync_session() as s:
        doc = s.get(Document, doc_id)
        if doc is None:
            raise LookupError(f"Document {doc_id} not found")
        doc.status = DocumentStatus.processing
        doc.attempts = (doc.attempts or 0) + 1
        doc.started_at, doc.completed_at = now, None
        doc.progress, doc.stage, doc.error_message = 1, "parse", None
        doc.invoice_count = 0
        # idempotent re-processing: drop derived data (corrections audit trail is preserved)
        s.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc_id))
        s.execute(delete(ValidationIssue).where(ValidationIssue.document_id == doc_id))
        s.execute(delete(Invoice).where(Invoice.document_id == doc_id))
        s.execute(delete(DocumentPage).where(DocumentPage.document_id == doc_id))
    doc = _load(doc_id)
    path = resolve_stored(doc.stored_path)
    if not path.exists():
        raise DocumentProcessingError("Stored file is missing")

    with stage(doc_id, "parse", 2, f"Parsing {doc.file_type.value} file") as info:
        if doc.file_type == FileType.pdf:
            pages, ocr_needed = pdf_pipeline.extract_digital_text(path)
            _store_pages(doc_id, pages)
            set_state(doc_id, page_count=len(pages),
                      progress=5 + int((PARSE_END - 5) * (len(pages) - len(ocr_needed)) / max(1, len(pages))))
            info.update(pages=len(pages), digital_pages=len(pages) - len(ocr_needed), ocr_pages=len(ocr_needed),
                        message=f"{len(pages)} pages: {len(pages) - len(ocr_needed)} digital, "
                                f"{len(ocr_needed)} need OCR")
            return ocr_needed
        if doc.file_type == FileType.image:
            n = image_pipeline.count_frames(path)
            set_state(doc_id, page_count=n)
            _store_pages(doc_id, [PageText(i + 1, "", "pending") for i in range(n)])
            image_pipeline.ocr_image_file(path, on_page=lambda p: _update_page(doc_id, p))
            info.update(pages=n, ocr_pages=n, message=f"OCR on {n} image frame(s)")
            return []
        kind = {FileType.xlsx: "xlsx", FileType.xls: "xls", FileType.csv: "csv"}[doc.file_type]
        tables, pages = parse_spreadsheet(path, kind)
        _store_pages(doc_id, pages)
        set_state(doc_id, page_count=len(pages), progress=PARSE_END,
                  meta={**(doc.meta or {}), "sheets": [
                      {"name": t.name, "rows": int(len(t.df)), "columns": [str(c) for c in t.df.columns][:50],
                       "header_row": t.header_row} for t in tables]})
        info.update(sheets=len(tables), pages=len(pages),
                    message=f"{len(tables)} sheet(s), {sum(len(t.df) for t in tables)} data rows")
        return []


def ocr_pages(doc_id: uuid.UUID, page_numbers: list[int]) -> None:
    doc = _load(doc_id)
    path = resolve_stored(doc.stored_path)
    t0 = time.perf_counter()
    results = pdf_pipeline.ocr_pages(path, page_numbers, on_page=lambda p: _update_page(doc_id, p))
    failed = [p.page_number for p in results if p.method == "failed"]
    confs = [p.ocr_confidence for p in results if p.ocr_confidence is not None]
    add_event(doc_id, "ocr", "completed",
              f"OCR pages {page_numbers[0]}-{page_numbers[-1]} ({len(page_numbers)} pages"
              + (f", {len(failed)} failed" if failed else "") + ")",
              details={"pages": page_numbers, "failed_pages": failed,
                       "mean_confidence": round(sum(confs) / len(confs), 4) if confs else None},
              duration_ms=int((time.perf_counter() - t0) * 1000))


# ---------------------------------------------------------------- stage 2-4
def _page_texts(doc_id: uuid.UUID) -> list[PageText]:
    with sync_session() as s:
        rows = s.scalars(select(DocumentPage).where(DocumentPage.document_id == doc_id)
                         .order_by(DocumentPage.page_number)).all()
        return [PageText(r.page_number, r.text or "", r.method, r.ocr_confidence, r.sheet_name,
                         r.quality or {}, r.error) for r in rows]


def _extract(doc: Document, pages: list[PageText], info: dict) -> list[ExtractedInvoice]:
    from app.extraction.heuristic import heuristic_extract
    from app.extraction.llm import extract_segments

    records: list[ExtractedInvoice] = []
    segments: list[Segment]
    if doc.file_type in (FileType.xlsx, FileType.xls, FileType.csv):
        from app.extraction.spreadsheet_mapper import map_spreadsheet

        kind = {FileType.xlsx: "xlsx", FileType.xls: "xls", FileType.csv: "csv"}[doc.file_type]
        tables, _ = parse_spreadsheet(resolve_stored(doc.stored_path), kind)
        mapped = map_spreadsheet(tables)
        records.extend(mapped.records)
        info["mapped_records"] = len(mapped.records)
        info["llm_sheets"] = mapped.unmapped_sheets
        # unmapped sheets (form-style invoices, free text) → LLM, one segment per page-chunk
        segments = [Segment(pages=[p]) for p in pages if p.sheet_name in mapped.unmapped_sheets]
    else:
        segments = segment_pages(pages)
    info["segments"] = len(segments)

    if segments:
        done = {"n": 0}

        def tick():
            done["n"] += 1
            if done["n"] % 5 == 0 or done["n"] == len(segments):
                set_state(doc.id, progress=PARSE_END + int((EXTRACT_END - PARSE_END) * done["n"] / len(segments)))

        if settings.llm_available:
            llm_records = extract_segments(segments, doc.original_filename, on_done=tick)
            records.extend(llm_records)
            info["extractor"] = f"llm:{settings.llm_label}"
            used = Counter(r.model_name or r.method for r in llm_records)
            if used:
                info["models_used"] = dict(used)
            fallbacks = sum(1 for r in llm_records if r.method == "heuristic")
            if fallbacks:
                info["heuristic_fallbacks"] = fallbacks
        else:
            for seg in segments:
                records.extend(heuristic_extract(seg))
                tick()
            info["extractor"] = "heuristic (LLM not configured)"
    return records


def _save_invoices(doc: Document, records: list[ExtractedInvoice]) -> list[uuid.UUID]:
    ids = []
    with sync_session() as s:
        for i, r in enumerate(records):
            d = parse_date(r.invoice_date) if r.invoice_date else None
            inv = Invoice(
                document_id=doc.id, owner_id=doc.owner_id, sequence=i, source_ref=r.source_ref,
                page_start=r.page_start, page_end=r.page_end, document_kind=r.document_kind,
                invoice_number=(r.invoice_number or None) and r.invoice_number[:128],
                invoice_number_norm=normalize_invoice_number(r.invoice_number),
                invoice_date=d, supplier_name=r.supplier_name and r.supplier_name[:512],
                supplier_name_norm=normalize_name(r.supplier_name),
                customer_name=r.customer_name and r.customer_name[:512],
                subtotal=r.subtotal, tax=r.tax, total=r.total, currency=r.currency,
                line_items=json_safe(r.line_items), field_confidence=json_safe(r.field_confidence),
                uncertain_fields=r.uncertain_fields,
                raw_extraction=json_safe({**r.raw, "evidence": r.evidence,
                                          "extracted": r.model_dump(exclude={"raw"})}),
                extraction_method=r.method, model_name=r.model_name,
            )
            s.add(inv)
            s.flush()
            ids.append(inv.id)
    return ids


def _validate(doc: Document, invoice_ids: list[uuid.UUID], pages: list[PageText], info: dict) -> bool:
    """Validate every invoice + document-level checks. Returns True if anything needs review."""
    needs_review = False
    counts: dict[str, int] = {}
    with sync_session() as s:
        for iid in invoice_ids:
            inv = s.get(Invoice, iid)
            for vi in validate_and_store(s, inv):
                counts[vi.code] = counts.get(vi.code, 0) + 1
            needs_review |= inv.needs_review

        def doc_issue(code, sev, msg, details=None):
            nonlocal needs_review
            s.add(ValidationIssue(document_id=doc.id, code=code, severity=sev, message=msg, details=details or {}))
            counts[code] = counts.get(code, 0) + 1
            needs_review |= sev in (Severity.error, Severity.warning)

        dup = s.execute(select(Document.id, Document.original_filename).where(
            Document.owner_id == doc.owner_id, Document.sha256 == doc.sha256, Document.id != doc.id,
            # files uploaded in the same request share created_at: break the tie by id so one is flagged
            or_(Document.created_at < doc.created_at,
                and_(Document.created_at == doc.created_at, Document.id < doc.id)))).first()
        if dup:
            doc_issue("DUPLICATE_FILE", Severity.warning,
                      f"An identical file was uploaded before ('{dup.original_filename}')",
                      {"document_id": str(dup.id)})
        failed_pages = [p.page_number for p in pages if p.method == "failed"]
        if failed_pages:
            doc_issue("PAGE_PROCESSING_FAILED", Severity.warning,
                      f"{len(failed_pages)} page(s) could not be read: {failed_pages[:20]}",
                      {"pages": failed_pages})
        low = [p.page_number for p in pages if p.ocr_confidence is not None
               and p.ocr_confidence < settings.low_confidence_threshold]
        if low:
            doc_issue("LOW_OCR_QUALITY", Severity.warning,
                      f"OCR confidence is low on {len(low)} page(s): {low[:20]}", {"pages": low})
        if not invoice_ids:
            doc_issue("NO_INVOICE_FOUND", Severity.warning,
                      "No invoice or receipt could be extracted from this document")
    info["issues"] = counts
    return needs_review


def _index(doc: Document, invoice_ids: list[uuid.UUID], pages: list[PageText], info: dict) -> None:
    if not settings.embeddings_available:
        info["message"] = "Embeddings disabled (EMBEDDING_PROVIDER=none or no GOOGLE_API_KEY) — keyword search only"
        return
    chunks: list[DocumentChunk] = []
    for p in pages:
        for j, c in enumerate(embeddings.chunk_text(p.text)):
            chunks.append(DocumentChunk(document_id=doc.id, owner_id=doc.owner_id, page_number=p.page_number,
                                        chunk_index=j, kind="page",
                                        content=f"[{doc.original_filename} p.{p.page_number}] {c}"))
    with sync_session() as s:
        for iid in invoice_ids:
            inv = s.get(Invoice, iid)
            items = "; ".join(filter(None, (li.get("description") for li in (inv.line_items or [])[:30])))
            summary = (f"Invoice {inv.invoice_number or '(no number)'} from {inv.supplier_name or 'unknown supplier'}"
                       f" to {inv.customer_name or 'unknown customer'}, dated {inv.invoice_date or 'unknown'},"
                       f" total {inv.total if inv.total is not None else 'unknown'} {inv.currency or ''}."
                       f" Items: {items}")
            chunks.append(DocumentChunk(document_id=doc.id, owner_id=doc.owner_id, invoice_id=iid,
                                        page_number=inv.page_start, chunk_index=0, kind="invoice",
                                        content=summary))
    if not chunks:
        return
    vectors = embeddings.embed_texts([c.content for c in chunks], title=doc.original_filename)
    for c, v in zip(chunks, vectors):
        c.embedding = v
    with sync_session() as s:
        s.add_all(chunks)
    info.update(chunks=len(chunks), model=settings.embedding_label, message=f"{len(chunks)} chunks embedded")


def finalize(doc_id: uuid.UUID) -> DocumentStatus:
    doc = _load(doc_id)
    pages = _page_texts(doc_id)
    # leftover 'pending' pages (e.g. an OCR sub-task crashed) count as failed pages
    pages = [p if p.method != "pending" else PageText(p.page_number, p.text, "failed", error="not processed")
             for p in pages]
    if not any(p.text.strip() for p in pages):
        raise DocumentProcessingError(
            "No text could be extracted from the document (blank, unreadable or failed OCR on every page)")

    with stage(doc_id, "extract", PARSE_END) as info:
        records = _extract(doc, pages, info)
        invoice_ids = _save_invoices(doc, records)
        info["invoices"] = len(invoice_ids)
        info["message"] = f"{len(invoice_ids)} invoice record(s) extracted from {info.get('segments', 0)} segment(s)"
    set_state(doc_id, invoice_count=len(invoice_ids))

    with stage(doc_id, "validate", EXTRACT_END) as info:
        needs_review = _validate(doc, invoice_ids, pages, info)
        info["message"] = f"{sum(info['issues'].values())} issue(s)" + (" — needs review" if needs_review else "")

    try:
        with stage(doc_id, "index", VALIDATE_END) as info:
            _index(doc, invoice_ids, pages, info)
    except Exception as exc:  # search indexing is best-effort; don't fail the document
        log.warning("Indexing failed for %s: %s", doc_id, exc)

    status = DocumentStatus.needs_review if needs_review else DocumentStatus.completed
    now = datetime.now(UTC)
    with sync_session() as s:
        d = s.get(Document, doc_id)
        d.status, d.progress, d.stage, d.completed_at = status, 100, "done", now
        if d.started_at:
            d.processing_ms = int((now - d.started_at).total_seconds() * 1000)
        s.add(ProcessingEvent(document_id=doc_id, stage="pipeline", status="completed",
                              message=f"Finished with status '{status.value}'", attempt=d.attempts,
                              duration_ms=d.processing_ms))
    return status


def run_inline(doc_id: uuid.UUID) -> DocumentStatus:
    """Run the full pipeline in-process (used by the evaluation harness and tests)."""
    try:
        pending = start_and_parse(doc_id)
        if pending:
            ocr_pages(doc_id, pending)
        return finalize(doc_id)
    except DocumentProcessingError as exc:
        mark_failed(doc_id, str(exc))
        return DocumentStatus.failed


def stored_path(doc: Document) -> Path:
    return resolve_stored(doc.stored_path)
