"use client";

import React, { useEffect } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Loader2, ShieldAlert } from "lucide-react";
import { useAuth } from "@/components/AdminProviders";
import { AdminShell } from "@/components/AdminShell";
import { canAccessAdminPath } from "@/lib/permissions";

export default function ConsoleLayout({ children }: { children: React.ReactNode }) {
  const { user, loading } = useAuth();
  const pathname = usePathname();
  const router = useRouter();

  useEffect(() => {
    if (!loading && !user) router.replace("/login");
  }, [loading, user, router]);

  if (loading || !user) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)] text-[var(--text-secondary)]">
        <Loader2 className="h-6 w-6 animate-spin text-[var(--accent)]" />
      </div>
    );
  }

  if (!canAccessAdminPath(user.role || "user", pathname)) {
    return (
      <AdminShell>
        <div className="mx-auto max-w-md space-y-3 px-4 py-20 text-center">
          <ShieldAlert className="mx-auto h-10 w-10 text-[var(--warning)]" />
          <h1 className="text-[22px] font-semibold tracking-[-0.03em]">Higher role required</h1>
          <p className="text-[13.5px] text-[var(--text-secondary)]">
            Your staff role ({user.role}) does not have permission for this section.
          </p>
          <Link href="/" className="ios-btn-primary inline-block rounded-full px-5 py-2 text-[13.5px]">
            Back to Overview
          </Link>
        </div>
      </AdminShell>
    );
  }

  return <AdminShell>{children}</AdminShell>;
}
