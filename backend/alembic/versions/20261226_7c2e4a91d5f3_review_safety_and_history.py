"""extraction history, invoice version (optimistic concurrency), discount/shipping/other charges

Additive only: new nullable columns, a version column defaulting to 1, and a new table.
Existing rows are untouched.

Revision ID: 7c2e4a91d5f3
Revises: 5b1e9d2a7c40
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "7c2e4a91d5f3"
down_revision = "5b1e9d2a7c40"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("invoices", sa.Column("discount", sa.Numeric(18, 2), nullable=True))
    op.add_column("invoices", sa.Column("shipping", sa.Numeric(18, 2), nullable=True))
    op.add_column("invoices", sa.Column("other_charges", sa.Numeric(18, 2), nullable=True))
    op.add_column("invoices", sa.Column("due_date", sa.Date(), nullable=True))
    op.add_column("invoices", sa.Column("payment_terms", sa.String(255), nullable=True))
    op.add_column("invoices", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))

    op.create_table(
        "extraction_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("document_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run", sa.Integer(), nullable=False),
        sa.Column("extractor", sa.String(255)),
        sa.Column("prompt_version", sa.String(64)),
        sa.Column("schema_version", sa.String(64)),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("invoice_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("records", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("issues", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("usage", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("reviews", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("document_id", "run", name="uq_extraction_runs_document_run"),
    )
    op.create_index("ix_extraction_runs_document_id", "extraction_runs", ["document_id"])
    op.create_index("ix_extraction_runs_owner_id", "extraction_runs", ["owner_id"])


def downgrade() -> None:
    # drops only what upgrade() added; the extraction history in extraction_runs is lost
    op.drop_index("ix_extraction_runs_owner_id", table_name="extraction_runs")
    op.drop_index("ix_extraction_runs_document_id", table_name="extraction_runs")
    op.drop_table("extraction_runs")
    for col in ("version", "payment_terms", "due_date", "other_charges", "shipping", "discount"):
        op.drop_column("invoices", col)
