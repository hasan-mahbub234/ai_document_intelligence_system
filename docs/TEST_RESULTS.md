# Automated test results

Command (from `backend/`):

```bash
uv run pytest -q --cov=app --cov-report=term
```

Environment: Python 3.12, PostgreSQL 17 + pgvector (isolated `docintel_test` database, schema
recreated per session, tables truncated per test), Redis db 15, Celery in eager mode, no real AI
API calls (LLM and Gemini embeddings replaced by deterministic fakes, and an autouse fixture fails any test that
would reach a real provider; PaddleOCR runs for real).

**Result: 122 passed in ~160 s, 0 failed. Total line coverage: 85 %.** (run 2026-12-23)

| Test file | Tests | What it covers |
|---|---:|---|
| `test_normalize_filetypes.py` | 26 | amount/date/currency/invoice-number normalisation, magic-byte sniffing, spoofed extensions |
| `test_pdf_spreadsheet.py` | 13 | digital PDF text, multi-page, corrupted/encrypted PDFs, CSV encodings & delimiters, multi-sheet XLSX/XLS, header detection |
| `test_extraction.py` | 11 | segmentation of multi-invoice PDFs, LLM path (faked), grounding check against hallucination, heuristic fallback when every provider fails, spreadsheet column mapper |
| `test_validation.py` | 13 | missing fields, invalid numbers, subtotal + tax = total, line-item sum, duplicates, manual-review flag |
| `test_ocr.py` | 7 | real PaddleOCR on clean, noisy, rotated, low-resolution and multi-frame TIFF images |
| `test_api.py` | 22 | auth (JWT cookie + CSRF), upload limits, status, results, corrections + revalidation, reprocess, search, tenant isolation, cross-verification |
| `test_providers.py` | 23 | LLM provider switching from `.env` (Gemini / Groq / OpenRouter), keys and fallback chain, settings validation, LangChain model construction + structured output, retry classification (429 / 5xx / daily quota / auth), server retry hints, provider fallback, malformed-output retry, Gemini embedding format (`gemini-embedding-2` text prefixes vs `task_type`), normalisation, dimension checks, vector-resize guard |
| `test_tasks.py` | 7 | Celery pipeline, chord OCR fan-out for long scans, retry on transient errors, failure marking |

## Coverage per module

```
Name                                   Stmts   Miss  Cover
----------------------------------------------------------
app/api/deps.py                           56      7    88%
app/api/routes/auth.py                    47     16    66%
app/api/routes/documents.py              169     67    60%
app/api/routes/invoices.py               144     76    47%
app/api/routes/search.py                  11      0   100%
app/api/routes/verify.py                  53     26    51%
app/cli.py                                59     59     0%
app/core/config.py                       130      2    98%
app/core/retry.py                         72      6    92%
app/core/security.py                      26      1    96%
app/db/session.py                         23      3    87%
app/db/vector_admin.py                    12      3    75%
app/extraction/grounding.py               58      3    95%
app/extraction/heuristic.py               58      4    93%
app/extraction/llm.py                     98      4    96%
app/extraction/normalize.py              122     12    90%
app/extraction/prompts.py                  3      0   100%
app/extraction/providers.py               51      2    96%
app/extraction/schemas.py                 55      0   100%
app/extraction/segmentation.py            81      3    96%
app/extraction/spreadsheet_mapper.py     114     12    89%
app/main.py                               53     11    79%
app/models/entities.py                   187      0   100%
app/pipeline/filetypes.py                 57      3    95%
app/pipeline/image.py                     40      8    80%
app/pipeline/ocr.py                       89      3    97%
app/pipeline/pdf.py                       73     12    84%
app/pipeline/preprocess.py                86      7    92%
app/pipeline/spreadsheet.py              128     20    84%
app/schemas/api.py                       231      0   100%
app/services/cross_verify.py              84     10    88%
app/services/embeddings.py                71      3    96%
app/services/processing.py               259     16    94%
app/services/search.py                   140     48    66%
app/services/storage.py                   47      3    94%
app/services/validation.py               132      5    96%
app/workers/celery_app.py                 11      3    73%
app/workers/tasks.py                      56      6    89%
----------------------------------------------------------
TOTAL                                   3198    464    85%
```

Note: the async route handlers show lower coverage than they really have, because coverage.py
can lose track of lines that run after an `await` inside the ASGI test transport. The endpoints
themselves are exercised by `test_api.py`. `app/cli.py` (the `reindex` maintenance command) is
not covered by the automated suite. Its no-key path was checked by hand (it exits with "Embeddings are disabled");
the full re-embed needs a real `GOOGLE_API_KEY`.

Run a subset: `uv run pytest -m "not ocr"` (skips the ~60 s OCR tests).
