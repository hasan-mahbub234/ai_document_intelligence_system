export type DocumentStatus = "queued" | "processing" | "completed" | "needs_review" | "failed";
export type FileType = "pdf" | "image" | "xlsx" | "xls" | "csv";
export type Severity = "error" | "warning" | "info";
export type InvoiceStatus = "extracted" | "needs_review" | "approved";

export interface User {
  id: string;
  email: string;
  full_name: string | null;
  role: "admin" | "reviewer";
  created_at: string;
}

export interface DocumentItem {
  id: string;
  original_filename: string;
  file_type: FileType;
  mime_type: string;
  size_bytes: number;
  sha256: string;
  status: DocumentStatus;
  stage: string | null;
  progress: number;
  page_count: number | null;
  invoice_count: number;
  error_message: string | null;
  attempts: number;
  processing_ms: number | null;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface Issue {
  id: string;
  invoice_id: string | null;
  code: string;
  field: string | null;
  severity: Severity;
  message: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface LineItem {
  description: string | null;
  quantity: number | null;
  unit_price: number | null;
  amount: number | null;
}

export interface Invoice {
  id: string;
  document_id: string;
  sequence: number;
  source_ref: string | null;
  page_start: number | null;
  page_end: number | null;
  document_kind: string | null;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  subtotal: string | null;
  tax: string | null;
  discount: string | null;
  shipping: string | null;
  other_charges: string | null;
  total: string | null;
  currency: string | null;
  due_date: string | null;
  payment_terms: string | null;
  line_items: LineItem[];
  field_confidence: Record<string, number | null>;
  uncertain_fields: string[];
  extraction_method: string;
  model_name: string | null;
  status: InvoiceStatus;
  needs_review: boolean;
  is_corrected: boolean;
  reviewed_at: string | null;
  version: number;
  created_at: string;
  updated_at: string;
  issues: Issue[];
}

export interface DocumentDetail extends DocumentItem {
  meta: Record<string, unknown>;
  invoices: Invoice[];
  document_issues: Issue[];
}

export interface InvoiceListItem {
  id: string;
  document_id: string;
  document_filename: string | null;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  total: string | null;
  currency: string | null;
  status: InvoiceStatus;
  needs_review: boolean;
  is_corrected: boolean;
  issue_count: number;
  error_count: number;
}

export interface Paged<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface PageText {
  page_number: number;
  sheet_name: string | null;
  text: string;
  method: string;
  ocr_confidence: number | null;
  quality: Record<string, unknown>;
  error: string | null;
}

export interface ProcessingEvent {
  id: string;
  stage: string;
  status: string;
  message: string | null;
  details: Record<string, unknown>;
  duration_ms: number | null;
  attempt: number;
  created_at: string;
}

export interface Correction {
  id: string;
  invoice_id: string | null;
  user_id: string | null;
  field: string;
  old_value: unknown;
  new_value: unknown;
  comment: string | null;
  created_at: string;
}

export interface Stats {
  documents_total: number;
  by_status: Record<string, number>;
  by_type: Record<string, number>;
  invoices_total: number;
  invoices_needing_review: number;
  invoices_approved: number;
  total_amount_by_currency: Record<string, number>;
  avg_processing_ms: number | null;
  open_issues_by_code: Record<string, number>;
}

export interface SearchFilters {
  supplier?: string;
  customer?: string;
  invoice_number?: string;
  currency?: string;
  date_from?: string;
  date_to?: string;
  min_total?: string;
  max_total?: string;
  needs_review?: boolean;
  file_type?: FileType;
}

export interface SearchHit {
  document_id: string;
  filename: string;
  file_type: FileType;
  status: DocumentStatus;
  invoice_id: string | null;
  invoice_number: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  invoice_date: string | null;
  total: string | null;
  currency: string | null;
  page_number: number | null;
  snippet: string | null;
  score: number;
  match: string[];
}

export interface SearchResponse {
  query: string;
  mode: string;
  semantic_available: boolean;
  hits: SearchHit[];
  took_ms: number;
}

export interface VerificationDiff {
  field: string;
  a: unknown;
  b: unknown;
  kind: "mismatch" | "missing";
  detail?: string;
}

export interface VerificationInvoice {
  invoice_id: string;
  invoice_number: string | null;
  invoice_date: string | null;
  supplier_name: string | null;
  customer_name: string | null;
  total: number | null;
  currency: string | null;
  source_ref: string | null;
}

export interface Verification {
  id: string;
  document_a_id: string;
  document_b_id: string;
  document_a_filename: string | null;
  document_b_filename: string | null;
  created_at: string;
  summary: {
    invoices_a: number;
    invoices_b: number;
    matched: number;
    fully_consistent: number;
    with_differences: number;
    only_in_a: number;
    only_in_b: number;
    consistency_rate: number | null;
  };
  result: {
    matched: {
      a: VerificationInvoice;
      b: VerificationInvoice;
      matched_by: string;
      status: "match" | "mismatch";
      differences: VerificationDiff[];
    }[];
    only_in_a: VerificationInvoice[];
    only_in_b: VerificationInvoice[];
  };
}
