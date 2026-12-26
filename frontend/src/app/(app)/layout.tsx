import { AppShell } from "@/components/app-shell";
import { AuthGate } from "@/components/auth";

export default function AppLayout({ children }: LayoutProps<"/">) {
  return (
    <AuthGate>
      <AppShell>{children}</AppShell>
    </AuthGate>
  );
}
