import logging

from celery import Celery
from celery.signals import worker_process_init

from app.core.config import settings

celery_app = Celery("docintel", broker=settings.redis_url, backend=settings.redis_url,
                    include=["app.workers.tasks"])
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_acks_late=True,  # a crashed worker's job is redelivered, not lost
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,  # long OCR jobs: don't hoard tasks
    task_time_limit=60 * 60 * 2,
    task_soft_time_limit=60 * 60 * 2 - 60,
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
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # forked workers must not share the parent's DB connections
    from app.db.session import sync_engine

    sync_engine.dispose(close=False)
