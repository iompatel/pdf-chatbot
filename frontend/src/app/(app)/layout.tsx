"use client";

import React, { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/components/providers";
import { AppShell } from "@/components/layout/AppShell";
import { RealtimeProvider } from "@/components/RealtimeProvider";
import { ScrollRestoration } from "@/components/ScrollRestoration";
import Loader from "@/components/kokonutui/loader";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (!loading && !user) {
      router.replace("/login");
    }
  }, [user, loading, router]);

  if (loading || !user) {
    return (
      <div className="apple-canvas flex min-h-screen items-center justify-center">
        <Loader
          size="md"
          title="Opening your workspace"
          subtitle="Loading your library"
        />
      </div>
    );
  }

  return (
    <RealtimeProvider>
      <ScrollRestoration />
      <AppShell>{children}</AppShell>
    </RealtimeProvider>
  );
}
