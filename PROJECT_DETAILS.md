# DocIntel: project details (briefing for a reviewer)

This file describes the whole project: what it must do, how it is built, why each technology was
chosen, the current state, and what still needs checking. Paths are relative to the repository root.
Facts marked **verified** were checked by running something; everything else is the design intent.

Last updated: 2026-12-26.

---

## 1. The assignment

The project answers "AI Engineer Task 1.3", an AI-powered document intelligence system with a
5-day deadline. Required:

| # | Requirement | Where it is met |
|---|---|---|
| 1 | Process PDF (digital, scanned, mixed, multi-page, multi-invoice, about 1000 pages), JPG, PNG, TIFF, XLSX, XLS, CSV | `backend/app/pipeline/` |
| 2 | OCR for scans and photos, with image quality handling | `pipeline/ocr.py`, `pipeline/preprocess.py` |
| 3 | AI extraction of invoice fields (number, date, supplier, customer, subtotal, tax, total, currency, line items) to JSON, without inventing values | `backend/app/extraction/` |
| 4 | Validation: missing fields, invalid values, arithmetic, duplicates, items that need manual review | `services/validation.py`, `services/processing.py` |
| 5 | REST API with background jobs: upload, status, results, reprocess failed jobs | `backend/app/api/routes/`, `backend/app/workers/` |
| 6 | Database, keyword search and semantic search | PostgreSQL + pg_trgm + pgvector, `services/search.py` |
| 7 | Web UI | `frontend/` (Next.js), light and dark theme (the user asked for both) |
| 8 | Cross-verification between documents (PDF↔PDF, PDF↔Excel) | `services/cross_verify.py`, `api/routes/verify.py` |
| 9 | Tests, an evaluation with measured accuracy, documentation, disclosure of AI use | `backend/tests/`, `backend/evaluation/`, `docs/` |

The user also asked for a dedicated database (`docintel_db`, separate from their other databases)
and for free AI APIs (Gemini, Groq, OpenRouter) that can be switched from `.env`.

---

## 2. Architecture at a glance

```
Browser ──> Next.js 16 (UI, proxies /api/v1 to the backend)
              │
              ▼
           FastAPI (async) ──enqueue──> Redis ──> Celery workers (queues: default, ocr)
              │                                     │
              ├──── PostgreSQL 17 (+ pgvector, pg_trgm) <──┤
              └──── local file storage (backend/storage) <─┤
                                                    ├─> PaddleOCR (local, CPU)
                                                    ├─> LLM via LangChain (Gemini / Groq / OpenRouter)
                                                    └─> Gemini embeddings (semantic search)
```

What happens to one uploaded file (`services/processing.py`):

| Stage | Progress | What happens |
|---|---|---|
| upload | 0 | API checks the file type by magic bytes, streams it to disk with a size limit, computes SHA-256, creates a `Document` (status `queued`) and enqueues `process_document` |
| parse | 0–60% | PDF text by PyMuPDF; pages without text go to OCR; images to OCR; spreadsheets to pandas. Scanned PDFs over 40 pages fan out to parallel 25-page OCR batches (a Celery chord on the `ocr` queue) |
| extract | 60–85% | Spreadsheets with recognisable columns are mapped deterministically. Everything else is split into per-invoice segments, then sent to the LLM (structured output). If every provider fails, a regex heuristic extractor runs instead and the result is flagged for review. A grounding check then confirms every value appears in the source text |
| validate | 85–92% | Field rules, arithmetic and duplicates. Document status becomes `completed` or `needs_review` |
| index | 92–100% | Text chunks and invoice summaries are embedded with Gemini for semantic search. Best-effort: it is skipped without a Google key and never fails the document |

Document statuses: `queued`, `processing`, `completed`, `needs_review`, `failed`.
Invoice statuses: `extracted`, `needs_review`, `approved`.

---

## 3. Technology choices and why

### Backend

| Technology | Version | Used for | Why this choice |
|---|---|---|---|
| Python | 3.12 (`backend/.python-version`) | All backend code | OCR, PDF, pandas and LangChain are strongest in Python, so one language covers the API and the pipeline. Not 3.14, because paddlepaddle 3.3.1 has no build for it |
| uv | n/a | Packages and virtualenv | Fast, with an exact lock file (`uv.lock`). `package = false`: the backend is an app, not a library |
| FastAPI | ≥ 0.168 | REST API | Async, automatic OpenAPI docs at `/docs`, Pydantic validation built in |
| Pydantic v2 + pydantic-settings | ≥ 2 | Schemas and settings | One definition gives request/response validation, the LLM output schema and typed settings from `.env` |
| SQLAlchemy 2 | ≥ 2 | ORM | Async engine (asyncpg) for the API; sync engine (psycopg2) for Celery workers, which are not async |
| Alembic | ≥ 1.20 | Migrations | Versioned schema changes (`backend/alembic/versions/`) |
| PostgreSQL 17 + pgvector + pg_trgm | pgvector Python ≥ 0.5.1 | Storage, keyword and semantic search | One transactional store. Vector search can be filtered by owner, status, supplier, date and amount in the same SQL query. Full-text search uses a generated `tsvector` column; fuzzy name matching uses trigram indexes. No second database to keep in sync |
| Celery 5 + Redis | Celery ≥ 5.7, redis ≥ 8.2 | Background jobs, rate limits | Mature, supports retries, `acks_late` redelivery after a worker crash, and chords for parallel OCR. Redis also backs the API rate limiter |
| PyMuPDF | ≥ 2.3 | PDF text and page rendering | Very fast (milliseconds per page), so a 1000-page digital PDF parses in seconds |
| PaddleOCR 3 (PP-OCRv5 mobile) + paddlepaddle 3.3.1 | ≥ 3 | OCR | Much better than Tesseract on noisy, skewed scans and photos. Runs locally on CPU (1–3 s per page). oneDNN is disabled (`enable_mkldnn=False`) because of a known Paddle 3.3 crash |
| OpenCV + Pillow | Pillow ≥ 13 | Image preprocessing | Deskew, denoise, sharpen, CLAHE, EXIF rotation, multi-frame TIFF. If OCR confidence on the cleaned image is below 0.85, the original is OCR'd too and the better result wins |
| pandas + openpyxl + xlrd | pandas ≥ 3.1 | XLSX, XLS, CSV | Encoding and delimiter sniffing, header-row detection, all sheets |
| LangChain | langchain-core 1.9.6; -google-genai 3.2.0; -groq 1.2.1; -openai 1.8.11 | LLM and embedding calls | One interface for three free providers. `with_structured_output(LLMExtraction)` returns the same Pydantic object whichever model answered. `langchain-openai` is used only as the client for OpenRouter's OpenAI-compatible API; OpenAI itself is not used |
| PyJWT + argon2-cffi | ≥ 2.15 / ≥ 25.1 | Authentication | JWT in an HttpOnly cookie (or Bearer token); Argon2id password hashing |
| numpy | ≥ 2.5 | Vector normalisation | L2-normalises embeddings |
| pytest, pytest-asyncio, httpx, pytest-cov | dev group | Tests | Async API tests through the ASGI transport, coverage |
| reportlab, xlwt | dev group | Test and evaluation data | Generate synthetic invoices (PDF, XLS) |

### AI models (free tiers, chosen in `.env`)

| Purpose | Provider and default model | Structured-output mode | Notes |
|---|---|---|---|
| Extraction | Gemini `gemini-3.5-flash` | native JSON schema | `gemini-2.5-flash` is closed to new keys. `gemini-3.5-flash-lite` is about 4× faster |
| Extraction | Groq `openai/gpt-oss-120b` | tool calling | Fastest in testing (under 2 s per invoice) |
| Extraction | OpenRouter `nvidia/nemotron-3.5-super-vl:free` | tool calling | Works, but slow and sometimes returns malformed output. The common free models (`google/gemma-4-31b-it:free`, `z-ai/glm-5.3:free`) returned 429 upstream when tested |
| Embeddings | Gemini `gemini-embedding-2`, 768 dimensions | n/a | Free and multilingual. 768 instead of the default 3072 keeps the HNSW index small and under pgvector's 2000-dimension index limit. Documents are sent as `title: … \| text: …` and queries as `task: search result \| query: …` (this model takes the task as text, not as `task_type`) |
| OCR | PaddleOCR PP-OCRv5, local | n/a | Not an LLM; no data leaves the machine |

On 2026-12-23, every default model above extracted a test invoice with all fields correct
(**verified** by live calls).

### Frontend

| Technology | Version | Why |
|---|---|---|
| Next.js | 16.5.3 (App Router, Turbopack) | Asked for in the assignment stack. Its rewrites proxy `/api/v1` to FastAPI, so the session cookie is same-origin |
| React | 19.3.1 | Comes with Next 16 |
| TypeScript | 5 | Typed API client (`src/lib/types.ts`) |
| Tailwind CSS 4 + shadcn/ui (Radix) | 4.3.3 | Accessible components; light and dark themes through CSS variables |
| next-themes | 0.4.6 | Light / dark / system toggle |
| SWR | 2.5.1 | Data fetching. It polls only while jobs are running |
| sonner | 2.0.8 | Toast messages |
| lucide-react | 1.95 | Icons |

### Infrastructure

| Item | Notes |
|---|---|
| Docker Compose (`docker-compose.yml`) | Runs postgres (pgvector/pgvector:0.8.7-pg17), redis 7, backend, worker and frontend. The backend runs `alembic upgrade head` at start. Not re-tested after the LangChain change |
| Development setup used | PostgreSQL in the user's existing container `interview-postgres` (port 5432), Redis on port 6380, API, worker and UI started by hand in separate terminals |

---

## 4. Repository map

```
.env.example                 every setting, with comments (copy to .env)
docker-compose.yml           full stack
README.md                    setup, provider switching, API overview, configuration reference
PROJECT_DETAILS.md           this file
docs/
  ARCHITECTURE.md            diagrams, design decisions with trade-offs, scalability, reliability, security
  DATABASE.md                ER diagram, table notes
  EVALUATION.md              measured accuracy report (generated; see 9.2)
  TEST_RESULTS.md            test run output and coverage
  AI_DISCLOSURE.md           prompts used by the system + disclosure of AI-assisted development
  WALKTHROUGH.md             script for a recorded demo
sample_data/                 46 hand-test files in 9 folders + expected_values.csv/json (seed 7777)
backend/
  CODE_REVIEW_CHECKLIST.md   62-item reading order through the backend, with checkpoint questions
  pyproject.toml, uv.lock, Dockerfile, alembic.ini
  alembic/versions/          c344f77936f8 initial schema; 5b1e9d2a7c40 vector(1536) -> vector(768)
  app/
    main.py                  app factory, CORS, security headers, /api/v1/health
    cli.py                   python -m app.cli reindex [--document ID] [--missing-only]
    core/config.py           all settings (pydantic-settings), provider validation
    core/retry.py            retry/backoff for AI API calls, provider-agnostic error classification
    core/security.py         Argon2, JWT
    db/session.py            async + sync engines
    db/vector_admin.py       resize the vector column + rebuild the HNSW index
    models/entities.py       SQLAlchemy models (the schema)
    schemas/api.py           request/response models
    pipeline/                filetypes (magic bytes), pdf, ocr, preprocess, image, spreadsheet
    extraction/              providers (LangChain), llm, prompts, schemas, segmentation,
                             grounding, heuristic, normalize, spreadsheet_mapper
    services/                processing (orchestrator), validation, search, embeddings,
                             cross_verify, storage
    workers/                 celery_app, tasks
    api/                     deps (auth, CSRF, rate limit), routes: auth, documents, invoices, search, verify
  tests/                     8 test files (see 8)
  evaluation/                synth.py, build_dataset.py (49 files, seed 2024), run_eval.py, build_samples.py
frontend/
  src/app/(auth)/            login, register
  src/app/(app)/             dashboard, upload, documents, documents/[id], review, search, verify
  src/components/            app shell, status badges, theme toggle, shadcn/ui
  src/lib/                   api client, types, formatting
```

Size: about 8,200 lines of Python (backend, tests, evaluation) plus the frontend.

---

## 5. Data model (`backend/app/models/entities.py`)

| Table | Purpose |
|---|---|
| `users` | Accounts; the first one becomes admin. Every document belongs to one user (tenant isolation) |
| `documents` | One uploaded file: type, size, SHA-256, status, stage, progress, attempts, error, metadata |
| `document_pages` | Text per page or sheet block, method (digital, ocr, spreadsheet, failed), OCR confidence, a generated `tsv` column with a GIN index |
| `invoices` | Extracted fields as `NUMERIC(18,2)` (never floats), `*_norm` columns for matching, JSONB line items, field confidence and raw model output, `model_name` such as `groq:openai/gpt-oss-120b` |
| `validation_issues` | Rule results with code, severity, message, details, resolved flag |
| `corrections` | Audit trail of manual edits (kept as `SET NULL` when an invoice is deleted) |
| `processing_events` | Stage history with durations and attempts |
| `document_chunks` | Text chunks and invoice summaries with `vector(768)` embeddings, HNSW cosine index (m=16, ef_construction=64) |
| `verification_runs` | Stored cross-verification results |

Validation issue codes: `MISSING_FIELD`, `INVALID_NUMBER`, `INVALID_DATE`, `INVALID_CURRENCY`,
`TOTAL_MISMATCH`, `LINE_ITEMS_SUBTOTAL_MISMATCH`, `LINE_ITEM_MATH`, `TAX_RATE_UNUSUAL`,
`LOW_CONFIDENCE`, `UNGROUNDED_VALUE`, `NOT_AN_INVOICE`, `DUPLICATE_INVOICE` (same number + supplier),
`POSSIBLE_DUPLICATE` (same supplier + date + total), plus the document-level codes `DUPLICATE_FILE`
(same SHA-256), `PAGE_PROCESSING_FAILED`, `LOW_OCR_QUALITY` and `NO_INVOICE_FOUND`.

---

## 6. Key design decisions

1. **Values are never invented.** Defence in depth:
   - the prompt rules and nullable schema fields allow the model to say "not found";
   - per-field confidence and `uncertain_fields`;
   - OCR page confidence caps field confidence;
   - the grounding check (`extraction/grounding.py`): any value not found in the source text gets
     confidence 0.4 and an `UNGROUNDED_VALUE` warning, which sends it to review;
   - validation reports inconsistencies but never fills values in.
2. **Three extraction paths:**
   - deterministic spreadsheet mapping (exact, free, instant);
   - the LLM, through the provider chain;
   - the heuristic regex fallback (no key, or every provider failed).
3. **Provider chain with retries** (`core/retry.py`, `extraction/llm.py`):
   - 429, 5xx and timeouts are retried with backoff, honouring the server's "retry in N s" hint;
   - daily-quota and auth errors skip straight to the next provider;
   - malformed structured output is retried once, then the next provider is tried;
   - errors are classified by HTTP status, class name and message, because each SDK raises its own exception types;
   - SDK-level retries are off (`max_retries=0`), so retries never stack.
4. **Long documents:**
   - segmentation by invoice-number changes and total/heading boundaries, with no LLM call
     (at most 12 pages per segment);
   - bounded LLM concurrency (`LLM_MAX_CONCURRENCY`, 2 for free tiers);
   - input truncation keeps the first 60% and the last 40%, because totals are at the end.
5. **Reliability:**
   - corrupted or encrypted files fail with a clear message and are not retried pointlessly;
   - one unreadable page doesn't fail the document;
   - a broker outage at upload marks the document failed ("queue unavailable") instead of losing it;
   - reprocessing is idempotent: derived data is deleted and rebuilt, and corrections are kept.
6. **Celery is separate from the API.** The user explicitly wants to start the worker themselves.
   An auto-start version was built and then removed at their request; don't re-add it.

---

## 7. Configuration (`backend/.env`, template in `.env.example`)

Required: `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET` (32+ characters).

AI switch:
```
LLM_PROVIDER=gemini | groq | openrouter | none
GEMINI_MODEL= / GROQ_MODEL= / OPENROUTER_MODEL=     blank = default model; OpenRouter ids must be vendor/model
LLM_MODEL=                                          legacy: main provider only (per-provider settings win)
LLM_FALLBACK_PROVIDERS=groq,openrouter              tried in order; providers without a key are skipped
GOOGLE_API_KEY (alias GEMINI_API_KEY), GROQ_API_KEY, OPENROUTER_API_KEY
LLM_MAX_CONCURRENCY=2  LLM_MAX_RETRIES=6  LLM_RETRY_MAX_WAIT_SECONDS=60  LLM_TIMEOUT_SECONDS=120
EMBEDDING_MODEL=gemini-embedding-2  EMBEDDING_DIM=768    (changing them requires: python -m app.cli reindex)
```

Other settings:
- **OCR:** `OCR_DPI` 200, `OCR_FANOUT_THRESHOLD` 40, `OCR_BATCH_SIZE` 25.
- **Validation:** `AMOUNT_TOLERANCE` 0.02, `LOW_CONFIDENCE_THRESHOLD` 0.7.
- **Uploads:** `MAX_UPLOAD_MB` 100, `MAX_FILES_PER_UPLOAD` 50.
- **Search:** `SEMANTIC_MIN_SIMILARITY` 0.3.
- **Security:** `COOKIE_SECURE`.

`GET /api/v1/health` reports the database, Redis, the active provider chain and the embedding model.

Note on the provider order: in testing, OpenRouter's free model sometimes needed about 2 minutes
(malformed output, a retry, then fallback), while Gemini and Groq answered in seconds. The
recommended order is `LLM_PROVIDER=gemini` with `LLM_FALLBACK_PROVIDERS=groq,openrouter`.

---

## 8. Running it

```bash
# database (once, as a superuser): docintel_db, plus docintel_test for tests, docintel_eval for the evaluation
CREATE DATABASE docintel_db;  CREATE EXTENSION vector;  CREATE EXTENSION pg_trgm;
cd backend && uv sync && uv run alembic upgrade head

uv run uvicorn app.main:app --reload --port 8000                                   # API, docs at /docs
uv run celery -A app.workers.celery_app worker -Q default,ocr --concurrency 2 -l INFO  # worker: BOTH queues
cd ../frontend && npm install && npm run dev                                        # UI at localhost:3000
```

Common mistakes:
- A worker started without `-Q default,ocr` never picks up jobs, and documents stay `queued`.
- Code changes need a worker restart; the API reloads by itself.

### Tests

```bash
cd backend
uv run pytest -m "not ocr"   # 113 tests, about 17 s
uv run pytest -m ocr         # 9 real-PaddleOCR tests, about 2 min
```

How the tests run:
- **Database:** they use the separate `docintel_test` database, rebuilt per session and truncated per test.
- **Celery:** runs eagerly, so jobs execute inside the test process.
- **No real AI calls:** an autouse fixture fails any test that would reach a real AI API; the LLM
  and embeddings are deterministic fakes.

**Verified on 2026-12-26:**
- 113 non-OCR tests pass (2026-12-26);
- 9 OCR tests pass (2026-12-26);
- 122 in total;
- the coverage table in `docs/TEST_RESULTS.md` (85%) is from the 120-test run of 2026-12-23.

Memory: on this 7 GB laptop, running the OCR tests in the same process as the rest while the worker
is also running PaddleOCR got the run killed (exit 137). Run the two groups separately.

| Test file | Tests | Covers |
|---|---:|---|
| test_normalize_filetypes.py | 26 | amounts, dates, currencies, invoice numbers, magic bytes |
| test_pdf_spreadsheet.py | 13 | PDF text, corrupted/encrypted PDFs, CSV encodings, XLSX/XLS |
| test_extraction.py | 11 | segmentation, LLM path (faked), grounding, heuristic fallback, spreadsheet mapper |
| test_validation.py | 13 | every validation rule |
| test_ocr.py | 7 | real PaddleOCR (marker `ocr`) |
| test_api.py | 22 | auth + CSRF, uploads, status, corrections, reprocess, search, tenant isolation, cross-verify |
| test_tasks.py | 7 | Celery pipeline, OCR chord, retries, failure marking |
| test_providers.py | 23 | provider switching, per-provider models, retries, fallback, Gemini embedding format |

### Evaluation

```bash
uv run python -m evaluation.run_eval          # uses the configured LLM; needs the docintel_eval database
uv run python -m evaluation.run_eval --no-llm # offline baseline
```

---

## 9. Current state and known gaps

### 9.1 Done and verified
- **Pipeline:** every file type processes end to end. Documents processed with Groq, OpenRouter and the Gemini fallback were
  seen in the user's worker logs (2026-12-23/26).
- **Embeddings:** live Gemini embeddings work. 768 dimensions; a related query scored higher than an unrelated one.
- **Reindex:** `python -m app.cli reindex` re-embedded the development data (6 chunks, 0 failures).
- **Database:** `docintel_db` is at migration `5b1e9d2a7c40`, with `vector(768)`. Document data was cleared on
  2026-12-24 and the user has uploaded a few files since.

### 9.2 Not up to date or not verified
- **`docs/EVALUATION.md` numbers are from the earlier OpenAI GPT-4o build:**
  - 97.9% field accuracy;
  - 100% invoice detection;
  - 100% no-invention rate.

  They haven't been re-measured with Gemini, Groq or OpenRouter. The report and the README say so.
  A re-run needs the `docintel_eval` database (it was dropped) and about 75 LLM calls.
- **The coverage table** in `docs/TEST_RESULTS.md` is from the 120-test run.
- **Docker Compose** wasn't re-tested after the LangChain change.
- **`app/cli.py`** has no automated tests.

### 9.3 Issues a reviewer should look at
1. **The frontend isn't in the root git repository.** `frontend/` has its own `.git` from
   create-next-app (one commit, "Initial commit from Create Next App"), so the root repo records it
   only as a submodule pointer. Cloning or pushing the root repo would not include the frontend
   source. Fix: remove `frontend/.git` and add the files to the root repo (not done; needs the
   user's decision).
2. **Uncommitted work.** The LangChain/Gemini migration and later changes are not committed. The
   root repo has two commits ("first commit", "document_intelligence").
3. **`backend/.env` holds real API keys.** It's in `.gitignore`. It also still has the unused
   `OPENAI_*` lines, which are harmless.
4. **Free-tier limits.**
   - Some Gemini free tiers allow about 20 requests per day, and the 1000-page sample PDF needs about 250 LLM calls.
   - Free tiers may use submitted data to train or improve models, so confidential documents shouldn't go through free keys.
5. **Unused files on disk.** `backend/storage/uploads` still holds about 49 uploaded files from
   before the 2026-12-24 data reset, with no database rows pointing to them.
6. **Known functional limits.**
   - The evaluation data is synthetic.
   - Segmentation is heuristic.
   - Corrections aren't re-applied after a document is reprocessed.
   - Storage is local disk, so several worker hosts would need shared or object storage.

### 9.4 Changes that were tried and deliberately reverted
- **Celery auto-start from the API:** reverted. The user wants to run the worker separately.
- **Duplicate handling (2026-12-26):** reverted at the user's request. Identical re-uploads are
  still processed again and only flagged `DUPLICATE_FILE` / `DUPLICATE_INVOICE`. The removed parts were:
  - skipping identical re-uploads by SHA-256, with a "same content already processed" message;
  - a "Mark as duplicate" invoice status.
- **OpenAI:** removed entirely. The `openai` package remains only as a dependency of `langchain-openai`.

---

## 10. Security summary

- **Passwords:** Argon2id. Login runs a dummy password check for unknown emails, so response timing doesn't reveal which emails exist.
- **Sessions:** JWT in an HttpOnly, SameSite=Strict cookie, or a Bearer token. Cookie-authenticated writes must send `X-Requested-With`
  (CSRF protection).
- **Rate limits:** Redis fixed-window limits on login and upload.
- **Uploads:**
  - the type comes from magic bytes, never the extension (a PDF renamed `.png` is rejected);
  - size limit;
  - random stored names;
  - path-traversal guard;
  - a CSP header on file downloads.
- **Tenant isolation:** every query is scoped to the owner, and unknown or foreign IDs return 404.
- **Responses:** security headers middleware; a catch-all 500 handler that doesn't leak tracebacks.
- **Secrets:** read only from the environment or `.env`; tests never call real APIs.

---

## 11. Suggested review order

1. Read `docs/ARCHITECTURE.md`, then use `backend/CODE_REVIEW_CHECKLIST.md` as the reading order.
2. Focus on the riskiest code:
   - `services/processing.py` (orchestration and statuses);
   - `extraction/llm.py`, `extraction/providers.py` and `core/retry.py` (provider chain and error handling);
   - `extraction/grounding.py` (the anti-hallucination guard);
   - `services/search.py` (owner scoping, hybrid ranking);
   - `api/routes/documents.py` (upload validation).
3. Run both test groups (section 8) and upload files from `sample_data/` through the UI. Compare
   with `sample_data/expected_values.csv` and `sample_data/07_cross_verification/EXPECTED_DIFFERENCES.md`.
4. Check the open items in 9.2 and 9.3.

The user doesn't want AI attribution (`Co-Authored-By` lines) in commits or PRs. Don't commit
or push without the user asking.
