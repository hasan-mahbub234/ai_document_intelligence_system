"use client";

import { ChevronLeft, ChevronRight, RefreshCw, RotateCcw, Upload } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import useSWR from "swr";

import { PageHeader } from "@/components/app-shell";
import { FileTypeIcon, StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, qs } from "@/lib/api";
import { formatBytes, formatDate, formatDuration, humanize } from "@/lib/format";
import type { DocumentItem, Paged } from "@/lib/types";

const PAGE_SIZE = 20;

export default function DocumentsPage() {
  const [status, setStatus] = useState("all");
  const [type, setType] = useState("all");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const key = `/documents${qs({ status: status === "all" ? undefined : status, file_type: type === "all" ? undefined : type, q, page, page_size: PAGE_SIZE })}`;
  const { data, isLoading, mutate } = useSWR<Paged<DocumentItem>>(key, {
    refreshInterval: (d) => (d?.items.some((x) => x.status === "queued" || x.status === "processing") ? 2000 : 15000),
    keepPreviousData: true,
  });
  const [busy, setBusy] = useState(false);
  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;

  async function reprocessFailed() {
    setBusy(true);
    try {
      const res = await api<DocumentItem[]>("/documents/reprocess-failed", { method: "POST" });
      toast.success(res.length ? `Re-queued ${res.length} failed document(s)` : "No failed documents");
      mutate();
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Documents"
        description="Every uploaded file with its processing status. Rows refresh automatically while jobs are running."
        actions={
          <>
            <Button variant="outline" size="sm" onClick={reprocessFailed} disabled={busy}>
              <RotateCcw className="size-3.5" /> Reprocess failed
            </Button>
            <Button size="sm" asChild>
              <Link href="/upload">
                <Upload className="size-3.5" /> Upload
              </Link>
            </Button>
          </>
        }
      />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Input
          placeholder="Filter by filename…"
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setPage(1);
          }}
          className="w-64"
        />
        <Select value={status} onValueChange={(v) => { setStatus(v); setPage(1); }}>
          <SelectTrigger className="w-40"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All statuses</SelectItem>
            {["queued", "processing", "completed", "needs_review", "failed"].map((s) => (
              <SelectItem key={s} value={s}>{humanize(s)}</SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={type} onValueChange={(v) => { setType(v); setPage(1); }}>
          <SelectTrigger className="w-36"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All types</SelectItem>
            {["pdf", "image", "xlsx", "xls", "csv"].map((s) => (
              <SelectItem key={s} value={s}>{s.toUpperCase()}</SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Button variant="ghost" size="icon-sm" onClick={() => mutate()} aria-label="Refresh">
          <RefreshCw className="size-3.5" />
        </Button>
      </div>

      <Card className="py-0">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="pl-4">File</TableHead>
              <TableHead>Status</TableHead>
              <TableHead className="text-right">Pages</TableHead>
              <TableHead className="text-right">Invoices</TableHead>
              <TableHead className="text-right">Time</TableHead>
              <TableHead className="pr-4">Uploaded</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {isLoading && !data
              ? Array.from({ length: 6 }).map((_, i) => (
                  <TableRow key={i}><TableCell colSpan={6} className="px-4"><Skeleton className="h-6" /></TableCell></TableRow>
                ))
              : data?.items.map((d) => (
                  <TableRow key={d.id} className="cursor-pointer">
                    <TableCell className="max-w-0 pl-4">
                      <Link href={`/documents/${d.id}`} className="flex items-center gap-2.5">
                        <FileTypeIcon type={d.file_type} />
                        <span className="min-w-0">
                          <span className="block truncate font-medium hover:underline">{d.original_filename}</span>
                          <span className="block text-xs text-muted-foreground">{d.file_type.toUpperCase()} · {formatBytes(d.size_bytes)}</span>
                        </span>
                      </Link>
                    </TableCell>
                    <TableCell className="w-56">
                      <div className="flex flex-col gap-1">
                        <StatusBadge status={d.status} className="w-fit" />
                        {d.status === "processing" || d.status === "queued" ? (
                          <div className="flex items-center gap-2">
                            <Progress value={d.progress} className="h-1 w-28" />
                            <span className="text-[11px] text-muted-foreground">{d.stage ? humanize(d.stage) : ""} {d.progress}%</span>
                          </div>
                        ) : d.status === "failed" && d.error_message ? (
                          <span className="max-w-52 truncate text-[11px] text-red-600 dark:text-red-400" title={d.error_message}>{d.error_message}</span>
                        ) : null}
                      </div>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{d.page_count ?? "—"}</TableCell>
                    <TableCell className="text-right tabular-nums">{d.invoice_count}</TableCell>
                    <TableCell className="text-right tabular-nums">{formatDuration(d.processing_ms)}</TableCell>
                    <TableCell className="pr-4 whitespace-nowrap text-muted-foreground">{formatDate(d.created_at, true)}</TableCell>
                  </TableRow>
                ))}
            {data && data.items.length === 0 ? (
              <TableRow>
                <TableCell colSpan={6} className="py-10 text-center text-muted-foreground">No documents match these filters.</TableCell>
              </TableRow>
            ) : null}
          </TableBody>
        </Table>
      </Card>

      {data && data.total > PAGE_SIZE ? (
        <div className="mt-4 flex items-center justify-end gap-2 text-sm">
          <span className="text-muted-foreground">Page {page} of {pages} · {data.total} documents</span>
          <Button variant="outline" size="icon-sm" disabled={page <= 1} onClick={() => setPage((p) => p - 1)} aria-label="Previous page">
            <ChevronLeft className="size-4" />
          </Button>
          <Button variant="outline" size="icon-sm" disabled={page >= pages} onClick={() => setPage((p) => p + 1)} aria-label="Next page">
            <ChevronRight className="size-4" />
          </Button>
        </div>
      ) : null}
    </>
  );
}
