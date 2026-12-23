import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from app.api.deps import get_current_user
from app.api.routes.documents import get_owned_document
from app.db.session import get_db
from app.models import Document, DocumentStatus, User, VerificationRun
from app.schemas.api import VerificationOut, VerifyRequest
from app.services.cross_verify import cross_verify

router = APIRouter(prefix="/verify", tags=["cross-verification"])
DONE = {DocumentStatus.completed, DocumentStatus.needs_review}


@router.post("", response_model=VerificationOut, status_code=201,
             summary="Cross-verify two processed documents (PDF↔PDF, PDF↔Excel, ...)")
async def verify(body: VerifyRequest, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if body.document_a_id == body.document_b_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose two different documents")
    a = await get_owned_document(body.document_a_id, user, db, selectinload(Document.invoices))
    b = await get_owned_document(body.document_b_id, user, db, selectinload(Document.invoices))
    for d in (a, b):
        if d.status not in DONE:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                f"'{d.original_filename}' is not processed yet (status {d.status.value})")
    summary, result = cross_verify(list(a.invoices), list(b.invoices))
    summary["document_a"] = {"filename": a.original_filename, "file_type": a.file_type.value}
    summary["document_b"] = {"filename": b.original_filename, "file_type": b.file_type.value}
    run = VerificationRun(owner_id=user.id, document_a_id=a.id, document_b_id=b.id, summary=summary, result=result)
    db.add(run)
    await db.commit()
    await db.refresh(run)
    out = VerificationOut.model_validate(run)
    out.document_a_filename, out.document_b_filename = a.original_filename, b.original_filename
    return out


async def _runs(db: AsyncSession, user: User, run_id: uuid.UUID | None = None):
    da, dbb = aliased(Document), aliased(Document)
    stmt = (select(VerificationRun, da.original_filename, dbb.original_filename)
            .join(da, da.id == VerificationRun.document_a_id).join(dbb, dbb.id == VerificationRun.document_b_id)
            .where(VerificationRun.owner_id == user.id))
    if run_id:
        stmt = stmt.where(VerificationRun.id == run_id)
    rows = (await db.execute(stmt.order_by(VerificationRun.created_at.desc()).limit(50))).all()
    out = []
    for run, fa, fb in rows:
        o = VerificationOut.model_validate(run)
        o.document_a_filename, o.document_b_filename = fa, fb
        out.append(o)
    return out


@router.get("", response_model=list[VerificationOut])
async def list_runs(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await _runs(db, user)


@router.get("/{run_id}", response_model=VerificationOut)
async def get_run(run_id: uuid.UUID, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    runs = await _runs(db, user, run_id)
    if not runs:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Verification run not found")
    return runs[0]
