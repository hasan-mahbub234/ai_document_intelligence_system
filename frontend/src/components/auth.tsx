"use client";

import { useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect } from "react";
import useSWR from "swr";

import { api } from "@/lib/api";
import type { User } from "@/lib/types";

interface AuthCtx {
  user: User | undefined;
  loading: boolean;
  logout: () => Promise<void>;
}

const Ctx = createContext<AuthCtx>({ user: undefined, loading: true, logout: async () => {} });

export function useAuth() {
  return useContext(Ctx);
}

/** Guards the app routes: loads /auth/me and redirects to /login when the session is missing. */
export function AuthGate({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const { data, error, isLoading, mutate } = useSWR<User>("/auth/me", { revalidateOnFocus: false });

  useEffect(() => {
    if (error) router.replace("/login");
  }, [error, router]);

  useEffect(() => {
    const onUnauthorized = () => {
      mutate(undefined, { revalidate: false });
      router.replace("/login");
    };
    window.addEventListener("docintel:unauthorized", onUnauthorized);
    return () => window.removeEventListener("docintel:unauthorized", onUnauthorized);
  }, [mutate, router]);

  const logout = useCallback(async () => {
    await api("/auth/logout", { method: "POST" }).catch(() => undefined);
    await mutate(undefined, { revalidate: false });
    router.replace("/login");
  }, [mutate, router]);

  // Always render children (Next.js instant-navigation validation requires every segment to render);
  // pages show their own skeletons, and any 401 from their requests redirects to /login.
  return <Ctx.Provider value={{ user: data, loading: isLoading, logout }}>{children}</Ctx.Provider>;
}
