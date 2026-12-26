"use client";

import { Loader2, Search as SearchIcon, SlidersHorizontal, Sparkles, X } from "lucide-react";
import Link from "next/link";
import { Fragment, useState } from "react";
import { toast } from "sonner";

import { PageHeader } from "@/components/app-shell";
import { FileTypeIcon, StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { api } from "@/lib/api";
import { formatDate, formatMoney } from "@/lib/format";
import type { SearchFilters, SearchResponse } from "@/lib/types";
import { cn } from "@/lib/utils";

const MODES = [
  { value: "hybrid", label: "Hybrid", hint: "Keyword + semantic, fused by rank" },
  { value: "keyword", label: "Keyword", hint: "Exact / fuzzy field match and full-text" },
  { value: "semantic", label: "Semantic", hint: "Meaning-based (vector embeddings)" },
] as const;

/** Render ts_headline snippets («match») safely as <mark> without using innerHTML. */
function Snippet({ text }: { text: string }) {
  const parts = text.split(/(«[^»]*»)/g);
  return (
    <>
      {parts.map((p, i) =>
        p.startsWith("«") && p.endsWith("»") ? <mark key={i}>{p.slice(1, -1)}</mark> : <Fragment key={i}>{p}</Fragment>,
      )}
    </>
  );
}

export default function SearchPage() {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<(typeof MODES)[number]["value"]>("hybrid");
  const [filters, setFilters] = useState<SearchFilters>({});
  const [showFilters, setShowFilters] = useState(false);
  const [result, setResult] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);

  const activeFilters = Object.entries(filters).filter(([, v]) => v !== undefined && v !== "" && v !== false).length;

  async function run(e?: React.FormEvent) {
    e?.preventDefault();
    setLoading(true);
    try {
      const clean = Object.fromEntries(Object.entries(filters).filter(([, v]) => v !== undefined && v !== "" && v !== false));
      setResult(await api<SearchResponse>("/search", { method: "POST", json: { query, mode, filters: clean, limit: 30 } }));
    } catch (err) {
      toast.error((err as Error).message);
    } finally {
      setLoading(false);
    }
  }

  const f = (k: keyof SearchFilters) => ({
    value: (filters[k] as string | undefined) ?? "",
    onChange: (e: React.ChangeEvent<HTMLInputElement>) => setFilters({ ...filters, [k]: e.target.value || undefined }),
  });

  return (
    <>
      <PageHeader title="Search" description="Find previously processed documents by invoice fields, full text or meaning — e.g. “late shipping charges from logistics vendors”." />

      <form onSubmit={run} className="space-y-3">
        <div className="flex flex-col gap-2 sm:flex-row">
          <div className="relative flex-1">
            <SearchIcon className="absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input className="h-10 pl-9" placeholder="Invoice number, supplier, product, or a natural-language question…" value={query} onChange={(e) => setQuery(e.target.value)} autoFocus />
          </div>
          <div className="flex gap-2">
            <div className="flex rounded-lg border p-0.5">
              {MODES.map((m) => (
                <button
                  key={m.value}
                  type="button"
                  title={m.hint}
                  onClick={() => setMode(m.value)}
                  className={cn("rounded-md px-3 text-sm transition-colors", mode === m.value ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground")}
                >
                  {m.value === "semantic" ? <Sparkles className="mr-1 inline size-3.5" /> : null}
                  {m.label}
                </button>
              ))}
            </div>
            <Button type="button" variant="outline" className="h-10" onClick={() => setShowFilters((s) => !s)}>
              <SlidersHorizontal className="size-4" /> Filters{activeFilters ? ` (${activeFilters})` : ""}
            </Button>
            <Button type="submit" className="h-10" disabled={loading}>
              {loading ? <Loader2 className="size-4 animate-spin" /> : <SearchIcon className="size-4" />} Search
            </Button>
          </div>
        </div>

        {showFilters ? (
          <Card className="py-4">
            <CardContent className="grid gap-3 px-4 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1"><Label className="text-xs">Supplier contains</Label><Input {...f("supplier")} /></div>
              <div className="space-y-1"><Label className="text-xs">Customer contains</Label><Input {...f("customer")} /></div>
              <div className="space-y-1"><Label className="text-xs">Invoice number</Label><Input {...f("invoice_number")} /></div>
              <div className="space-y-1"><Label className="text-xs">Currency</Label><Input maxLength={3} placeholder="USD" {...f("currency")} /></div>
              <div className="space-y-1"><Label className="text-xs">Date from</Label><Input type="date" {...f("date_from")} /></div>
              <div className="space-y-1"><Label className="text-xs">Date to</Label><Input type="date" {...f("date_to")} /></div>
              <div className="space-y-1"><Label className="text-xs">Min total</Label><Input inputMode="decimal" {...f("min_total")} /></div>
              <div className="space-y-1"><Label className="text-xs">Max total</Label><Input inputMode="decimal" {...f("max_total")} /></div>
              <div className="space-y-1">
                <Label className="text-xs">File type</Label>
                <Select value={filters.file_type ?? "any"} onValueChange={(v) => setFilters({ ...filters, file_type: v === "any" ? undefined : (v as SearchFilters["file_type"]) })}>
                  <SelectTrigger className="w-full"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="any">Any</SelectItem>
                    {["pdf", "image", "xlsx", "xls", "csv"].map((t) => <SelectItem key={t} value={t}>{t.toUpperCase()}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              <label className="flex items-center gap-2 self-end pb-2 text-sm">
                <Checkbox checked={!!filters.needs_review} onCheckedChange={(c) => setFilters({ ...filters, needs_review: c ? true : undefined })} />
                Only needs review
              </label>
              <div className="flex items-end lg:col-span-2 lg:justify-end">
                <Button type="button" variant="ghost" size="sm" onClick={() => setFilters({})}><X className="size-3.5" /> Clear filters</Button>
              </div>
            </CardContent>
          </Card>
        ) : null}
      </form>

      <div className="mt-6">
        {result ? (
          <>
            <div className="mb-3 text-sm text-muted-foreground">
              {result.hits.length} result{result.hits.length === 1 ? "" : "s"} · {result.mode} search · {result.took_ms} ms
              {!result.semantic_available && mode !== "keyword" ? " · semantic search unavailable (no embeddings configured), used keyword" : ""}
            </div>
            <div className="space-y-2">
              {result.hits.map((h, idx) => (
                <Link key={`${h.document_id}-${h.invoice_id}-${idx}`} href={`/documents/${h.document_id}${h.invoice_id ? `?invoice=${h.invoice_id}` : ""}`} className="block">
                  <Card className="gap-2 py-3 transition-colors hover:border-primary/40 hover:bg-muted/30">
                    <div className="flex flex-wrap items-center gap-2 px-4">
                      <FileTypeIcon type={h.file_type} />
                      <span className="font-medium">{h.invoice_number ? `Invoice ${h.invoice_number}` : h.filename}</span>
                      {h.supplier_name ? <span className="text-sm text-muted-foreground">· {h.supplier_name}</span> : null}
                      <span className="ml-auto flex items-center gap-2">
                        {h.match.map((m) => <span key={m} className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">{m.replace("_", " ")}</span>)}
                        <StatusBadge status={h.status} />
                      </span>
                    </div>
                    <div className="flex flex-wrap gap-x-4 gap-y-1 px-4 text-xs text-muted-foreground">
                      <span>{h.filename}{h.page_number ? ` · p.${h.page_number}` : ""}</span>
                      {h.customer_name ? <span>Customer: {h.customer_name}</span> : null}
                      {h.invoice_date ? <span>{formatDate(h.invoice_date)}</span> : null}
                      {h.total ? <span className="font-medium text-foreground">{formatMoney(h.total, h.currency)}</span> : null}
                    </div>
                    {h.snippet ? <p className="line-clamp-2 px-4 text-sm text-muted-foreground"><Snippet text={h.snippet} /></p> : null}
                  </Card>
                </Link>
              ))}
              {result.hits.length === 0 ? <p className="py-10 text-center text-sm text-muted-foreground">No matching documents. Try another phrasing or switch to semantic search.</p> : null}
            </div>
          </>
        ) : (
          <p className="py-10 text-center text-sm text-muted-foreground">Enter a query, apply filters, or both — an empty query with filters lists all matching invoices.</p>
        )}
      </div>
    </>
  );
}
