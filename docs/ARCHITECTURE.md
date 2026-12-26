# Architecture

## System overview

```mermaid
flowchart LR
    subgraph Client
        B[Browser<br/>Next.js 16 UI<br/>light / dark]
    end
    subgraph Web["Next.js server"]
        N[App Router pages<br/>rewrites /api/* → FastAPI]
    end
    subgraph API["FastAPI (uvicorn, async)"]
        A1[Auth · JWT + Argon2id]
        A2[Upload · magic-byte validation<br/>streamed to storage]
        A3[Documents · status · results<br/>corrections · review]
        A4[Search · keyword / semantic / hybrid]
        A5[Cross-verification]
    end
    subgraph Workers["Celery workers"]
        W1[queue: default<br/>parse · extract · validate · index]
        W2[queue: ocr<br/>page-batch OCR sub-tasks]
    end
    PG[(PostgreSQL 17<br/>+ pgvector + pg_trgm)]
    R[(Redis<br/>broker · results · rate limits)]
    FS[(File storage<br/>local FS / S3 in prod)]
    OCR[[PaddleOCR PP-OCRv5<br/>+ OpenCV preprocessing]]
    LLM[[LLM via LangChain<br/>Gemini · Groq · OpenRouter<br/>structured output + fallback chain]]
    EMB[[Gemini embeddings<br/>gemini-embedding-2, 768-d]]

    B -- HTTPS, HttpOnly cookie --> N --> API
    A2 --> FS
    API <--> PG
    API -- enqueue --> R --> W1 & W2
    W1 & W2 <--> PG
    W1 & W2 --> FS
    W1 --> LLM
    W1 --> EMB
    W2 --> OCR
    W1 --> OCR
    A4 --> EMB
```

* **Browser → Next.js → FastAPI.** The browser only talks to the Next.js origin; `/api/*` is rewritten to
  FastAPI. The session is a first-party `HttpOnly; SameSite=Strict` cookie, so there is no token in
  JavaScript and no CORS surface. API clients (Swagger, scripts) use `Authorization: Bearer`.
* **FastAPI** is fully async (SQLAlchemy 2 async + asyncpg). Uploads are streamed to disk in 1 MB chunks
  while hashing (SHA-256) and enforcing the size limit, then validated by magic bytes, stored, and a Celery job
  is queued. The request returns `202 Accepted` immediately.
* **Celery workers** run the time-consuming work (OCR, LLM, embeddings) with synchronous SQLAlchemy
  (psycopg2). Two queues let OCR capacity be scaled independently (`-Q ocr` workers on CPU/GPU boxes).
* **PostgreSQL** stores everything: metadata, page text (with a generated `tsvector` column for full-text
  search), structured results, validation issues, corrections, processing history and embeddings (pgvector).

## Processing pipeline

```mermaid
flowchart TD
    U[Upload] --> V{magic bytes<br/>match extension?}
    V -- no --> X[415 rejected<br/>per-file reason]
    V -- yes --> Q[(queued)]
    Q --> P[parse 0-60%]
    P -->|PDF| PDF[PyMuPDF text layer per page]
    PDF -->|page has < 25 chars<br/>or garbled text| NEED[mark page for OCR]
    PDF --> SEG
    NEED -->|≤ 40 pages| OCRI[OCR inline]
    NEED -->|> 40 pages| FAN[chord: OCR batches of 25 pages<br/>in parallel on queue 'ocr']
    OCRI --> SEG
    FAN --> SEG
    P -->|JPG/PNG/TIFF| IMG[Pillow: EXIF transpose, all TIFF frames<br/>OpenCV: quality score, resize, deskew,<br/>denoise/sharpen, CLAHE → PaddleOCR<br/>retry on original if confidence low]
    IMG --> SEG
    P -->|XLSX/XLS/CSV| SS[pandas + openpyxl/xlrd<br/>encoding + delimiter sniffing<br/>header-row detection, all sheets]
    SS --> MAP{columns map to<br/>invoice fields?}
    MAP -- yes --> DET[deterministic extraction<br/>group rows by invoice number]
    MAP -- no, e.g. form layout --> SEG
    SEG[segment pages into invoices<br/>invoice-number changes, total + new heading] --> LLM[LLM structured output via LangChain<br/>provider chain from .env<br/>bounded concurrency, retries, fallback]
    LLM -- every provider failed --> HEU[heuristic fallback]
    LLM --> GR[grounding check:<br/>every value must appear in source text]
    HEU --> GR
    DET --> VAL
    GR --> VAL[validate 85-92%<br/>rules + duplicate lookup]
    VAL --> IDX[index 92-100%<br/>embed page chunks + invoice summaries]
    IDX --> DONE{any error/warning?}
    DONE -- yes --> NR[needs_review]
    DONE -- no --> OK[completed]
```

Every stage writes a `processing_events` row (started / completed / failed / retry, duration, attempt), which
powers the History tab and makes failures diagnosable.

## Key design decisions

| Decision | Why | Trade-off |
|---|---|---|
| **Python end-to-end (FastAPI + Celery)** instead of NestJS + BullMQ | OCR, PDF, pandas and LangChain are best in Python; one language for API and pipeline means shared models/validation and one test suite. | Two runtimes in the repo (Python API, Node only for the UI). |
| **PostgreSQL + pgvector** instead of a separate vector DB | One transactional store; semantic hits can be filtered by owner, status, supplier, date, amount in the *same SQL query*; HNSW index; no sync job between databases. | A dedicated vector DB scales further past ~10⁷ vectors; the `DocumentChunk` table is the only thing to migrate. |
| **Postgres full-text + pg_trgm** for keyword search | Generated `tsvector` column (always in sync), `websearch_to_tsquery` syntax, `ts_headline` snippets, fuzzy supplier matching via trigram similarity. | Not as tunable as Elasticsearch; adequate for this scale. |
| **Hybrid search via Reciprocal Rank Fusion** | Exact invoice numbers need keyword search; “fuel surcharges from logistics vendors” needs semantics. RRF needs no score calibration. | Two queries per search (~50-500 ms incl. one embedding call). |
| **PaddleOCR PP-OCRv5 (mobile)** | Much better than Tesseract on noisy/skewed scans and photos; runs on CPU (~1-3 s/page). | ~700 MB RAM per worker process; Paddle 3.3’s oneDNN path is disabled due to a known crash. |
| **OpenCV preprocessing with self-check** | Deskew, denoise/sharpen and CLAHE help bad scans but can hurt clean ones, so if OCR confidence is < 0.85 the original image is OCR’d too and the better result wins. | Up to 2× OCR time on poor images. |
| **LangChain with switchable free-tier providers** (Gemini, Groq, OpenRouter) | `with_structured_output(LLMExtraction)` gives every provider the same Pydantic schema, so the pipeline never knows which model answered; the provider, model and fallback chain are set in `.env`. Each provider uses the structured-output mode it supports best (Gemini: native JSON schema; Groq/OpenRouter: tool calling). Nullable fields + per-field confidence + `uncertain_fields` let the model say “I don’t know”. | Free tiers have low rate limits and daily quotas (handled by retries + fallback chain) and may use prompts for training; free models get retired, so defaults may need `GEMINI_MODEL` / `GROQ_MODEL` / `OPENROUTER_MODEL` overrides. Accuracy varies by model — re-run the evaluation after switching. |
| **Gemini embeddings at 768 dimensions** | `gemini-embedding-2` is free and multilingual; 768-d (Matryoshka truncation) keeps the HNSW index small and under pgvector's 2000-dim index limit with little quality loss. Documents and queries use the model's asymmetric retrieval text format. | Changing model or size needs a column resize + re-embed (`python -m app.cli reindex`). |
| **Grounding check after the LLM** | Every extracted number/name/ID must be traceable to the source text; otherwise confidence is capped at 0.4 and an `UNGROUNDED_VALUE` warning sends it to review. This is the main guard against invented values. | Reformatted values (e.g. OCR splitting a number) can occasionally be flagged — they go to review, not lost. |
| **Deterministic spreadsheet mapping before LLM** | Registers/ledger exports are already structured: synonym-based column mapping is exact, free and instant. Only form-style sheets go to the LLM. | Unusual column names fall back to the LLM path. |
| **Heuristic segmentation of long PDFs** | A 1000-page batch is split into invoices by invoice-number changes / total+heading boundaries without any LLM calls; the LLM may still return several invoices per segment, so mis-splits degrade gracefully. | Exotic layouts without numbers may merge pages (capped at 12 pages per segment). |
| **Idempotent re-processing** | Re-running a job deletes and rebuilds derived data (pages, invoices, issues, chunks) in one place, so retries are safe. Human corrections and approvals are snapshotted first and re-applied afterwards (see *Reliability*); the corrections audit trail is kept. | A review is re-applied only if the new run produces a matching invoice; otherwise it is reported (`CORRECTION_NOT_REAPPLIED`) and must be redone. |
| **Exact decimal money** | Amounts are `NUMERIC(18,2)` in the database and `Decimal` quantized to 2 dp (`ROUND_HALF_UP`) in every rule: `total = subtotal + tax + shipping + other_charges − discount`, with tax-inclusive invoices and discounts already netted into the subtotal recognised as info, not errors. | 3-decimal currencies (KWD, BHD, OMR…) are rounded to 2 dp. |

## Scalability (1000-page PDFs, thousands of documents/day)

* **Digital PDFs**: PyMuPDF text extraction is ~1-5 ms/page — a 1000-page digital PDF parses in seconds.
* **Scanned PDFs**: pages needing OCR are fanned out as a Celery **chord** of 25-page batches on the `ocr` queue
  (threshold: > 40 pages). With N OCR worker processes, OCR time is ~`pages × 2 s / N`. Progress is updated
  per page from the database, so the UI shows real progress across parallel batches.
* **LLM extraction** runs with bounded concurrency (`LLM_MAX_CONCURRENCY`, default 2 for free tiers) per document,
  with backoff retries on rate limits that honour the server's retry hint, and a provider fallback chain; very long segments are truncated head + tail (totals live at the end).
* **Workers** are stateless; scale with `docker compose up --scale worker=N`. `acks_late` +
  `reject_on_worker_lost` mean a crashed worker’s job is redelivered, `prefetch_multiplier=1` prevents one worker
  hoarding long jobs, `max_tasks_per_child` bounds memory growth.
* **API** is async, paginated everywhere, with connection pooling; the list/status endpoints are cheap so polling
  from many browsers is fine (SWR polls only while jobs are running).
* **Database**: indexes on owner/status/date/total, normalized invoice number + supplier (duplicate checks),
  GIN `tsvector` on page text, GIN trigram on supplier/customer/filename, HNSW (cosine) on embeddings.
* **Storage** is one module (`app/services/storage.py`: save / resolve / delete / find orphans), local filesystem only.
  Workers on several hosts need a shared volume today; an object-store backend is not implemented.

## Reliability

* Corrupted, encrypted, empty or truncated files fail with a clear message (`DocumentProcessingError`) and are
  never retried pointlessly; one unreadable page in a long PDF is recorded as a page-level failure and the rest
  of the document is processed.
* Transient errors (DB connection, broker) → Celery retries with backoff, recorded as `retry` events.
  LLM rate limits/timeouts/5xx → retried with backoff on the same provider (`app/core/retry.py`, classified by HTTP
  status and message since every SDK raises its own exceptions); daily-quota and auth errors skip straight to the
  next provider in `LLM_FALLBACK_PROVIDERS`; malformed structured output is retried once. If every provider fails,
  that segment falls back to the heuristic extractor (marked low-confidence → review) instead of failing the document.
* Embedding/indexing failures never fail a document (keyword search still works).
* **Run tokens.** Every run takes a new number (`documents.attempts`) under a row lock; every later write checks
  it and a superseded run (duplicate delivery, a user re-process while the old run is still going) stops without
  writing (`SupersededRun`). Duplicate deliveries of a finished job are skipped.
* **Broker visibility timeout** is set above the 2 h task limit, so Redis never redelivers a job that is still running.
* **Stale-job recovery** (`app/services/recovery.py`, run when a worker starts and via `python -m app.cli recover`)
  re-queues `queued` documents that never reached the broker (no `task_id`, older than 5 min) and `processing`
  documents with no update for longer than the task time limit + 15 min (worker killed).
* **Human reviews survive re-processing**: corrections and approvals are snapshotted into `documents.meta` before a
  run and re-applied after it (`app/services/reviews.py`), matched by invoice number (human or original AI reading),
  then by position. The snapshot is consumed only when the run completes, so a crashed run does not lose it:

  | Situation | Result |
  |---|---|
  | new AI value equals the human value | human value kept, nothing flagged |
  | new AI value equals the old AI value (AI repeated its mistake) | human value kept, `CORRECTION_CONFLICT` info |
  | new AI value differs from both | human value kept, `CORRECTION_CONFLICT` warning (new reading shown) |
  | approved and every value unchanged | stays approved |
  | approved but some value changed | `APPROVAL_INVALIDATED` warning, back to review |
  | no new invoice matches | document-level `CORRECTION_NOT_REAPPLIED` warning; correction rows kept |
* **Extraction history** is append-only (`extraction_runs`).
* `POST /documents/{id}/reprocess` and `POST /documents/reprocess-failed` re-run failed jobs; stale jobs
  (no progress for 30 min) can be force-re-queued.
* If the broker is down at upload time, the document is stored and marked failed with “queue unavailable”, so
  nothing is lost and it can be re-processed later.

## Security

* Passwords hashed with **Argon2id**; login runs a dummy verify for unknown emails (no user enumeration by timing).
* **JWT** (HS256, 12 h) in an `HttpOnly`, `SameSite=Strict` cookie (+ `Secure` behind HTTPS); cookie-authenticated
  state-changing requests must carry `X-Requested-With` (CSRF defence). Bearer tokens for API clients.
* **Rate limiting** (Redis fixed window) on login/register and uploads.
* **Tenant isolation**: every query is scoped by `owner_id`; other users’ documents return 404 (tested).
* **Upload hardening**: extension allow-list *and* magic-byte sniffing (a PDF renamed `.png` is rejected), per-file
  size cap enforced while streaming, random server-side file names, path-traversal guard on reads, Pillow
  decompression-bomb limit, no macro-enabled formats accepted, max files per request.
* **Headers**: `X-Content-Type-Options: nosniff`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`,
  HSTS when secure; downloaded non-PDF files get a sandboxing CSP.
* **LLM safety**: document text is passed as delimited data in the user message; the response is constrained by a
  strict JSON schema; extracted values are grounded against the source, so a prompt-injection inside a document
  cannot make up totals without being flagged.
* Secrets only via environment (`.env` is git-ignored and docker-ignored); containers run as non-root.
* `ENVIRONMENT=staging|production` refuses to start with the default JWT secret, insecure cookies, eager Celery or
  CORS `*`; JWTs must carry `exp`/`iat`/`sub`/`type`; self-registration can be disabled; rate limits key on the real
  client IP (`X-Forwarded-For` only from `TRUSTED_PROXIES`).
* Every request gets an `X-Request-ID`; worker log lines carry the document and task id.
* **Not implemented:** JWT revocation / refresh tokens, MFA, per-account rate limits, virus scanning of uploads,
  encryption at rest beyond the disk/database volume. The prompt has no explicit "ignore instructions inside the
  document" rule; the schema and grounding checks above do not depend on the model obeying one.
