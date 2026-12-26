"""Provider-agnostic retry for AI API calls (Gemini, Groq, OpenRouter).

Each SDK raises its own exception classes, so errors are classified by what they carry
(HTTP status, class name, message) instead of by type. Free tiers mostly fail with
"429 too many requests": those are retried with backoff, honouring the wait the server
suggests. A *daily* quota error is not retried: waiting a minute cannot fix it, so the
caller should move on to the next provider straight away.
"""

import logging
import random
import re
import time
from collections.abc import Callable
from typing import TypeVar

from app.core.config import settings

log = logging.getLogger(__name__)

T = TypeVar("T")

TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}
TRANSIENT_NAMES = ("RateLimit", "Timeout", "Connection", "ServiceUnavailable", "InternalServer",
                   "ResourceExhausted", "ServerError", "DeadlineExceeded", "Overloaded")
TRANSIENT_TEXT = ("429", "resource_exhausted", "rate limit", "rate_limit", "too many requests",
                  "503", "unavailable", "overloaded", "timed out", "timeout")
DAILY_QUOTA_TEXT = ("perday", "per day", "per_day", "requests per day", "daily")
_RETRY_IN = re.compile(r"retry(?:[ _-]?delay)?\D{0,20}?(\d+(?:\.\d+)?)\s*s", re.IGNORECASE)


def _chain(exc: BaseException, depth: int = 5):
    seen = 0
    while exc is not None and seen < depth:
        yield exc
        exc = exc.__cause__ or exc.__context__
        seen += 1


def _status(e: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        v = getattr(e, attr, None)
        if isinstance(v, int):
            return v
    resp = getattr(e, "response", None)
    v = getattr(resp, "status_code", None)
    return v if isinstance(v, int) else None


def is_daily_quota(exc: BaseException) -> bool:
    text = " ".join(str(e) for e in _chain(exc)).lower().replace(" ", "")
    return any(t.replace(" ", "") in text for t in DAILY_QUOTA_TEXT) and (
        "quota" in text or "429" in text or "exhausted" in text)


def is_transient(exc: BaseException) -> bool:
    """Worth retrying on the same provider (rate limit, timeout, connection, 5xx)."""
    if is_daily_quota(exc):
        return False
    for e in _chain(exc):
        if isinstance(e, (TimeoutError, ConnectionError)):
            return True
        if _status(e) in TRANSIENT_STATUS:
            return True
        if any(n in type(e).__name__ for n in TRANSIENT_NAMES):
            return True
        msg = str(e).lower()
        if any(t in msg for t in TRANSIENT_TEXT):
            return True
    return False


def retry_delay(exc: BaseException, attempt: int) -> float:
    """Seconds to wait: the server's hint when it gives one, else exponential backoff with jitter."""
    cap = settings.llm_retry_max_wait_seconds
    for e in _chain(exc):
        resp = getattr(e, "response", None)
        header = getattr(resp, "headers", {}) or {}
        ra = header.get("retry-after") if hasattr(header, "get") else None
        if ra:
            try:
                return min(cap, float(ra) + random.uniform(0, 1))
            except ValueError:
                pass
        m = _RETRY_IN.search(str(e))
        if m:
            return min(cap, float(m.group(1)) + random.uniform(0, 1))
    return min(cap, (2 ** attempt) + random.uniform(0, 1))


def call_with_retry(fn: Callable[[], T], *, what: str, max_attempts: int | None = None,
                    sleep: Callable[[float], None] | None = None) -> T:
    """Call ``fn``; retry transient failures with backoff, re-raise anything else."""
    attempts = max(1, max_attempts or settings.llm_max_retries)
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt >= attempts or not is_transient(exc):
                raise
            delay = retry_delay(exc, attempt)
            log.warning("%s failed (%s: %s); retry %d/%d in %.1fs", what, type(exc).__name__,
                        str(exc)[:200], attempt, attempts - 1, delay)
            (sleep or time.sleep)(delay)
    raise AssertionError("unreachable")
