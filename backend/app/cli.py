"""Maintenance commands.

    uv run python -m app.cli reindex                 # re-embed every processed document
    uv run python -m app.cli reindex --missing-only  # only documents with no embeddings yet
    uv run python -m app.cli reindex --document <id>
    uv run python -m app.cli recover                 # re-queue documents stuck in queued/processing
    uv run python -m app.cli orphans [--delete]      # stored files with no database row
    uv run python -m app.cli create-user EMAIL [--role admin|reviewer]   # password read from a prompt

Use it after changing EMBEDDING_MODEL / EMBEDDING_DIM, or after the free embedding quota ran
out during processing (those documents finished, but without semantic-search vectors).
If EMBEDDING_DIM no longer matches the database column, the column is resized first.
"""

import argparse
import logging
import sys
import uuid

from sqlalchemy import delete, exists, select

from app.core.config import settings
from app.db import vector_admin
from app.db.session import sync_engine, sync_session
from app.models import Document, DocumentChunk, DocumentStatus, Invoice

log = logging.getLogger("docintel.cli")


def _ensure_dim() -> None:
    with sync_engine.begin() as conn:
        dim = vector_admin.current_dim(conn)
        if dim != settings.embedding_dim:
            print(f"Resizing embedding column vector({dim}) -> vector({settings.embedding_dim}); "
                  "existing vectors are removed and rebuilt below")
            vector_admin.resize(conn, settings.embedding_dim)


def reindex(document_id: uuid.UUID | None = None, missing_only: bool = False) -> tuple[int, int]:
    """Rebuild the semantic-search chunks; returns (documents done, documents failed)."""
    from app.services import processing

    if not settings.embeddings_available:
        raise SystemExit("Embeddings are disabled: set GOOGLE_API_KEY (and EMBEDDING_PROVIDER=gemini)")
    _ensure_dim()
    with sync_session() as s:
        q = select(Document.id).where(Document.status.in_([DocumentStatus.completed, DocumentStatus.needs_review]))
        if document_id:
            q = q.where(Document.id == document_id)
        if missing_only:
            q = q.where(~exists().where(DocumentChunk.document_id == Document.id))
        ids = list(s.scalars(q.order_by(Document.created_at)))
    done = failed = 0
    for i, doc_id in enumerate(ids, 1):
        try:
            doc = processing._load(doc_id)
            pages = processing._page_texts(doc_id)
            with sync_session() as s:
                invoice_ids = list(s.scalars(select(Invoice.id).where(Invoice.document_id == doc_id)
                                             .order_by(Invoice.sequence)))
                s.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc_id))
            info: dict = {}
            processing._index(doc, invoice_ids, pages, info)
            done += 1
            print(f"[{i}/{len(ids)}] {doc.original_filename}: {info.get('message', 'ok')}")
        except Exception as exc:
            failed += 1
            print(f"[{i}/{len(ids)}] {doc_id}: FAILED {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
    return done, failed


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("reindex", help="(re)build semantic-search embeddings")
    r.add_argument("--document", type=uuid.UUID, help="only this document id")
    r.add_argument("--missing-only", action="store_true", help="only documents without embeddings")
    sub.add_parser("recover", help="re-queue documents the queue lost (never queued / worker lost)")
    o = sub.add_parser("orphans", help="list stored upload files that no document references")
    o.add_argument("--delete", action="store_true", help="delete them (after listing)")
    c = sub.add_parser("create-user", help="create a user (for ALLOW_REGISTRATION=false deployments)")
    c.add_argument("email")
    c.add_argument("--role", choices=["admin", "reviewer"], default="reviewer")
    args = parser.parse_args(argv)
    if args.cmd == "create-user":
        import getpass

        from app.core.security import hash_password
        from app.models import User, UserRole

        password = getpass.getpass("Password (min 8 chars, letters and digits): ")
        if len(password) < 8 or password.isalpha() or password.isdigit():
            print("Password too weak", file=sys.stderr)
            return 1
        email = args.email.strip().lower()
        with sync_session() as s:
            if s.scalar(select(User.id).where(User.email == email)):
                print(f"{email} already exists", file=sys.stderr)
                return 1
            s.add(User(email=email, hashed_password=hash_password(password), role=UserRole(args.role)))
        print(f"Created {args.role} {email}")
        return 0
    if args.cmd == "recover":
        from app.services.recovery import recover_stale_documents

        out = recover_stale_documents()
        print(f"Re-queued {len(out['requeued'])} document(s); {len(out['failed'])} could not be queued")
        return 1 if out["failed"] else 0
    if args.cmd == "orphans":
        from app.services.storage import find_orphans

        files = find_orphans()
        for f in files:
            print(f)
        print(f"{len(files)} orphan file(s), {sum(f.stat().st_size for f in files):,} bytes")
        if args.delete:
            for f in files:
                f.unlink(missing_ok=True)
            print("Deleted.")
        return 0
    if args.cmd == "reindex":
        done, failed = reindex(args.document, args.missing_only)
        print(f"Re-indexed {done} document(s), {failed} failed")
        return 1 if failed else 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
