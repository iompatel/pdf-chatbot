"use client";

import React, { memo, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { RefreshCw, ShieldAlert } from "lucide-react";
import { useAuth, useToast } from "@/components/AdminProviders";
import { getAdminOverview } from "@/lib/admin-backend";
import { canAccessAdminPath } from "@/lib/permissions";
import type { AdminOverview } from "@/lib/types";
import { cn } from "@/lib/utils";

const DualLineTrendChart = memo(function DualLineTrendChart({
  data,
}: {
  data: { day: string; queries: number; quizzes: number }[];
}) {
  if (data.length === 0) {
    return (
      <div className="flex h-[190px] items-center justify-center text-[12.5px] text-[var(--text-tertiary)]">
        No activity in the last 7 days.
      </div>
    );
  }
  const w = 520;
  const h = 190;
  const padL = 36;
  const padR = 14;
  const padT = 16;
  const padB = 28;
  const maxVal = Math.max(10, ...data.flatMap((d) => [d.queries, d.quizzes]));
  const stepX = (w - padL - padR) / Math.max(1, data.length - 1);
  const y = (v: number) => h - padB - ((v / maxVal) * (h - padT - padB));
  const x = (i: number) => padL + i * stepX;

  const qPts = data.map((d, i) => `${x(i)},${y(d.queries)}`).join(" ");
  const zPts = data.map((d, i) => `${x(i)},${y(d.quizzes)}`).join(" ");

  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="w-full h-auto overflow-visible">
      {[0, 0.25, 0.5, 0.75, 1].map((t) => {
        const yy = y(maxVal * t);
        return (
          <g key={t}>
            <line x1={padL} y1={yy} x2={w - padR} y2={yy} stroke="var(--separator)" strokeWidth="1" />
            <text x={padL - 8} y={yy + 4} textAnchor="end" fontSize="10" fill="var(--text-tertiary)">
              {Math.round(maxVal * t)}
            </text>
          </g>
        );
      })}
      <polyline fill="none" stroke="var(--accent)" strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round" points={qPts} />
      <polyline fill="none" stroke="var(--text-tertiary)" strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round" points={zPts} />
      {data.map((d, i) => (
        <g key={d.day}>
          <circle cx={x(i)} cy={y(d.queries)} r="3.5" fill="var(--accent)" />
          <circle cx={x(i)} cy={y(d.quizzes)} r="3.5" fill="var(--text-tertiary)" />
          <text x={x(i)} y={h - 6} textAnchor="middle" fontSize="10.5" fill="var(--text-tertiary)">
            {d.day}
          </text>
        </g>
      ))}
    </svg>
  );
});

export default function AdminOverviewPage() {
  const { user } = useAuth();
  const { toast } = useToast();
  const userId = user?.id;
  const userRole = user?.role;
  const isStaff = userRole === "admin" || userRole === "super_admin" || userRole === "moderator";
  const [data, setData] = useState<AdminOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const reqIdRef = useRef(0);

  const loadOverview = useCallback(
    async (fresh = false) => {
      if (!isStaff) {
        setLoading(false);
        return;
      }
      const reqId = ++reqIdRef.current;
      if (fresh) setRefreshing(true);
      else setLoading(true);
      setError(null);
      try {
        const res = await getAdminOverview({ fresh });
        if (reqId === reqIdRef.current) setData(res);
      } catch (err) {
        if (reqId !== reqIdRef.current) return;
        const msg = (err as Error).message || "Failed to load admin overview";
        setError(msg);
        toast(msg, "error");
      } finally {
        if (reqId === reqIdRef.current) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    },
    [isStaff, toast],
  );

  useEffect(() => {
    void loadOverview(false);
    return () => {
      reqIdRef.current += 1;
    };
  }, [userId, userRole, loadOverview]);

  if (!loading && !isStaff) {
    return (
      <div className="mx-auto max-w-md px-4 py-20 text-center space-y-3">
        <ShieldAlert className="mx-auto h-10 w-10 text-[var(--warning)]" />
        <h1 className="text-[22px] font-bold">Admin access required</h1>
        <p className="text-[13.5px] text-[var(--text-secondary)]">Sign in with an administrator account to open the Admin Console.</p>
        <Link href="/" className="ios-btn-primary inline-block rounded-full px-5 py-2 text-[13.5px]">Back to Home</Link>
      </div>
    );
  }

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">
            Admin Console
          </h1>
          <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
            {error
              ? "Unable to load live system status."
              : !data
                ? "Loading system overview…"
                : data.kpis.uptime_pct === "Healthy" && data.queue.failed === 0
                  ? "Updated just now, all systems normal."
                  : data.kpis.uptime_pct !== "Healthy"
                    ? "System degraded — check storage, API, and ingestion queue."
                    : `${data.queue.failed} failed ingestion job${data.queue.failed === 1 ? "" : "s"} require attention.`}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={loading || refreshing}
            onClick={() => void loadOverview(true)}
            className="ios-btn-secondary inline-flex items-center gap-1.5 rounded-full px-3.5 py-2 text-[13px] font-semibold disabled:opacity-50"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} />
            Refresh
          </button>
          <Link href="/users" className="ios-btn-secondary rounded-full px-4 py-2 text-[13px] font-semibold">
            Users &amp; Quotas
          </Link>
          <Link href="/content" className="ios-btn-secondary rounded-full px-4 py-2 text-[13px] font-semibold">
            Content
          </Link>
          <Link href="/jobs" className="ios-btn-secondary rounded-full px-4 py-2 text-[13px] font-semibold">
            Jobs
          </Link>
          <Link href="/security" className="ios-btn-secondary rounded-full px-4 py-2 text-[13px] font-semibold">
            Security
          </Link>
          {canAccessAdminPath(user?.role, "/ai") ? (
            <Link href="/ai" className="ios-btn-secondary rounded-full px-4 py-2 text-[13px] font-semibold">
              AI &amp; Plans
            </Link>
          ) : null}
          {canAccessAdminPath(user?.role, "/system") ? (
            <Link href="/system" className="ios-btn-primary rounded-full px-4 py-2 text-[13px]">
              RAG Engine &amp; Logs
            </Link>
          ) : null}
        </div>
      </div>

      {loading ? (
        <div className="grid grid-cols-1 min-[380px]:grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
          {[1, 2, 3, 4].map((i) => <div key={i} className="ios-card h-28 animate-pulse" />)}
        </div>
      ) : error || !data ? (
        <div className="ios-card p-6 text-center space-y-3">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{error || "Overview unavailable."}</p>
          <button
            type="button"
            disabled={loading || refreshing}
            onClick={() => void loadOverview(true)}
            className="ios-btn-secondary rounded-full px-4 py-1.5 text-[13px] font-semibold disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      ) : (
        <>
          <div className="grid grid-cols-1 min-[380px]:grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
            <div className="ios-card p-4 sm:p-5">
              <p className="text-[12px] font-medium text-[var(--text-secondary)]">Total Users</p>
              <p className="mt-2 text-[26px] sm:text-[32px] font-bold tracking-tight tabular-nums leading-none">{data.kpis.total_users}</p>
              <p className="mt-2.5 text-[12px] font-semibold text-[var(--success)]">Isolated</p>
            </div>
            <div className="ios-card p-4 sm:p-5">
              <p className="text-[12px] font-medium text-[var(--text-secondary)]">Indexed PDFs</p>
              <p className="mt-2 text-[26px] sm:text-[32px] font-bold tracking-tight tabular-nums leading-none">{data.kpis.total_docs}</p>
              <p className="mt-2.5 text-[12px] text-[var(--text-tertiary)]">Indexed</p>
            </div>
            <div className="ios-card p-4 sm:p-5">
              <p className="text-[12px] font-medium text-[var(--text-secondary)]">System health</p>
              <p className={cn("mt-2 text-[26px] sm:text-[32px] font-bold tracking-tight tabular-nums leading-none", data.kpis.uptime_pct !== "Healthy" && "text-[var(--warning)]")}>{data.kpis.uptime_pct}</p>
              <p className={cn("mt-2.5 text-[12px] font-semibold", data.kpis.uptime_pct === "Healthy" ? "text-[var(--success)]" : "text-[var(--warning)]")}>API, database and storage</p>
            </div>
            <div className="ios-card p-4 sm:p-5">
              <p className="text-[12px] font-medium text-[var(--text-secondary)]">Avg response latency</p>
              <p className="mt-2 text-[26px] sm:text-[32px] font-bold tracking-tight tabular-nums leading-none">{data.kpis.avg_ttft_s}s</p>
              <p className="mt-2.5 text-[12px] text-[var(--text-tertiary)]">End-to-end chat response time</p>
            </div>
          </div>

          {/* Trend Chart + Live Ingestion Queue */}
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
            <div className="lg:col-span-7 ios-card p-5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-[16px] font-bold tracking-tight">Daily RAG queries and quiz completions</h2>
                <div className="flex items-center gap-4 text-[12px] text-[var(--text-secondary)]">
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2.5 w-2.5 rounded-full bg-[var(--accent)]" /> RAG queries
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2.5 w-2.5 rounded-full bg-[var(--text-tertiary)]" /> Quiz completions
                  </span>
                </div>
              </div>
              <DualLineTrendChart data={data.trend} />
            </div>

            <div className="lg:col-span-5 ios-card p-5 flex flex-col justify-between space-y-4">
              <div className="space-y-4">
                <div className="flex items-center justify-between">
                  <h2 className="text-[16px] font-bold tracking-tight">Live Ingestion Queue</h2>
                  <span className={cn(
                    "rounded-full px-2.5 py-0.5 text-[11.5px] font-semibold",
                    data.queue.failed === 0 ? "bg-[var(--success-soft)] text-[var(--success)]" : "bg-[var(--warning-soft)] text-[var(--warning)]",
                  )}>
                    {data.queue.health}
                  </span>
                </div>

                <div className="grid grid-cols-1 min-[360px]:grid-cols-3 gap-2">
                  <div>
                    <p className="text-[26px] font-bold tabular-nums leading-none">{data.queue.active}</p>
                    <p className="mt-1 text-[11.5px] text-[var(--text-tertiary)]">Active</p>
                  </div>
                  <div>
                    <p className="text-[26px] font-bold text-[var(--success)] tabular-nums leading-none">{data.queue.failed}</p>
                    <p className="mt-1 text-[11.5px] text-[var(--text-tertiary)]">Failed</p>
                  </div>
                  <div>
                    <p className="text-[26px] font-bold tabular-nums leading-none">{data.queue.indexed_today}</p>
                    <p className="mt-1 text-[11.5px] text-[var(--text-tertiary)]">Ready</p>
                  </div>
                </div>

                <div className="space-y-3 pt-1">
                  {data.queue.items.length === 0 ? (
                    <p className="text-[12.5px] text-[var(--text-tertiary)]">No recent ingestion jobs.</p>
                  ) : data.queue.items.map((item) => (
                    <div key={item.id} className="space-y-1">
                      <div className="flex items-center justify-between text-[12.5px]">
                        <span className="truncate font-semibold">{item.original_name}</span>
                        <span className="tabular-nums text-[var(--text-tertiary)]">{item.progress_pct}%</span>
                      </div>
                      <div className="h-1.5 overflow-hidden rounded-full bg-[var(--bg-secondary)]">
                        <div className="h-full rounded-full bg-[var(--accent)]" style={{ width: `${item.progress_pct}%` }} />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
