import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import get_current_user, rate_limit
from app.core.config import settings
from app.db.session import get_db
from app.models import (
    Document,
    DocumentPage,
    DocumentStatus,
    ExtractionRun,
    FileType,
    Invoice,
    InvoiceStatus,
    ProcessingEvent,
    User,
    ValidationIssue,
)
from app.pipeline.filetypes import ALLOWED_EXTENSIONS, UnsupportedFileError, detect_file_type
from app.schemas.api import (
    DocumentDetailOut,
    DocumentOut,
    DocumentStatusOut,
    EventOut,
    ExtractionRunOut,
    InvoiceOut,
    IssueOut,
    Page,
    PageOut,
    StatsOut,
    UploadRejected,
    UploadResponse,
)
from app.services.storage import FileTooLargeError, delete_stored, resolve_stored, save_upload

log = logging.getLogger(__name__)
router = APIRouter(prefix="/documents", tags=["documents"])

REPROCESSABLE = {DocumentStatus.failed, DocumentStatus.completed, DocumentStatus.needs_review}
STALE_AFTER = timedelta(minutes=30)


async def enqueue(db: AsyncSession, doc: Document) -> None:
    from app.workers.tasks import process_document

    try:
        # .delay() is blocking I/O (and runs the whole pipeline in eager/test mode): keep it off the loop
        res = await asyncio.to_thread(process_document.delay, str(doc.id))
        doc.task_id = res.id
        log.info("Queued document %s as task %s", doc.id, res.id)  # links this request id to the worker logs
    except Exception as exc:  # broker unavailable
        log.exception("Failed to enqueue %s", doc.id)
        doc.status = DocumentStatus.failed
        doc.error_message = f"Could not queue the job (queue unavailable): {exc}"
    await db.commit()


async def get_owned_document(doc_id: uuid.UUID, user: User, db: AsyncSession, *options) -> Document:
    doc = await db.scalar(select(Document).where(Document.id == doc_id, Document.owner_id == user.id).options(*options))
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc


def _safe_name(name: str | None) -> str:
    base = Path(name or "upload").name.replace("\x00", "")
    return base[:255] or "upload"


@router.post("", response_model=UploadResponse, status_code=status.HTTP_202_ACCEPTED,
             dependencies=[Depends(rate_limit("upload", "upload_rate_limit_per_minute"))],
             summary="Upload one or more documents (PDF, JPG, PNG, TIFF, XLSX, XLS, CSV)")
async def upload_documents(
    files: list[UploadFile] = File(..., description="Files to process"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if len(files) > settings.max_files_per_upload:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            f"At most {settings.max_files_per_upload} files per upload")
    accepted: list[Document] = []
    rejected: list[UploadRejected] = []
    for f in files:
        name = _safe_name(f.filename)
        ext = Path(name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            rejected.append(UploadRejected(filename=name, reason=f"Unsupported file type '{ext or '(none)'}'"))
            continue
        try:
            stored = await save_upload(f, user.id, ext)
        except FileTooLargeError as exc:
            rejected.append(UploadRejected(filename=name, reason=str(exc)))
            continue
        try:
            detected = detect_file_type(stored.path, name)
        except UnsupportedFileError as exc:
            stored.path.unlink(missing_ok=True)
            rejected.append(UploadRejected(filename=name, reason=str(exc)))
            continue
        doc = Document(owner_id=user.id, original_filename=name, stored_path=str(stored.path),
                       file_type=detected.file_type, mime_type=detected.mime_type, size_bytes=stored.size,
                       sha256=stored.sha256, status=DocumentStatus.queued, stage="queued", progress=0,
                       meta={"detected_kind": detected.kind})
        db.add(doc)
        await db.flush()
        db.add(ProcessingEvent(document_id=doc.id, stage="upload", status="completed",
                               message=f"Uploaded {name} ({stored.size:,} bytes, {detected.kind})",
                               details={"sha256": stored.sha256}, attempt=0))
        accepted.append(doc)
    await db.commit()
    for doc in accepted:
        await enqueue(db, doc)
    for doc in accepted:
        await db.refresh(doc)
    if not accepted and rejected and len(rejected) == len(files):
        # every file was rejected: report as a client error, with the per-file reasons
        all_types = all("Unsupported" in r.reason or "does not match" in r.reason or "looks like" in r.reason
                        or "empty" in r.reason for r in rejected)
        code = status.HTTP_415_UNSUPPORTED_MEDIA_TYPE if all_types else status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
        raise HTTPException(code, detail={"message": "No files were accepted",
                                          "rejected": [r.model_dump() for r in rejected]})
    return UploadResponse(accepted=[DocumentOut.model_validate(d) for d in accepted], rejected=rejected)


@router.get("", response_model=Page)
async def list_documents(
    status_: DocumentStatus | None = Query(None, alias="status"),
    file_type: FileType | None = None,
    q: str | None = Query(None, max_length=200, description="Filename contains"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(Document).where(Document.owner_id == user.id)
    if status_:
        stmt = stmt.where(Document.status == status_)
    if file_type:
        stmt = stmt.where(Document.file_type == file_type)
    if q:
        stmt = stmt.where(Document.original_filename.ilike(f"%{q.replace('%', r'\%').replace('_', r'\_')}%"))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(Document.created_at.desc())
                             .offset((page - 1) * page_size).limit(page_size))).all()
    return Page(items=[DocumentOut.model_validate(r) for r in rows], total=total or 0, page=page, page_size=page_size)


@router.get("/stats", response_model=StatsOut)
async def stats(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    by_status = dict((await db.execute(select(Document.status, func.count()).where(Document.owner_id == user.id)
                                       .group_by(Document.status))).all())
    by_type = dict((await db.execute(select(Document.file_type, func.count()).where(Document.owner_id == user.id)
                                     .group_by(Document.file_type))).all())
    inv_total = await db.scalar(select(func.count()).where(Invoice.owner_id == user.id)) or 0
    inv_review = await db.scalar(select(func.count()).where(Invoice.owner_id == user.id, Invoice.needs_review)) or 0
    inv_approved = await db.scalar(select(func.count()).where(
        Invoice.owner_id == user.id, Invoice.status == InvoiceStatus.approved)) or 0
    amounts = (await db.execute(select(Invoice.currency, func.sum(Invoice.total))
                                .where(Invoice.owner_id == user.id, Invoice.total.isnot(None))
                                .group_by(Invoice.currency))).all()
    avg_ms = await db.scalar(select(func.avg(Document.processing_ms)).where(
        Document.owner_id == user.id, Document.status.in_([DocumentStatus.completed, DocumentStatus.needs_review])))
    issues = (await db.execute(
        select(ValidationIssue.code, func.count())
        .join(Document, Document.id == ValidationIssue.document_id)
        .outerjoin(Invoice, Invoice.id == ValidationIssue.invoice_id)
        .where(Document.owner_id == user.id, ValidationIssue.resolved.is_(False),
               (Invoice.id.is_(None)) | (Invoice.needs_review.is_(True)))
        .group_by(ValidationIssue.code))).all()
    return StatsOut(
        documents_total=sum(by_status.values()),
        by_status={k.value: v for k, v in by_status.items()},
        by_type={k.value: v for k, v in by_type.items()},
        invoices_total=inv_total, invoices_needing_review=inv_review, invoices_approved=inv_approved,
        total_amount_by_currency={(c or "UNKNOWN"): float(s or 0) for c, s in amounts},
        avg_processing_ms=float(avg_ms) if avg_ms is not None else None,
        open_issues_by_code=dict(issues),
    )


@router.post("/reprocess-failed", response_model=list[DocumentOut],
             summary="Re-queue every failed document of the current user")
async def reprocess_failed(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    docs = (await db.scalars(select(Document).where(Document.owner_id == user.id,
                                                    Document.status == DocumentStatus.failed))).all()
    for d in docs:
        _reset_for_reprocess(d)
        db.add(ProcessingEvent(document_id=d.id, stage="reprocess", status="info",
                               message="Re-queued (bulk reprocess of failed jobs)", attempt=d.attempts))
    await db.commit()
    for d in docs:
        await enqueue(db, d)
        await db.refresh(d)
    return [DocumentOut.model_validate(d) for d in docs]


def _reset_for_reprocess(doc: Document) -> None:
    doc.status, doc.stage, doc.progress, doc.error_message = DocumentStatus.queued, "queued", 0, None


@router.get("/{doc_id}", response_model=DocumentDetailOut)
async def get_document(doc_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    doc = await get_owned_document(
        doc_id, user, db,
        selectinload(Document.invoices).selectinload(Invoice.issues),
        selectinload(Document.issues),
    )
    return DocumentDetailOut(
        **DocumentOut.model_validate(doc).model_dump(),
        meta=doc.meta or {},
        invoices=[InvoiceOut.model_validate(i) for i in doc.invoices],
        document_issues=[IssueOut.model_validate(i) for i in doc.issues if i.invoice_id is None],
    )


@router.get("/{doc_id}/status", response_model=DocumentStatusOut)
async def get_status(doc_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await get_owned_document(doc_id, user, db)


@router.get("/{doc_id}/results", response_model=list[InvoiceOut],
            summary="Structured extraction results (JSON) for a document")
async def get_results(doc_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    doc = await get_owned_document(doc_id, user, db, selectinload(Document.invoices).selectinload(Invoice.issues))
    return doc.invoices


@router.get("/{doc_id}/pages", response_model=Page)
async def get_pages(
    doc_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await get_owned_document(doc_id, user, db)
    total = await db.scalar(select(func.count()).where(DocumentPage.document_id == doc_id))
    rows = (await db.scalars(select(DocumentPage).where(DocumentPage.document_id == doc_id)
                             .order_by(DocumentPage.page_number)
                             .offset((page - 1) * page_size).limit(page_size))).all()
    return Page(items=[PageOut.model_validate(r) for r in rows], total=total or 0, page=page, page_size=page_size)


@router.get("/{doc_id}/events", response_model=list[EventOut], summary="Processing history")
async def get_events(doc_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await get_owned_document(doc_id, user, db)
    rows = (await db.scalars(select(ProcessingEvent).where(ProcessingEvent.document_id == doc_id)
                             .order_by(ProcessingEvent.created_at))).all()
    return rows


@router.get("/{doc_id}/extractions", response_model=list[ExtractionRunOut],
            summary="Extraction history: what every processing run produced (newest first)")
async def get_extractions(doc_id: uuid.UUID, user: User = Depends(get_current_user),
                          db: AsyncSession = Depends(get_db)):
    await get_owned_document(doc_id, user, db)
    rows = (await db.scalars(select(ExtractionRun).where(ExtractionRun.document_id == doc_id,
                                                         ExtractionRun.owner_id == user.id)
                             .order_by(ExtractionRun.run.desc()))).all()
    return rows


@router.get("/{doc_id}/file", summary="Download / preview the original file")
async def get_file(doc_id: uuid.UUID, inline: bool = False, user: User = Depends(get_current_user),
                   db: AsyncSession = Depends(get_db)):
    doc = await get_owned_document(doc_id, user, db)
    try:
        path = resolve_stored(doc.stored_path)
    except PermissionError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found") from None
    if not path.exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
    previewable = doc.file_type in (FileType.pdf, FileType.image) and doc.mime_type != "image/tiff"
    disposition = "inline" if inline and previewable else "attachment"
    headers = {"Cache-Control": "private, max-age=300"}
    if doc.file_type != FileType.pdf:
        # images/spreadsheets never need to run anything; PDFs are exempt so the browser's
        # built-in viewer can render them inline (it is blocked by a sandbox CSP)
        headers["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; sandbox"
    return FileResponse(path, media_type=doc.mime_type, filename=doc.original_filename,
                        content_disposition_type=disposition, headers=headers)


@router.post("/{doc_id}/reprocess", response_model=DocumentOut, summary="Re-run processing (e.g. a failed job)")
async def reprocess(doc_id: uuid.UUID, force: bool = False, user: User = Depends(get_current_user),
                    db: AsyncSession = Depends(get_db)):
    doc = await get_owned_document(doc_id, user, db)
    stale = doc.updated_at and datetime.now(UTC) - doc.updated_at > STALE_AFTER
    if doc.status not in REPROCESSABLE and not (force or stale):
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Document is currently '{doc.status.value}'; wait for it to finish or use force=true")
    _reset_for_reprocess(doc)
    db.add(ProcessingEvent(document_id=doc.id, stage="reprocess", status="info",
                           message=f"Re-queued by {user.email}", attempt=doc.attempts))
    await db.commit()
    await enqueue(db, doc)
    await db.refresh(doc)
    return doc


@router.delete("/{doc_id}", status_code=204)
async def delete_document(doc_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    doc = await get_owned_document(doc_id, user, db)
    path = doc.stored_path
    await db.delete(doc)
    await db.commit()
    delete_stored(path)
