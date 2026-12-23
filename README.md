# DocIntel — AI-Powered Document Intelligence System

Upload invoices, receipts, scanned PDFs, photos and spreadsheets; DocIntel extracts the text (PyMuPDF / PaddleOCR /
pandas), pulls out structured invoice data with GPT-4o, validates it, flags what needs a human, lets reviewers
correct and approve it, cross-verifies documents against each other (PDF↔PDF, PDF↔Excel) and makes everything
searchable (keyword, semantic and hybrid) through a REST API and a Next.js web app with light and dark themes.

| | |
|---|---|
| **Formats** | PDF (digital, scanned, mixed, multi-page, multi-invoice), JPG, PNG, TIFF (multi-page), XLSX (multi-sheet), XLS, CSV (any delimiter/encoding) |
| **Extraction** | invoice number, date, supplier, customer, subtotal, tax, total, currency, line items → JSON, with per-field confidence; absent values are `null`, never invented |
| **Validation** | missing fields, invalid numbers/dates/currencies, line-item math, Σ lines vs subtotal, subtotal + tax vs total, unusual tax rate, duplicates (same number / same supplier+date+total / identical file), low confidence, values not found in the source |
| **API** | uploads, status/progress, results, page text, history, search, corrections + audit, approve, reprocess (single / all failed), cross-verification — OpenAPI at `/docs` |
| **Search** | Postgres full-text + trigram fuzzy matching + structured filters, pgvector semantic search, hybrid (RRF) |
| **UI** | dashboard, multi-file upload with progress, document list, document review/correction, review queue, search, cross-verify — light/dark/system theme |
| **Quality** | 99 automated tests (incl. real OCR), 86% line coverage · evaluation on a 49-file labelled dataset — see [docs/EVALUATION.md](docs/EVALUATION.md) |

**Measured results** (49-file labelled dataset, 73 invoices, GPT-4o, CPU-only OCR; full report in [docs/EVALUATION.md](docs/EVALUATION.md)):

| Metric | Value |
|---|---|
| Document success rate / failure rate | 100% / 0% |
| Corrupted or invalid files correctly rejected | 6 / 6 |
| Invoice detection recall / precision | 100% / 100% |
| Field-level extraction accuracy (8 header fields) | 97.9% |
| Invoices with every field exactly correct | 84.9% |
| Line-item amount F1 | 100% |
| No-invention rate (absent fields returned as null) | 100% |
| Planted validation errors detected | 100% |
| Mean / p95 time per document | 10.1 s / 28.0 s |

The remaining errors fall into two groups: OCR reading `SI-` as `Sl-` in invoice numbers, and dates where
both day and month are 12 or less, so the order is ambiguous (e.g. `05/02/2024`). Both are listed in the report.

## Documentation

* [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — architecture & pipeline diagrams, design decisions, scalability, reliability, security
* [docs/DATABASE.md](docs/DATABASE.md) — ER diagram and schema notes
* [docs/EVALUATION.md](docs/EVALUATION.md) — measured extraction accuracy, processing time, success/failure rates
* [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md) — automated test run output and coverage
* [sample_data/](sample_data/README.md) — 46 ready-made test files (PDF, scans, images, XLSX/XLS/CSV, errors, cross-verification pairs, 1000-page PDF) with expected values
* [docs/AI_DISCLOSURE.md](docs/AI_DISCLOSURE.md) — LLM prompts used by the system and disclosure of AI-assisted development
* [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md) — script for the recorded walkthrough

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
| AI | OpenAI GPT-4o (Structured Outputs) + text-embedding-3-small |
| Auth | JWT (PyJWT) in HttpOnly cookie / Bearer + Argon2id |
| Testing | pytest, pytest-asyncio, httpx (ASGI), real PaddleOCR |
| Deployment | Docker + Docker Compose |

## Repository layout

```
backend/
  app/
    api/routes/        auth, documents, invoices, search, verify (FastAPI routers)
    core/              settings, security (JWT, Argon2)
    db/                async + sync engines
    models/            SQLAlchemy models (schema)
    pipeline/          file-type sniffing, PDF, image, OCR, preprocessing, spreadsheets
    extraction/        LLM extractor + prompts + schemas, segmentation, grounding, heuristic, spreadsheet mapper
    services/          processing orchestrator, validation, search, embeddings, cross-verification, storage
    workers/           Celery app and tasks
  alembic/             migrations
  tests/               pytest suite
  evaluation/          synthetic labelled-dataset generator, dataset, evaluation harness, results
frontend/
  src/app/             (auth)/login, register · (app)/dashboard, upload, documents, documents/[id], review, search, verify
  src/components/      app shell, status badges, theme toggle, shadcn/ui components
  src/lib/             API client, types, formatting
docs/                  architecture, database, evaluation, tests, AI disclosure, walkthrough
docker-compose.yml
```

## Running locally (development)

**Prerequisites:** Python 3.12 + [uv](https://docs.astral.sh/uv/), Node 20+ (tested with 24), PostgreSQL 17 with
pgvector, Redis 7. (Or skip to *Docker Compose* below.)

### 1. Configuration

Settings are read from `.env` in the repository root **or** `backend/.env` (see [.env.example](.env.example)):

```bash
cp .env.example .env      # then set OPENAI_API_KEY, DATABASE_URL, REDIS_URL, JWT_SECRET
```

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
cp .env.example .env    # set OPENAI_API_KEY and JWT_SECRET
docker compose up --build
docker compose up -d --scale worker=4   # more processing capacity
```

UI on http://localhost:3000, API docs on http://localhost:8000/docs. Compose runs its own PostgreSQL 17 + pgvector
(exposed on host port 5435) and Redis, applies migrations on start, and bakes the OCR models into the image.

## Tests

```bash
cd backend
uv run pytest                  # full suite (uses docintel_test; includes real PaddleOCR tests, ~2 min)
uv run pytest -m "not ocr"     # fast suite (~30 s)
uv run pytest --cov=app        # with coverage
```

Tests never call OpenAI: LLM and embedding calls are replaced with deterministic fakes; one test suite
exercises the fallback path when the API fails. See [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md).

## Evaluation

```bash
cd backend
uv run python -m evaluation.build_dataset     # regenerate the labelled dataset (deterministic)
uv run python -m evaluation.run_eval          # full pipeline with GPT-4o → docs/EVALUATION.md
uv run python -m evaluation.run_eval --no-llm # offline baseline (heuristic extractor)
```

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
| `GET /documents/{id}/file?inline=` | Original file (download / preview) |
| `POST /documents/{id}/reprocess?force=` | Re-run processing (failed or finished jobs) |
| `POST /documents/reprocess-failed` | Re-queue all failed jobs |
| `DELETE /documents/{id}` | Delete document and derived data |
| `GET /invoices?q=&supplier=&customer=&invoice_number=&currency=&date_from=&date_to=&min_total=&max_total=&needs_review=&status=&sort=` | Keyword filtering over extracted invoices (review queue = `needs_review=true`) |
| `GET /invoices/{id}` | One invoice |
| `PATCH /invoices/{id}` | Manual corrections (audited, re-validated) |
| `POST /invoices/{id}/approve` · `POST /invoices/{id}/revalidate` | Review actions |
| `GET /invoices/{id}/corrections` | Correction audit trail |
| `POST /search` `{query, mode: keyword\|semantic\|hybrid, filters, limit}` | Search |
| `POST /verify` `{document_a_id, document_b_id}` · `GET /verify` · `GET /verify/{id}` | Cross-verification |
| `GET /health` | DB / Redis / LLM status |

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
| `OPENAI_API_KEY` | empty | Enables GPT-4o extraction + embeddings; empty → heuristic extractor, keyword search |
| `OPENAI_MODEL` / `OPENAI_EMBEDDING_MODEL` | `gpt-4o` / `text-embedding-3-small` | Models |
| `JWT_SECRET` | — | ≥ 32 random chars |
| `COOKIE_SECURE` | `false` | Set `true` behind HTTPS |
| `MAX_UPLOAD_MB` / `MAX_FILES_PER_UPLOAD` | 100 / 50 | Upload limits |
| `LLM_MAX_CONCURRENCY` | 6 | Parallel LLM calls per document |
| `OCR_DPI` / `OCR_FANOUT_THRESHOLD` / `OCR_BATCH_SIZE` | 200 / 40 / 25 | Scanned-PDF OCR rendering and parallelism |
| `LOW_CONFIDENCE_THRESHOLD` / `AMOUNT_TOLERANCE` | 0.7 / 0.02 | Validation tuning |
| `SEMANTIC_MIN_SIMILARITY` | 0.3 | Cosine-similarity floor for semantic hits |

## Known limitations

* The evaluation dataset is synthetic (generated layouts, simulated scan noise). It is labelled exactly and covers
  every format, but real documents (handwriting, stamps, complex multi-column tables) will score lower.
* Invoice segmentation of long PDFs is heuristic; layouts without invoice numbers or totals may be merged (capped at 12 pages).
* Manual corrections are kept in the audit trail but are not re-applied automatically if a document is re-processed.
* Local filesystem storage is for development; use shared/object storage when running workers on several hosts.
