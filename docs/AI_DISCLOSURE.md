# AI prompts and disclosure of AI-assisted development

## 1. AI used inside the product (runtime)

| Purpose | Model | Where |
|---|---|---|
| Invoice / receipt information extraction | Switchable in `.env` through **LangChain** `with_structured_output(LLMExtraction, include_raw=True)`: **Gemini** `gemini-3.5-flash` (native JSON schema, default), **Groq** `openai/gpt-oss-120b` (tool calling), **OpenRouter** `nvidia/nemotron-3.5-super-vl:free` (tool calling). Optional fallback chain (`LLM_FALLBACK_PROVIDERS`); temperature 0 except Gemini 3 (provider default, as Google recommends) | `backend/app/extraction/providers.py`, `backend/app/extraction/llm.py` |
| Semantic search embeddings (document chunks, invoice summaries, queries) | Google **gemini-embedding-2**, 768-d (`output_dimensionality`), asymmetric retrieval format: documents `title: … \| text: …`, queries `task: search result \| query: …` | `backend/app/services/embeddings.py` |
| OCR | PaddleOCR PP-OCRv5 (local model, not an LLM) | `backend/app/pipeline/ocr.py` |

Each extracted invoice records which provider and model produced it (`model_name`, e.g. `gemini:gemini-3.5-flash`)
plus token usage and any providers it fell back from (`raw.usage`). The same prompt and schema are used with
every provider.

**Data use.** Free API tiers may use submitted content to improve the provider's products (this applies to the
Google AI Studio free tier and to many OpenRouter `:free` models). Use paid keys (or `LLM_PROVIDER=none`) for
confidential documents. With no API key, or with `LLM_PROVIDER=none` and `EMBEDDINGS_ENABLED=false`, the system runs
fully offline with a rule-based extractor and keyword-only search.

### Extraction prompt (version `invoice-extract-v4`, schema `llm-extraction-2`)

System prompt — verbatim from `backend/app/extraction/prompts.py`:

```text
You are a meticulous financial document extraction engine.
You receive raw text extracted from a business document (digital PDF text, OCR output of a scan/photo,
or a rendered spreadsheet). Extract every invoice, receipt or credit note it contains.

STRICT RULES — never invent data:
1. Only extract values that are explicitly present in the text. If a field is absent, cut off,
   or illegible, return null. Never guess supplier/customer names, invoice numbers or dates.
2. Never calculate a missing amount. If the tax is not printed, tax = null even if total and subtotal
   are printed. If the subtotal is not printed, subtotal = null. Copy amounts exactly as printed.
3. Amounts: return plain numbers (no symbols, no thousands separators). Handle formats like
   "1,234.56", "1.234,56" (European) and "(120.00)" (negative). Credit notes keep negative totals
   only if printed negative.
4. Dates: return ISO 8601 (YYYY-MM-DD). Use the invoice/issue date, not the due date.
   If a numeric date is ambiguous (e.g. 03/04/2024) use any other date in the document, the
   currency or the supplier country to decide; if still ambiguous, pick day-first and list
   "invoice_date" in uncertain_fields with confidence <= 0.6.
5. Currency: ISO 4217 code. Map explicit symbols/codes (€→EUR, £→GBP, ৳/Tk→BDT, ₹/Rs→INR).
   A bare "$" with no other country evidence → USD with confidence <= 0.7. No symbol or code → null.
6. supplier_name is the party issuing the invoice (seller); customer_name is the "Bill To"/"Sold To"
   party. Do not swap them. Use the legal/company name as written, without addresses.
7. line_items: one entry per product/service row, in order. Do not include subtotal/tax/discount/
   shipping summary rows as line items. Use null for columns not shown. Report an invoice-level
   discount in `discount` (as a positive number), shipping/freight in `shipping`, and any other charge
   printed between the subtotal and the total (handling, fees, rounding) in `other_charges`; null when
   not printed. If prices already include tax ("incl. VAT"), copy subtotal, tax and total as printed.
   due_date and payment_terms only when printed.
8. The text may contain OCR errors (O↔0, l↔1, S↔5, missing decimal points). Correct a character only
   when the context makes it certain (e.g. totals that must be numeric); otherwise lower the confidence
   and add the field to uncertain_fields.
9. confidence: 0-1 per field reflecting how certain you are that the value is exactly right
   (1.0 = clearly printed and unambiguous; use a low score, not a guess, when unsure; null fields
   that are genuinely absent get confidence 1.0 for being absent).
10. evidence: quote the short source snippets containing the invoice number and the total.
11. If the text contains several distinct invoices/receipts, return one entry for each. If it contains
    no invoice-like document at all, return an empty invoices list and explain in notes.
```

User message template:

```text
Document: {filename}
Source: {source_ref} ({method}{quality})

<document_text>
{text}
</document_text>

Extract all invoices/receipts from the document text above following the rules.
```

`{method}` is `digital`, `ocr` or `spreadsheet`; `{quality}` adds the minimum OCR confidence for scanned pages so the
model knows to be careful. Text longer than 28 000 characters keeps the first 60 % and the last 40 % (totals are at the end).

### Response schema (enforced by each provider's structured-output mode and validated with Pydantic)

```text
LLMExtraction { invoices: LLMInvoice[], notes: string|null }
LLMInvoice {
  document_kind: "invoice"|"receipt"|"credit_note"|"proforma"|"other",
  invoice_number, invoice_date, due_date (YYYY-MM-DD), supplier_name, customer_name, payment_terms: string|null,
  subtotal, tax, discount, shipping, other_charges, total: number|null, currency: string|null (ISO 4217),
  line_items: { description: string|null, quantity, unit_price, amount: number|null }[],
  confidence: { <each field>: number 0-1 },
  uncertain_fields: string[], evidence: string|null
}
```

### How "do not invent values" is enforced (defence in depth)

1. Prompt rules 1-2 and nullable fields in the schema (the model is allowed — and told — to return null).
2. Per-field confidence and `uncertain_fields` reported by the model; OCR page confidence caps field confidence.
3. **Grounding check** (`backend/app/extraction/grounding.py`): every returned invoice number, name, amount and date
   must be found in the source text (amount matching is format-tolerant: `1.234,56` == `1234.56`). Ungrounded values
   are capped at confidence 0.4 and raise an `UNGROUNDED_VALUE` warning → manual review.
   If every provider fails, the rule-based extractor is used and the invoice is flagged `EXTRACTION_FALLBACK`.
4. Validation rules never fill values in; arithmetic checks only *report* inconsistencies.
5. Measured: the evaluation reports a **no-invention rate** (fields absent in the document that the system returned as
   null): 100% (19/19) in the 2026-12-26 run — see `docs/EVALUATION.md`.
6. Each run's raw AI output, model, `PROMPT_VERSION` and `SCHEMA_VERSION` are stored append-only in `extraction_runs`.

## 2. AI-assisted development (disclosure)

This project was developed with the help of an AI coding assistant (**Claude**, Anthropic, used through
Claude Code in VS Code). The assistant was used for:

* drafting the architecture, database schema and project scaffolding;
* writing backend, frontend, test and evaluation code, Dockerfiles and documentation;
* running the test suite, the evaluation and headless-browser screenshots to verify the work, and fixing the
  defects those runs revealed (e.g. a PaddleOCR/oneDNN crash, pandas-3 `NaN` values reaching JSONB, a
  SQLAlchemy auto-correlation bug in filtered search, regex edge cases in the fallback extractor).

The candidate's role: defining the requirements and technology stack, providing infrastructure/credentials,
reviewing the output and making the final decisions. All metrics in `docs/EVALUATION.md` and
`docs/TEST_RESULTS.md` were produced by actually running the code — none were written by hand.

Main prompt given to the assistant (summarised): *"Complete the attached AI Engineer assignment (document processing,
AI extraction, validation, REST API with background jobs, database + keyword/semantic search, React/Next.js UI,
tests and evaluation) using this stack: Next.js 16 + TypeScript, Tailwind + shadcn/ui, FastAPI (uv), Pydantic v2,
PostgreSQL 17, SQLAlchemy 2 async, Alembic, Celery + Redis, PyMuPDF, PaddleOCR, OpenCV + Pillow, pandas + openpyxl,
GPT-4o with structured outputs, text-embedding-3-small, pgvector, JWT + Argon2, local file storage, pytest, Docker
Compose. Create a separate database for the project using the credentials in .env, and support both dark and light UI."*

Follow-up change (summarised): *"Use LangChain with free AI APIs (Gemini, Groq, OpenRouter), switchable from .env;
use Gemini for embeddings."* The assistant replaced the OpenAI SDK with LangChain providers, added the retry /
fallback logic, the 768-d embedding migration and reindex command, and updated tests and docs.

Hardening pass (summarised): *"Audit the system and make it production-grade: processing reliability, grounded and
versioned extraction, Decimal money rules (discount, shipping, tax-inclusive), preserving human corrections across
re-processing, optimistic locking, security configuration, observability, Docker, tests and a re-measured AI
evaluation."* The assistant added run tokens and stale-job recovery, review carry-over with conflict flags,
`extraction_runs` history, the money rules, a production configuration guard, request ids in logs, one additive
migration and 37 tests, then re-ran the evaluation with the current providers (`docs/EVALUATION.md`).
