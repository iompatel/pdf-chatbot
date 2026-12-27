"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { RefreshCw, XCircle } from "lucide-react";
import { useToast } from "@/components/AdminProviders";
import { adminJobAction, adminRetryFailedJobs, listAdminJobs } from "@/lib/admin-backend";
import { cn } from "@/lib/utils";

export default function AdminJobsPage() {
  const { toast } = useToast();
  const [jobs, setJobs] = useState<Array<Record<string, unknown>>>([]);
  const [statusFilter, setStatusFilter] = useState("all");
  const [loading, setLoading] = useState(true);
  const [retryingAll, setRetryingAll] = useState(false);
  const [busyJobId, setBusyJobId] = useState<string | null>(null);
  const reqIdRef = useRef(0);

  const load = useCallback(async () => {
    const reqId = ++reqIdRef.current;
    setLoading(true);
    try {
      const res = await listAdminJobs(statusFilter);
      if (reqId !== reqIdRef.current) return;
      setJobs(res.items || []);
    } catch (err) {
      if (reqId !== reqIdRef.current) return;
      toast((err as Error).message, "error");
    } finally {
      if (reqId === reqIdRef.current) setLoading(false);
    }
  }, [statusFilter, toast]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">Ingestion Jobs</h1>
          <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">Retry, cancel, and inspect document indexing jobs.</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {["all", "queued", "running", "failed", "canceled", "succeeded"].map((s) => (
            <button key={s} onClick={() => setStatusFilter(s)} className={cn("rounded-full px-3.5 py-1.5 text-[12px] font-semibold capitalize", statusFilter === s ? "bg-[var(--accent)] text-white" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]")}>{s}</button>
          ))}
          <button
            onClick={() => void load()}
            disabled={loading}
            className="ios-btn-secondary inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            Refresh
          </button>
          <button
            disabled={retryingAll}
            onClick={async () => {
              if (!window.confirm("Re-queue all failed ingestion jobs?")) return;
              setRetryingAll(true);
              try {
                const res = await adminRetryFailedJobs();
                toast(`Re-queued ${res.queued} failed job(s)`, "success");
                await load();
              } catch (err) {
                toast((err as Error).message, "error");
              } finally {
                setRetryingAll(false);
              }
            }}
            className="ios-btn-secondary rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
          >
            {retryingAll ? "Re-queueing…" : "Retry all failed"}
          </button>
        </div>
      </div>
      <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
        {loading && jobs.length === 0 ? (
          <p className="px-4 py-10 text-center text-[13px] text-[var(--text-tertiary)]">Loading jobs…</p>
        ) : jobs.length === 0 ? (
          <p className="px-4 py-10 text-center text-[13px] text-[var(--text-tertiary)]">No jobs found.</p>
        ) : jobs.map((job) => {
          const jobId = String(job.id);
          const jobStatus = String(job.status || "");
          const docStatus = String(job.document_status || "");
          const ownerEmail = String((job.owner as Record<string, unknown> | undefined)?.email || job.owner_id || "unknown");
          const canRetry = ["failed", "canceled", "cancelled"].includes(jobStatus) || (jobStatus === "succeeded" && docStatus === "failed");
          const canCancel = ["queued", "running"].includes(jobStatus);
          const isBusy = busyJobId === jobId;
          return (
          <div key={jobId} className="flex flex-wrap items-center gap-3 px-4 py-3 text-[13px]">
            <div className="min-w-0 flex-1">
              <p className="truncate font-semibold">{String(job.document_title || job.document_original_name || job.document_id || "Document")}</p>
              <p className="truncate text-[11.5px] text-[var(--text-tertiary)]">{String(job.stage || "")} · {jobStatus} · {String(job.progress_pct ?? 0)}% · {ownerEmail}</p>
            </div>
            {job.error_log ? <p className="w-full truncate text-[11.5px] text-[var(--danger)]">{String(job.error_log)}</p> : null}
            {canRetry ? (
              <button
                disabled={isBusy}
                onClick={async () => {
                  setBusyJobId(jobId);
                  try {
                    await adminJobAction(jobId, "retry");
                    await load();
                    toast("Retry queued", "success");
                  } catch (err) {
                    toast((err as Error).message, "error");
                  } finally {
                    setBusyJobId(null);
                  }
                }}
                className="text-[var(--accent)] disabled:opacity-40"
                title="Retry job"
                aria-label={`Retry job ${String(job.document_title || jobId)}`}
              >
                <RefreshCw className="h-4 w-4" />
              </button>
            ) : null}
            {canCancel ? (
              <button
                disabled={isBusy}
                onClick={async () => {
                  if (!window.confirm("Cancel this ingestion job?")) return;
                  setBusyJobId(jobId);
                  try {
                    await adminJobAction(jobId, "cancel");
                    await load();
                    toast("Job canceled", "info");
                  } catch (err) {
                    toast((err as Error).message, "error");
                  } finally {
                    setBusyJobId(null);
                  }
                }}
                className="text-[var(--danger)] disabled:opacity-40"
                title="Cancel job"
                aria-label={`Cancel job ${String(job.document_title || jobId)}`}
              >
                <XCircle className="h-4 w-4" />
              </button>
            ) : null}
          </div>
          );
        })}
      </div>
    </div>
  );
}
