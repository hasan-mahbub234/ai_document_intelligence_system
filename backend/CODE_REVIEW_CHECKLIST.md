# Backend code review checklist

Read the files in this order. Each phase builds on the one before it: foundations first, then the
path one uploaded document takes (upload → parse → extract → validate → index → search), then the
API, tests and evaluation. Tick a box when you have read the file and understood it.

Each phase ends with **checkpoint questions**. If you can answer them without looking, move on.

> Tip: keep [`../docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) open beside the code. Its diagram
> is the map for this checklist.

**Progress:** 0 / 56 items

| Phase | Area | Items | Lines |
|---|---|---:|---:|
| 1 | Project setup | 5 | ~270 |
| 2 | Core: config, security, DB session | 3 | 187 |
| 3 | Data model & migrations | 5 | ~650 |
| 4 | API contract (Pydantic schemas) | 1 | 293 |
| 5 | Parsing pipeline (files → text) | 8 | ~800 |
| 6 | AI extraction (text → invoice fields) | 8 | ~930 |
| 7 | Services: validation, processing, search, … | 5 | ~1020 |
| 8 | Background workers | 2 | 114 |
| 9 | HTTP API | 7 | ~850 |
| 10 | Tests | 8 | ~1310 |
| 11 | Evaluation harness | 4 | ~1280 |

The empty `__init__.py` files under `app/`, `app/*/` and `tests/` only mark packages. You don't need
to read them.

---

## Phase 1 — Project setup

- [ ] [`pyproject.toml`](pyproject.toml) (57). Dependencies and pytest config. Note `package = false`,
  `asyncio_mode = "auto"`, and the `ocr` / `live_llm` markers used to select tests.
- [ ] [`.python-version`](.python-version) (1). Pins Python 3.12 for `uv`.
- [ ] `uv.lock` (skim only). Exact versions that `uv sync` installs. Don't read it line by line.
- [ ] [`Dockerfile`](Dockerfile) (25) and [`.dockerignore`](.dockerignore) (8). How the image is
  built. The same image runs both the API and the Celery worker.
- [ ] [`alembic.ini`](alembic.ini) (148). Mostly the generated default; look only at `script_location`
  and `file_template`.

**Checkpoint:** Which command installs the packages? Which pytest marker skips the slow OCR tests?

---

## Phase 2 — Core

- [ ] [`app/core/config.py`](app/core/config.py) (104). Every setting comes from env vars / `.env`
  (pydantic-settings). Note:
  - both `.env` locations are read;
  - `cors_origins` uses `NoDecode`;
  - `sync_database_url` swaps asyncpg for psycopg2, for Celery;
  - `llm_available` / `embeddings_available`;
  - the processing knobs: `ocr_fanout_threshold`, `ocr_batch_size`, `amount_tolerance`,
    `low_confidence_threshold`.
- [ ] [`app/core/security.py`](app/core/security.py) (45). Argon2 password hashing and JWT creation
  and decoding. Note the `type: "access"` claim check.
- [ ] [`app/db/session.py`](app/db/session.py) (38). There are **two** engines: async (used by FastAPI)
  and sync (used by Celery and the pipeline). `get_db()` is the FastAPI dependency;
  `sync_session()` is a context manager that commits or rolls back.

**Checkpoint:** Why does the project need both a sync and an async database engine? Where does the
JWT secret come from?

---

## Phase 3 — Data model & migrations

- [ ] [`app/models/entities.py`](app/models/entities.py) (329). **The most important file to
  understand.** Read it slowly. The tables:
  - `User`
  - `Document`: one uploaded file, with status, stage, progress, sha256, attempts, meta
  - `DocumentPage`: text per page, method (digital/ocr/spreadsheet), OCR confidence, and a
    generated `tsv` column for full-text search
  - `Invoice`: extracted fields as `Numeric(18,2)`, `*_norm` columns for matching, JSONB
    `line_items` / `field_confidence` / `raw`
  - `ValidationIssue`
  - `Correction`: audit trail of manual edits
  - `ProcessingEvent`: stage history
  - `DocumentChunk`: `Vector(1536)` embeddings with an HNSW index
  - `VerificationRun`

  Look at each table's indexes and its `ondelete` rules.
- [ ] [`app/models/__init__.py`](app/models/__init__.py) (17). Re-exports the models.
- [ ] [`alembic/env.py`](alembic/env.py) (35). Points Alembic at the settings URL and the models'
  metadata.
- [ ] [`alembic/versions/20261222_c344f77936f8_initial_schema.py`](alembic/versions/20261222_c344f77936f8_initial_schema.py)
  (258). The real DDL: `CREATE EXTENSION vector / pg_trgm`, enums, tables, GIN/HNSW indexes.
  Compare it with `entities.py`.
- [ ] [`alembic/script.py.mako`](alembic/script.py.mako) (28). Template for new migrations. Skim it.

**Checkpoint:**
- What is the difference between `Document.status` and `Invoice.status`?
- How is keyword search made fast (which column, which index)?
- Why are amounts stored as `Numeric` and not `float`?
- What happens to a `Correction` when its invoice is deleted?

---

## Phase 4 — API contract

- [ ] [`app/schemas/api.py`](app/schemas/api.py) (293). All request and response models.
  - `ORM` enables `from_attributes`.
  - Compare `InvoiceOut` with the `Invoice` model.
  - Also look at `InvoiceCorrection` (what a user may edit), `SearchRequest`/`SearchFilters`, and
    `UploadResponse` (accepted vs rejected).

**Checkpoint:** Which fields can a reviewer correct? What does an upload return for a file it
refuses?

---

## Phase 5 — Parsing pipeline (file → text per page)

- [ ] [`app/pipeline/types.py`](app/pipeline/types.py) (18). `PageText` (the unit passed through the
  whole pipeline) and `DocumentProcessingError`.
- [ ] [`app/pipeline/filetypes.py`](app/pipeline/filetypes.py) (101). Checks the **magic bytes**, so
  the type is never trusted from the extension. `detect_file_type` rejects mismatches such as a
  PDF renamed `.png`.
- [ ] [`app/services/storage.py`](app/services/storage.py) (66). Streams uploads to disk in 1 MB
  chunks, enforces the size limit and computes sha256 on the way. `resolve_stored` prevents path
  traversal.
- [ ] [`app/pipeline/pdf.py`](app/pipeline/pdf.py) (103). PyMuPDF.
  - `extract_digital_text` returns the text plus the list of pages that need OCR.
  - `_needs_ocr` decides when a page is a scan.
  - `render_page` produces the image for OCR.
- [ ] [`app/pipeline/preprocess.py`](app/pipeline/preprocess.py) (117). OpenCV clean-up before OCR:
  `assess_quality` (blur and contrast), resize limits, `estimate_skew`/`deskew`, and denoise/CLAHE
  in `enhance_for_ocr`.
- [ ] [`app/pipeline/ocr.py`](app/pipeline/ocr.py) (129). PaddleOCR.
  - The lazy singleton `get_engine` sets `enable_mkldnn=False` because of a Paddle 3.3 crash.
  - `_reconstruct_lines` turns word boxes back into reading-order lines.
  - When confidence is below `RETRY_CONFIDENCE`, the other image variant is tried too.
- [ ] [`app/pipeline/image.py`](app/pipeline/image.py) (50). PNG/JPG/TIFF, including multi-frame
  TIFF. Corrupted images raise `DocumentProcessingError`.
- [ ] [`app/pipeline/spreadsheet.py`](app/pipeline/spreadsheet.py) (164). CSV (encoding and delimiter
  sniffing), XLSX (openpyxl), XLS (xlrd). `_detect_header` skips title rows. Returns both
  `SheetTable`s (for the mapper) and text pages (for search and the LLM).

**Checkpoint:**
- How does the system decide that a PDF page needs OCR?
- What happens when a 1,000-page PDF is a scan?
- How is a semicolon CSV with decimal commas read correctly?
- Why does a file renamed from `.pdf` to `.png` get rejected?

---

## Phase 6 — AI extraction (text → structured invoice)

- [ ] [`app/extraction/normalize.py`](app/extraction/normalize.py) (163). Turns messy values into clean
  ones: `parse_amount` handles `1.234,56`, `(100)` and currency symbols; `parse_date` handles
  day-first vs month-first; `detect_currency`, `normalize_invoice_number`, `normalize_name` (strips
  Ltd/Inc/GmbH), and `json_safe` (NaN → null).
- [ ] [`app/extraction/schemas.py`](app/extraction/schemas.py) (74). `LLMExtraction`/`LLMInvoice` is
  the schema GPT-4o must return (structured outputs). `ExtractedInvoice` is the internal record
  that every extractor produces.
- [ ] [`app/extraction/segmentation.py`](app/extraction/segmentation.py) (115). Splits a long PDF into
  per-invoice `Segment`s using the invoice number, headings and totals. Continuation pages attach
  to the previous invoice. `truncate_for_llm` caps the input size.
- [ ] [`app/extraction/prompts.py`](app/extraction/prompts.py) (45). The system prompt; it is versioned
  (`PROMPT_VERSION`). Read every rule, especially "never invent values: use null".
- [ ] [`app/extraction/llm.py`](app/extraction/llm.py) (156).
  - `_call_llm` calls `client.chat.completions.parse(response_format=...)` with tenacity retries on
    transient errors.
  - `extract_segments` runs segments in parallel on a bounded thread pool and **falls back to the
    heuristic extractor** when the LLM fails.
- [ ] [`app/extraction/grounding.py`](app/extraction/grounding.py) (80). Anti-hallucination check. Every
  extracted value must appear in the source text; if it doesn't, its confidence is capped at 0.4 and
  it is listed in `raw.ungrounded_fields`.
- [ ] [`app/extraction/heuristic.py`](app/extraction/heuristic.py) (92). Regex fallback used when there
  is no API key or the LLM fails. `_labelled_amount` takes the last number on the last line with
  the label and skips percentages.
- [ ] [`app/extraction/spreadsheet_mapper.py`](app/extraction/spreadsheet_mapper.py) (203). Deterministic
  path for registers: `SYNONYMS` maps headers such as "Vendor" or "Grand Total" to fields, and rows
  are grouped by invoice number. Only sheets it can't map go to the LLM.

**Checkpoint:**
- Name the three ways an invoice can be extracted, and when each is used.
- How does the system stop GPT-4o from making up a customer name?
- Why are spreadsheets not simply sent to the LLM?
- What happens if OpenAI is down?

---

## Phase 7 — Services (the business logic)

- [ ] [`app/services/validation.py`](app/services/validation.py) (232).
  - `validate_fields`: required/recommended fields, invalid or negative amounts,
    subtotal + tax = total, line-item sum = subtotal (with tolerance), future dates, low
    confidence.
  - `find_duplicates`: same invoice number and supplier across documents.
  - `validate_and_store`: replaces old issues and sets `needs_review`.
- [ ] [`app/services/embeddings.py`](app/services/embeddings.py) (53). `chunk_text` (overlapping
  chunks), then batched `text-embedding-3-small` calls.
- [ ] [`app/services/processing.py`](app/services/processing.py) (395). **The orchestrator. Read it
  twice.**
  - `stage()` is a context manager that writes `ProcessingEvent`s and progress.
  - `start_and_parse` (0–60%), with `ocr_pages` for scanned pages.
  - `finalize`: `_extract` (60–85%), `_save_invoices`, `_validate` (85–92%) including the
    document-level issues `DUPLICATE_FILE` / `PAGE_PROCESSING_FAILED` / `LOW_OCR_QUALITY` /
    `NO_INVOICE_FOUND`, then `_index` (92–100%).
  - `mark_failed`; `run_inline` (used by tests and evaluation).
- [ ] [`app/services/search.py`](app/services/search.py) (207).
  - `keyword_search`: `websearch_to_tsquery` on page `tsv` plus trigram matching on invoice fields.
  - `semantic_search`: pgvector cosine distance with a similarity floor.
  - `_rrf`: Reciprocal Rank Fusion (k = 60) for hybrid mode.
  - Every query is scoped to the owner (`_doc_conds`).
- [ ] [`app/services/cross_verify.py`](app/services/cross_verify.py) (134). Matches invoices between
  two documents, by invoice number first and by supplier + date + total as a fallback.
  `compare_pair` diffs amounts (with tolerance) and names (fuzzy).
> `storage.py` was already read in Phase 5.

**Checkpoint:**
- List the stages and progress ranges of one document.
- What makes a document `needs_review` instead of `completed`?
- How does hybrid search combine two ranked lists?
- Why can a user never see another user's documents in search?

---

## Phase 8 — Background workers

- [ ] [`app/workers/celery_app.py`](app/workers/celery_app.py) (35).
  - Default queue `default`; `ocr_batch` goes to the `ocr` queue. That is why the worker needs
    `-Q default,ocr`.
  - `acks_late` + `reject_on_worker_lost` mean a crashed job is redelivered.
  - Prefetch 1. After each fork, `_init_worker` disposes the DB engine.
- [ ] [`app/workers/tasks.py`](app/workers/tasks.py) (79).
  - `process_document`: parse; if the scan has more than `ocr_fanout_threshold` pages, a
    **chord** of `ocr_batch` tasks runs in parallel and then `finalize_document`.
  - `_handle_failure`: retry transient errors, mark the document failed otherwise.
  - `on_chord_error`.

**Checkpoint:** Trace what happens when a 50-page scanned PDF is uploaded, task by task. What
happens if the worker is killed in the middle of a job?

---

## Phase 9 — HTTP API

- [ ] [`app/main.py`](app/main.py) (87). App factory: CORS, the security-headers middleware, the
  catch-all 500 handler, router registration and `/api/v1/health`.
- [ ] [`app/api/deps.py`](app/api/deps.py) (80).
  - `get_current_user` accepts a Bearer token **or** the HttpOnly cookie. A cookie-authenticated
    write must send the `X-Requested-With` header (CSRF protection).
  - `rate_limit` is a Redis fixed-window counter.
- [ ] [`app/api/routes/auth.py`](app/api/routes/auth.py) (74). register / login / token (for the
  Swagger "Authorize" button) / logout / me. `_DUMMY_HASH` keeps login timing the same whether or
  not the email exists.
- [ ] [`app/api/routes/documents.py`](app/api/routes/documents.py) (302).
  - `upload_documents` validates and stores each file, then `enqueue`s it; if the broker is down,
    the document is marked failed.
  - Also: list/filter, `stats`, detail/status/results/pages/events, file download (CSP header for
    non-PDF files), single reprocess and `reprocess-failed`.
  - `get_owned_document` provides the tenant isolation.
- [ ] [`app/api/routes/invoices.py`](app/api/routes/invoices.py) (218). List with filters; `PATCH`
  correction writes a `Correction` row per changed field, re-runs validation and refreshes the
  document status. Also approve, revalidate and the corrections history.
- [ ] [`app/api/routes/search.py`](app/api/routes/search.py) (17). A thin wrapper around
  `services/search.py`.
- [ ] [`app/api/routes/verify.py`](app/api/routes/verify.py) (68). Runs and stores a cross-verification
  between two finished documents.

**Checkpoint:**
- What stops one user from opening another user's document by guessing its UUID?
- What happens in the database, step by step, when a reviewer changes a total?
- Why does the upload return `202` instead of `200`?

---

## Phase 10 — Tests (read them as executable documentation)

- [ ] [`tests/conftest.py`](tests/conftest.py) (195).
  - Test settings: the `docintel_test` DB, eager Celery, temp storage, OpenAI disabled.
  - The schema is rebuilt per session and tables are truncated per test.
  - Fixtures `fake_llm`, `fake_embeddings`, `make_files`, and the `register` helper.
- [ ] [`tests/test_normalize_filetypes.py`](tests/test_normalize_filetypes.py) (85)
- [ ] [`tests/test_pdf_spreadsheet.py`](tests/test_pdf_spreadsheet.py) (152)
- [ ] [`tests/test_ocr.py`](tests/test_ocr.py) (94). Real PaddleOCR (`-m ocr`).
- [ ] [`tests/test_extraction.py`](tests/test_extraction.py) (145)
- [ ] [`tests/test_validation.py`](tests/test_validation.py) (149)
- [ ] [`tests/test_tasks.py`](tests/test_tasks.py) (141). Includes the chord fan-out and retry.
- [ ] [`tests/test_api.py`](tests/test_api.py) (351). The end-to-end flows through HTTP.

**Checkpoint:** How do the tests run the whole pipeline without Redis workers or OpenAI? Pick any
validation rule from Phase 7 and find the test that proves it.

---

## Phase 11 — Evaluation harness

- [ ] [`evaluation/synth.py`](evaluation/synth.py) (443). Generates the synthetic invoices: PDF
  layouts, scan degradation (`degrade`), images, registers and corrupted files, each with the
  correct values.
- [ ] [`evaluation/build_dataset.py`](evaluation/build_dataset.py) (144). The labelled 49-file
  evaluation set (seed 2024).
- [ ] [`evaluation/run_eval.py`](evaluation/run_eval.py) (446). Runs the pipeline on every file and
  scores it (field accuracy, detection recall and precision, no-invention rate, timings). Writes
  `docs/EVALUATION.md`.
- [ ] [`evaluation/build_samples.py`](evaluation/build_samples.py) (245). The hands-on
  `sample_data/` pack (seed 7777).

**Checkpoint:** How is "field accuracy" measured? Why is the evaluation set kept separate from the
sample pack?

---

## Final self-test

Explain out loud, without notes, what happens from the moment a user drops `scanned_3_invoices.pdf`
on the upload page until it appears in search results. Name each file and function involved. If
you can, you understand the backend.

## Notes / questions while reading

| File | Line | Note or question |
|---|---|---|
| | | |
