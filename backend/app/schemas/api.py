"""Request/response schemas for the REST API."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models import DocumentStatus, FileType, InvoiceStatus, Severity, UserRole


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- auth
class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=200)

    @field_validator("password")
    @classmethod
    def _strength(cls, v: str) -> str:
        if not any(c.isdigit() for c in v) or not any(c.isalpha() for c in v):
            raise ValueError("Password must contain letters and digits")
        return v


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class UserOut(ORM):
    id: UUID
    email: str
    full_name: str | None
    role: UserRole
    created_at: datetime


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


# ---------- documents
class DocumentOut(ORM):
    id: UUID
    original_filename: str
    file_type: FileType
    mime_type: str
    size_bytes: int
    sha256: str
    status: DocumentStatus
    stage: str | None
    progress: int
    page_count: int | None
    invoice_count: int
    error_message: str | None
    attempts: int
    processing_ms: int | None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class DocumentStatusOut(ORM):
    id: UUID
    status: DocumentStatus
    stage: str | None
    progress: int
    error_message: str | None
    invoice_count: int
    page_count: int | None
    updated_at: datetime


class UploadRejected(BaseModel):
    filename: str
    reason: str


class UploadResponse(BaseModel):
    accepted: list[DocumentOut]
    rejected: list[UploadRejected]


class PageOut(ORM):
    page_number: int
    sheet_name: str | None
    text: str
    method: str
    ocr_confidence: float | None
    quality: dict
    error: str | None


class EventOut(ORM):
    id: UUID
    stage: str
    status: str
    message: str | None
    details: dict
    duration_ms: int | None
    attempt: int
    created_at: datetime


class IssueOut(ORM):
    id: UUID
    invoice_id: UUID | None
    code: str
    field: str | None
    severity: Severity
    message: str
    details: dict
    created_at: datetime


class LineItem(BaseModel):
    description: str | None = None
    quantity: float | None = None
    unit_price: float | None = None
    amount: float | None = None


class InvoiceOut(ORM):
    id: UUID
    document_id: UUID
    sequence: int
    source_ref: str | None
    page_start: int | None
    page_end: int | None
    document_kind: str | None
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    subtotal: Decimal | None
    tax: Decimal | None
    discount: Decimal | None = None
    shipping: Decimal | None = None
    other_charges: Decimal | None = None
    total: Decimal | None
    currency: str | None
    due_date: date | None = None
    payment_terms: str | None = None
    line_items: list[LineItem]
    field_confidence: dict[str, float | None]
    uncertain_fields: list[str]
    extraction_method: str
    model_name: str | None
    status: InvoiceStatus
    needs_review: bool
    is_corrected: bool
    reviewed_at: datetime | None
    version: int = 1  # send back as expected_version when correcting / approving
    created_at: datetime
    updated_at: datetime
    issues: list[IssueOut] = []


class InvoiceListItem(ORM):
    id: UUID
    document_id: UUID
    document_filename: str | None = None
    invoice_number: str | None
    invoice_date: date | None
    supplier_name: str | None
    customer_name: str | None
    total: Decimal | None
    currency: str | None
    status: InvoiceStatus
    needs_review: bool
    is_corrected: bool
    issue_count: int = 0
    error_count: int = 0


class DocumentDetailOut(DocumentOut):
    meta: dict
    invoices: list[InvoiceOut]
    document_issues: list[IssueOut]


class Page(BaseModel):
    items: list[Any]
    total: int
    page: int
    page_size: int


class StatsOut(BaseModel):
    documents_total: int
    by_status: dict[str, int]
    by_type: dict[str, int]
    invoices_total: int
    invoices_needing_review: int
    invoices_approved: int
    total_amount_by_currency: dict[str, float]
    avg_processing_ms: float | None
    open_issues_by_code: dict[str, int]


# ---------- corrections
class InvoiceCorrection(BaseModel):
    invoice_number: str | None = None
    invoice_date: date | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: Decimal | None = Field(default=None, max_digits=18, decimal_places=2)
    tax: Decimal | None = Field(default=None, max_digits=18, decimal_places=2)
    discount: Decimal | None = Field(default=None, max_digits=18, decimal_places=2, ge=0)
    shipping: Decimal | None = Field(default=None, max_digits=18, decimal_places=2)
    other_charges: Decimal | None = Field(default=None, max_digits=18, decimal_places=2)
    total: Decimal | None = Field(default=None, max_digits=18, decimal_places=2)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    due_date: date | None = None
    payment_terms: str | None = Field(default=None, max_length=255)
    line_items: list[LineItem] | None = None
    document_kind: Literal["invoice", "receipt", "credit_note", "proforma", "other"] | None = None
    comment: str | None = Field(default=None, max_length=2000)
    expected_version: int | None = Field(
        default=None, ge=1, description="The invoice `version` you edited; 409 if someone changed it since")


class ApproveRequest(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)


class ExtractionRunOut(ORM):
    id: UUID
    run: int
    extractor: str | None
    prompt_version: str | None
    schema_version: str | None
    status: str
    invoice_count: int
    issues: dict
    usage: dict
    reviews: dict
    records: list
    created_at: datetime


class CorrectionOut(ORM):
    id: UUID
    invoice_id: UUID | None
    user_id: UUID | None
    field: str
    old_value: Any
    new_value: Any
    comment: str | None
    created_at: datetime


# ---------- search
class SearchFilters(BaseModel):
    supplier: str | None = None
    customer: str | None = None
    invoice_number: str | None = None
    currency: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    min_total: Decimal | None = None
    max_total: Decimal | None = None
    needs_review: bool | None = None
    file_type: FileType | None = None
    status: DocumentStatus | None = None


class SearchRequest(BaseModel):
    query: str = Field(default="", max_length=1000)
    mode: Literal["keyword", "semantic", "hybrid"] = "hybrid"
    filters: SearchFilters = SearchFilters()
    limit: int = Field(default=20, ge=1, le=100)


class SearchHit(BaseModel):
    document_id: UUID
    filename: str
    file_type: FileType
    status: DocumentStatus
    invoice_id: UUID | None = None
    invoice_number: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    invoice_date: date | None = None
    total: Decimal | None = None
    currency: str | None = None
    page_number: int | None = None
    snippet: str | None = None
    score: float
    match: list[str]


class SearchResponse(BaseModel):
    query: str
    mode: str
    semantic_available: bool
    hits: list[SearchHit]
    took_ms: int


# ---------- verification
class VerifyRequest(BaseModel):
    document_a_id: UUID
    document_b_id: UUID


class VerificationOut(ORM):
    id: UUID
    document_a_id: UUID
    document_b_id: UUID
    summary: dict
    result: dict
    created_at: datetime
    document_a_filename: str | None = None
    document_b_filename: str | None = None
