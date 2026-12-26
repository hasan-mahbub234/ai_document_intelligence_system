"use client";

import { History, Loader2, Plus, Save, ShieldCheck, Trash2, Undo2 } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import useSWR from "swr";

import { ConfidenceDot, InvoiceStatusBadge, SeverityBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { ApiError, api } from "@/lib/api";
import { FIELD_LABELS, formatDate, formatMoney, humanize } from "@/lib/format";
import type { Correction, Invoice, Issue, LineItem } from "@/lib/types";
import { cn } from "@/lib/utils";

type FormState = {
  invoice_number: string;
  invoice_date: string;
  supplier_name: string;
  customer_name: string;
  due_date: string;
  payment_terms: string;
  subtotal: string;
  tax: string;
  discount: string;
  shipping: string;
  other_charges: string;
  total: string;
  currency: string;
  document_kind: string;
  line_items: LineItem[];
};

function toForm(inv: Invoice): FormState {
  return {
    invoice_number: inv.invoice_number ?? "",
    invoice_date: inv.invoice_date ?? "",
    supplier_name: inv.supplier_name ?? "",
    customer_name: inv.customer_name ?? "",
    due_date: inv.due_date ?? "",
    payment_terms: inv.payment_terms ?? "",
    subtotal: inv.subtotal ?? "",
    tax: inv.tax ?? "",
    discount: inv.discount ?? "",
    shipping: inv.shipping ?? "",
    other_charges: inv.other_charges ?? "",
    total: inv.total ?? "",
    currency: inv.currency ?? "",
    document_kind: inv.document_kind ?? "invoice",
    line_items: inv.line_items.map((li) => ({ ...li })),
  };
}

const TEXT_FIELDS = ["invoice_number", "invoice_date", "due_date", "payment_terms", "supplier_name", "customer_name"] as const;
const MONEY_FIELDS = ["subtotal", "tax", "discount", "shipping", "other_charges", "total"] as const;

function sameItems(a: LineItem[], b: LineItem[]) {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function InvoiceEditor({ invoice, onChanged }: { invoice: Invoice; onChanged: () => void }) {
  const [form, setForm] = useState<FormState>(() => toForm(invoice));
  const [comment, setComment] = useState("");
  const [saving, setSaving] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const { data: history, mutate: refreshHistory } = useSWR<Correction[]>(
    showHistory ? `/invoices/${invoice.id}/corrections` : null,
  );

  // reset the form when the server copy changes (after save / approve / reprocess)
  const [syncedAt, setSyncedAt] = useState(invoice.updated_at);
  if (invoice.updated_at !== syncedAt) {
    setSyncedAt(invoice.updated_at);
    setForm(toForm(invoice));
  }

  const original = useMemo(() => toForm(invoice), [invoice]);
  const changed = useMemo(() => {
    const out: Record<string, unknown> = {};
    for (const k of [...TEXT_FIELDS, ...MONEY_FIELDS, "currency", "document_kind"] as const) {
      if (form[k] !== original[k]) out[k] = form[k] === "" ? null : k === "currency" ? form[k].toUpperCase() : form[k];
    }
    if (!sameItems(form.line_items, original.line_items)) out.line_items = form.line_items;
    return out;
  }, [form, original]);
  const dirty = Object.keys(changed).length > 0;

  const issuesByField = useMemo(() => {
    const m: Record<string, Issue[]> = {};
    for (const i of invoice.issues) (m[i.field ?? "_"] ??= []).push(i);
    return m;
  }, [invoice.issues]);

  // 409: someone else saved (or the document was re-processed) since this form was loaded
  function conflict(e: unknown) {
    if (!(e instanceof ApiError) || e.status !== 409) return false;
    toast.warning("This invoice changed since you opened it", {
      description: "The latest version has been loaded. Re-apply your edits if they are still needed.",
    });
    onChanged();
    return true;
  }

  async function save() {
    setSaving(true);
    try {
      await api(`/invoices/${invoice.id}`, {
        method: "PATCH",
        json: { ...changed, comment: comment || undefined, expected_version: invoice.version },
      });
      toast.success("Corrections saved", { description: "Validation re-ran with the corrected values." });
      setComment("");
      onChanged();
      refreshHistory();
    } catch (e) {
      if (conflict(e)) return;
      toast.error("Could not save", { description: (e as Error).message });
    } finally {
      setSaving(false);
    }
  }

  async function approve() {
    setSaving(true);
    try {
      await api(`/invoices/${invoice.id}/approve`, { method: "POST", json: { expected_version: invoice.version } });
      toast.success("Invoice approved");
      onChanged();
    } catch (e) {
      if (conflict(e)) return;
      toast.error((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const fieldBox = (field: string, children: React.ReactNode, wide = false) => {
    const fieldIssues = issuesByField[field] ?? [];
    const uncertain = invoice.uncertain_fields.includes(field);
    const worst = fieldIssues.find((i) => i.severity === "error") ?? fieldIssues.find((i) => i.severity === "warning");
    return (
      <div className={cn("space-y-1.5", wide && "sm:col-span-2")}>
        <div className="flex items-center justify-between gap-2">
          <Label htmlFor={`f-${field}`} className="text-xs text-muted-foreground">
            {FIELD_LABELS[field] ?? humanize(field)}
            {uncertain ? <span className="ml-1 text-amber-600 dark:text-amber-400">(uncertain)</span> : null}
          </Label>
          <ConfidenceDot value={invoice.field_confidence[field]} />
        </div>
        <div
          className={cn(
            "rounded-lg",
            worst?.severity === "error" && "ring-2 ring-red-500/40",
            worst?.severity === "warning" && "ring-2 ring-amber-500/40",
          )}
        >
          {children}
        </div>
        {fieldIssues.filter((i) => i.severity !== "info").map((i) => (
          <p key={i.id} className={cn("text-xs", i.severity === "error" ? "text-red-600 dark:text-red-400" : "text-amber-700 dark:text-amber-400")}>
            {i.message}
          </p>
        ))}
      </div>
    );
  };

  const setItem = (idx: number, key: keyof LineItem, value: string) => {
    setForm((f) => {
      const items = f.line_items.map((li, i) => {
        if (i !== idx) return li;
        if (key === "description") return { ...li, description: value || null };
        const n = value === "" ? null : Number(value);
        return { ...li, [key]: n === null || Number.isNaN(n) ? null : n };
      });
      return { ...f, line_items: items };
    });
  };

  const itemsSum = form.line_items.reduce((s, li) => s + (li.amount ?? 0), 0);
  const generalIssues = (issuesByField["_"] ?? []).concat(
    Object.entries(issuesByField).filter(([k]) => k !== "_" && !(k in form)).flatMap(([, v]) => v),
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-2">
        <InvoiceStatusBadge status={invoice.status} />
        <span className="text-xs text-muted-foreground">
          {invoice.source_ref ? `Source: ${invoice.source_ref} · ` : ""}
          Extracted by {invoice.extraction_method === "llm" ? invoice.model_name ?? "LLM" : invoice.extraction_method}
          {invoice.is_corrected ? " · manually corrected" : ""}
          {invoice.reviewed_at ? ` · approved ${formatDate(invoice.reviewed_at, true)}` : ""}
        </span>
        <div className="flex-1" />
        <Button variant="ghost" size="sm" onClick={() => setShowHistory((s) => !s)}>
          <History className="size-3.5" /> {showHistory ? "Hide" : "Show"} correction history
        </Button>
      </div>

      {generalIssues.length ? (
        <ul className="space-y-1.5">
          {generalIssues.map((i) => (
            <li key={i.id} className="flex items-start gap-2 text-sm">
              <SeverityBadge severity={i.severity} />
              <span>{i.message}</span>
            </li>
          ))}
        </ul>
      ) : null}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {fieldBox("invoice_number", <Input id="f-invoice_number" value={form.invoice_number} onChange={(e) => setForm({ ...form, invoice_number: e.target.value })} placeholder="Not found" />)}
        {fieldBox("invoice_date", <Input id="f-invoice_date" type="date" value={form.invoice_date} onChange={(e) => setForm({ ...form, invoice_date: e.target.value })} />)}
        {fieldBox("currency", <Input id="f-currency" value={form.currency} maxLength={3} onChange={(e) => setForm({ ...form, currency: e.target.value.toUpperCase() })} placeholder="e.g. USD" />)}
        {fieldBox(
          "document_kind",
          <Select value={form.document_kind} onValueChange={(v) => setForm({ ...form, document_kind: v })}>
            <SelectTrigger id="f-document_kind" className="w-full"><SelectValue /></SelectTrigger>
            <SelectContent>
              {["invoice", "receipt", "credit_note", "proforma", "other"].map((k) => (
                <SelectItem key={k} value={k}>{humanize(k)}</SelectItem>
              ))}
            </SelectContent>
          </Select>,
        )}
        {fieldBox("supplier_name", <Input id="f-supplier_name" value={form.supplier_name} onChange={(e) => setForm({ ...form, supplier_name: e.target.value })} placeholder="Not found" />, true)}
        {fieldBox("customer_name", <Input id="f-customer_name" value={form.customer_name} onChange={(e) => setForm({ ...form, customer_name: e.target.value })} placeholder="Not found" />, true)}
        {fieldBox("due_date", <Input id="f-due_date" type="date" value={form.due_date} onChange={(e) => setForm({ ...form, due_date: e.target.value })} />)}
        {fieldBox("payment_terms", <Input id="f-payment_terms" value={form.payment_terms} maxLength={255} onChange={(e) => setForm({ ...form, payment_terms: e.target.value })} placeholder="e.g. Net 30" />)}
        {MONEY_FIELDS.map((f) => (
          <div key={f}>
            {fieldBox(f, <Input id={`f-${f}`} inputMode="decimal" className="text-right tabular-nums" value={form[f]} onChange={(e) => setForm({ ...form, [f]: e.target.value })} placeholder="—" />)}
          </div>
        ))}
        <div className="flex flex-col justify-end rounded-lg border border-dashed p-3 text-xs text-muted-foreground">
          <div>Line items sum: <span className="font-medium text-foreground tabular-nums">{formatMoney(itemsSum, form.currency || null)}</span></div>
          <div title="subtotal + tax + shipping + other charges − discount">
            Expected total:{" "}
            <span className="font-medium text-foreground tabular-nums">
              {formatMoney(
                [form.subtotal, form.tax, form.shipping, form.other_charges].reduce((s, v) => s + (Number(v) || 0), 0) -
                  Math.abs(Number(form.discount) || 0),
                form.currency || null,
              )}
            </span>
          </div>
        </div>
      </div>

      <div>
        <div className="mb-2 flex items-center justify-between">
          <div className="flex items-center gap-2 text-sm font-medium">
            Line items <ConfidenceDot value={invoice.field_confidence.line_items} />
          </div>
          <Button variant="outline" size="xs" onClick={() => setForm({ ...form, line_items: [...form.line_items, { description: null, quantity: null, unit_price: null, amount: null }] })}>
            <Plus className="size-3" /> Add line
          </Button>
        </div>
        {(issuesByField.line_items ?? []).filter((i) => i.severity !== "info").map((i) => (
          <p key={i.id} className={cn("mb-1 text-xs", i.severity === "error" ? "text-red-600 dark:text-red-400" : "text-amber-700 dark:text-amber-400")}>{i.message}</p>
        ))}
        <div className="overflow-hidden rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow className="bg-muted/40">
                <TableHead className="w-10 text-center">#</TableHead>
                <TableHead>Description</TableHead>
                <TableHead className="w-24 text-right">Qty</TableHead>
                <TableHead className="w-32 text-right">Unit price</TableHead>
                <TableHead className="w-32 text-right">Amount</TableHead>
                <TableHead className="w-10" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {form.line_items.length === 0 ? (
                <TableRow><TableCell colSpan={6} className="py-6 text-center text-sm text-muted-foreground">No line items extracted.</TableCell></TableRow>
              ) : (
                form.line_items.map((li, idx) => {
                  const lineIssue = invoice.issues.find((i) => i.code === "LINE_ITEM_MATH" && (i.details as { line?: number }).line === idx + 1);
                  return (
                    <TableRow key={idx} className={cn(lineIssue && "bg-red-500/5")}>
                      <TableCell className="text-center text-xs text-muted-foreground">{idx + 1}</TableCell>
                      <TableCell className="py-1"><Input className="h-7" value={li.description ?? ""} onChange={(e) => setItem(idx, "description", e.target.value)} /></TableCell>
                      <TableCell className="py-1"><Input className="h-7 text-right tabular-nums" inputMode="decimal" value={li.quantity ?? ""} onChange={(e) => setItem(idx, "quantity", e.target.value)} /></TableCell>
                      <TableCell className="py-1"><Input className="h-7 text-right tabular-nums" inputMode="decimal" value={li.unit_price ?? ""} onChange={(e) => setItem(idx, "unit_price", e.target.value)} /></TableCell>
                      <TableCell className="py-1"><Input className={cn("h-7 text-right tabular-nums", lineIssue && "border-red-500/60")} inputMode="decimal" value={li.amount ?? ""} onChange={(e) => setItem(idx, "amount", e.target.value)} title={lineIssue?.message} /></TableCell>
                      <TableCell className="py-1">
                        <Button variant="ghost" size="icon-xs" aria-label="Remove line" onClick={() => setForm({ ...form, line_items: form.line_items.filter((_, i) => i !== idx) })}>
                          <Trash2 className="size-3" />
                        </Button>
                      </TableCell>
                    </TableRow>
                  );
                })
              )}
            </TableBody>
          </Table>
        </div>
      </div>

      <div className="flex flex-col gap-3 rounded-xl border bg-muted/30 p-4 sm:flex-row sm:items-end">
        <div className="flex-1 space-y-1.5">
          <Label htmlFor="comment" className="text-xs text-muted-foreground">Correction note (optional, stored in the audit trail)</Label>
          <Textarea id="comment" rows={1} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="e.g. Verified against the original paper invoice" className="min-h-9" />
        </div>
        <div className="flex gap-2">
          <Button variant="ghost" disabled={!dirty || saving} onClick={() => setForm(original)}>
            <Undo2 className="size-4" /> Reset
          </Button>
          <Button variant="outline" disabled={!dirty || saving} onClick={save}>
            {saving ? <Loader2 className="size-4 animate-spin" /> : <Save className="size-4" />} Save corrections
          </Button>
          <Button disabled={dirty || saving || invoice.status === "approved"} onClick={approve} title={dirty ? "Save your corrections first" : undefined}>
            <ShieldCheck className="size-4" /> {invoice.status === "approved" ? "Approved" : "Approve"}
          </Button>
        </div>
      </div>

      {showHistory ? (
        <div className="rounded-xl border p-4">
          <div className="mb-2 text-sm font-medium">Correction history</div>
          {!history ? (
            <p className="text-sm text-muted-foreground">Loading…</p>
          ) : history.length === 0 ? (
            <p className="text-sm text-muted-foreground">No manual corrections yet.</p>
          ) : (
            <ul className="space-y-2 text-sm">
              {history.map((c) => (
                <li key={c.id} className="flex flex-wrap items-baseline gap-x-2">
                  <span className="text-xs text-muted-foreground">{formatDate(c.created_at, true)}</span>
                  <span className="font-medium">{FIELD_LABELS[c.field] ?? c.field}</span>
                  <span className="text-muted-foreground line-through">{c.field === "line_items" ? `${(c.old_value as unknown[] | null)?.length ?? 0} lines` : String(c.old_value ?? "∅")}</span>
                  <span>→ {c.field === "line_items" ? `${(c.new_value as unknown[] | null)?.length ?? 0} lines` : String(c.new_value ?? "∅")}</span>
                  {c.comment ? <span className="text-xs text-muted-foreground italic">“{c.comment}”</span> : null}
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
    </div>
  );
}
