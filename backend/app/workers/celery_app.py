import logging

from celery import Celery
from celery.signals import task_postrun, task_prerun, worker_process_init, worker_ready

from app.core.config import settings
from app.core.logging import document_id_var, request_id_var, setup_logging, task_id_var

celery_app = Celery("docintel", broker=settings.redis_url, backend=settings.redis_url,
                    include=["app.workers.tasks"])
TASK_TIME_LIMIT = 60 * 60 * 2

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_acks_late=True,  # a crashed worker's job is redelivered, not lost
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,  # long OCR jobs: don't hoard tasks
    task_time_limit=TASK_TIME_LIMIT,
    task_soft_time_limit=TASK_TIME_LIMIT - 60,
    # Redis redelivers an unacknowledged message after visibility_timeout (default 1 h). It must be
    # longer than the longest task, or a long OCR job is started twice while still running.
    broker_transport_options={"visibility_timeout": TASK_TIME_LIMIT + 60 * 60},
    result_backend_transport_options={"visibility_timeout": TASK_TIME_LIMIT + 60 * 60},
    result_expires=60 * 60 * 24,
    task_routes={"app.workers.tasks.ocr_batch": {"queue": "ocr"}},
    task_default_queue="default",
    task_always_eager=settings.celery_task_always_eager,
    task_eager_propagates=False,
    broker_connection_retry_on_startup=True,
    worker_max_tasks_per_child=200,
)


@worker_process_init.connect
def _init_worker(**_):
    setup_logging()
    # forked workers must not share the parent's DB connections
    from app.db.session import sync_engine

    sync_engine.dispose(close=False)


@worker_ready.connect
def _recover_on_start(sender=None, **_):
    """Re-queue documents left behind by a crash or a lost message (see app/services/recovery.py)."""
    try:
        sender.app.send_task("app.workers.tasks.recover_stale")
    except Exception:  # never stop the worker from starting
        logging.getLogger(__name__).exception("Could not schedule stale-job recovery")


_tokens: dict[str, tuple] = {}


@task_prerun.connect
def _bind_log_context(task_id=None, task=None, args=None, kwargs=None, **_):
    """Every document task takes the document id first: put it (and the task id) on each log line."""
    doc = (args[0] if args else None) or (kwargs or {}).get("document_id") or "-"
    rid = ((getattr(task.request, "headers", None) or {}).get("request_id") if task else None) or "-"
    _tokens[task_id] = (document_id_var.set(str(doc)), task_id_var.set(task_id or "-"), request_id_var.set(rid))


@task_postrun.connect
def _unbind_log_context(task_id=None, **_):
    toks = _tokens.pop(task_id, None)
    if toks:
        for var, tok in zip((document_id_var, task_id_var, request_id_var), toks):
            var.reset(tok)
