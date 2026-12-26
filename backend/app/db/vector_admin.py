"""Resize the pgvector column when the embedding model / EMBEDDING_DIM changes.

Vectors of different sizes can't be compared, so resizing deletes the stored chunks; run
`python -m app.cli reindex` afterwards to embed every document again.
"""

from sqlalchemy import text
from sqlalchemy.engine import Connection

INDEX = "ix_chunks_embedding_hnsw"


def resize_statements(dim: int) -> list[str]:
    if not 1 <= dim <= 2000:
        raise ValueError(f"EMBEDDING_DIM={dim}: pgvector HNSW indexes support 1-2000 dimensions")
    return [
        f"DROP INDEX IF EXISTS {INDEX}",
        "DELETE FROM document_chunks",
        f"ALTER TABLE document_chunks ALTER COLUMN embedding TYPE vector({dim})",
        f"CREATE INDEX {INDEX} ON document_chunks USING hnsw (embedding vector_cosine_ops) "
        "WITH (m = 16, ef_construction = 64)",
    ]


def current_dim(conn: Connection) -> int | None:
    """Dimension of document_chunks.embedding as declared in the database."""
    return conn.execute(text(
        "SELECT atttypmod FROM pg_attribute "
        "WHERE attrelid = 'document_chunks'::regclass AND attname = 'embedding'")).scalar()


def resize(conn: Connection, dim: int) -> None:
    for sql in resize_statements(dim):
        conn.execute(text(sql))
