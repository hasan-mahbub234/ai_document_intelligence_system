"""Embeddings (OpenAI text-embedding-3-small) for semantic search."""

import logging

from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_random_exponential

from app.core.config import settings
from app.extraction.llm import TRANSIENT_ERRORS, get_client

log = logging.getLogger(__name__)

BATCH = 96
CHUNK_CHARS = 1800
CHUNK_OVERLAP = 200


def chunk_text(text: str, size: int = CHUNK_CHARS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):  # prefer to break on a line boundary
            nl = text.rfind("\n", start + size // 2, end)
            if nl > 0:
                end = nl
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [c for c in chunks if c]


@retry(retry=retry_if_exception_type(TRANSIENT_ERRORS), wait=wait_random_exponential(max=30),
       stop=stop_after_attempt(5), reraise=True)
def _embed_batch(texts: list[str]) -> list[list[float]]:
    resp = get_client().embeddings.create(model=settings.openai_embedding_model, input=texts)
    return [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]


def embed_texts(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), BATCH):
        # the API limit is ~8k tokens per input; our chunks are far below that
        out.extend(_embed_batch([t[:8000] for t in texts[i:i + BATCH]]))
    return out


def embed_query(text: str) -> list[float]:
    return _embed_batch([text[:8000]])[0]
