"use client";

import React, { useCallback, useMemo, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  Clock,
  Cpu,
  Files,
  KeyRound,
  LogOut,
  Search,
  Shield,
  Users,
} from "lucide-react";
import { useAuth } from "@/components/AdminProviders";
import { ThemeToggle } from "@/components/ui/theme-toggle";
import { canAccessAdminPath } from "@/lib/permissions";
import { cn, getInitials } from "@/lib/utils";

const ADMIN_NAV = [
  { href: "/", label: "Overview", icon: Activity, exact: true },
  { href: "/users", label: "Users & Quotas", icon: Users, exact: false },
  { href: "/content", label: "Content", icon: Files, exact: false },
  { href: "/jobs", label: "Jobs", icon: Clock, exact: false },
  { href: "/ai", label: "AI & Plans", icon: Cpu, exact: false },
  { href: "/rag", label: "RAG Playground", icon: Search, exact: false },
  { href: "/security", label: "Security", icon: Shield, exact: false },
  { href: "/system", label: "RAG Engine & Audit", icon: Cpu, exact: false },
  { href: "/account", label: "Account & 2FA", icon: KeyRound, exact: false },
];

export function AdminShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { user, logout } = useAuth();
  const [signingOut, setSigningOut] = useState(false);

  const visibleNav = useMemo(
    () => ADMIN_NAV.filter((item) => canAccessAdminPath(user?.role, item.href)),
    [user?.role],
  );

  const handleSignOut = useCallback(async () => {
    if (signingOut) return;
    setSigningOut(true);
    try {
      await logout();
      router.replace("/login");
    } finally {
      setSigningOut(false);
    }
  }, [logout, router, signingOut]);

  return (
    <div className="flex min-h-screen bg-[var(--bg-canvas)] text-[var(--text-primary)]">
      <aside className="hidden w-64 shrink-0 flex-col border-r border-[var(--separator)] bg-[var(--bg-surface)]/80 p-4 backdrop-blur-xl md:flex">
        <div className="mb-6 flex items-center gap-2.5 px-2 pt-1">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[var(--accent)] text-white shadow-sm">
            <Shield className="h-4.5 w-4.5" />
          </div>
          <div className="min-w-0">
            <p className="truncate text-[14px] font-semibold tracking-[-0.02em]">Admin Console</p>
            <p className="truncate text-[11px] font-medium text-[var(--text-tertiary)]">Isolated Staff Origin</p>
          </div>
        </div>

        <nav className="flex-1 space-y-1">
          {visibleNav.map((item) => {
            const Icon = item.icon;
            const active = item.exact
              ? pathname === item.href
              : pathname === item.href || pathname.startsWith(`${item.href}/`);
            return (
              <Link
                key={item.href}
                href={item.href}
                className={cn(
                  "flex items-center gap-2.5 rounded-xl px-3 py-2 text-[13.5px] font-medium transition",
                  active
                    ? "bg-[var(--accent-soft)] text-[var(--accent)]"
                    : "text-[var(--text-secondary)] hover:bg-[var(--bg-secondary)] hover:text-[var(--text-primary)]",
                )}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span>{item.label}</span>
              </Link>
            );
          })}
        </nav>

        <div className="mt-4 space-y-2 border-t border-[var(--separator)] pt-4">
          <div className="flex items-center gap-2.5 px-2">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-[var(--accent-soft)] text-[11px] font-semibold text-[var(--accent)]">
              {getInitials(user?.full_name || user?.email || "S")}
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-[12.5px] font-semibold">{user?.full_name || user?.email}</p>
              <p className="truncate text-[11px] uppercase tracking-[0.06em] text-[var(--text-tertiary)]">
                {user?.role || "staff"}
              </p>
            </div>
          </div>
          <div className="flex items-center justify-between gap-2 px-1">
            <ThemeToggle />
            <button
              type="button"
              disabled={signingOut}
              onClick={() => void handleSignOut()}
              className="flex items-center gap-1.5 rounded-xl border border-[var(--separator)] px-3 py-1.5 text-[12px] font-medium text-[var(--text-secondary)] transition hover:bg-[var(--bg-secondary)] hover:text-[var(--danger)] disabled:opacity-50"
            >
              <LogOut className="h-3.5 w-3.5" />
              {signingOut ? "Signing out…" : "Sign out"}
            </button>
          </div>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex items-center justify-between border-b border-[var(--separator)] bg-[var(--bg-surface)]/85 px-4 py-3 backdrop-blur-xl md:hidden">
          <div className="flex items-center gap-2">
            <Shield className="h-4.5 w-4.5 text-[var(--accent)]" />
            <span className="text-[14px] font-semibold">Admin Console</span>
          </div>
          <div className="flex items-center gap-2">
            <ThemeToggle />
            <button
              type="button"
              disabled={signingOut}
              onClick={() => void handleSignOut()}
              className="rounded-lg p-1.5 text-[var(--text-secondary)] disabled:opacity-50"
              aria-label="Sign out"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </header>
        <div className="flex gap-1.5 overflow-x-auto border-b border-[var(--separator)] px-3 py-2 md:hidden">
          {visibleNav.map((item) => {
            const active = item.exact ? pathname === item.href : pathname === item.href || pathname.startsWith(`${item.href}/`);
            return (
              <Link
                key={item.href}
                href={item.href}
                className={cn(
                  "shrink-0 rounded-full px-3 py-1 text-[12px] font-medium",
                  active ? "bg-[var(--accent-soft)] text-[var(--accent)]" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]",
                )}
              >
                {item.label}
              </Link>
            );
          })}
        </div>
        <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 sm:px-6">{children}</main>
      </div>
    </div>
  );
}
