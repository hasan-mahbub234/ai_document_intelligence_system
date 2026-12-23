"""Document search.

keyword  : structured filters + invoice field matching (ILIKE / pg_trgm similarity) + Postgres
           full-text search over extracted page text (websearch_to_tsquery, ts_rank_cd, ts_headline)
semantic : pgvector cosine similarity between the query embedding and page/invoice chunk embeddings
hybrid   : Reciprocal Rank Fusion (k=60) of both result lists
"""

import asyncio
import time
import uuid

from sqlalchemy import and_, case, exists, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import settings
from app.extraction.normalize import normalize_invoice_number
from app.models import Document, DocumentChunk, DocumentPage, Invoice, User
from app.schemas.api import SearchFilters, SearchHit, SearchRequest, SearchResponse

RRF_K = 60


def _like(v: str) -> str:
    return "%" + v.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"


def _invoice_conds(f: SearchFilters, Invoice=Invoice) -> list:  # noqa: N803 (model or alias)
    c = []
    if f.supplier:
        c.append(Invoice.supplier_name.ilike(_like(f.supplier)))
    if f.customer:
        c.append(Invoice.customer_name.ilike(_like(f.customer)))
    if f.invoice_number:
        c.append(Invoice.invoice_number_norm.like(_like(normalize_invoice_number(f.invoice_number) or "")))
    if f.currency:
        c.append(Invoice.currency == f.currency.upper())
    if f.date_from:
        c.append(Invoice.invoice_date >= f.date_from)
    if f.date_to:
        c.append(Invoice.invoice_date <= f.date_to)
    if f.min_total is not None:
        c.append(Invoice.total >= f.min_total)
    if f.max_total is not None:
        c.append(Invoice.total <= f.max_total)
    if f.needs_review is not None:
        c.append(Invoice.needs_review.is_(f.needs_review))
    return c


def _doc_conds(user: User, f: SearchFilters) -> list:
    c = [Document.owner_id == user.id]
    if f.file_type:
        c.append(Document.file_type == f.file_type)
    if f.status:
        c.append(Document.status == f.status)
    inv_alias = aliased(Invoice)
    inv = _invoice_conds(f, inv_alias)
    if inv:
        c.append(exists().where(inv_alias.document_id == Document.id, *inv).correlate(Document))
    return c


def _hit_from_invoice(inv: Invoice, doc: Document, score: float, match: list[str], snippet=None, page=None) -> SearchHit:
    return SearchHit(
        document_id=doc.id, filename=doc.original_filename, file_type=doc.file_type, status=doc.status,
        invoice_id=inv.id if inv else None, invoice_number=inv.invoice_number if inv else None,
        supplier_name=inv.supplier_name if inv else None, customer_name=inv.customer_name if inv else None,
        invoice_date=inv.invoice_date if inv else None, total=inv.total if inv else None,
        currency=inv.currency if inv else None, page_number=page if page is not None else (inv.page_start if inv else None),
        snippet=snippet, score=round(float(score), 4), match=match,
    )


async def _invoice_for_page(db: AsyncSession, doc_id: uuid.UUID, page: int | None) -> Invoice | None:
    stmt = select(Invoice).where(Invoice.document_id == doc_id)
    if page is not None:
        stmt = stmt.where(or_(Invoice.page_start.is_(None),
                              and_(Invoice.page_start <= page, Invoice.page_end >= page)))
    return await db.scalar(stmt.order_by(Invoice.sequence).limit(1))


async def keyword_search(db: AsyncSession, user: User, req: SearchRequest) -> list[SearchHit]:
    q = req.query.strip()
    f = req.filters
    hits: list[SearchHit] = []

    # 1) invoice field matches (and pure filter queries when q is empty)
    inv_stmt = (select(Invoice, Document).join(Document, Document.id == Invoice.document_id)
                .where(*_doc_conds(user, f), *_invoice_conds(f)))
    if q:
        num = normalize_invoice_number(q) or ""
        sim = func.greatest(func.similarity(func.coalesce(Invoice.supplier_name, ""), q),
                            func.similarity(func.coalesce(Invoice.customer_name, ""), q))
        score = func.greatest(sim, case((Invoice.invoice_number_norm == num, 1.0), else_=0.0) if num else literal(0.0))
        inv_stmt = inv_stmt.where(or_(
            Invoice.invoice_number.ilike(_like(q)),
            (Invoice.invoice_number_norm == num) if num else literal(False),
            Invoice.supplier_name.ilike(_like(q)), Invoice.customer_name.ilike(_like(q)),
            sim > 0.3,
        )).add_columns(score.label("score")).order_by(score.desc())
    else:
        inv_stmt = inv_stmt.add_columns(literal(1.0).label("score")).order_by(Invoice.created_at.desc())
    for inv, doc, score in (await db.execute(inv_stmt.limit(req.limit))).all():
        match = ["filters"] if not q else [
            m for m, ok in (("invoice_number", q.lower() in (inv.invoice_number or "").lower()
                             or normalize_invoice_number(q) == inv.invoice_number_norm),
                            ("supplier", q.lower() in (inv.supplier_name or "").lower()),
                            ("customer", q.lower() in (inv.customer_name or "").lower())) if ok
        ] or ["fuzzy_name"]
        hits.append(_hit_from_invoice(inv, doc, 1.0 + float(score or 0), match))

    # 2) full-text over extracted page text
    if q:
        tsq = func.websearch_to_tsquery("english", q)
        rank = func.ts_rank_cd(DocumentPage.tsv, tsq)
        headline = func.ts_headline("english", DocumentPage.text, tsq,
                                    "MaxWords=30, MinWords=12, MaxFragments=2, StartSel=«, StopSel=»")
        page_stmt = (select(DocumentPage.document_id, DocumentPage.page_number, rank.label("rank"),
                            headline.label("snippet"), Document)
                     .join(Document, Document.id == DocumentPage.document_id)
                     .where(DocumentPage.tsv.op("@@")(tsq), *_doc_conds(user, f))
                     .order_by(rank.desc()).limit(req.limit))
        seen = {(h.document_id, h.invoice_id) for h in hits}
        for doc_id, page_no, rank_v, snippet, doc in (await db.execute(page_stmt)).all():
            inv = await _invoice_for_page(db, doc_id, page_no)
            key = (doc_id, inv.id if inv else None)
            if key in seen:
                for h in hits:  # enrich the existing hit with the text snippet
                    if (h.document_id, h.invoice_id) == key and not h.snippet:
                        h.snippet, h.page_number = snippet, page_no
                        h.match.append("full_text")
                continue
            seen.add(key)
            hits.append(_hit_from_invoice(inv, doc, float(rank_v), ["full_text"], snippet, page_no))
    hits.sort(key=lambda h: h.score, reverse=True)
    return hits[: req.limit]


async def semantic_search(db: AsyncSession, user: User, req: SearchRequest) -> list[SearchHit]:
    from app.services.embeddings import embed_query

    if not req.query.strip():
        return []
    vec = await asyncio.to_thread(embed_query, req.query)
    dist = DocumentChunk.embedding.cosine_distance(vec)
    stmt = (select(DocumentChunk, Document, dist.label("dist"))
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(DocumentChunk.owner_id == user.id, *_doc_conds(user, req.filters))
            .order_by(dist).limit(req.limit * 3))
    await db.execute(select(func.set_config("hnsw.ef_search", "100", True)))
    hits: list[SearchHit] = []
    seen: set = set()
    for chunk, doc, d in (await db.execute(stmt)).all():
        if 1 - float(d) < settings.semantic_min_similarity:
            break  # ordered by distance: everything after is less similar
        inv = await db.get(Invoice, chunk.invoice_id) if chunk.invoice_id else \
            await _invoice_for_page(db, doc.id, chunk.page_number)
        key = (doc.id, inv.id if inv else None)
        if key in seen:
            continue
        seen.add(key)
        snippet = chunk.content[:300]
        hits.append(_hit_from_invoice(inv, doc, 1 - float(d), ["semantic"], snippet, chunk.page_number))
        if len(hits) >= req.limit:
            break
    return hits


def _rrf(*lists: list[SearchHit], limit: int) -> list[SearchHit]:
    scores: dict[tuple, float] = {}
    best: dict[tuple, SearchHit] = {}
    for hits in lists:
        for rank, h in enumerate(hits):
            key = (h.document_id, h.invoice_id)
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank + 1)
            if key not in best:
                best[key] = h.model_copy()
            else:
                b = best[key]
                b.match = sorted(set(b.match) | set(h.match))
                b.snippet = b.snippet or h.snippet
    out = []
    for key, s in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:limit]:
        h = best[key]
        h.score = round(s, 5)
        out.append(h)
    return out


async def search(db: AsyncSession, user: User, req: SearchRequest) -> SearchResponse:
    t0 = time.perf_counter()
    semantic_ok = settings.embeddings_available
    mode = req.mode
    if mode in ("semantic", "hybrid") and not semantic_ok:
        mode = "keyword"
    if mode == "keyword" or not req.query.strip():
        hits = await keyword_search(db, user, req)
    elif mode == "semantic":
        hits = await semantic_search(db, user, req)
    else:
        kw = await keyword_search(db, user, req)
        sem = await semantic_search(db, user, req)
        hits = _rrf(kw, sem, limit=req.limit)
    return SearchResponse(query=req.query, mode=mode, semantic_available=semantic_ok, hits=hits,
                          took_ms=int((time.perf_counter() - t0) * 1000))
