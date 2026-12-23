# Automated test results

Command (from `backend/`):

```bash
uv run pytest -q --cov=app --cov-report=term
```

Environment: Python 3.12, PostgreSQL 17 + pgvector (isolated `docintel_test` database, schema
recreated per session, tables truncated per test), Redis db 15, Celery in eager mode, OpenAI
disabled (LLM and embeddings replaced by deterministic fakes; PaddleOCR runs for real).

**Result: 99 passed in ~205 s, 0 failed. Total line coverage: 86 %.**

| Test file | Tests | What it covers |
|---|---:|---|
| `test_normalize_filetypes.py` | 26 | amount/date/currency/invoice-number normalisation, magic-byte sniffing, spoofed extensions |
| `test_pdf_spreadsheet.py` | 13 | digital PDF text, multi-page, corrupted/encrypted PDFs, CSV encodings & delimiters, multi-sheet XLSX/XLS, header detection |
| `test_extraction.py` | 11 | segmentation of multi-invoice PDFs, LLM path (faked), grounding check against hallucination, heuristic fallback, spreadsheet column mapper |
| `test_validation.py` | 13 | missing fields, invalid numbers, subtotal + tax = total, line-item sum, duplicates, manual-review flag |
| `test_ocr.py` | 7 | real PaddleOCR on clean, noisy, rotated, low-resolution and multi-frame TIFF images |
| `test_api.py` | 22 | auth (JWT cookie + CSRF), upload limits, status, results, corrections + revalidation, reprocess, search, tenant isolation, cross-verification |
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
app/core/config.py                        71      1    99%
app/core/security.py                      26      1    96%
app/db/session.py                         23      3    87%
app/extraction/grounding.py               58      3    95%
app/extraction/heuristic.py               58      4    93%
app/extraction/llm.py                     77     11    86%
app/extraction/normalize.py              122     12    90%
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
app/services/embeddings.py                37      3    92%
app/services/processing.py               251     15    94%
app/services/search.py                   140     48    66%
app/services/storage.py                   47      3    94%
app/services/validation.py               132      5    96%
app/workers/celery_app.py                 11      3    73%
app/workers/tasks.py                      56      6    89%
----------------------------------------------------------
TOTAL                                   2882    399    86%
```

Note: the async route handlers show lower coverage than they really have, because coverage.py
can lose track of lines that run after an `await` inside the ASGI test transport. The endpoints
themselves are exercised by `test_api.py`.

Run a subset: `uv run pytest -m "not ocr"` (skips the ~60 s OCR tests).
