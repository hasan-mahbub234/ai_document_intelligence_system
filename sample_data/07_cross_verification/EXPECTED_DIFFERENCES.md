# Expected cross-verification results

## pdf_vs_pdf_A_our_invoices.pdf  vs  pdf_vs_pdf_B_supplier_statement.pdf
- matched & identical: IN-2024-99852, IN-2025-80121
- mismatch on tax and total: INV-2025-51369  (A tax 571.36 / total 3428.16; B tax 714.20 / total 3571.00)
- mismatch on customer_name: IN-2025-33791  (A "Hooli Cloud Services"; B "Completely Different Buyer Ltd")
- only in A: INV-2025-85383
- only in B: INV-2024-68690

## pdf_vs_excel_A_invoices.pdf  vs  pdf_vs_excel_B_accounting_ledger.xlsx
- matched & identical: BILL-2025-57009, IN-2024-60108, BILL-2025-32680
- mismatch on subtotal and total: IN-2024-56045  (PDF 1148.97 / 1321.32; ledger 1248.97 / 1421.32)
- only in the PDF: INV-2025-37132
- only in the ledger: BILL-2024-11571
