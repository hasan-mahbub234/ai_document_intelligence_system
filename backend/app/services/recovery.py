"""Recovery of documents the queue lost track of.

Celery delivers at least once, but two gaps remain between the database and the broker:

* the API commits a Document and then enqueues it; if the process dies in between, the document
  stays ``queued`` with no ``task_id`` and nothing will ever pick it up;
* a worker killed hard (OOM, power loss) whose message is gone leaves a document ``processing``
  forever.

``recover_stale_documents`` finds both cases and enqueues them again. It runs when a worker starts
(``worker_ready`` signal) and from ``python -m app.cli recover``. It is safe to run any time: a
second run of a document that is in fact still alive is stopped by the run token check in
``app.services.processing`` (the newer run wins), and finished documents are never touched.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select

from app.db.session import sync_session
from app.models import Document, DocumentStatus, ProcessingEvent

log = logging.getLogger(__name__)

UNQUEUED_AFTER = timedelta(minutes=5)  # committed but never handed to the broker


def _processing_stale_after() -> timedelta:
    from app.workers.celery_app import TASK_TIME_LIMIT

    # a run updates updated_at at every stage and page; silence longer than the hard time limit
    # means no worker is running it any more
    return timedelta(seconds=TASK_TIME_LIMIT) + timedelta(minutes=15)


def find_stale(now: datetime | None = None) -> list[tuple[Document, str]]:
    now = now or datetime.now(UTC)
    with sync_session() as s:
        rows = s.scalars(select(Document).where(or_(
            (Document.status == DocumentStatus.queued) & Document.task_id.is_(None)
            & (Document.updated_at < now - UNQUEUED_AFTER),
            (Document.status == DocumentStatus.processing)
            & (Document.updated_at < now - _processing_stale_after()),
        ))).all()
        for d in rows:
            s.expunge(d)
    return [(d, "never queued" if d.status == DocumentStatus.queued else "worker lost") for d in rows]


def recover_stale_documents(now: datetime | None = None, enqueue=None) -> dict:
    """Re-queue stale documents. Returns {"requeued": [...ids], "failed": [...ids]}."""
    if enqueue is None:
        from app.workers.tasks import process_document

        def enqueue(doc_id: str) -> str:
            return process_document.delay(doc_id).id

    out: dict[str, list[str]] = {"requeued": [], "failed": []}
    for doc, reason in find_stale(now):
        try:
            task_id = enqueue(str(doc.id))
        except Exception as exc:  # broker still down: leave it for the next recovery pass
            log.warning("Recovery could not enqueue %s: %s", doc.id, exc)
            out["failed"].append(str(doc.id))
            continue
        with sync_session() as s:
            d = s.get(Document, doc.id)
            if d is None:
                continue
            d.status, d.stage, d.task_id = DocumentStatus.queued, "queued", task_id
            s.add(ProcessingEvent(document_id=d.id, stage="recovery", status="retry",
                                  message=f"Re-queued by stale-job recovery ({reason})", attempt=d.attempts))
        out["requeued"].append(str(doc.id))
        log.info("Recovered %s (%s)", doc.id, reason)
    return out
