"""Logging with correlation ids.

Every log line carries `request_id` (API) and/or `document_id` / `task_id` (worker), taken from
context variables, so one upload can be followed from the HTTP request through every Celery task.
"""

import logging
import re
import uuid
from contextvars import ContextVar

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
document_id_var: ContextVar[str] = ContextVar("document_id", default="-")
task_id_var: ContextVar[str] = ContextVar("task_id", default="-")

FORMAT = ("%(asctime)s %(levelname)s %(name)s [req=%(request_id)s doc=%(document_id)s task=%(task_id)s]: "
          "%(message)s")
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        record.document_id = document_id_var.get()
        record.task_id = task_id_var.get()
        return True


def setup_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=level, format=FORMAT)
    for h in root.handlers:
        if not any(isinstance(f, ContextFilter) for f in h.filters):
            h.addFilter(ContextFilter())
        h.setFormatter(logging.Formatter(FORMAT))
    root.setLevel(level)


def incoming_request_id(value: str | None) -> str:
    """Accept a caller's X-Request-ID only if it is a short safe token (no log injection)."""
    if value and _VALID_ID.match(value):
        return value
    return uuid.uuid4().hex
