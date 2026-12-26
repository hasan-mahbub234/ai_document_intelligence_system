"use client";

import { AlertTriangle, ArrowRight, CheckCircle2, FileStack, Gauge, Receipt, Upload } from "lucide-react";
import Link from "next/link";
import useSWR from "swr";

import { PageHeader } from "@/components/app-shell";
import { FileTypeIcon, StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { formatDuration, formatMoney, humanize, timeAgo } from "@/lib/format";
import type { DocumentItem, DocumentStatus, Paged, Stats } from "@/lib/types";

const STATUS_ORDER: DocumentStatus[] = ["completed", "needs_review", "processing", "queued", "failed"];
const STATUS_COLOR: Record<DocumentStatus, string> = {
  completed: "bg-emerald-500",
  needs_review: "bg-amber-500",
  processing: "bg-sky-500",
  queued: "bg-slate-400",
  failed: "bg-red-500",
};

function Stat({ icon: Icon, label, value, hint, tone }: {
  icon: React.ElementType; label: string; value: React.ReactNode; hint?: string; tone: string;
}) {
  return (
    <Card className="py-4">
      <CardContent className="flex items-start gap-3 px-4">
        <span className={`flex size-9 shrink-0 items-center justify-center rounded-lg ${tone}`}>
          <Icon className="size-4.5" />
        </span>
        <div className="min-w-0">
          <div className="text-xs text-muted-foreground">{label}</div>
          <div className="text-2xl font-semibold tabular-nums">{value}</div>
          {hint ? <div className="truncate text-xs text-muted-foreground">{hint}</div> : null}
        </div>
      </CardContent>
    </Card>
  );
}

export default function DashboardPage() {
  // poll fast only while something is in the pipeline; idle dashboards refresh every 30 s
  const { data: recent } = useSWR<Paged<DocumentItem>>("/documents?page_size=8", {
    refreshInterval: (d) => (d?.items.some((x) => x.status === "queued" || x.status === "processing") ? 3000 : 30000),
  });
  const busy = recent?.items.some((x) => x.status === "queued" || x.status === "processing") ?? false;
  const { data: stats } = useSWR<Stats>("/documents/stats", { refreshInterval: busy ? 5000 : 30000 });

  const total = stats?.documents_total ?? 0;
  const done = (stats?.by_status.completed ?? 0) + (stats?.by_status.needs_review ?? 0);
  const failed = stats?.by_status.failed ?? 0;
  const successRate = done + failed > 0 ? Math.round((done / (done + failed)) * 100) : null;

  return (
    <>
      <PageHeader
        title="Dashboard"
        description="Overview of processed documents, extraction results and items awaiting review."
        actions={
          <Button asChild>
            <Link href="/upload">
              <Upload className="size-4" /> Upload documents
            </Link>
          </Button>
        }
      />

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {stats ? (
          <>
            <Stat icon={FileStack} label="Documents" value={total} hint={successRate !== null ? `${successRate}% processed successfully` : "No documents yet"} tone="bg-primary/10 text-primary" />
            <Stat icon={Receipt} label="Invoices extracted" value={stats.invoices_total} hint={`${stats.invoices_approved} approved by reviewers`} tone="bg-emerald-500/10 text-emerald-600 dark:text-emerald-400" />
            <Stat icon={AlertTriangle} label="Needs review" value={stats.invoices_needing_review} hint="Invoices with validation issues" tone="bg-amber-500/10 text-amber-600 dark:text-amber-400" />
            <Stat icon={Gauge} label="Avg. processing time" value={formatDuration(stats.avg_processing_ms)} hint="Per document, end to end" tone="bg-sky-500/10 text-sky-600 dark:text-sky-400" />
          </>
        ) : (
          Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} className="h-24 rounded-xl" />)
        )}
      </div>

      <div className="mt-6 grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader className="flex flex-row items-center justify-between">
            <div>
              <CardTitle>Recent documents</CardTitle>
              <CardDescription>Live processing status</CardDescription>
            </div>
            <Button variant="ghost" size="sm" asChild>
              <Link href="/documents">
                View all <ArrowRight className="size-3.5" />
              </Link>
            </Button>
          </CardHeader>
          <CardContent className="px-2">
            {!recent ? (
              <div className="space-y-2 px-2">{Array.from({ length: 5 }).map((_, i) => <Skeleton key={i} className="h-10" />)}</div>
            ) : recent.items.length === 0 ? (
              <EmptyState />
            ) : (
              <ul className="divide-y">
                {recent.items.map((d) => (
                  <li key={d.id}>
                    <Link href={`/documents/${d.id}`} className="flex items-center gap-3 rounded-lg px-2 py-2.5 hover:bg-muted/60">
                      <FileTypeIcon type={d.file_type} />
                      <div className="min-w-0 flex-1">
                        <div className="truncate text-sm font-medium">{d.original_filename}</div>
                        <div className="text-xs text-muted-foreground">
                          {timeAgo(d.created_at)} · {d.invoice_count} invoice{d.invoice_count === 1 ? "" : "s"}
                          {d.page_count ? ` · ${d.page_count} page${d.page_count === 1 ? "" : "s"}` : ""}
                        </div>
                      </div>
                      {d.status === "processing" || d.status === "queued" ? (
                        <span className="text-xs text-muted-foreground tabular-nums">{d.progress}%</span>
                      ) : null}
                      <StatusBadge status={d.status} />
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle>Processing status</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              {total > 0 ? (
                <>
                  <div className="flex h-2.5 overflow-hidden rounded-full bg-muted">
                    {STATUS_ORDER.map((s) =>
                      stats?.by_status[s] ? (
                        <div key={s} className={STATUS_COLOR[s]} style={{ width: `${(stats.by_status[s] / total) * 100}%` }} />
                      ) : null,
                    )}
                  </div>
                  <ul className="space-y-1.5 text-sm">
                    {STATUS_ORDER.map((s) => (
                      <li key={s} className="flex items-center gap-2">
                        <span className={`size-2 rounded-full ${STATUS_COLOR[s]}`} />
                        <span className="flex-1 text-muted-foreground">{humanize(s)}</span>
                        <span className="font-medium tabular-nums">{stats?.by_status[s] ?? 0}</span>
                      </li>
                    ))}
                  </ul>
                </>
              ) : (
                <p className="text-sm text-muted-foreground">Nothing processed yet.</p>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Invoice value by currency</CardTitle>
            </CardHeader>
            <CardContent>
              {stats && Object.keys(stats.total_amount_by_currency).length ? (
                <ul className="space-y-1.5 text-sm">
                  {Object.entries(stats.total_amount_by_currency)
                    .sort((a, b) => b[1] - a[1])
                    .map(([cur, amt]) => (
                      <li key={cur} className="flex justify-between gap-2">
                        <span className="text-muted-foreground">{cur}</span>
                        <span className="font-medium tabular-nums">{formatMoney(amt, cur === "UNKNOWN" ? null : cur)}</span>
                      </li>
                    ))}
                </ul>
              ) : (
                <p className="text-sm text-muted-foreground">No totals yet.</p>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Open validation issues</CardTitle>
            </CardHeader>
            <CardContent>
              {stats && Object.keys(stats.open_issues_by_code).length ? (
                <ul className="space-y-1.5 text-sm">
                  {Object.entries(stats.open_issues_by_code)
                    .sort((a, b) => b[1] - a[1])
                    .slice(0, 8)
                    .map(([code, n]) => (
                      <li key={code} className="flex justify-between gap-2">
                        <span className="truncate text-muted-foreground">{humanize(code)}</span>
                        <span className="font-medium tabular-nums">{n}</span>
                      </li>
                    ))}
                </ul>
              ) : (
                <p className="flex items-center gap-2 text-sm text-muted-foreground">
                  <CheckCircle2 className="size-4 text-emerald-500" /> No open issues
                </p>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </>
  );
}

function EmptyState() {
  return (
    <div className="flex flex-col items-center gap-3 py-10 text-center">
      <span className="flex size-12 items-center justify-center rounded-full bg-primary/10 text-primary">
        <Upload className="size-5" />
      </span>
      <div>
        <div className="font-medium">No documents yet</div>
        <p className="text-sm text-muted-foreground">Upload invoices, receipts or spreadsheets to get started.</p>
      </div>
      <Button asChild size="sm">
        <Link href="/upload">Upload documents</Link>
      </Button>
    </div>
  );
}
