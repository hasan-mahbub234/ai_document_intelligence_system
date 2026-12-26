"use client";

import {
  ArrowLeft,
  Braces,
  Check,
  Copy,
  Download,
  FileSearch,
  History,
  Loader2,
  ReceiptText,
  RotateCcw,
  ScrollText,
  Trash2,
} from "lucide-react";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import useSWR from "swr";

import { ConfidenceDot, FileTypeIcon, InvoiceStatusBadge, SeverityBadge, StatusBadge } from "@/components/status";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { API, api } from "@/lib/api";
import { formatBytes, formatDate, formatDuration, formatMoney, humanize } from "@/lib/format";
import type { DocumentDetail, Paged, PageText, ProcessingEvent } from "@/lib/types";
import { cn } from "@/lib/utils";

import { InvoiceEditor } from "./invoice-editor";

export function DocumentView() {
  const { id } = useParams<{ id: string }>();
  const search = useSearchParams();
  const router = useRouter();
  const { data: doc, error, mutate } = useSWR<DocumentDetail>(`/documents/${id}`, {
    refreshInterval: (d) => (d && (d.status === "queued" || d.status === "processing") ? 1500 : 0),
  });
  const [selected, setSelected] = useState<string | null>(search.get("invoice"));
  const [busy, setBusy] = useState(false);

  if (error) {
    return (
      <Alert variant="destructive">
        <AlertTitle>Document not available</AlertTitle>
        <AlertDescription>{error.message}</AlertDescription>
      </Alert>
    );
  }
  if (!doc) return <DetailSkeleton />;

  const running = doc.status === "queued" || doc.status === "processing";
  const invoice = doc.invoices.find((i) => i.id === selected) ?? doc.invoices[0];

  async function reprocess() {
    setBusy(true);
    try {
      await api(`/documents/${id}/reprocess${running ? "?force=true" : ""}`, { method: "POST" });
      toast.success("Re-queued for processing");
      mutate();
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    try {
      await api(`/documents/${id}`, { method: "DELETE" });
      toast.success("Document deleted");
      router.push("/documents");
    } catch (e) {
      toast.error((e as Error).message);
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <Link href="/documents" className="mb-3 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-3.5" /> Documents
        </Link>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex min-w-0 items-start gap-3">
            <span className="mt-0.5 flex size-10 shrink-0 items-center justify-center rounded-lg border bg-card">
              <FileTypeIcon type={doc.file_type} className="size-5" />
            </span>
            <div className="min-w-0">
              <h1 className="truncate text-xl font-semibold tracking-tight">{doc.original_filename}</h1>
              <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                <StatusBadge status={doc.status} />
                <span>{doc.file_type.toUpperCase()} · {formatBytes(doc.size_bytes)}</span>
                <span>Uploaded {formatDate(doc.created_at, true)}</span>
                {doc.attempts > 1 ? <span>Attempt {doc.attempts}</span> : null}
              </div>
            </div>
          </div>
          <div className="flex gap-2">
            <Button variant="outline" size="sm" asChild>
              <a href={`${API}/documents/${id}/file`}>
                <Download className="size-3.5" /> Original
              </a>
            </Button>
            <Button variant="outline" size="sm" onClick={reprocess} disabled={busy}>
              {busy ? <Loader2 className="size-3.5 animate-spin" /> : <RotateCcw className="size-3.5" />} Reprocess
            </Button>
            <Dialog>
              <DialogTrigger asChild>
                <Button variant="destructive" size="sm"><Trash2 className="size-3.5" /> Delete</Button>
              </DialogTrigger>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>Delete this document?</DialogTitle>
                  <DialogDescription>
                    The original file, extracted text, invoices, validation issues and history for “{doc.original_filename}” will be permanently removed.
                  </DialogDescription>
                </DialogHeader>
                <DialogFooter>
                  <DialogClose asChild><Button variant="outline">Cancel</Button></DialogClose>
                  <Button variant="destructive" onClick={remove}>Delete permanently</Button>
                </DialogFooter>
              </DialogContent>
            </Dialog>
          </div>
        </div>
      </div>

      {running ? (
        <Card className="py-4">
          <CardContent className="flex items-center gap-4 px-4">
            <Loader2 className="size-5 animate-spin text-primary" />
            <div className="flex-1">
              <div className="mb-1.5 flex justify-between text-sm">
                <span className="font-medium">{doc.stage && doc.stage !== "queued" ? `${humanize(doc.stage)}…` : "Waiting for a worker…"}</span>
                <span className="text-muted-foreground tabular-nums">{doc.progress}%</span>
              </div>
              <Progress value={doc.progress} />
            </div>
          </CardContent>
        </Card>
      ) : null}

      {doc.status === "failed" ? (
        <Alert variant="destructive">
          <AlertTitle>Processing failed</AlertTitle>
          <AlertDescription>
            {doc.error_message ?? "Unknown error"}
            <div className="mt-2">
              <Button size="sm" variant="outline" onClick={reprocess} disabled={busy}><RotateCcw className="size-3.5" /> Retry</Button>
            </div>
          </AlertDescription>
        </Alert>
      ) : null}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {[
          ["Pages / blocks", doc.page_count ?? "—"],
          ["Invoices found", doc.invoice_count],
          ["Processing time", formatDuration(doc.processing_ms)],
          ["Open issues", doc.invoices.reduce((n, i) => n + (i.needs_review ? i.issues.filter((x) => x.severity !== "info").length : 0), 0) + doc.document_issues.filter((i) => i.severity !== "info").length],
        ].map(([label, value]) => (
          <div key={String(label)} className="rounded-xl border bg-card px-4 py-3">
            <div className="text-xs text-muted-foreground">{label}</div>
            <div className="text-lg font-semibold tabular-nums">{value}</div>
          </div>
        ))}
      </div>

      {doc.document_issues.length ? (
        <div className="space-y-2">
          {doc.document_issues.map((i) => (
            <div key={i.id} className="flex items-start gap-2 rounded-lg border bg-card px-3 py-2 text-sm">
              <SeverityBadge severity={i.severity} />
              <span className="font-medium">{humanize(i.code)}</span>
              <span className="text-muted-foreground">{i.message}</span>
            </div>
          ))}
        </div>
      ) : null}

      <Tabs defaultValue="extraction">
        <TabsList>
          <TabsTrigger value="extraction"><ReceiptText className="size-3.5" /> Extracted data</TabsTrigger>
          <TabsTrigger value="source"><FileSearch className="size-3.5" /> Source</TabsTrigger>
          <TabsTrigger value="text"><ScrollText className="size-3.5" /> Text</TabsTrigger>
          <TabsTrigger value="history"><History className="size-3.5" /> History</TabsTrigger>
          <TabsTrigger value="json"><Braces className="size-3.5" /> JSON</TabsTrigger>
        </TabsList>

        <TabsContent value="extraction" className="mt-4">
          {doc.invoices.length === 0 ? (
            <Card><CardContent className="py-10 text-center text-sm text-muted-foreground">
              {running ? "Extraction results will appear here when processing finishes." : "No invoice records were extracted from this document."}
            </CardContent></Card>
          ) : (
            <div className="grid gap-4 lg:grid-cols-[260px_1fr]">
              <div className="space-y-1.5 lg:max-h-[75vh] lg:overflow-y-auto lg:pr-1">
                <div className="px-1 text-xs font-medium text-muted-foreground">{doc.invoices.length} record{doc.invoices.length === 1 ? "" : "s"}</div>
                {doc.invoices.map((inv) => (
                  <button
                    key={inv.id}
                    onClick={() => setSelected(inv.id)}
                    className={cn(
                      "w-full rounded-lg border px-3 py-2 text-left transition-colors",
                      inv.id === invoice?.id ? "border-primary/60 bg-primary/5" : "bg-card hover:bg-muted/60",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-medium">{inv.invoice_number ?? "(no number)"}</span>
                      <InvoiceStatusBadge status={inv.status} />
                    </div>
                    <div className="mt-0.5 truncate text-xs text-muted-foreground">{inv.supplier_name ?? "Unknown supplier"}</div>
                    <div className="mt-0.5 flex justify-between text-xs">
                      <span className="text-muted-foreground">{inv.source_ref}</span>
                      <span className="font-medium tabular-nums">{formatMoney(inv.total, inv.currency)}</span>
                    </div>
                  </button>
                ))}
              </div>
              <Card>
                <CardContent>{invoice ? <InvoiceEditor key={invoice.id} invoice={invoice} onChanged={() => mutate()} /> : null}</CardContent>
              </Card>
            </div>
          )}
        </TabsContent>

        <TabsContent value="source" className="mt-4">
          <SourcePreview doc={doc} />
        </TabsContent>

        <TabsContent value="text" className="mt-4">
          <PagesPanel id={id} />
        </TabsContent>

        <TabsContent value="history" className="mt-4">
          <EventsPanel id={id} live={running} />
        </TabsContent>

        <TabsContent value="json" className="mt-4">
          <JsonPanel data={doc.invoices.map(({ issues, ...rest }) => ({ ...rest, validation_issues: issues.map(({ code, severity, field, message }) => ({ code, severity, field, message })) }))} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

function SourcePreview({ doc }: { doc: DocumentDetail }) {
  const url = `${API}/documents/${doc.id}/file?inline=true`;
  if (doc.file_type === "pdf") {
    return <iframe src={url} title="Original PDF" className="h-[78vh] w-full rounded-xl border bg-white" />;
  }
  if (doc.file_type === "image" && doc.mime_type !== "image/tiff") {
    // eslint-disable-next-line @next/next/no-img-element
    return <img src={url} alt={doc.original_filename} className="mx-auto max-h-[80vh] rounded-xl border bg-white object-contain" />;
  }
  const sheets = (doc.meta?.sheets as { name: string; rows: number; columns: string[]; header_row: number | null }[] | undefined) ?? [];
  return (
    <Card>
      <CardContent className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          {doc.mime_type === "image/tiff"
            ? "TIFF files can't be previewed in the browser — see the Text tab for the OCR output, or download the original."
            : "Spreadsheet structure detected during parsing. Cell contents are in the Text tab."}
        </p>
        {sheets.map((s) => (
          <div key={s.name} className="rounded-lg border p-3">
            <div className="font-medium">Sheet “{s.name}” · {s.rows} data rows{s.header_row !== null ? ` · header on row ${s.header_row + 1}` : " · no header row"}</div>
            <div className="mt-1 flex flex-wrap gap-1">
              {s.columns.map((c) => <span key={c} className="rounded border bg-muted/50 px-1.5 py-0.5 text-xs">{c}</span>)}
            </div>
          </div>
        ))}
        <Button variant="outline" size="sm" asChild>
          <a href={`${API}/documents/${doc.id}/file`}><Download className="size-3.5" /> Download original</a>
        </Button>
      </CardContent>
    </Card>
  );
}

function PagesPanel({ id }: { id: string }) {
  const [page, setPage] = useState(1);
  const { data } = useSWR<Paged<PageText>>(`/documents/${id}/pages?page=${page}&page_size=10`);
  if (!data) return <Skeleton className="h-64" />;
  const pages = Math.ceil(data.total / 10);
  return (
    <div className="space-y-3">
      {data.items.map((p) => (
        <Card key={p.page_number} className="gap-2 py-3">
          <div className="flex flex-wrap items-center gap-2 px-4 text-xs">
            <span className="font-semibold">{p.sheet_name ? `Sheet “${p.sheet_name}” · block ${p.page_number}` : `Page ${p.page_number}`}</span>
            <span className={cn("rounded px-1.5 py-0.5 font-medium", p.method === "ocr" ? "bg-violet-500/10 text-violet-700 dark:text-violet-300" : p.method === "failed" ? "bg-red-500/10 text-red-600" : "bg-muted text-muted-foreground")}>
              {p.method === "ocr" ? "OCR" : humanize(p.method)}
            </span>
            {p.ocr_confidence !== null ? <ConfidenceDot value={p.ocr_confidence} /> : null}
            {Array.isArray((p.quality?.preprocessing as { steps?: string[] })?.steps) && (p.quality.preprocessing as { steps: string[] }).steps.length ? (
              <span className="text-muted-foreground">preprocessing: {(p.quality.preprocessing as { steps: string[] }).steps.join(", ")}</span>
            ) : null}
            {p.error ? <span className="text-red-600 dark:text-red-400">{p.error}</span> : null}
          </div>
          <pre className="mx-4 max-h-96 overflow-auto rounded-lg bg-muted/50 p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap">{p.text || "(no text)"}</pre>
        </Card>
      ))}
      {pages > 1 ? (
        <div className="flex items-center justify-end gap-2 text-sm">
          <span className="text-muted-foreground">Pages {(page - 1) * 10 + 1}–{Math.min(page * 10, data.total)} of {data.total}</span>
          <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
          <Button size="sm" variant="outline" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</Button>
        </div>
      ) : null}
    </div>
  );
}

const EVENT_DOT: Record<string, string> = {
  completed: "bg-emerald-500", started: "bg-sky-500", failed: "bg-red-500", retry: "bg-amber-500", info: "bg-slate-400",
};

function EventsPanel({ id, live }: { id: string; live: boolean }) {
  const { data } = useSWR<ProcessingEvent[]>(`/documents/${id}/events`, { refreshInterval: live ? 1500 : 0 });
  if (!data) return <Skeleton className="h-64" />;
  return (
    <Card>
      <CardContent>
        <ol className="relative space-y-4 border-l pl-5">
          {data.map((e) => (
            <li key={e.id} className="relative">
              <span className={cn("absolute top-1.5 -left-[25px] size-2.5 rounded-full ring-4 ring-card", EVENT_DOT[e.status] ?? "bg-slate-400")} />
              <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
                <span className="font-medium">{humanize(e.stage)}</span>
                <span className="text-xs text-muted-foreground">{e.status}</span>
                {e.duration_ms !== null ? <span className="text-xs text-muted-foreground tabular-nums">· {formatDuration(e.duration_ms)}</span> : null}
                {e.attempt > 1 ? <span className="text-xs text-muted-foreground">· attempt {e.attempt}</span> : null}
                <span className="ml-auto text-xs text-muted-foreground">{formatDate(e.created_at, true)}</span>
              </div>
              {e.message ? <p className={cn("text-sm", e.status === "failed" ? "text-red-600 dark:text-red-400" : "text-muted-foreground")}>{e.message}</p> : null}
            </li>
          ))}
        </ol>
      </CardContent>
    </Card>
  );
}

function JsonPanel({ data }: { data: unknown }) {
  const [copied, setCopied] = useState(false);
  const text = JSON.stringify(data, null, 2);
  return (
    <Card className="relative">
      <Button
        size="sm"
        variant="outline"
        className="absolute top-3 right-3"
        onClick={async () => {
          await navigator.clipboard.writeText(text);
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        }}
      >
        {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />} {copied ? "Copied" : "Copy"}
      </Button>
      <CardContent>
        <pre className="max-h-[70vh] overflow-auto font-mono text-xs leading-relaxed">{text}</pre>
      </CardContent>
    </Card>
  );
}

function DetailSkeleton() {
  return (
    <div className="space-y-4">
      <Skeleton className="h-8 w-72" />
      <div className="grid grid-cols-4 gap-3">{Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} className="h-16" />)}</div>
      <Skeleton className="h-96" />
    </div>
  );
}
