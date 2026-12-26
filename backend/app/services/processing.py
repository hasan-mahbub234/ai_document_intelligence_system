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
from app.extraction.normalize import json_safe, money, normalize_invoice_number, normalize_name, parse_date
from app.extraction.schemas import ExtractedInvoice
from app.extraction.segmentation import Segment, segment_pages
from app.models import (
    Document,
    DocumentChunk,
    DocumentPage,
    DocumentStatus,
    ExtractionRun,
    FileType,
    Invoice,
    InvoiceStatus,
    ProcessingEvent,
    Severity,
    ValidationIssue,
)
from app.pipeline import image as image_pipeline
from app.pipeline import pdf as pdf_pipeline
from app.pipeline.spreadsheet import parse_spreadsheet
from app.pipeline.types import DocumentProcessingError, PageText
from app.services import embeddings
from app.services.reviews import reapply_reviews, snapshot_reviews
from app.services.storage import resolve_stored
from app.services.validation import validate_and_store

log = logging.getLogger(__name__)

PARSE_END, EXTRACT_END, VALIDATE_END = 60, 85, 92


class SupersededRun(Exception):
    """A newer run of the same document started (redelivered message, forced reprocess): stop
    writing. Celery delivers at least once, so two runs of one document can overlap; every write
    checks the run token (the attempt number taken when the run began) under a row lock."""


def _check_run(s, doc_id: uuid.UUID, run: int | None) -> None:
    if run is None:  # callers without a token (old queued messages, direct calls in tests)
        return
    current = s.scalar(select(Document.attempts).where(Document.id == doc_id).with_for_update())
    if current != run:
        raise SupersededRun(f"run {run} of document {doc_id} was superseded by run {current}")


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


def _store_pages(doc_id: uuid.UUID, pages: list[PageText], run: int | None = None) -> None:
    with sync_session() as s:
        _check_run(s, doc_id, run)
        for p in pages:
            s.add(DocumentPage(document_id=doc_id, page_number=p.page_number, sheet_name=p.sheet_name,
                               text=p.text, method=p.method, ocr_confidence=p.ocr_confidence,
                               quality=p.quality, error=p.error))


def _update_page(doc_id: uuid.UUID, p: PageText, run: int | None = None) -> None:
    with sync_session() as s:
        _check_run(s, doc_id, run)
        s.execute(update(DocumentPage)
                  .where(DocumentPage.document_id == doc_id, DocumentPage.page_number == p.page_number)
                  .values(text=p.text, method=p.method, ocr_confidence=p.ocr_confidence,
                          quality=p.quality, error=p.error))
        total = s.scalar(select(func.count()).where(DocumentPage.document_id == doc_id)) or 1
        done = s.scalar(select(func.count()).where(DocumentPage.document_id == doc_id,
                                                   DocumentPage.method != "pending")) or 0
        s.execute(update(Document).where(Document.id == doc_id)
                  .values(progress=5 + int((PARSE_END - 5) * done / total)))


def should_process(doc_id: uuid.UUID) -> bool:
    """False for a stale duplicate message: the document already finished (re-processing always
    sets the status back to queued first)."""
    with sync_session() as s:
        status = s.scalar(select(Document.status).where(Document.id == doc_id))
    if status is None:
        raise LookupError(f"Document {doc_id} not found")
    return status in (DocumentStatus.queued, DocumentStatus.processing)


def mark_failed(doc_id: uuid.UUID, message: str, stage_name: str | None = None, run: int | None = None) -> None:
    now = datetime.now(UTC)
    with sync_session() as s:
        doc = s.scalar(select(Document).where(Document.id == doc_id).with_for_update())
        if doc is None or (run is not None and doc.attempts != run):
            return  # a newer run owns the document now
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
    return begin_run(doc_id)[0]


def begin_run(doc_id: uuid.UUID) -> tuple[list[int], int]:
    """Start a run: take a new run token (attempt number) under a row lock, reset previous results,
    extract text. Returns (PDF page numbers still needing OCR, run token)."""
    now = datetime.now(UTC)
    with sync_session() as s:
        doc = s.scalar(select(Document).where(Document.id == doc_id).with_for_update())
        if doc is None:
            raise LookupError(f"Document {doc_id} not found")
        doc.status = DocumentStatus.processing
        doc.attempts = (doc.attempts or 0) + 1
        run = doc.attempts
        doc.started_at, doc.completed_at = now, None
        doc.progress, doc.stage, doc.error_message = 1, "parse", None
        doc.invoice_count = 0
        # keep human reviews: snapshot them before the invoices go (re-applied in finalize). If an earlier
        # run already took a snapshot and crashed before consuming it, its invoices are gone: keep that one.
        carried = snapshot_reviews(s, doc_id)
        meta = dict(doc.meta or {})
        if carried:
            meta["carried_reviews"] = carried
        doc.meta = meta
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
            _store_pages(doc_id, pages, run)
            set_state(doc_id, page_count=len(pages),
                      progress=5 + int((PARSE_END - 5) * (len(pages) - len(ocr_needed)) / max(1, len(pages))))
            info.update(pages=len(pages), digital_pages=len(pages) - len(ocr_needed), ocr_pages=len(ocr_needed),
                        message=f"{len(pages)} pages: {len(pages) - len(ocr_needed)} digital, "
                                f"{len(ocr_needed)} need OCR")
            return ocr_needed, run
        if doc.file_type == FileType.image:
            n = image_pipeline.count_frames(path)
            set_state(doc_id, page_count=n)
            _store_pages(doc_id, [PageText(i + 1, "", "pending") for i in range(n)], run)
            image_pipeline.ocr_image_file(path, on_page=lambda p: _update_page(doc_id, p, run))
            info.update(pages=n, ocr_pages=n, message=f"OCR on {n} image frame(s)")
            return [], run
        kind = {FileType.xlsx: "xlsx", FileType.xls: "xls", FileType.csv: "csv"}[doc.file_type]
        tables, pages = parse_spreadsheet(path, kind)
        _store_pages(doc_id, pages, run)
        set_state(doc_id, page_count=len(pages), progress=PARSE_END,
                  meta={**(doc.meta or {}), "sheets": [
                      {"name": t.name, "rows": int(len(t.df)), "columns": [str(c) for c in t.df.columns][:50],
                       "header_row": t.header_row} for t in tables]})
        info.update(sheets=len(tables), pages=len(pages),
                    message=f"{len(tables)} sheet(s), {sum(len(t.df) for t in tables)} data rows")
        return [], run


def ocr_pages(doc_id: uuid.UUID, page_numbers: list[int], run: int | None = None) -> None:
    doc = _load(doc_id)
    path = resolve_stored(doc.stored_path)
    t0 = time.perf_counter()
    results = pdf_pipeline.ocr_pages(path, page_numbers, on_page=lambda p: _update_page(doc_id, p, run))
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


def _save_invoices(doc: Document, records: list[ExtractedInvoice], run: int | None = None) -> list[uuid.UUID]:
    ids = []
    with sync_session() as s:
        _check_run(s, doc.id, run)
        # a retried finalize of this same run must not duplicate what an earlier attempt saved
        s.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc.id))
        s.execute(delete(ValidationIssue).where(ValidationIssue.document_id == doc.id))
        s.execute(delete(Invoice).where(Invoice.document_id == doc.id))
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
                subtotal=money(r.subtotal), tax=money(r.tax), total=money(r.total), currency=r.currency,
                discount=money(r.discount), shipping=money(r.shipping), other_charges=money(r.other_charges),
                due_date=parse_date(r.due_date) if r.due_date else None,
                payment_terms=r.payment_terms and r.payment_terms[:255],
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


def _validate(doc: Document, invoice_ids: list[uuid.UUID], pages: list[PageText], info: dict,
              run: int | None = None) -> bool:
    """Validate every invoice + document-level checks. Returns True if anything needs review."""
    needs_review = False
    counts: dict[str, int] = {}
    with sync_session() as s:
        _check_run(s, doc.id, run)
        for iid in invoice_ids:
            inv = s.get(Invoice, iid)
            for vi in validate_and_store(s, inv):
                counts[vi.code] = counts.get(vi.code, 0) + 1
                if inv.status == InvoiceStatus.approved:
                    vi.resolved = True  # approval carried over unchanged: its issues were already reviewed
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


def _index(doc: Document, invoice_ids: list[uuid.UUID], pages: list[PageText], info: dict,
           run: int | None = None) -> None:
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
        _check_run(s, doc.id, run)
        s.add_all(chunks)
    info.update(chunks=len(chunks), model=settings.embedding_label, message=f"{len(chunks)} chunks embedded")


def _reapply_reviews(doc_id: uuid.UUID, invoice_ids: list[uuid.UUID], run: int | None) -> dict:
    with sync_session() as s:
        _check_run(s, doc_id, run)
        d = s.scalar(select(Document).where(Document.id == doc_id).with_for_update())
        # read, don't consume: the snapshot is removed only when the run completes, so a retried finalize
        # (transient error after this point) re-applies it to its own fresh invoices
        reviews = (d.meta or {}).get("carried_reviews") or []
        summary = reapply_reviews(s, doc_id, reviews, invoice_ids)
        if reviews:
            s.add(ProcessingEvent(
                document_id=doc_id, stage="review", status="info", attempt=d.attempts,
                message=f"Re-applied {summary['reapplied_fields']} human correction(s) to the new extraction"
                        + (f"; {summary['conflicts']} conflict(s)" if summary["conflicts"] else "")
                        + (f"; {summary['not_reapplied']} reviewed invoice(s) not matched"
                           if summary["not_reapplied"] else ""),
                details=summary))
        return summary


def _usage_totals(records: list[ExtractedInvoice]) -> dict:
    """Token totals per run; invoices from the same segment share one LLM call, so count each call once."""
    seen, totals = set(), {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "llm_calls": 0}
    for r in records:
        u = (r.raw or {}).get("usage") or {}
        key = r.source_ref
        if not u or key in seen:
            continue
        seen.add(key)
        totals["llm_calls"] += 1
        for k in ("input_tokens", "output_tokens", "total_tokens"):
            totals[k] += int(u.get(k) or 0)
    return totals


def _record_run(s, doc: Document, run: int | None, status: DocumentStatus, records: list[ExtractedInvoice],
                extract_info: dict, issue_counts: dict, review_summary: dict) -> None:
    """Append this run's output to the immutable extraction history."""
    from app.extraction.prompts import PROMPT_VERSION
    from app.extraction.schemas import SCHEMA_VERSION

    usage = _usage_totals(records)
    for k in ("models_used", "heuristic_fallbacks"):
        if extract_info.get(k):
            usage[k] = extract_info[k]
    s.add(ExtractionRun(
        document_id=doc.id, owner_id=doc.owner_id, run=run if run is not None else (doc.attempts or 0),
        extractor=(extract_info.get("extractor") or "")[:255] or None,
        prompt_version=PROMPT_VERSION, schema_version=SCHEMA_VERSION, status=status.value,
        invoice_count=len(records),
        records=json_safe([{**r.model_dump(exclude={"raw"}),
                            "llm_output": (r.raw or {}).get("llm_output"),
                            "llm_error": (r.raw or {}).get("llm_error"),
                            "ungrounded_fields": (r.raw or {}).get("ungrounded_fields", [])} for r in records]),
        issues=issue_counts, usage=usage, reviews=review_summary or {}))


def finalize(doc_id: uuid.UUID, run: int | None = None) -> DocumentStatus:
    doc = _load(doc_id)
    if doc.status != DocumentStatus.processing:
        # a redelivered finalize for a run that already completed: re-extracting now would replace
        # invoices (and any review made since) — leave the finished result alone
        log.info("finalize skipped for %s: status is already %s", doc_id, doc.status.value)
        return doc.status
    pages = _page_texts(doc_id)
    # leftover 'pending' pages (e.g. an OCR sub-task crashed) count as failed pages
    pages = [p if p.method != "pending" else PageText(p.page_number, p.text, "failed", error="not processed")
             for p in pages]
    if not any(p.text.strip() for p in pages):
        raise DocumentProcessingError(
            "No text could be extracted from the document (blank, unreadable or failed OCR on every page)")

    with stage(doc_id, "extract", PARSE_END) as info:
        records = _extract(doc, pages, info)
        extract_info = info
        invoice_ids = _save_invoices(doc, records, run)
        review_summary = _reapply_reviews(doc_id, invoice_ids, run)
        if review_summary.get("carried"):
            info["reviews"] = review_summary
        info["invoices"] = len(invoice_ids)
        info["message"] = f"{len(invoice_ids)} invoice record(s) extracted from {info.get('segments', 0)} segment(s)"
    set_state(doc_id, invoice_count=len(invoice_ids))

    with stage(doc_id, "validate", EXTRACT_END) as info:
        needs_review = _validate(doc, invoice_ids, pages, info, run)
        needs_review |= bool(review_summary.get("not_reapplied"))
        issue_counts = dict(info.get("issues") or {})
        info["message"] = f"{sum(info['issues'].values())} issue(s)" + (" — needs review" if needs_review else "")

    try:
        with stage(doc_id, "index", VALIDATE_END) as info:
            _index(doc, invoice_ids, pages, info, run)
    except SupersededRun:
        raise
    except Exception as exc:  # search indexing is best-effort; don't fail the document
        log.warning("Indexing failed for %s: %s", doc_id, exc)

    status = DocumentStatus.needs_review if needs_review else DocumentStatus.completed
    now = datetime.now(UTC)
    with sync_session() as s:
        _check_run(s, doc_id, run)
        d = s.get(Document, doc_id)
        d.status, d.progress, d.stage, d.completed_at = status, 100, "done", now
        if d.started_at:
            d.processing_ms = int((now - d.started_at).total_seconds() * 1000)
        if "carried_reviews" in (d.meta or {}):
            d.meta = {k: v for k, v in d.meta.items() if k != "carried_reviews"}
        _record_run(s, d, run, status, records, extract_info, issue_counts, review_summary)
        s.add(ProcessingEvent(document_id=doc_id, stage="pipeline", status="completed",
                              message=f"Finished with status '{status.value}'", attempt=d.attempts,
                              duration_ms=d.processing_ms))
    return status


def run_inline(doc_id: uuid.UUID) -> DocumentStatus:
    """Run the full pipeline in-process (used by the evaluation harness and tests)."""
    try:
        pending, run = begin_run(doc_id)
        if pending:
            ocr_pages(doc_id, pending, run)
        return finalize(doc_id, run)
    except DocumentProcessingError as exc:
        mark_failed(doc_id, str(exc))
        return DocumentStatus.failed


def stored_path(doc: Document) -> Path:
    return resolve_stored(doc.stored_path)
