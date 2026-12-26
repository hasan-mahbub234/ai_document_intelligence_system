# DocIntel — AI-Powered Document Intelligence System

Upload invoices, receipts, scanned PDFs, photos and spreadsheets; DocIntel extracts the text (PyMuPDF / PaddleOCR /
pandas), pulls out structured invoice data with an LLM (Gemini, Groq or OpenRouter through LangChain, switchable in `.env`), validates it, flags what needs a human, lets reviewers
correct and approve it, cross-verifies documents against each other (PDF↔PDF, PDF↔Excel) and makes everything
searchable (keyword, semantic and hybrid) through a REST API and a Next.js web app with light and dark themes.

| | |
|---|---|
| **Formats** | PDF (digital, scanned, mixed, multi-page, multi-invoice), JPG, PNG, TIFF (multi-page), XLSX (multi-sheet), XLS, CSV (any delimiter/encoding) |
| **Extraction** | invoice number, date, due date, payment terms, supplier, customer, subtotal, tax, discount, shipping, other charges, total, currency, line items → JSON, with per-field confidence; absent values are `null`, never invented |
| **Validation** | missing fields, invalid numbers/dates/currencies, line-item math, Σ lines vs subtotal, subtotal + tax + shipping + other − discount vs total (tax-inclusive invoices recognised), unusual tax rate, duplicates (same number / same supplier+date+total / identical file), low confidence, values not found in the source |
| **API** | uploads, status/progress, results, page text, history, search, corrections + audit, approve, reprocess (single / all failed), cross-verification — OpenAPI at `/docs` |
| **Search** | Postgres full-text + trigram fuzzy matching + structured filters, pgvector semantic search, hybrid (RRF) |
| **UI** | dashboard, multi-file upload with progress, document list, document review/correction, review queue, search, cross-verify — light/dark/system theme |
| **AI** | LangChain structured output on Gemini / Groq / OpenRouter free tiers with automatic provider fallback; Gemini embeddings for semantic search; works offline (heuristic extractor + keyword search) without any key |
| **Review safety** | human corrections and approvals survive re-processing (conflicts flagged), optimistic locking (409 on stale edits), append-only extraction history per run |
| **Quality** | 150 automated tests (incl. real OCR) · evaluation on a 49-file labelled dataset — see [docs/EVALUATION.md](docs/EVALUATION.md) |

**Measured results** (2026-12-26, prompt `invoice-extract-v4`, 49-file synthetic labelled dataset with 73 invoices, CPU-only OCR).
The LLM chain was Groq `openai/gpt-oss-120b` for 47 extraction calls, with Gemini `gemini-3.5-flash-lite` as the fallback for 2.
The analysis and the comparison with the heuristic baseline are in [docs/EVALUATION.md](docs/EVALUATION.md); the
generated per-file results are in `backend/evaluation/results/`:

| Metric | Value |
|---|---|
| Document success rate / failure rate | 100% / 0% |
| Corrupted or invalid files correctly rejected | 6 / 6 |
| Invoice detection recall / precision | 100% / 100% |
| Field-level extraction accuracy (8 header fields) | 97.9% (heuristic baseline: 88.5%) |
| Invoices with every field exactly correct | 84.9% |
| Line-item amount F1 | 100% |
| No-invention rate (absent fields returned as null) | 100% |
| Planted validation errors detected | 4 / 4 (heuristic: 2 / 4) |
| Clean invoices flagged for review | 15.9% (heuristic: 76.8%) |
| Mean / p95 time per document | 14.6 s / 42.1 s (mostly free-tier rate-limit waits) |

The remaining errors fall into two groups: OCR reading `SI-` as `Sl-` in invoice numbers, and dates where
both day and month are 12 or less, so the order is ambiguous (e.g. `05/02/2024`). Both are listed in the report.
One of the four swapped dates was not flagged for review.

## Deliverables

| # | Deliverable | Where |
|---|---|---|
| 1 | Source code | this repository (`backend/`, `frontend/`) |
| 2 | README and setup instructions | this file — [Running locally](#running-locally-development), [Docker Compose](#running-with-docker-compose) |
| 3 | Architecture diagram and database schema | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (system and pipeline diagrams, design decisions, scalability, reliability, security) · [docs/DATABASE.md](docs/DATABASE.md) (ER diagram, tables, indexes, migrations) |
| 4 | Working backend API and frontend | [API overview](#api-overview) · OpenAPI at `http://localhost:8000/docs` · web UI at `http://localhost:3000` |
| 5 | PDF, image, Excel and CSV pipelines | `backend/app/pipeline/`, `backend/app/extraction/` — flow in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#processing-pipeline) |
| 6 | Automated tests and test results | `backend/tests/` · [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md) |
| 7 | Evaluation report with measured metrics | [docs/EVALUATION.md](docs/EVALUATION.md) · raw results in `backend/evaluation/results/` |
| 8 | Recorded walkthrough | _add the video link here_ |
| 9 | AI prompts and AI-assistance disclosure | [docs/AI_DISCLOSURE.md](docs/AI_DISCLOSURE.md) |

Sample files to try: [sample_data/](sample_data/README.md) — 46 files (PDFs, scans, images, XLSX/XLS/CSV,
validation errors, cross-verification pairs, a 1000-page PDF) with expected values.

## Tech stack

| Component | Technology |
|---|---|
| Frontend | Next.js 16 (App Router) + TypeScript, Tailwind CSS 4 + shadcn/ui, SWR, next-themes |
| Backend | Python 3.12, FastAPI, Pydantic v2, uv |
| Database | PostgreSQL 17 + pgvector (HNSW) + pg_trgm, SQLAlchemy 2.0 async (asyncpg) / sync (psycopg2) for workers, Alembic |
| Background jobs | Celery 5 with Redis (queues `default` and `ocr`, chord fan-out for large scans) |
| Digital PDFs | PyMuPDF |
| OCR | PaddleOCR 3 (PP-OCRv5 mobile) + OpenCV/Pillow preprocessing |
| Spreadsheets | pandas + openpyxl / xlrd |
| AI | LangChain (`langchain-google-genai`, `langchain-groq`, `langchain-openai` for OpenRouter) · default LLM `gemini-3.5-flash`, fallbacks `openai/gpt-oss-120b` (Groq), `nvidia/nemotron-3.5-super-vl:free` (OpenRouter) · embeddings `gemini-embedding-2` (768-d) |
| Auth | JWT (PyJWT) in HttpOnly cookie / Bearer + Argon2id |
| Testing | pytest, pytest-asyncio, httpx (ASGI), real PaddleOCR |
| Deployment | Docker + Docker Compose |

## Repository layout

```
backend/
  app/
    api/routes/        auth, documents, invoices, search, verify (FastAPI routers)
    core/              settings (+ production guard), security (JWT, Argon2), retry/backoff for AI calls, logging
    db/                async + sync engines, vector column resize (vector_admin)
    models/            SQLAlchemy models (schema)
    pipeline/          file-type sniffing, PDF, image, OCR, preprocessing, spreadsheets
    extraction/        LangChain providers (Gemini/Groq/OpenRouter), LLM extractor + prompts + schemas, segmentation, grounding, heuristic, spreadsheet mapper
    services/          processing orchestrator, validation, review carry-over, stale-job recovery, search,
                       embeddings, cross-verification, storage
    workers/           Celery app and tasks
    cli.py             maintenance commands: reindex, recover, orphans, create-user
  alembic/             migrations
  tests/               pytest suite
  evaluation/          synthetic labelled-dataset generator, dataset, evaluation harness, results
frontend/
  src/app/             (auth)/login, register · (app)/dashboard, upload, documents, documents/[id], review, search, verify
  src/components/      app shell, status badges, theme toggle, shadcn/ui components
  src/lib/             API client, types, formatting
docs/                  architecture, database schema, test results, evaluation, AI prompts and disclosure
sample_data/           ready-made test files with expected values
docker-compose.yml
```

## Running locally (development)

**Prerequisites:** Python 3.12 + [uv](https://docs.astral.sh/uv/), Node 20+ (tested with 24), PostgreSQL 17 with
pgvector, Redis 7. (Or skip to *Docker Compose* below.)

### 1. Configuration

Settings are read from `.env` in the repository root **or** `backend/.env` (see [.env.example](.env.example)):

```bash
cp .env.example .env      # then set DATABASE_URL, REDIS_URL, JWT_SECRET and GOOGLE_API_KEY
```

#### Choosing the AI provider

Extraction runs through LangChain; pick the provider in `.env`, no code change:

```bash
LLM_PROVIDER=gemini                 # gemini | groq | openrouter | none
GEMINI_MODEL=                       # model per provider; blank = default (table below)
GROQ_MODEL=
OPENROUTER_MODEL=                   # OpenRouter ids are vendor/model, e.g. google/gemma-4-31b-it:free
LLM_FALLBACK_PROVIDERS=groq,openrouter   # optional: tried in order when the main provider fails
GOOGLE_API_KEY=...                  # https://aistudio.google.com/apikey  (also used for embeddings)
GROQ_API_KEY=...                    # https://console.groq.com/keys
OPENROUTER_API_KEY=...              # https://openrouter.ai/keys
```

| Provider | Default model | Structured output |
|---|---|---|
| `gemini` | `gemini-3.5-flash` | native JSON schema |
| `groq` | `openai/gpt-oss-120b` | tool calling |
| `openrouter` | `nvidia/nemotron-3.5-super-vl:free` | tool calling (OpenAI-compatible API) |

* Providers without an API key are skipped, so you can list fallbacks before you have every key.
* Rate limits (HTTP 429) and timeouts are retried with backoff, honouring the server's "retry in N s" hint; a
  **daily** quota error is not retried and moves straight to the next provider. If every provider fails, that
  invoice segment falls back to the rule-based heuristic extractor and is flagged for review.
* Free tiers allow only a few requests per minute, so `LLM_MAX_CONCURRENCY` defaults to 2. A 1000-page PDF with
  250 invoices needs ~250 LLM calls: more than most free daily quotas, so configure fallbacks for it.
* Free tiers may use your prompts to improve the provider's models (Google AI Studio free tier, many OpenRouter
  `:free` models). Don't send confidential documents through a free key; use a paid key for real data.
* Semantic search uses Gemini embeddings (`EMBEDDING_MODEL=gemini-embedding-2`, `EMBEDDING_DIM=768`) and needs
  `GOOGLE_API_KEY`; without it search is keyword-only. After changing `EMBEDDING_DIM` or the embedding model, run
  `uv run python -m app.cli reindex` (resizes the vector column and re-embeds every document).
* `GET /api/v1/health` reports database and Redis status and whether the LLM and embeddings are configured
  (it does not reveal which provider or model).

### 2. Database

This project uses its own database, `docintel_db` (plus `docintel_test` for tests and `docintel_eval` for the
evaluation). Extensions need a superuser once:

```bash
createdb docintel_db            # or: CREATE DATABASE docintel_db;
psql -d docintel_db -c "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm;"
# same for docintel_test (tests) and docintel_eval (evaluation)

cd backend
uv sync
uv run alembic upgrade head
```

Upgrading an existing database from the OpenAI build: migration `5b1e9d2a7c40` changes the vector column
from 1536 to 768 dimensions and clears the old chunks; with `GOOGLE_API_KEY` set, run
`uv run python -m app.cli reindex` to re-embed existing documents (or `--missing-only` to resume).

A Redis for development: `docker run -d --name docintel-redis -p 127.0.0.1:6380:6379 redis:7-alpine`.

### 3. Start the services (three terminals)

```bash
# API  →  http://localhost:8000/docs
cd backend && uv run uvicorn app.main:app --reload --port 8000

# Worker (both queues; add more workers / `-Q ocr` workers to scale)
cd backend && uv run celery -A app.workers.celery_app worker -Q default,ocr --concurrency 2 --loglevel INFO

# Web UI  →  http://localhost:3000
cd frontend && npm install && npm run dev
```

Open http://localhost:3000, create an account (the first one becomes admin) and upload files. Sample documents
(with ground truth) are in `backend/evaluation/dataset/files/`.

The first OCR job downloads the PaddleOCR models (~20 MB) into `~/.paddlex`.

## Running with Docker Compose

```bash
cp .env.example .env    # set JWT_SECRET and GOOGLE_API_KEY (optionally GROQ_API_KEY / OPENROUTER_API_KEY)
docker compose up --build
docker compose up -d --scale worker=4   # more processing capacity
```

UI on http://localhost:3000, API docs on http://localhost:8000/docs. Compose runs its own PostgreSQL 17 + pgvector
(exposed on host port 5435) and Redis, applies migrations in a one-shot `migrate` service before the API starts, and
bakes the OCR models into the image (a failed download fails the build; `--build-arg BAKE_OCR_MODELS=0` skips it).
All ports bind to `127.0.0.1`; put a TLS-terminating reverse proxy in front for remote access.

**Production settings.** `ENVIRONMENT=production` makes the API and worker refuse to start with an unsafe
configuration (default or short `JWT_SECRET`, `COOKIE_SECURE=false`, eager Celery, `CORS_ORIGINS=*`). Also set:

* `JWT_SECRET` — `python -c "import secrets;print(secrets.token_urlsafe(48))"`
* `COOKIE_SECURE=true`, `CORS_ORIGINS` = the exact UI origin, `TRUSTED_PROXIES` = your reverse proxy only
* `ALLOW_REGISTRATION=false` once accounts exist (create them with `python -m app.cli create-user`)
* an LLM provider whose data-use terms are approved for your documents, or `LLM_PROVIDER=none`
* `STORAGE_DIR` on a persistent volume shared by the API and all workers

**Upgrading.** Back up the database, deploy, and let the `migrate` service run `alembic upgrade head` (all
migrations in this repository are additive). **Restart the Celery workers** together with the API.

**Maintenance commands** (`cd backend`):

| Command | Purpose |
|---|---|
| `uv run python -m app.cli recover` | re-queue documents stuck in `queued` (never sent) or `processing` (worker lost); also runs on worker start |
| `uv run python -m app.cli reindex [--missing-only]` | rebuild embeddings after a model/dimension change or a quota outage |
| `uv run python -m app.cli orphans [--delete]` | list (then delete) stored files that no document references |
| `uv run python -m app.cli create-user EMAIL [--role admin]` | add an account when registration is disabled (password is prompted) |

Logs carry `req=<request id> doc=<document id> task=<task id>`, and every API response has an `X-Request-ID`
header, so a user-reported error can be found in the logs.

## Tests

```bash
cd backend
uv run pytest                  # full suite (uses docintel_test; includes real PaddleOCR tests, ~3-4 min on a laptop CPU)
uv run pytest -m "not ocr"     # fast suite (~30 s)
uv run pytest --cov=app        # with coverage
```

Tests never call a real AI API (an autouse fixture fails any test that tries): LLM and embedding calls are
replaced with deterministic fakes. `tests/test_providers.py` covers provider switching, retries, daily-quota
handling, provider fallback and the Gemini embedding format; another test covers the heuristic fallback when
every provider fails. Latest run and coverage: [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md).

## Evaluation

```bash
cd backend
uv run python -m evaluation.build_dataset     # regenerate the labelled dataset (deterministic)
uv run python -m evaluation.run_eval          # full pipeline with the configured LLM → evaluation/results/
uv run python -m evaluation.run_eval --no-llm # offline baseline (heuristic extractor)
```

The evaluation uses its own database (`docintel_eval`, reset on every run). The LLM run needs about 50 extraction
calls plus embedding calls; on a free tier set `LLM_FALLBACK_PROVIDERS` and `LLM_MAX_CONCURRENCY=1` so rate limits
and daily quotas don't push invoices into the heuristic fallback. Results are written to
`backend/evaluation/results/`; the written analysis is [docs/EVALUATION.md](docs/EVALUATION.md).

## API overview

All endpoints are under `/api/v1` (interactive docs at `/docs`). Authenticate with `POST /auth/login`
(sets the session cookie and returns a bearer token) or `POST /auth/token` (OAuth2 form, used by Swagger).

| Method & path | Purpose |
|---|---|
| `POST /auth/register` · `POST /auth/login` · `POST /auth/token` · `POST /auth/logout` · `GET /auth/me` | Authentication |
| `POST /documents` (multipart `files[]`) | Upload one or many files → `202` with accepted / rejected (+ reason) lists |
| `GET /documents?status=&file_type=&q=&page=` | List documents |
| `GET /documents/stats` | Dashboard statistics |
| `GET /documents/{id}` | Document with extracted invoices and validation issues |
| `GET /documents/{id}/status` | Lightweight processing status / progress (for polling) |
| `GET /documents/{id}/results` | Structured extraction results (JSON) |
| `GET /documents/{id}/pages` | Extracted text per page (method, OCR confidence, quality) |
| `GET /documents/{id}/events` | Processing history |
| `GET /documents/{id}/extractions` | Append-only extraction history (one entry per run: model, prompt version, AI output, usage) |
| `GET /documents/{id}/file?inline=` | Original file (download / preview) |
| `POST /documents/{id}/reprocess?force=` | Re-run processing (failed or finished jobs) |
| `POST /documents/reprocess-failed` | Re-queue all failed jobs |
| `DELETE /documents/{id}` | Delete document and derived data |
| `GET /invoices?q=&supplier=&customer=&invoice_number=&currency=&date_from=&date_to=&min_total=&max_total=&needs_review=&status=&sort=` | Keyword filtering over extracted invoices (review queue = `needs_review=true`) |
| `GET /invoices/{id}` | One invoice |
| `PATCH /invoices/{id}` | Manual corrections (audited, re-validated); send `expected_version` → 409 if changed meanwhile |
| `POST /invoices/{id}/approve` `{expected_version?}` · `POST /invoices/{id}/revalidate` | Review actions |
| `GET /invoices/{id}/corrections` | Correction audit trail |
| `POST /search` `{query, mode: keyword\|semantic\|hybrid, filters, limit}` | Search |
| `POST /verify` `{document_a_id, document_b_id}` · `GET /verify` · `GET /verify/{id}` | Cross-verification |
| `GET /health` | DB / Redis status; whether LLM / embeddings are configured |

Example:

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/login -H 'content-type: application/json' \
  -d '{"email":"me@example.com","password":"Secret123"}' | jq -r .access_token)
curl -H "Authorization: Bearer $TOKEN" -F files=@invoice.pdf -F files=@ledger.xlsx localhost:8000/api/v1/documents
curl -H "Authorization: Bearer $TOKEN" localhost:8000/api/v1/documents/<id>/results
```

## Configuration reference

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | — | `postgresql+asyncpg://…/docintel_db` |
| `REDIS_URL` | `redis://localhost:6380/0` | Celery broker/result backend, rate limits |
| `LLM_PROVIDER` | `gemini` | `gemini` \| `groq` \| `openrouter` \| `none` (heuristic extractor only) |
| `GEMINI_MODEL` / `GROQ_MODEL` / `OPENROUTER_MODEL` | empty | Model for each provider (main or fallback); empty = provider default. `LLM_MODEL` is still read as a legacy override for the main provider only |
| `LLM_FALLBACK_PROVIDERS` | empty | Comma-separated providers tried in order after the main one |
| `GOOGLE_API_KEY` (alias `GEMINI_API_KEY`) / `GROQ_API_KEY` / `OPENROUTER_API_KEY` | empty | Provider keys; a provider without a key is skipped. No key at all → heuristic extractor |
| `LLM_STRUCTURED_METHOD` / `LLM_TEMPERATURE` | empty | Override structured-output method (`json_schema`, `function_calling`, `json_mode`) / temperature |
| `LLM_MAX_RETRIES` / `LLM_RETRY_MAX_WAIT_SECONDS` / `LLM_TIMEOUT_SECONDS` | 6 / 60 / 120 | Retries per provider on 429/5xx/timeouts |
| `EMBEDDING_MODEL` / `EMBEDDING_DIM` | `gemini-embedding-2` / 768 | Gemini embeddings (needs `GOOGLE_API_KEY`); dim ≤ 2000 for the HNSW index |
| `EMBEDDINGS_ENABLED` / `LLM_ENABLED` | `true` | Turn the AI features off without removing keys |
| `JWT_SECRET` | — | ≥ 32 random chars |
| `COOKIE_SECURE` | `false` | Set `true` behind HTTPS |
| `ENVIRONMENT` | `development` | `staging` / `production` refuse to start with unsafe settings (see [Production settings](#running-with-docker-compose)) |
| `ALLOW_REGISTRATION` | `true` | `false` disables self sign-up; add users with `python -m app.cli create-user` |
| `TRUSTED_PROXIES` | `127.0.0.1/32,::1/128` | Proxies whose `X-Forwarded-For` is trusted for rate limiting |
| `MAX_UPLOAD_MB` / `MAX_FILES_PER_UPLOAD` | 100 / 50 | Upload limits |
| `LLM_MAX_CONCURRENCY` | 2 | Parallel LLM calls per document (free tiers allow few requests per minute) |
| `OCR_DPI` / `OCR_FANOUT_THRESHOLD` / `OCR_BATCH_SIZE` | 200 / 40 / 25 | Scanned-PDF OCR rendering and parallelism |
| `LOW_CONFIDENCE_THRESHOLD` / `AMOUNT_TOLERANCE` | 0.7 / 0.02 | Validation tuning |
| `SEMANTIC_MIN_SIMILARITY` | 0.3 | Cosine-similarity floor for semantic hits |

## Known limitations

**Extraction**
* The evaluation dataset is synthetic; real documents (handwriting, stamps, complex tables) will score lower. No
  real-document benchmark has been run.
* Ambiguous numeric dates (`05/02/2024`) can be read in the wrong order, and OCR can confuse `I`/`l` in invoice
  numbers; both are in the evaluation's error analysis.
* Invoice segmentation of long PDFs is heuristic; segments cut at the 12-page limit are flagged `SEGMENTATION_UNCERTAIN`.
* The rule-based fallback (no LLM, or every provider failed) reads labelled amounts only, without line items; its
  invoices are flagged `EXTRACTION_FALLBACK`.
* 3-decimal currencies (KWD, BHD, OMR…) are stored with 2 decimals; mixed tax rates per line are not modelled.

**Review workflow**
* A human review is re-applied after re-processing only if the new run produces a matching invoice (by number or
  position); otherwise it is reported as `CORRECTION_NOT_REAPPLIED` and must be redone (the audit rows are kept).
* Optimistic locking covers invoice edits and approvals, not document-level actions (re-process, delete).
* Cross-verification compares one document with one other; there is no many-to-many reconciliation. Duplicate
  detection does not catch the same invoice re-issued under a different number.

**Platform**
* Free-tier LLM quotas are small and some free tiers may use submitted data; choose providers accordingly.
* Storage is local filesystem only (a shared volume is needed for workers on several hosts).
* Lost queue messages are recovered by the stale-job sweep (worker start or `app.cli recover`), not by an outbox relay.
* No JWT revocation or refresh tokens, no MFA, rate limits per IP rather than per account, no virus scanning.
* No metrics endpoint or tracing (structured logs with request/document/task ids only); the UI polls instead of push.
* The frontend has no automated tests; it is type-checked and linted.
