"""SQLAlchemy ORM models.

Schema overview (see docs/DATABASE.md for the ER diagram):

users ─┬─< documents ─┬─< document_pages        (extracted text, per page / sheet chunk)
       │              ├─< invoices ─┬─< validation_issues
       │              │             └─< corrections        (manual-edit audit trail)
       │              ├─< validation_issues    (document-level issues, e.g. duplicate file)
       │              ├─< processing_events    (processing history)
       │              └─< document_chunks      (pgvector embeddings for semantic search)
       └─< verification_runs                   (PDF↔PDF / PDF↔Excel cross verification)
"""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.config import settings


class Base(DeclarativeBase):
    pass


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class UserRole(str, enum.Enum):
    admin = "admin"
    reviewer = "reviewer"


class DocumentStatus(str, enum.Enum):
    queued = "queued"
    processing = "processing"
    completed = "completed"
    needs_review = "needs_review"
    failed = "failed"


class FileType(str, enum.Enum):
    pdf = "pdf"
    image = "image"
    xlsx = "xlsx"
    xls = "xls"
    csv = "csv"


class Severity(str, enum.Enum):
    error = "error"
    warning = "warning"
    info = "info"


class InvoiceStatus(str, enum.Enum):
    extracted = "extracted"
    needs_review = "needs_review"
    approved = "approved"


def _enum(e: type[enum.Enum], name: str) -> Enum:
    return Enum(e, name=name, values_callable=lambda x: [m.value for m in x])


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _uuid_pk()
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    full_name: Mapped[str | None] = mapped_column(String(200))
    hashed_password: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(_enum(UserRole, "user_role"), default=UserRole.reviewer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = _created()


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_owner_created", "owner_id", "created_at"),
        Index("ix_documents_filename_trgm", "original_filename",
              postgresql_using="gin", postgresql_ops={"original_filename": "gin_trgm_ops"}),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    original_filename: Mapped[str] = mapped_column(String(512))
    stored_path: Mapped[str] = mapped_column(String(1024))
    file_type: Mapped[FileType] = mapped_column(_enum(FileType, "file_type"))
    mime_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64), index=True)

    status: Mapped[DocumentStatus] = mapped_column(
        _enum(DocumentStatus, "document_status"), default=DocumentStatus.queued, index=True
    )
    stage: Mapped[str | None] = mapped_column(String(64))
    progress: Mapped[int] = mapped_column(Integer, default=0)
    page_count: Mapped[int | None] = mapped_column(Integer)
    invoice_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    task_id: Mapped[str | None] = mapped_column(String(64))
    processing_ms: Mapped[int | None] = mapped_column(Integer)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)  # sheet names, OCR stats, quality, ...

    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    pages: Mapped[list["DocumentPage"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True,
        order_by="DocumentPage.page_number",
    )
    invoices: Mapped[list["Invoice"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True,
        order_by="Invoice.sequence",
    )
    issues: Mapped[list["ValidationIssue"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True
    )
    events: Mapped[list["ProcessingEvent"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", passive_deletes=True,
        order_by="ProcessingEvent.created_at",
    )


class DocumentPage(Base):
    """One unit of extracted text: a PDF page, an image frame, or a block of spreadsheet rows."""

    __tablename__ = "document_pages"
    __table_args__ = (
        Index("ix_pages_document_page", "document_id", "page_number", unique=True),
        Index("ix_pages_tsv", "tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    page_number: Mapped[int] = mapped_column(Integer)  # 1-based
    sheet_name: Mapped[str | None] = mapped_column(String(255))
    text: Mapped[str] = mapped_column(Text, default="")
    method: Mapped[str] = mapped_column(String(32))  # digital | ocr | spreadsheet | pending | failed
    ocr_confidence: Mapped[float | None] = mapped_column(Float)
    quality: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    tsv = mapped_column(TSVECTOR, Computed("to_tsvector('english', coalesce(text, ''))", persisted=True))

    document: Mapped[Document] = relationship(back_populates="pages")


class Invoice(Base):
    """A structured invoice/receipt record extracted from a document (one document may hold many)."""

    __tablename__ = "invoices"
    __table_args__ = (
        Index("ix_invoices_number_supplier", "invoice_number_norm", "supplier_name_norm"),
        Index("ix_invoices_supplier_trgm", "supplier_name",
              postgresql_using="gin", postgresql_ops={"supplier_name": "gin_trgm_ops"}),
        Index("ix_invoices_customer_trgm", "customer_name",
              postgresql_using="gin", postgresql_ops={"customer_name": "gin_trgm_ops"}),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    sequence: Mapped[int] = mapped_column(Integer, default=0)
    source_ref: Mapped[str | None] = mapped_column(String(255))  # e.g. "pages 3-4" / "sheet Jan rows 2-9"
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    document_kind: Mapped[str | None] = mapped_column(String(32))

    invoice_number: Mapped[str | None] = mapped_column(String(128))
    invoice_number_norm: Mapped[str | None] = mapped_column(String(128))
    invoice_date: Mapped[date | None] = mapped_column(Date, index=True)
    supplier_name: Mapped[str | None] = mapped_column(String(512))
    supplier_name_norm: Mapped[str | None] = mapped_column(String(512))
    customer_name: Mapped[str | None] = mapped_column(String(512))
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    tax: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    # adjustments between subtotal and total (null = not printed on the invoice)
    discount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    shipping: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    other_charges: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    total: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), index=True)
    currency: Mapped[str | None] = mapped_column(String(3), index=True)
    due_date: Mapped[date | None] = mapped_column(Date)
    payment_terms: Mapped[str | None] = mapped_column(String(255))
    line_items: Mapped[list] = mapped_column(JSONB, default=list)

    field_confidence: Mapped[dict] = mapped_column(JSONB, default=dict)
    uncertain_fields: Mapped[list] = mapped_column(JSONB, default=list)
    raw_extraction: Mapped[dict] = mapped_column(JSONB, default=dict)  # immutable model output
    extraction_method: Mapped[str] = mapped_column(String(32))  # llm | heuristic | spreadsheet
    model_name: Mapped[str | None] = mapped_column(String(64))

    status: Mapped[InvoiceStatus] = mapped_column(
        _enum(InvoiceStatus, "invoice_status"), default=InvoiceStatus.extracted, index=True
    )
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_corrected: Mapped[bool] = mapped_column(Boolean, default=False)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # optimistic concurrency: incremented on every ORM update; reviewers send the version they edited
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __mapper_args__ = {"version_id_col": version}

    document: Mapped[Document] = relationship(back_populates="invoices")
    issues: Mapped[list["ValidationIssue"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", passive_deletes=True
    )


class ValidationIssue(Base):
    __tablename__ = "validation_issues"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), index=True
    )
    code: Mapped[str] = mapped_column(String(64), index=True)
    field: Mapped[str | None] = mapped_column(String(64))
    severity: Mapped[Severity] = mapped_column(_enum(Severity, "issue_severity"))
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _created()

    document: Mapped[Document] = relationship(back_populates="issues")
    invoice: Mapped[Invoice | None] = relationship(back_populates="issues")


class Correction(Base):
    """Audit trail of manual corrections. Survives re-processing (invoice FK is SET NULL)."""

    __tablename__ = "corrections"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="SET NULL"), index=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    field: Mapped[str] = mapped_column(String(64))
    old_value = mapped_column(JSONB)
    new_value = mapped_column(JSONB)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class ProcessingEvent(Base):
    __tablename__ = "processing_events"

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    stage: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))  # started | completed | failed | info | retry
    message: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )

    document: Mapped[Document] = relationship(back_populates="events")


class DocumentChunk(Base):
    """Embedded text chunk for semantic search (pgvector, HNSW cosine index)."""

    __tablename__ = "document_chunks"
    __table_args__ = (
        Index(
            "ix_chunks_embedding_hnsw", "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("invoices.id", ondelete="CASCADE"))
    page_number: Mapped[int | None] = mapped_column(Integer)
    chunk_index: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))  # page | invoice
    content: Mapped[str] = mapped_column(Text)
    embedding = mapped_column(Vector(settings.embedding_dim))
    created_at: Mapped[datetime] = _created()


class ExtractionRun(Base):
    """Append-only history: one row per processing run of a document, never updated or replaced.

    The `invoices` table holds the current state (incl. human corrections); this table keeps what
    each run extracted, with which provider/model/prompt, so earlier results stay auditable."""

    __tablename__ = "extraction_runs"
    __table_args__ = (UniqueConstraint("document_id", "run", name="uq_extraction_runs_document_run"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    run: Mapped[int] = mapped_column(Integer)  # = documents.attempts of that run
    extractor: Mapped[str | None] = mapped_column(String(255))  # e.g. "llm:groq:openai/gpt-oss-120b"
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    schema_version: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))  # completed | needs_review
    invoice_count: Mapped[int] = mapped_column(Integer, default=0)
    records: Mapped[list] = mapped_column(JSONB, default=list)  # normalized output + raw model output per invoice
    issues: Mapped[dict] = mapped_column(JSONB, default=dict)  # validation issue counts by code
    usage: Mapped[dict] = mapped_column(JSONB, default=dict)  # token totals, models used, fallbacks
    reviews: Mapped[dict] = mapped_column(JSONB, default=dict)  # human corrections re-applied / conflicts
    created_at: Mapped[datetime] = _created()


class VerificationRun(Base):
    """Cross-verification of two documents (PDF↔PDF, PDF↔Excel, ...)."""

    __tablename__ = "verification_runs"

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    document_a_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    document_b_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)
    result: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = _created()
