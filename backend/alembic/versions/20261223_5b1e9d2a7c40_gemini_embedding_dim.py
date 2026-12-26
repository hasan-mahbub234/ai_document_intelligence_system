"""switch embeddings to Gemini: vector(1536) -> vector(EMBEDDING_DIM)

Revision ID: 5b1e9d2a7c40
Revises: c344f77936f8
Create Date: 2026-12-23 10:00:00

OpenAI text-embedding-3-small (1536 dims) is replaced by Gemini gemini-embedding-2, stored at
EMBEDDING_DIM (default 768). Old vectors are incompatible, so stored chunks are deleted;
re-embed existing documents with `python -m app.cli reindex`.
"""
from typing import Sequence, Union

from alembic import op

from app.core.config import settings
from app.db.vector_admin import resize_statements

revision: str = '5b1e9d2a7c40'
down_revision: Union[str, Sequence[str], None] = 'c344f77936f8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for sql in resize_statements(settings.embedding_dim):
        op.execute(sql)


def downgrade() -> None:
    for sql in resize_statements(1536):
        op.execute(sql)
