"""Gemini embeddings (via LangChain) for semantic search.

gemini-embedding-2 takes the retrieval task as text, not as a parameter: documents are sent as
"title: {title} | text: {content}" and queries as "task: search result | query: {query}"
(asymmetric retrieval format from the Gemini embeddings guide). Older models
(gemini-embedding-001) use the task_type parameter instead. Vectors are L2-normalised so
cosine distance in pgvector is meaningful at any output size.
"""

import logging
from functools import lru_cache

import numpy as np

from app.core.config import settings
from app.core.retry import call_with_retry

log = logging.getLogger(__name__)

CHUNK_CHARS = 1800
CHUNK_OVERLAP = 200
MAX_INPUT_CHARS = 8000  # well under the model's input limit, chunks are ~1.8k chars


class EmbeddingError(Exception):
    pass


@lru_cache
def get_embedder():
    from langchain_google_genai import GoogleGenerativeAIEmbeddings

    return GoogleGenerativeAIEmbeddings(model=settings.embedding_model, google_api_key=settings.google_api_key)


def _uses_task_type() -> bool:
    """Legacy embedding models take task_type; gemini-embedding-2 takes the task as a text prefix."""
    m = settings.embedding_model
    return "embedding-001" in m or m.startswith(("text-embedding", "models/text-embedding"))


def format_document(text: str, title: str | None = None) -> str:
    if _uses_task_type():
        return text
    clean_title = " ".join((title or "none").split()) or "none"
    return f"title: {clean_title} | text: {text}"


def format_query(text: str) -> str:
    return text if _uses_task_type() else f"task: search result | query: {text}"


def _normalize(vectors: list[list[float]]) -> list[list[float]]:
    out = []
    for v in vectors:
        a = np.asarray(v, dtype=np.float32)
        if a.shape[0] != settings.embedding_dim:
            raise EmbeddingError(f"Embedding has {a.shape[0]} dims, expected EMBEDDING_DIM={settings.embedding_dim}")
        n = float(np.linalg.norm(a))
        out.append((a / n if n else a).tolist())
    return out


def _embed_batch(texts: list[str], task: str = "document") -> list[list[float]]:
    """One API call for already-formatted texts. task: document | query."""
    emb = get_embedder()
    kw = {"output_dimensionality": settings.embedding_dim}
    if _uses_task_type():
        kw["task_type"] = "RETRIEVAL_QUERY" if task == "query" else "RETRIEVAL_DOCUMENT"

    def call():
        if task == "query":
            return [emb.embed_query(texts[0], **kw)]
        return emb.embed_documents(texts, batch_size=len(texts), **kw)

    return _normalize(call_with_retry(call, what=f"embedding {settings.embedding_model}"))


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


def embed_texts(texts: list[str], title: str | None = None) -> list[list[float]]:
    """Embed document chunks in batches (one API request per batch keeps free-tier usage low)."""
    out: list[list[float]] = []
    size = max(1, settings.embedding_batch_size)
    formatted = [format_document(t[:MAX_INPUT_CHARS], title) for t in texts]
    for i in range(0, len(formatted), size):
        out.extend(_embed_batch(formatted[i:i + size], "document"))
    return out


def embed_query(text: str) -> list[float]:
    return _embed_batch([format_query(text[:MAX_INPUT_CHARS])], "query")[0]
