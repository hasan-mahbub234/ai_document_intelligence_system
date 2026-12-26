import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  FileImage,
  FileSpreadsheet,
  FileText,
  Info,
  Loader2,
  ShieldCheck,
  XCircle,
} from "lucide-react";

import { cn } from "@/lib/utils";
import type { DocumentStatus, FileType, InvoiceStatus, Severity } from "@/lib/types";

const pill = "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs font-medium whitespace-nowrap";

const STATUS: Record<DocumentStatus, { label: string; cls: string; icon: React.ElementType }> = {
  queued: { label: "Queued", cls: "border-slate-300 bg-slate-100 text-slate-700 dark:border-slate-700 dark:bg-slate-800/60 dark:text-slate-300", icon: Clock },
  processing: { label: "Processing", cls: "border-sky-300 bg-sky-50 text-sky-700 dark:border-sky-800 dark:bg-sky-950/60 dark:text-sky-300", icon: Loader2 },
  completed: { label: "Completed", cls: "border-emerald-300 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300", icon: CheckCircle2 },
  needs_review: { label: "Needs review", cls: "border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-800 dark:bg-amber-950/60 dark:text-amber-300", icon: AlertTriangle },
  failed: { label: "Failed", cls: "border-red-300 bg-red-50 text-red-700 dark:border-red-900 dark:bg-red-950/60 dark:text-red-300", icon: XCircle },
};

export function StatusBadge({ status, className }: { status: DocumentStatus; className?: string }) {
  const s = STATUS[status];
  const Icon = s.icon;
  return (
    <span className={cn(pill, s.cls, className)}>
      <Icon className={cn("size-3", status === "processing" && "animate-spin")} />
      {s.label}
    </span>
  );
}

const INV: Record<InvoiceStatus, { label: string; cls: string; icon: React.ElementType }> = {
  extracted: { label: "Valid", cls: STATUS.completed.cls, icon: CheckCircle2 },
  needs_review: { label: "Needs review", cls: STATUS.needs_review.cls, icon: AlertTriangle },
  approved: { label: "Approved", cls: "border-indigo-300 bg-indigo-50 text-indigo-700 dark:border-indigo-800 dark:bg-indigo-950/60 dark:text-indigo-300", icon: ShieldCheck },
};

export function InvoiceStatusBadge({ status }: { status: InvoiceStatus }) {
  const s = INV[status];
  const Icon = s.icon;
  return (
    <span className={cn(pill, s.cls)}>
      <Icon className="size-3" />
      {s.label}
    </span>
  );
}

const SEV: Record<Severity, { cls: string; icon: React.ElementType }> = {
  error: { cls: STATUS.failed.cls, icon: XCircle },
  warning: { cls: STATUS.needs_review.cls, icon: AlertTriangle },
  info: { cls: "border-slate-300 bg-slate-50 text-slate-600 dark:border-slate-700 dark:bg-slate-800/50 dark:text-slate-300", icon: Info },
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  const s = SEV[severity];
  const Icon = s.icon;
  return (
    <span className={cn(pill, s.cls, "capitalize")}>
      <Icon className="size-3" />
      {severity}
    </span>
  );
}

export function FileTypeIcon({ type, className }: { type: FileType; className?: string }) {
  const Icon = type === "image" ? FileImage : type === "pdf" ? FileText : FileSpreadsheet;
  const color =
    type === "pdf" ? "text-red-500" : type === "image" ? "text-violet-500" : "text-emerald-600 dark:text-emerald-400";
  return <Icon className={cn("size-4 shrink-0", color, className)} />;
}

export function ConfidenceDot({ value }: { value: number | null | undefined }) {
  if (value === null || value === undefined) return null;
  const pct = Math.round(value * 100);
  const cls = value >= 0.9 ? "bg-emerald-500" : value >= 0.7 ? "bg-amber-500" : "bg-red-500";
  return (
    <span className="inline-flex items-center gap-1 text-[11px] text-muted-foreground tabular-nums" title={`Model confidence ${pct}%`}>
      <span className={cn("size-1.5 rounded-full", cls)} />
      {pct}%
    </span>
  );
}
