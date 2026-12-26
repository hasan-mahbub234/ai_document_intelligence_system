# Walkthrough script (for the screen recording)

A ~8-minute path through every requirement. Sample files: `backend/evaluation/dataset/files/`
(regenerate with `uv run python -m evaluation.build_dataset`).

| # | Show | Talking points |
|---|---|---|
| 1 | `docker compose ps` / the three terminals (API, worker, web) and `http://localhost:8000/docs` | FastAPI + Celery + Redis + Postgres/pgvector + Next.js; OpenAPI docs for every endpoint. Show `.env` `LLM_PROVIDER` / `LLM_FALLBACK_PROVIDERS` (Gemini, Groq, OpenRouter via LangChain) and `GET /api/v1/health` reporting the active provider chain and embedding model. |
| 2 | **Register** at `/register`, toggle **light/dark** theme (top-right) | Argon2id passwords, JWT in an HttpOnly cookie; first user becomes admin. |
| 3 | **Upload**: drag in a mix — `digital_02_modern_eur.pdf`, `multi_4_invoices_5_pages.pdf`, `scanned_06_heavy.pdf`, `image_07_heavy.jpg`, `image_multipage_2.tiff`, `register_lines_2_sheets.xlsx`, `legacy_register.xls`, `register_eu_semicolon_latin1.csv`, `form_invoice_1.xlsx`, plus `corrupt_garbage.pdf` and `pdf_renamed_as.png` | Per-file upload progress, then live processing progress (stage + %). The renamed PDF is rejected instantly (magic-byte check); the garbage PDF is accepted and then fails with a clear message. |
| 4 | **Documents** list | Status badges refresh automatically; pages, invoice count, processing time per file. |
| 5 | Open `multi_4_invoices_5_pages.pdf` | One PDF → 4 invoice records (the continuation page is merged into invoice 2). Source tab shows the PDF; Text tab shows per-page text and method. |
| 6 | Open `scanned_06_heavy.pdf` → **Text** tab | OCR text, OCR confidence and the preprocessing steps applied (deskew, denoise, CLAHE). |
| 7 | Open `digital_error_total_mismatch.pdf` (or any *needs review* doc) | The JSON tab's `model_name` shows which provider produced it (e.g. `gemini:gemini-3.5-flash`). Field-level confidence dots, red/amber highlights, `TOTAL_MISMATCH` message with the computed difference. **Correct** the total → Save → validation re-runs, issue disappears → **Approve**. Show *correction history*. |
| 8 | **Review queue** | Everything flagged by validation, errors first; badge count in the sidebar. |
| 9 | **History** tab of any document | Processing events with durations and attempts. |
| 10 | Open `corrupt_garbage.pdf` → **Retry** (or *Reprocess failed* on the Documents page) | Failed-job re-processing; attempt counter increments. |
| 11 | Upload `zz_duplicate_of_digital_01.pdf` after `digital_01_classic_usd.pdf` | `DUPLICATE_INVOICE` detected across documents. |
| 12 | **Search**: `Keyword` for an invoice number; `Semantic` for “diesel generator rental”; Filters (supplier, date range, min/max total, needs review) | Postgres full-text + trigram, pgvector similarity over Gemini embeddings (768-d), hybrid RRF; highlighted snippets. |
| 13 | **Cross-verify**: `multi_6_invoices.pdf` vs an Excel register (or two PDFs) | PDF↔PDF / PDF↔Excel matching by invoice number, field-by-field differences, only-in-A/B lists. |
| 14 | **JSON** tab | The structured JSON output per invoice (incl. line items and validation issues). |
| 15 | Terminal: `uv run pytest` and `docs/EVALUATION.md` | 100+ automated tests incl. real OCR; measured accuracy, timing, success/failure rates. |
