"use client";

import { CheckCircle2, ChevronLeft, ChevronRight } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import useSWR from "swr";

import { PageHeader } from "@/components/app-shell";
import { InvoiceStatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { qs } from "@/lib/api";
import { formatDate, formatMoney } from "@/lib/format";
import type { InvoiceListItem, Paged } from "@/lib/types";

const PAGE_SIZE = 25;

export default function ReviewPage() {
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const { data, isLoading } = useSWR<Paged<InvoiceListItem>>(
    `/invoices${qs({ needs_review: true, q, page, page_size: PAGE_SIZE })}`,
    { refreshInterval: 10000, keepPreviousData: true },
  );
  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;

  return (
    <>
      <PageHeader
        title="Review queue"
        description="Invoices flagged by validation (missing fields, arithmetic mismatches, duplicates, low confidence or unverifiable values). Records with errors are listed first."
      />
      <div className="mb-4">
        <Input className="w-72" placeholder="Search number, supplier, customer, file…" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
      </div>
      <Card className="py-0">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="pl-4">Invoice</TableHead>
              <TableHead>Supplier</TableHead>
              <TableHead>Date</TableHead>
              <TableHead className="text-right">Total</TableHead>
              <TableHead>Issues</TableHead>
              <TableHead className="pr-4">Source document</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {isLoading && !data
              ? Array.from({ length: 5 }).map((_, i) => <TableRow key={i}><TableCell colSpan={6} className="px-4"><Skeleton className="h-6" /></TableCell></TableRow>)
              : data?.items.map((i) => (
                  <TableRow key={i.id}>
                    <TableCell className="pl-4">
                      <Link href={`/documents/${i.document_id}?invoice=${i.id}`} className="font-medium hover:underline">
                        {i.invoice_number ?? "(no number)"}
                      </Link>
                      <div className="mt-0.5"><InvoiceStatusBadge status={i.status} /></div>
                    </TableCell>
                    <TableCell className="max-w-56 truncate">{i.supplier_name ?? <span className="text-muted-foreground">—</span>}</TableCell>
                    <TableCell className="whitespace-nowrap">{formatDate(i.invoice_date)}</TableCell>
                    <TableCell className="text-right whitespace-nowrap tabular-nums">{formatMoney(i.total, i.currency)}</TableCell>
                    <TableCell>
                      <div className="flex gap-1.5 text-xs">
                        {i.error_count ? <span className="rounded-full bg-red-500/10 px-2 py-0.5 font-medium text-red-600 dark:text-red-400">{i.error_count} error{i.error_count > 1 ? "s" : ""}</span> : null}
                        {i.issue_count - i.error_count > 0 ? <span className="rounded-full bg-amber-500/10 px-2 py-0.5 font-medium text-amber-700 dark:text-amber-400">{i.issue_count - i.error_count} other</span> : null}
                      </div>
                    </TableCell>
                    <TableCell className="max-w-56 truncate pr-4 text-muted-foreground">{i.document_filename}</TableCell>
                  </TableRow>
                ))}
            {data && data.items.length === 0 ? (
              <TableRow>
                <TableCell colSpan={6} className="py-12 text-center">
                  <CheckCircle2 className="mx-auto mb-2 size-8 text-emerald-500" />
                  <div className="font-medium">All caught up</div>
                  <div className="text-sm text-muted-foreground">No invoices currently need manual review.</div>
                </TableCell>
              </TableRow>
            ) : null}
          </TableBody>
        </Table>
      </Card>
      {data && data.total > PAGE_SIZE ? (
        <div className="mt-4 flex items-center justify-end gap-2 text-sm">
          <span className="text-muted-foreground">Page {page} of {pages} · {data.total} invoices</span>
          <Button variant="outline" size="icon-sm" disabled={page <= 1} onClick={() => setPage(page - 1)} aria-label="Previous"><ChevronLeft className="size-4" /></Button>
          <Button variant="outline" size="icon-sm" disabled={page >= pages} onClick={() => setPage(page + 1)} aria-label="Next"><ChevronRight className="size-4" /></Button>
        </div>
      ) : null}
    </>
  );
}
