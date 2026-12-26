# Database schema

PostgreSQL 17 with the `vector` (pgvector 0.8) and `pg_trgm` extensions. Managed with Alembic
(`backend/alembic/versions/`); models in `backend/app/models/entities.py`.

```mermaid
erDiagram
    users ||--o{ documents : owns
    users ||--o{ invoices : owns
    users ||--o{ verification_runs : runs
    documents ||--o{ document_pages : "text per page / sheet block"
    documents ||--o{ invoices : "extracted records"
    documents ||--o{ validation_issues : "document-level issues"
    documents ||--o{ processing_events : "processing history"
    documents ||--o{ document_chunks : "embeddings"
    documents ||--o{ corrections : "audit trail"
    invoices ||--o{ validation_issues : "invoice-level issues"
    invoices ||--o{ corrections : "manual edits"
    invoices ||--o{ document_chunks : "invoice summary vector"
    documents ||--o{ verification_runs : "A / B"
    documents ||--o{ extraction_runs : "append-only run history"

    users {
        uuid id PK
        varchar email UK
        varchar full_name
        varchar hashed_password "Argon2id"
        enum role "admin | reviewer"
        bool is_active
        timestamptz created_at
    }
    documents {
        uuid id PK
        uuid owner_id FK
        varchar original_filename "trigram index"
        varchar stored_path "random name"
        enum file_type "pdf | image | xlsx | xls | csv"
        varchar mime_type
        bigint size_bytes
        varchar sha256 "duplicate-file detection"
        enum status "queued | processing | completed | needs_review | failed"
        varchar stage
        int progress "0-100"
        int page_count
        int invoice_count
        text error_message
        int attempts
        varchar task_id
        int processing_ms
        jsonb meta "sheets, detected kind"
        timestamptz created_at
        timestamptz started_at
        timestamptz completed_at
    }
    document_pages {
        uuid id PK
        uuid document_id FK
        int page_number "unique per document"
        varchar sheet_name
        text text
        varchar method "digital | ocr | spreadsheet | failed"
        float ocr_confidence
        jsonb quality "sharpness, contrast, preprocessing"
        text error
        tsvector tsv "GENERATED, GIN index"
    }
    invoices {
        uuid id PK
        uuid document_id FK
        uuid owner_id FK
        int sequence
        varchar source_ref "page 3-4 / sheet rows"
        varchar document_kind
        varchar invoice_number
        varchar invoice_number_norm "dup detection"
        date invoice_date
        varchar supplier_name "trigram index"
        varchar supplier_name_norm
        varchar customer_name "trigram index"
        numeric subtotal "18,2"
        numeric tax "18,2"
        numeric discount "18,2, stored positive, subtracted"
        numeric shipping "18,2"
        numeric other_charges "18,2"
        numeric total "18,2"
        char currency "ISO-4217"
        date due_date
        varchar payment_terms
        jsonb line_items
        jsonb field_confidence
        jsonb uncertain_fields
        jsonb raw_extraction "immutable model output, usage, evidence"
        varchar extraction_method "llm | heuristic | spreadsheet"
        varchar model_name
        enum status "extracted | needs_review | approved"
        bool needs_review
        bool is_corrected
        uuid reviewed_by FK
        timestamptz reviewed_at
        int version "optimistic locking (version_id_col)"
    }
    extraction_runs {
        uuid id PK
        uuid document_id FK
        uuid owner_id FK
        int run "UK with document_id; = documents.attempts"
        varchar extractor "llm:provider:model | heuristic"
        varchar prompt_version
        varchar schema_version
        varchar status
        int invoice_count
        jsonb records "AI output of this run (pre-correction)"
        jsonb issues "issue counts by code"
        jsonb usage "token totals, models, fallbacks"
        jsonb reviews "human reviews re-applied / conflicts"
        timestamptz created_at
    }
    validation_issues {
        uuid id PK
        uuid document_id FK
        uuid invoice_id FK "null = document-level"
        varchar code
        varchar field
        enum severity "error | warning | info"
        text message
        jsonb details
        bool resolved
    }
    corrections {
        uuid id PK
        uuid document_id FK
        uuid invoice_id FK "SET NULL on reprocess"
        uuid user_id FK
        varchar field
        jsonb old_value
        jsonb new_value
        text comment
        timestamptz created_at
    }
    processing_events {
        uuid id PK
        uuid document_id FK
        varchar stage "upload | parse | ocr | extract | validate | index | pipeline | correction | review"
        varchar status "started | completed | failed | retry | info"
        text message
        jsonb details
        int duration_ms
        int attempt
        timestamptz created_at
    }
    document_chunks {
        uuid id PK
        uuid document_id FK
        uuid owner_id FK
        uuid invoice_id FK
        int page_number
        int chunk_index
        varchar kind "page | invoice"
        text content
        vector embedding "768-d (EMBEDDING_DIM), HNSW cosine"
    }
    verification_runs {
        uuid id PK
        uuid owner_id FK
        uuid document_a_id FK
        uuid document_b_id FK
        jsonb summary
        jsonb result
        timestamptz created_at
    }
```

## Notes

| Table | Purpose / notable choices |
|---|---|
| `documents` | One row per uploaded file. `status` + `stage` + `progress` drive the UI; `attempts` counts (re)processing runs. `sha256` flags byte-identical re-uploads. |
| `document_pages` | Extracted text per PDF page, image frame or block of spreadsheet rows, with method and OCR confidence. `tsv` is a **generated** column (`to_tsvector('english', text)`) with a GIN index, so full-text search is always consistent. |
| `invoices` | Structured results. Money is `NUMERIC(18,2)` (never floats; values are quantized with `ROUND_HALF_UP` through `normalize.money()` before they are stored or compared). `version` is SQLAlchemy's `version_id_col`: every UPDATE checks and bumps it, and the API maps a stale write to HTTP 409. `raw_extraction["carried_review"]` records conflicts between a kept human correction and a newer AI reading. `raw_extraction` keeps the original model output, token usage, prompt version, evidence quotes and which fields were ungrounded — the corrected values live in the columns, the original stays for audit. `*_norm` columns support duplicate detection (`INV-0042` = `inv 42`; `Acme Ltd` = `ACME Limited`). |
| `validation_issues` | Output of the validation rules (`MISSING_FIELD`, `TOTAL_MISMATCH`, `LINE_ITEMS_SUBTOTAL_MISMATCH`, `LINE_ITEM_MATH`, `INVALID_NUMBER`, `INVALID_DATE`, `INVALID_CURRENCY`, `TAX_RATE_UNUSUAL`, `LOW_CONFIDENCE`, `UNGROUNDED_VALUE`, `DUPLICATE_INVOICE`, `POSSIBLE_DUPLICATE`, `NOT_AN_INVOICE`) and document-level checks (`DUPLICATE_FILE`, `PAGE_PROCESSING_FAILED`, `LOW_OCR_QUALITY`, `NO_INVOICE_FOUND`). Re-run after every correction. |
| `corrections` | Field-level audit trail of manual edits (old → new, who, when, note). Money values are stored as exact 2-dp strings. On re-processing the invoice row is re-created; the corrections are re-linked to the matching new invoice (`app/services/reviews.py`). |
| `extraction_runs` | **Append-only** history, one row per processing run (`UNIQUE(document_id, run)`): extractor/model, prompt and schema version, the raw AI records of that run, issue counts, token usage and what happened to carried-over human reviews. Never updated; `GET /documents/{id}/extractions`. |
| `processing_events` | Append-only processing history (timeline in the UI). Uses `clock_timestamp()` so events inside one transaction are ordered. |
| `document_chunks` | ~1800-char page chunks plus one natural-language summary per invoice, embedded with Gemini `gemini-embedding-2` at 768 dimensions (`EMBEDDING_DIM`, L2-normalised), HNSW index (`m=16, ef_construction=64`, cosine). The dimension is set by migration `5b1e9d2a7c40` (was 1536 for the original OpenAI build); to change it, run `python -m app.cli reindex`, which resizes the column, rebuilds the index and re-embeds every document (`app/db/vector_admin.py`). `owner_id` is denormalised so vector search is tenant-filtered without a join. |
| `verification_runs` | Saved PDF↔PDF / PDF↔Excel cross-verification reports. |

### Migrations

| Revision | Change | Data impact |
|---|---|---|
| `5b1e9d2a7c40` | embedding dimension 1536 → 768 | embeddings rebuilt by `app.cli reindex` |
| `7c2e4a91d5f3` | `invoices.discount/shipping/other_charges/due_date/payment_terms/version`, table `extraction_runs` | additive only: new nullable columns, `version` defaults to 1, new table. Downgrade drops only these. |

Migrations run as an explicit step (`alembic upgrade head`; the compose `migrate` service), never inside API start-up.

### Indexes

* `documents(owner_id, created_at)`, `documents(status)`, `documents(sha256)`, GIN trigram on `original_filename`
* `invoices(invoice_number_norm, supplier_name_norm)`, `invoices(invoice_date)`, `invoices(total)`,
  `invoices(currency)`, `invoices(needs_review)`, `invoices(status)`, GIN trigram on `supplier_name`, `customer_name`
* `document_pages(document_id, page_number)` unique, GIN on `tsv`
* `document_chunks` HNSW on `embedding vector_cosine_ops`
* `extraction_runs(document_id)`, `extraction_runs(owner_id)`, unique `(document_id, run)`
* foreign-key columns on all child tables

### Databases used in this project

| Database | Used by |
|---|---|
| `docintel_db` | the application (`DATABASE_URL`) |
| `docintel_test` | the automated test suite (re-created on each run) |
| `docintel_eval` | the evaluation harness (reset on each run) |
