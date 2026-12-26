# Sample data for manual testing

46 files covering every supported format and feature, with the correct value of every invoice in
[`expected_values.csv`](expected_values.csv) (open it in Excel to compare) and `expected_values.json`.
All data is synthetic: the companies and numbers are made up.

Regenerate at any time (deterministic):

```bash
cd backend && uv run python -m evaluation.build_samples
```

Open http://localhost:3000, sign in, go to **Upload** and drag in a folder's files. You can select
many files at once.

## What each folder tests

| Folder | Files | What to check |
|---|---|---|
| `01_pdf_digital/` | 6 PDFs (3 layouts × USD/EUR/GBP/BDT/CAD) | Fields match `expected_values.csv`. Receipts have **no customer**, so the field must stay empty (the system must not invent values). |
| `02_pdf_multi_invoice/` | 1 PDF: 7 pages, 5 invoices | Split into **5 invoices**. The 2 "terms / delivery notes" pages attach to the invoice before them (see the page range on each invoice). |
| `03_pdf_scanned/` | light / medium / heavy scans + a 3-invoice scan | OCR: the document shows OCR confidence and the **Text** tab shows the recognised text per page. |
| `04_images/` | PNG, JPG, TIFF, low-resolution JPG, heavy-noise JPG, 2-frame TIFF | Image clean-up + OCR. The multi-frame TIFF gives **2 invoices**. |
| `05_spreadsheets/` | XLSX (2 sheets, title rows), header-only XLSX export, form-style XLSX, legacy `.xls`, CSV comma/UTF-8, CSV semicolon/latin-1/decimal comma | Registers are mapped column by column, without the LLM (source shows `sheet 'January' rows 3-5`). The form-style workbook goes to the LLM. The EU CSV must read `1.234,56` correctly. |
| `06_validation_errors/` | total mismatch, line items ≠ subtotal, missing invoice number, duplicates | Each lands in **Review** with the matching issue: `TOTAL_MISMATCH`, `LINE_ITEMS_SUBTOTAL_MISMATCH`, `MISSING_FIELD`, `DUPLICATE_INVOICE`. Upload `dup_original.pdf`, then `dup_exact_copy_of_original.pdf`: the copy gets a `DUPLICATE_FILE` warning. |
| `07_cross_verification/` | PDF↔PDF pair and PDF↔Excel pair | See below. The answers are in `EXPECTED_DIFFERENCES.md`. |
| `08_large_documents/` | 50-page scanned PDF (25 invoices); **1000-page** digital PDF (250 invoices) | Progress bar and stages. The 50-page scan triggers parallel OCR batches (more than 40 pages). The 1000-page PDF splits into 250 invoices. |
| `09_corrupted_invalid/` | truncated PDF, random bytes, broken PNG, fake XLSX, empty CSV, PDF renamed `.png`, `.txt` | Fake XLSX, empty CSV, disguised PDF and `.txt` are **rejected at upload** with a reason. The other three **fail** with a clear error and can be reprocessed. |

> ⚠️ `digital_1000_pages_250_invoices.pdf` makes about **250 LLM calls**. That is more than most free daily
> quotas (some Gemini free tiers allow ~20 requests/day), so set `LLM_FALLBACK_PROVIDERS` (e.g. `groq,openrouter`)
> or use a paid key; invoices that no provider could process fall back to the heuristic extractor and go to review.
> With a paid key it takes about 3–6 minutes. Everything else together needs about 60 LLM calls.

## Feature walkthrough

1. **Upload & progress:** upload `02_pdf_multi_invoice/` and `03_pdf_scanned/`. Watch the status go
   queued → parsing → extracting → validating → indexing.
2. **Inspect results:** open a document. The tabs are **Extracted data** (editable fields and issues),
   **Source** (the original file), **Text** (parsed or OCR text per page), **History** (each processing
   step with its duration) and **JSON** (the raw result).
3. **Review & correct:** open **Review** and pick `error_total_mismatch.pdf`. Change the total to the
   value in `expected_values.csv`, or correct the line item, and click **Save corrections**. Validation
   runs again, the issue disappears, the change appears under *Show correction history*, and
   **Approve** marks the invoice done.
4. **Search:**
   - Keyword: an invoice number from `expected_values.csv` (e.g. `IN-2024-7259`) or `Müller Maschinenbau`.
   - Semantic (meaning-based): `frozen seafood shipment`, `office furniture purchase`,
     `industrial safety equipment`, `software subscription`.
   - Filters: currency `EUR`, a total range, a date range.
5. **Cross-verification:** on the **Verify** page:
   - `pdf_vs_pdf_A_our_invoices.pdf` vs `pdf_vs_pdf_B_supplier_statement.pdf`: 4 matched, 2 with
     differences (tax/total on one, customer on another), 1 only in A, 1 only in B.
   - `pdf_vs_excel_A_invoices.pdf` vs `pdf_vs_excel_B_accounting_ledger.xlsx`: 4 matched, 1 with
     a subtotal/total difference of 100.00, 1 only in the PDF, 1 only in the ledger.

   Both sides contain the same invoice numbers, so they also flag each other as
   `DUPLICATE_INVOICE` in Review. That is expected.
6. **Reprocess:** on **Documents**, click **Reprocess failed**, or open a failed document and click
   **Retry** / **Reprocess**. They fail again, and the attempt counter goes up.

## Tested result

The whole pack (except the 1000-page PDF) was run through the live stack (API + Celery + GPT-4o, the original OpenAI build; re-check with your configured provider):
**38 / 38 files behaved as expected.**
- Every accepted file found the right number of invoices, and all totals matched.
- All corrupted and invalid files were rejected or failed cleanly.
- Both cross-verification runs reported exactly the differences listed in `EXPECTED_DIFFERENCES.md`.

The 1000-page PDF was checked offline: 1000 pages parsed in about 7 s and split into exactly
250 invoices of 4 pages each.
