"""Pydantic schemas: the LLM structured-output contract (LangChain with_structured_output) and internal records."""

from typing import Literal

from pydantic import BaseModel, Field

INVOICE_FIELDS = (
    "invoice_number", "invoice_date", "supplier_name", "customer_name",
    "subtotal", "tax", "total", "currency", "line_items",
)


class LLMLineItem(BaseModel):
    description: str | None = Field(description="Item/service description exactly as written")
    quantity: float | None = Field(description="Quantity, null if not shown")
    unit_price: float | None = Field(description="Unit price, null if not shown")
    amount: float | None = Field(description="Line total as printed, null if not shown")


class LLMFieldConfidence(BaseModel):
    invoice_number: float = Field(description="0-1 confidence")
    invoice_date: float
    supplier_name: float
    customer_name: float
    subtotal: float
    tax: float
    total: float
    currency: float
    line_items: float


class LLMInvoice(BaseModel):
    document_kind: Literal["invoice", "receipt", "credit_note", "proforma", "other"]
    invoice_number: str | None
    invoice_date: str | None = Field(description="ISO 8601 date YYYY-MM-DD, or null")
    supplier_name: str | None = Field(description="Seller / vendor / issuer")
    customer_name: str | None = Field(description="Buyer / bill-to party")
    subtotal: float | None = Field(description="Amount before tax, as printed")
    tax: float | None = Field(description="Total tax amount (VAT/GST/sales tax), as printed")
    total: float | None = Field(description="Grand total / amount due, as printed")
    currency: str | None = Field(description="ISO 4217 code, e.g. USD, EUR, BDT")
    line_items: list[LLMLineItem]
    confidence: LLMFieldConfidence
    uncertain_fields: list[str] = Field(description="Fields that are illegible, ambiguous or guessed")
    evidence: str | None = Field(description="Short quote(s) from the text supporting number and total")


class LLMExtraction(BaseModel):
    invoices: list[LLMInvoice] = Field(description="One entry per distinct invoice/receipt in the text")
    notes: str | None


class ExtractedInvoice(BaseModel):
    """Normalized extraction record produced by any extractor (LLM, heuristic, spreadsheet)."""

    document_kind: str | None = "invoice"
    invoice_number: str | None = None
    invoice_date: str | None = None  # ISO date
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: float | None = None
    tax: float | None = None
    total: float | None = None
    currency: str | None = None
    line_items: list[dict] = Field(default_factory=list)
    field_confidence: dict[str, float] = Field(default_factory=dict)
    uncertain_fields: list[str] = Field(default_factory=list)
    evidence: str | None = None
    method: str = "llm"
    model_name: str | None = None
    source_ref: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    raw: dict = Field(default_factory=dict)
