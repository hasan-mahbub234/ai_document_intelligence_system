import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy import case, func, select
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, selectinload

from app.api.deps import get_current_user
from app.db.session import get_db
from app.extraction.normalize import normalize_invoice_number, normalize_name
from app.models import (
    Correction,
    Document,
    DocumentStatus,
    Invoice,
    InvoiceStatus,
    ProcessingEvent,
    Severity,
    User,
    ValidationIssue,
)
from app.schemas.api import ApproveRequest, CorrectionOut, InvoiceCorrection, InvoiceListItem, InvoiceOut, Page
from app.services.reviews import REVIEWABLE, drop_conflict, to_json
from app.services.validation import validate_and_store

router = APIRouter(prefix="/invoices", tags=["invoices"])

EDITABLE = REVIEWABLE

STALE = "This invoice was changed by someone else (or re-processed) since you loaded it. Reload and try again."


def _check_version(inv: Invoice, expected: int | None) -> None:
    if expected is not None and expected != inv.version:
        raise HTTPException(status.HTTP_409_CONFLICT, STALE)


async def _commit(db: AsyncSession) -> None:
    """Commit; a concurrent writer that bumped the version first turns this into a 409."""
    try:
        await db.commit()
    except StaleDataError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, STALE) from None


def _like(v: str) -> str:
    return "%" + v.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"


@router.get("", response_model=Page, summary="List / filter extracted invoices (keyword filtering)")
async def list_invoices(
    q: str | None = Query(None, max_length=200, description="Matches number, supplier or customer"),
    supplier: str | None = Query(None, max_length=200),
    customer: str | None = Query(None, max_length=200),
    invoice_number: str | None = Query(None, max_length=128),
    currency: str | None = Query(None, min_length=3, max_length=3),
    date_from: date | None = None,
    date_to: date | None = None,
    min_total: Decimal | None = None,
    max_total: Decimal | None = None,
    needs_review: bool | None = None,
    status_: InvoiceStatus | None = Query(None, alias="status"),
    document_id: uuid.UUID | None = None,
    sort: str = Query("-created_at", pattern=r"^-?(created_at|invoice_date|total|supplier_name)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    issue_count = (select(func.count()).where(ValidationIssue.invoice_id == Invoice.id)
                   .correlate(Invoice).scalar_subquery())
    error_count = (select(func.count()).where(ValidationIssue.invoice_id == Invoice.id,
                                              ValidationIssue.severity == Severity.error)
                   .correlate(Invoice).scalar_subquery())
    stmt = (select(Invoice, Document.original_filename, issue_count.label("ic"), error_count.label("ec"))
            .join(Document, Document.id == Invoice.document_id)
            .where(Invoice.owner_id == user.id))
    if q:
        stmt = stmt.where(Invoice.invoice_number.ilike(_like(q)) | Invoice.supplier_name.ilike(_like(q))
                          | Invoice.customer_name.ilike(_like(q)) | Document.original_filename.ilike(_like(q)))
    if supplier:
        stmt = stmt.where(Invoice.supplier_name.ilike(_like(supplier)))
    if customer:
        stmt = stmt.where(Invoice.customer_name.ilike(_like(customer)))
    if invoice_number:
        stmt = stmt.where(Invoice.invoice_number_norm.like(_like(normalize_invoice_number(invoice_number) or "")))
    if currency:
        stmt = stmt.where(Invoice.currency == currency.upper())
    if date_from:
        stmt = stmt.where(Invoice.invoice_date >= date_from)
    if date_to:
        stmt = stmt.where(Invoice.invoice_date <= date_to)
    if min_total is not None:
        stmt = stmt.where(Invoice.total >= min_total)
    if max_total is not None:
        stmt = stmt.where(Invoice.total <= max_total)
    if needs_review is not None:
        stmt = stmt.where(Invoice.needs_review.is_(needs_review))
    if status_:
        stmt = stmt.where(Invoice.status == status_)
    if document_id:
        stmt = stmt.where(Invoice.document_id == document_id)

    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    col = getattr(Invoice, sort.lstrip("-"))
    order = col.desc().nulls_last() if sort.startswith("-") else col.asc().nulls_last()
    if needs_review:
        # review queue: invoices with hard errors first
        stmt = stmt.order_by(case((error_count > 0, 0), else_=1), order)
    else:
        stmt = stmt.order_by(order)
    rows = (await db.execute(stmt.offset((page - 1) * page_size).limit(page_size))).all()
    items = []
    for inv, fname, ic, ec in rows:
        item = InvoiceListItem.model_validate(inv)
        item.document_filename, item.issue_count, item.error_count = fname, ic, ec
        items.append(item)
    return Page(items=items, total=total or 0, page=page, page_size=page_size)


async def _get_invoice(inv_id: uuid.UUID, user: User, db: AsyncSession) -> Invoice:
    inv = await db.scalar(select(Invoice).where(Invoice.id == inv_id, Invoice.owner_id == user.id)
                          .options(selectinload(Invoice.issues))
                          .execution_options(populate_existing=True))
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invoice not found")
    return inv


@router.get("/{inv_id}", response_model=InvoiceOut)
async def get_invoice(inv_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await _get_invoice(inv_id, user, db)


def _jsonable(v):
    # money as exact 2-dp strings (never binary floats) in the correction audit trail
    return to_json(v)


def _refresh_document_status(session: Session, document_id: uuid.UUID) -> None:
    doc = session.get(Document, document_id)
    if doc is None or doc.status not in (DocumentStatus.completed, DocumentStatus.needs_review):
        return
    inv_review = session.scalar(select(func.count()).where(Invoice.document_id == document_id, Invoice.needs_review))
    doc_issues = session.scalar(select(func.count()).where(
        ValidationIssue.document_id == document_id, ValidationIssue.invoice_id.is_(None),
        ValidationIssue.resolved.is_(False), ValidationIssue.severity != Severity.info))
    doc.status = DocumentStatus.needs_review if (inv_review or doc_issues) else DocumentStatus.completed


@router.patch("/{inv_id}", response_model=InvoiceOut, summary="Manually correct extracted values")
async def correct_invoice(inv_id: uuid.UUID, body: InvoiceCorrection, user: User = Depends(get_current_user),
                          db: AsyncSession = Depends(get_db)):
    inv = await _get_invoice(inv_id, user, db)
    changes = body.model_dump(exclude_unset=True)
    comment = changes.pop("comment", None)
    _check_version(inv, changes.pop("expected_version", None))
    if not changes:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "No fields to update")
    changed_any = False
    for field, new in changes.items():
        if field not in EDITABLE:
            continue
        if field == "currency" and new:
            new = new.upper()
        if field == "line_items" and new is not None:
            new = [li if isinstance(li, dict) else li.model_dump() for li in new]
        old = getattr(inv, field)
        if _jsonable(old) == _jsonable(new):
            continue
        db.add(Correction(document_id=inv.document_id, invoice_id=inv.id, user_id=user.id, field=field,
                          old_value=_jsonable(old), new_value=_jsonable(new), comment=comment))
        setattr(inv, field, new)
        # a human-confirmed value is certain
        inv.field_confidence = {**(inv.field_confidence or {}), field: 1.0}
        inv.uncertain_fields = [f for f in (inv.uncertain_fields or []) if f != field]
        raw = dict(inv.raw_extraction or {})
        raw["ungrounded_fields"] = [f for f in raw.get("ungrounded_fields", []) if f != field]
        inv.raw_extraction = raw
        drop_conflict(inv, field)
        changed_any = True
    if changed_any:
        inv.invoice_number_norm = normalize_invoice_number(inv.invoice_number)
        inv.supplier_name_norm = normalize_name(inv.supplier_name)
        inv.is_corrected = True
        if inv.status == InvoiceStatus.approved:
            inv.status = InvoiceStatus.extracted  # edited after approval → re-validate
        await db.flush()
        await db.run_sync(lambda s: validate_and_store(s, s.get(Invoice, inv.id)))
        await db.run_sync(lambda s: _refresh_document_status(s, inv.document_id))
        db.add(ProcessingEvent(document_id=inv.document_id, stage="correction", status="info",
                               message=f"{user.email} corrected {', '.join(changes)} on invoice "
                                       f"{inv.invoice_number or inv.id}", details={"fields": list(changes)}))
        await _commit(db)
    return await _get_invoice(inv_id, user, db)


@router.post("/{inv_id}/approve", response_model=InvoiceOut,
             summary="Mark an invoice as reviewed and approved (clears it from the review queue)")
async def approve_invoice(inv_id: uuid.UUID, body: ApproveRequest | None = Body(default=None),
                          user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    inv = await _get_invoice(inv_id, user, db)
    _check_version(inv, body.expected_version if body else None)
    inv.status, inv.needs_review = InvoiceStatus.approved, False
    if (inv.raw_extraction or {}).get("carried_review"):
        # the reviewer has now seen the re-extraction conflicts: settle them
        inv.raw_extraction = {k: v for k, v in inv.raw_extraction.items() if k != "carried_review"}
    inv.reviewed_by, inv.reviewed_at = user.id, datetime.now(UTC)
    for issue in inv.issues:
        issue.resolved = True
    await db.flush()
    await db.run_sync(lambda s: _refresh_document_status(s, inv.document_id))
    db.add(ProcessingEvent(document_id=inv.document_id, stage="review", status="info",
                           message=f"Invoice {inv.invoice_number or inv.id} approved by {user.email}"))
    await _commit(db)
    return await _get_invoice(inv_id, user, db)


@router.post("/{inv_id}/revalidate", response_model=InvoiceOut, summary="Re-run validation rules")
async def revalidate_invoice(inv_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    inv = await _get_invoice(inv_id, user, db)
    await db.run_sync(lambda s: validate_and_store(s, s.get(Invoice, inv.id)))
    await db.run_sync(lambda s: _refresh_document_status(s, inv.document_id))
    await db.commit()
    return await _get_invoice(inv_id, user, db)


@router.get("/{inv_id}/corrections", response_model=list[CorrectionOut])
async def list_corrections(inv_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    inv = await _get_invoice(inv_id, user, db)
    rows = (await db.scalars(select(Correction).where(Correction.invoice_id == inv.id)
                             .order_by(Correction.created_at.desc()))).all()
    return rows
