"use client";

import { CloudUpload, ExternalLink, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { PageHeader } from "@/components/app-shell";
import { FileTypeIcon, StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { api, uploadFile } from "@/lib/api";
import { formatBytes, humanize } from "@/lib/format";
import type { DocumentStatus, FileType } from "@/lib/types";
import { cn } from "@/lib/utils";

const ACCEPT = ".pdf,.png,.jpg,.jpeg,.tif,.tiff,.xlsx,.xls,.csv";
const EXT_TYPE: Record<string, FileType> = {
  pdf: "pdf", png: "image", jpg: "image", jpeg: "image", tif: "image", tiff: "image", xlsx: "xlsx", xls: "xls", csv: "csv",
};
const PARALLEL_UPLOADS = 3;

interface Item {
  key: string;
  file: File;
  type: FileType | null;
  phase: "waiting" | "uploading" | "rejected" | "processing" | "done";
  uploadPct: number;
  docId?: string;
  status?: DocumentStatus;
  stage?: string | null;
  progress?: number;
  error?: string;
  invoices?: number;
  abort?: () => void;
}

interface StatusOut {
  status: DocumentStatus;
  stage: string | null;
  progress: number;
  error_message: string | null;
  invoice_count: number;
}

export default function UploadPage() {
  const [items, setItems] = useState<Item[]>([]);
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const active = useRef(0);

  const patch = useCallback((key: string, p: Partial<Item>) => {
    setItems((prev) => prev.map((it) => (it.key === key ? { ...it, ...p } : it)));
  }, []);

  const addFiles = useCallback((files: FileList | File[]) => {
    const list = Array.from(files).map((file) => {
      const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
      const type = EXT_TYPE[ext] ?? null;
      return {
        key: `${file.name}-${file.size}-${crypto.randomUUID()}`,
        file,
        type,
        phase: type ? "waiting" : "rejected",
        uploadPct: 0,
        error: type ? undefined : `Unsupported file type .${ext || "?"}`,
      } as Item;
    });
    setItems((prev) => [...list, ...prev]);
  }, []);

  // upload queue: at most PARALLEL_UPLOADS concurrent uploads
  useEffect(() => {
    const waiting = items.filter((i) => i.phase === "waiting");
    for (const it of waiting) {
      if (active.current >= PARALLEL_UPLOADS) break;
      active.current += 1;
      const { promise, abort } = uploadFile(it.file, (pct) => patch(it.key, { uploadPct: pct }));
      patch(it.key, { phase: "uploading", abort });
      promise
        .then((res) => {
          if (res.accepted.length) {
            patch(it.key, { phase: "processing", docId: res.accepted[0].id, uploadPct: 100, status: "queued", progress: 0 });
          } else {
            patch(it.key, { phase: "rejected", error: res.rejected[0]?.reason ?? "Rejected" });
          }
        })
        .catch((err: Error) => patch(it.key, { phase: "rejected", error: err.message }))
        .finally(() => {
          active.current -= 1;
          setItems((prev) => [...prev]); // nudge the queue
        });
    }
  }, [items, patch]);

  // poll processing status for documents still in the pipeline
  const processingIds = items.filter((i) => i.phase === "processing" && i.docId).map((i) => `${i.key}|${i.docId}`).join(",");
  useEffect(() => {
    if (!processingIds) return;
    // adaptive polling: 1.5 s while progress moves, backing off to 10 s when nothing changes
    // (long OCR stages), paused while the tab is hidden
    let delay = 1500;
    let timer: ReturnType<typeof setTimeout>;
    let stopped = false;
    const last = new Map<string, string>();
    const tick = async () => {
      if (stopped) return;
      if (document.visibilityState === "hidden") {
        timer = setTimeout(tick, 5000);
        return;
      }
      let moved = false;
      await Promise.all(processingIds.split(",").map(async (pair) => {
        const [key, id] = pair.split("|");
        try {
          const s = await api<StatusOut>(`/documents/${id}/status`);
          const finished = ["completed", "needs_review", "failed"].includes(s.status);
          const sig = `${s.status}|${s.stage}|${s.progress}`;
          if (last.get(key) !== sig) moved = true;
          last.set(key, sig);
          patch(key, {
            status: s.status, stage: s.stage, progress: s.progress, invoices: s.invoice_count,
            error: s.error_message ?? undefined, phase: finished ? "done" : "processing",
          });
          if (finished && s.status === "failed") toast.error("Processing failed", { description: s.error_message ?? undefined });
        } catch {
          /* transient — retry on next tick */
        }
      }));
      delay = moved ? 1500 : Math.min(10000, Math.round(delay * 1.5));
      if (!stopped) timer = setTimeout(tick, delay);
    };
    timer = setTimeout(tick, delay);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [processingIds, patch]);

  const counts = {
    total: items.length,
    done: items.filter((i) => i.phase === "done").length,
    inflight: items.filter((i) => ["waiting", "uploading", "processing"].includes(i.phase)).length,
  };

  return (
    <>
      <PageHeader
        title="Upload documents"
        description="Drop invoices, receipts, scanned PDFs, images or spreadsheets. Files are validated, queued and processed in the background."
        actions={
          items.length ? (
            <Button variant="outline" size="sm" onClick={() => setItems((p) => p.filter((i) => ["waiting", "uploading", "processing"].includes(i.phase)))}>
              <Trash2 className="size-3.5" /> Clear finished
            </Button>
          ) : null
        }
      />

      <div
        role="button"
        tabIndex={0}
        onClick={() => inputRef.current?.click()}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
        }}
        className={cn(
          "flex cursor-pointer flex-col items-center justify-center gap-3 rounded-xl border-2 border-dashed px-6 py-12 text-center transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
          dragging ? "border-primary bg-primary/5" : "border-border hover:border-primary/50 hover:bg-muted/40",
        )}
      >
        <span className="flex size-12 items-center justify-center rounded-full bg-primary/10 text-primary">
          <CloudUpload className="size-6" />
        </span>
        <div>
          <div className="font-medium">Drag &amp; drop files here, or click to browse</div>
          <div className="mt-1 text-sm text-muted-foreground">PDF, JPG, PNG, TIFF, XLSX, XLS, CSV · up to 100 MB each · multiple files supported</div>
        </div>
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={ACCEPT}
          className="hidden"
          onChange={(e) => {
            if (e.target.files?.length) addFiles(e.target.files);
            e.target.value = "";
          }}
        />
      </div>

      {items.length ? (
        <Card className="mt-6 py-0">
          <div className="flex items-center justify-between border-b px-4 py-3 text-sm">
            <span className="font-medium">
              {counts.total} file{counts.total === 1 ? "" : "s"}
            </span>
            <span className="text-muted-foreground">
              {counts.inflight ? `${counts.inflight} in progress · ` : ""}
              {counts.done} finished
            </span>
          </div>
          <CardContent className="divide-y px-0">
            {items.map((it) => (
              <div key={it.key} className="flex items-center gap-3 px-4 py-3">
                {it.type ? <FileTypeIcon type={it.type} className="size-5" /> : <X className="size-5 text-red-500" />}
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2">
                    <span className="truncate text-sm font-medium">{it.file.name}</span>
                    <span className="shrink-0 text-xs text-muted-foreground">{formatBytes(it.file.size)}</span>
                  </div>
                  {it.phase === "uploading" || it.phase === "waiting" ? (
                    <div className="mt-1.5 flex items-center gap-2">
                      <Progress value={it.uploadPct} className="h-1.5" />
                      <span className="w-20 text-right text-xs text-muted-foreground tabular-nums">
                        {it.phase === "waiting" ? "waiting" : `upload ${it.uploadPct}%`}
                      </span>
                    </div>
                  ) : it.phase === "processing" ? (
                    <div className="mt-1.5 flex items-center gap-2">
                      <Progress value={it.progress ?? 0} className="h-1.5" />
                      <span className="w-20 text-right text-xs text-muted-foreground tabular-nums">
                        {it.stage && it.stage !== "queued" ? humanize(it.stage) : "queued"} {it.progress ?? 0}%
                      </span>
                    </div>
                  ) : it.error ? (
                    <div className="mt-0.5 truncate text-xs text-red-600 dark:text-red-400" title={it.error}>
                      {it.error}
                    </div>
                  ) : it.phase === "done" ? (
                    <div className="mt-0.5 text-xs text-muted-foreground">
                      {it.invoices} invoice record{it.invoices === 1 ? "" : "s"} extracted
                    </div>
                  ) : null}
                </div>
                {it.status ? <StatusBadge status={it.status} /> : it.phase === "rejected" ? (
                  <span className="text-xs font-medium text-red-600 dark:text-red-400">Rejected</span>
                ) : null}
                {it.docId ? (
                  <Button variant="ghost" size="icon-sm" asChild aria-label="Open document">
                    <Link href={`/documents/${it.docId}`}>
                      <ExternalLink className="size-3.5" />
                    </Link>
                  </Button>
                ) : it.phase === "uploading" ? (
                  <Button variant="ghost" size="icon-sm" onClick={() => it.abort?.()} aria-label="Cancel upload">
                    <X className="size-3.5" />
                  </Button>
                ) : null}
              </div>
            ))}
          </CardContent>
        </Card>
      ) : null}
    </>
  );
}
