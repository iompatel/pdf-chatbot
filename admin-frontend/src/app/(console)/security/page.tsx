"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { RefreshCw } from "lucide-react";
import { useAuth, useToast } from "@/components/AdminProviders";
import { apiFetch } from "@/lib/admin-api";
import { canRevokeAdminSessions } from "@/lib/permissions";
import { listAdminAuditLogs, listAdminSessions } from "@/lib/admin-backend";
import { cn, formatRelativeTime } from "@/lib/utils";

export default function AdminSecurityPage() {
  const router = useRouter();
  const { toast } = useToast();
  const { user, logout } = useAuth();
  const canRevoke = canRevokeAdminSessions(user?.role);
  const [logs, setLogs] = useState<Array<Record<string, unknown>>>([]);
  const [sessions, setSessions] = useState<Array<Record<string, unknown>>>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [logsError, setLogsError] = useState<string | null>(null);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const reqIdRef = useRef(0);
  const didMountRef = useRef(false);

  const load = useCallback(async (fresh = false) => {
    const reqId = ++reqIdRef.current;
    if (fresh) setRefreshing(true);
    const opts = fresh ? { fresh: true } : undefined;
    const [aRes, sRes] = await Promise.allSettled([
      listAdminAuditLogs(search, opts),
      listAdminSessions(search, opts),
    ]);
    if (reqId !== reqIdRef.current) return;
    let firstErr: string | null = null;
    if (aRes.status === "fulfilled") {
      setLogs(aRes.value.items || []);
      setLogsError(null);
    } else {
      const msg = (aRes.reason as Error)?.message || "Failed to load audit logs.";
      setLogsError(msg);
      firstErr = firstErr || msg;
    }
    if (sRes.status === "fulfilled") {
      setSessions(sRes.value.items || []);
      setSessionsError(null);
    } else {
      const msg = (sRes.reason as Error)?.message || "Failed to load sessions.";
      setSessionsError(msg);
      firstErr = firstErr || msg;
    }
    if (firstErr) toast(firstErr, "error");
    setLoading(false);
    setRefreshing(false);
  }, [search, toast]);

  useEffect(() => {
    if (!didMountRef.current) {
      didMountRef.current = true;
      void load(false);
      return;
    }
    const t = setTimeout(() => void load(false), 250);
    return () => clearTimeout(t);
  }, [load]);

  useEffect(() => {
    return () => {
      reqIdRef.current += 1;
    };
  }, []);

  const handleRevoke = async (sessionId: string, email: string) => {
    if (revokingId) return;
    if (!window.confirm(`Revoke active session for ${email || "this user"}?`)) return;
    setRevokingId(sessionId);
    try {
      const res = await apiFetch<{ signed_out?: boolean }>(
        `/api/v1/admin/sessions/${encodeURIComponent(sessionId)}`,
        { method: "DELETE" },
      );
      if (res?.signed_out) {
        toast("You revoked your current session.", "info");
        await logout();
        router.replace("/login");
        return;
      }
      await load(true);
      toast("Session revoked", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setRevokingId(null);
    }
  };

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">Security &amp; Audit</h1>
          <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">Audit log and active session management.</p>
        </div>
        <button
          type="button"
          disabled={loading || refreshing}
          onClick={() => void load(true)}
          className="ios-btn-secondary inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} />
          Refresh
        </button>
      </div>
      <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search email, action, session..." className="ios-input w-full max-w-sm px-3.5 py-2 text-[13.5px]" />
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <section className="ios-card overflow-hidden">
          <p className="border-b border-[var(--separator)] px-4 py-3 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">Active Sessions ({sessions.length})</p>
          <div className="divide-y divide-[var(--separator)] max-h-[60vh] overflow-y-auto">
            {sessionsError ? (
              <div className="px-4 py-6 text-center space-y-2">
                <p className="text-[12.5px] font-semibold text-[var(--danger)]">{sessionsError}</p>
                <button
                  type="button"
                  disabled={refreshing}
                  onClick={() => void load(true)}
                  className="ios-btn-secondary rounded-full px-3.5 py-1 text-[12px] font-semibold disabled:opacity-50"
                >
                  Retry
                </button>
              </div>
            ) : loading && sessions.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">Loading sessions…</p>
            ) : sessions.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">No active sessions found.</p>
            ) : sessions.map((s) => {
              const sid = String(s.id);
              const email = String(s.user_email || "");
              return (
              <div key={sid} className="flex items-center gap-3 px-4 py-3 text-[12.5px]">
                <div className="min-w-0 flex-1">
                  <p className="truncate font-semibold">{email}</p>
                  <p className="truncate text-[11px] text-[var(--text-tertiary)]">{String(s.device_label || "")} · {String(s.ip_address || "")}</p>
                </div>
                {canRevoke ? (
                  <button disabled={revokingId !== null} onClick={() => void handleRevoke(sid, email)} className="text-[11.5px] font-semibold text-[var(--danger)] disabled:opacity-40">
                    Revoke
                  </button>
                ) : (
                  <span className="text-[11px] text-[var(--text-tertiary)]">View only</span>
                )}
              </div>
              );
            })}
          </div>
        </section>
        <section className="ios-card overflow-hidden">
          <p className="border-b border-[var(--separator)] px-4 py-3 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">Audit Logs ({logs.length})</p>
          <div className="divide-y divide-[var(--separator)] max-h-[60vh] overflow-y-auto">
            {logsError ? (
              <div className="px-4 py-6 text-center space-y-2">
                <p className="text-[12.5px] font-semibold text-[var(--danger)]">{logsError}</p>
                <button
                  type="button"
                  disabled={refreshing}
                  onClick={() => void load(true)}
                  className="ios-btn-secondary rounded-full px-3.5 py-1 text-[12px] font-semibold disabled:opacity-50"
                >
                  Retry
                </button>
              </div>
            ) : loading && logs.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">Loading audit logs…</p>
            ) : logs.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">No audit log entries found.</p>
            ) : logs.map((log) => (
              <div key={String(log.id)} className="px-4 py-2.5 text-[12px]">
                <p className="font-semibold">{String(log.action || "")}</p>
                <p className="text-[11px] text-[var(--text-tertiary)]">{String(log.actor_email || "system")} · {formatRelativeTime(String(log.created_at || ""))}</p>
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}
