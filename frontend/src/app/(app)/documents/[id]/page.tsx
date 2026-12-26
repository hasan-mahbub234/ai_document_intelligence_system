import { Suspense } from "react";

import { Skeleton } from "@/components/ui/skeleton";

import { DocumentView } from "./document-view";

export default function DocumentPage() {
  return (
    <Suspense fallback={<Skeleton className="h-96" />}>
      <DocumentView />
    </Suspense>
  );
}
