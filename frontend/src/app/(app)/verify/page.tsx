"use client";

import { ArrowLeftRight, CheckCircle2, GitCompareArrows, Loader2, XCircle } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import useSWR from "swr";

import { PageHeader } from "@/components/app-shell";
import { FileTypeIcon } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api } from "@/lib/api";
import { FIELD_LABELS, formatDate, formatMoney, humanize } from "@/lib/format";
import type { DocumentItem, Paged, Verification, VerificationInvoice } from "@/lib/types";
import { cn } from "@/lib/utils";

function fmt(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "number") return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  return String(v);
}

function InvoiceMini({ inv }: { inv: VerificationInvoice }) {
  return (
    <div className="min-w-0">
      <div className="truncate font-medium">{inv.invoice_number ?? "(no number)"}</div>
      <div className="truncate text-xs text-muted-foreground">
        {inv.supplier_name ?? "—"} · {formatDate(inv.invoice_date)} · {formatMoney(inv.total, inv.currency)}
      </div>
    </div>
  );
}

export default function VerifyPage() {
  const { data: docs } = useSWR<Paged<DocumentItem>>("/documents?page_size=100");
  const { data: runs, mutate } = useSWR<Verification[]>("/verify");
  const [a, setA] = useState<string>();
  const [b, setB] = useState<string>();
  const [run, setRun] = useState<Verification | null>(null);
  const [loading, setLoading] = useState(false);
  const ready = docs?.items.filter((d) => d.status === "completed" || d.status === "needs_review") ?? [];

  async function compare() {
    if (!a || !b) return;
    setLoading(true);
    try {
      const res = await api<Verification>("/verify", { method: "POST", json: { document_a_id: a, document_b_id: b } });
      setRun(res);
      mutate();
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  const picker = (value: string | undefined, onChange: (v: string) => void, label: string) => (
    <div className="min-w-0 flex-1 space-y-1">
      <div className="text-xs font-medium text-muted-foreground">{label}</div>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger className="w-full"><SelectValue placeholder="Choose a processed document…" /></SelectTrigger>
        <SelectContent>
          {ready.map((d) => (
            <SelectItem key={d.id} value={d.id}>
              <FileTypeIcon type={d.file_type} /> {d.original_filename} <span className="text-muted-foreground">({d.invoice_count})</span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );

  const s = run?.summary;
  return (
    <>
      <PageHeader
        title="Cross-verification"
        description="Compare two processed documents — PDF vs PDF (e.g. invoice vs statement) or PDF vs Excel/CSV (e.g. invoices vs the accounting export). Invoices are matched by number, falling back to supplier + date + total."
      />
      <Card className="py-4">
        <CardContent className="flex flex-col gap-3 px-4 md:flex-row md:items-end">
          {picker(a, setA, "Document A")}
          <Button variant="ghost" size="icon" className="self-center md:mb-0.5" onClick={() => { setA(b); setB(a); }} aria-label="Swap"><ArrowLeftRight className="size-4" /></Button>
          {picker(b, setB, "Document B")}
          <Button onClick={compare} disabled={!a || !b || a === b || loading}>
            {loading ? <Loader2 className="size-4 animate-spin" /> : <GitCompareArrows className="size-4" />} Compare
          </Button>
        </CardContent>
      </Card>

      {run && s ? (
        <div className="mt-6 space-y-4">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
            {[
              ["Matched", s.matched, ""],
              ["Consistent", s.fully_consistent, "text-emerald-600 dark:text-emerald-400"],
              ["With differences", s.with_differences, s.with_differences ? "text-red-600 dark:text-red-400" : ""],
              [`Only in A`, s.only_in_a, s.only_in_a ? "text-amber-600 dark:text-amber-400" : ""],
              [`Only in B`, s.only_in_b, s.only_in_b ? "text-amber-600 dark:text-amber-400" : ""],
            ].map(([label, v, cls]) => (
              <div key={String(label)} className="rounded-xl border bg-card px-4 py-3">
                <div className="text-xs text-muted-foreground">{label}</div>
                <div className={cn("text-xl font-semibold tabular-nums", cls as string)}>{v}</div>
              </div>
            ))}
          </div>
          <p className="text-sm text-muted-foreground">
            A: <span className="font-medium text-foreground">{run.document_a_filename}</span> ({s.invoices_a} invoices) ·
            B: <span className="font-medium text-foreground">{run.document_b_filename}</span> ({s.invoices_b} invoices)
            {s.consistency_rate !== null ? ` · consistency ${(s.consistency_rate * 100).toFixed(0)}%` : ""}
          </p>

          <Card className="py-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-8 pl-4" />
                  <TableHead>Document A</TableHead>
                  <TableHead>Document B</TableHead>
                  <TableHead className="pr-4">Differences</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {run.result.matched.map((m, i) => (
                  <TableRow key={i} className={cn(m.status === "mismatch" && "bg-red-500/[0.03]")}>
                    <TableCell className="pl-4">{m.status === "match" ? <CheckCircle2 className="size-4 text-emerald-500" /> : <XCircle className="size-4 text-red-500" />}</TableCell>
                    <TableCell className="max-w-64"><InvoiceMini inv={m.a} /></TableCell>
                    <TableCell className="max-w-64"><InvoiceMini inv={m.b} /><div className="text-[11px] text-muted-foreground">matched by {humanize(m.matched_by)}</div></TableCell>
                    <TableCell className="pr-4">
                      {m.differences.length === 0 ? (
                        <span className="text-sm text-muted-foreground">All compared fields agree</span>
                      ) : (
                        <ul className="space-y-0.5 text-sm">
                          {m.differences.map((d, j) => (
                            <li key={j}>
                              <span className="font-medium">{FIELD_LABELS[d.field] ?? humanize(d.field)}</span>{" "}
                              <span className="text-red-600 dark:text-red-400">{fmt(d.a)}</span> vs <span className="text-red-600 dark:text-red-400">{fmt(d.b)}</span>
                              {d.detail ? <span className="text-xs text-muted-foreground"> ({d.detail})</span> : null}
                            </li>
                          ))}
                        </ul>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
                {run.result.matched.length === 0 ? <TableRow><TableCell colSpan={4} className="py-8 text-center text-muted-foreground">No invoices could be matched between the two documents.</TableCell></TableRow> : null}
              </TableBody>
            </Table>
          </Card>

          <div className="grid gap-4 md:grid-cols-2">
            {([["Only in document A", run.result.only_in_a], ["Only in document B", run.result.only_in_b]] as const).map(([title, list]) => (
              <Card key={title}>
                <CardHeader><CardTitle className="text-sm">{title}</CardTitle><CardDescription>{list.length} unmatched invoice(s)</CardDescription></CardHeader>
                <CardContent className="space-y-2">
                  {list.length === 0 ? <p className="text-sm text-muted-foreground">None</p> : list.map((inv) => <InvoiceMini key={inv.invoice_id} inv={inv} />)}
                </CardContent>
              </Card>
            ))}
          </div>
        </div>
      ) : null}

      <Card className="mt-6">
        <CardHeader><CardTitle className="text-sm">Previous comparisons</CardTitle></CardHeader>
        <CardContent>
          {!runs?.length ? (
            <p className="text-sm text-muted-foreground">No comparisons yet.</p>
          ) : (
            <ul className="divide-y text-sm">
              {runs.map((r) => (
                <li key={r.id}>
                  <button className="flex w-full flex-wrap items-center gap-2 py-2 text-left hover:text-primary" onClick={() => setRun(r)}>
                    <span className="font-medium">{r.document_a_filename}</span>
                    <ArrowLeftRight className="size-3 text-muted-foreground" />
                    <span className="font-medium">{r.document_b_filename}</span>
                    <span className="text-muted-foreground">· {r.summary.matched} matched, {r.summary.with_differences} with differences</span>
                    <span className="ml-auto text-xs text-muted-foreground">{formatDate(r.created_at, true)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
      <p className="mt-4 text-xs text-muted-foreground">
        Tip: open a document from <Link className="underline" href="/documents">Documents</Link> to correct a value, then re-run the comparison.
      </p>
    </>
  );
}
