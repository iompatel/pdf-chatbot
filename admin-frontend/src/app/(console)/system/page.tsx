"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { useToast } from "@/components/AdminProviders";
import { getAdminSystem, listFeatureFlags, reindexStaleEmbeddings, setFeatureFlag, testProvider, updateAdminSystem } from "@/lib/admin-backend";
import type { AdminSystemData } from "@/lib/types";
import { cn, formatRelativeTime } from "@/lib/utils";

const STATUS_BADGE: Record<string, string> = {
  indexed: "bg-[var(--success-soft)] text-[var(--success)]",
  success: "bg-[var(--success-soft)] text-[var(--success)]",
  blocked: "bg-[var(--danger-soft)] text-[var(--danger)]",
  updated: "bg-[var(--accent-soft)] text-[var(--accent)]",
  revoked: "bg-[var(--warning-soft)] text-[var(--warning)]",
};

export default function AdminSystemPage() {
  const { toast } = useToast();
  const [data, setData] = useState<AdminSystemData | null>(null);
  const [maxMb, setMaxMb] = useState(50);
  const [maxMbInput, setMaxMbInput] = useState("50");
  const [maxPages, setMaxPages] = useState(500);
  const [maxPagesInput, setMaxPagesInput] = useState("500");
  const [quotaMb, setQuotaMb] = useState(500);
  const [quotaMbInput, setQuotaMbInput] = useState("500");
  const [compareEnabled, setCompareEnabled] = useState(false);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [systemError, setSystemError] = useState<string | null>(null);
  const [flagError, setFlagError] = useState<string | null>(null);
  const [togglingFlag, setTogglingFlag] = useState(false);
  const [embeddingTest, setEmbeddingTest] = useState("");
  const [ocrTest, setOcrTest] = useState("");
  const [testingEmbedding, setTestingEmbedding] = useState(false);
  const [testingOcr, setTestingOcr] = useState(false);
  const [savingLimits, setSavingLimits] = useState(false);
  const [reindexBusy, setReindexBusy] = useState(false);
  const reqIdRef = useRef(0);

  const loadSystem = useCallback(async (fresh = false) => {
    const reqId = ++reqIdRef.current;
    if (fresh) setRefreshing(true);
    else setLoading(true);
    const opts = fresh ? { fresh: true } : undefined;
    const [sysRes, flagRes] = await Promise.allSettled([
      getAdminSystem(opts),
      listFeatureFlags(opts),
    ]);
    if (reqId !== reqIdRef.current) return;
    if (sysRes.status === "fulfilled") {
      const res = sysRes.value;
      setData(res);
      setMaxMb(res.max_upload_mb);
      setMaxMbInput(String(res.max_upload_mb));
      setMaxPages(res.max_pages_per_pdf);
      setMaxPagesInput(String(res.max_pages_per_pdf));
      setQuotaMb(res.storage_quota_mb);
      setQuotaMbInput(String(res.storage_quota_mb));
      setSystemError(null);
    } else {
      const msg = (sysRes.reason as Error)?.message || "Failed to load system settings.";
      setSystemError(msg);
      toast(msg, "error");
    }
    if (flagRes.status === "fulfilled") {
      const flag = (flagRes.value.items || []).find((item) => item.key === "document_compare");
      setCompareEnabled(Boolean(flag?.enabled));
      setFlagError(null);
    } else {
      const msg = (flagRes.reason as Error)?.message || "Failed to load feature flags.";
      setFlagError(msg);
      toast(msg, "error");
    }
    setLoading(false);
    setRefreshing(false);
  }, [toast]);

  useEffect(() => {
    void loadSystem(false);
    return () => {
      reqIdRef.current += 1;
    };
  }, [loadSystem]);

  const toggleCompare = async () => {
    if (togglingFlag || flagError) return;
    const next = !compareEnabled;
    setTogglingFlag(true);
    try {
      await setFeatureFlag("document_compare", next);
      setCompareEnabled(next);
      toast(next ? "Document comparison enabled" : "Document comparison disabled", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setTogglingFlag(false);
    }
  };

  const handleEmbeddingTest = async () => {
    if (testingEmbedding) return;
    setTestingEmbedding(true);
    try {
      const res = await testProvider("embedding");
      const parts = [
        res.message ? String(res.message) : "",
        res.model ? `model ${String(res.model)}` : "",
        res.native_dimension ? `${String(res.native_dimension)} dims` : "",
        res.latency_ms !== undefined && res.latency_ms !== null ? `${String(res.latency_ms)} ms` : "",
      ].filter(Boolean);
      setEmbeddingTest(`${res.ok ? "OK" : "Failed"}${parts.length ? `: ${parts.join(" · ")}` : ""}`);
      toast(res.ok ? "Embedding provider responded" : "Embedding provider test failed", res.ok ? "success" : "error");
    } catch (err) {
      setEmbeddingTest(`Failed: ${(err as Error).message}`);
      toast((err as Error).message, "error");
    } finally {
      setTestingEmbedding(false);
    }
  };

  const handleOcrTest = async () => {
    if (testingOcr) return;
    setTestingOcr(true);
    try {
      const res = await testProvider("ocr");
      const parts = [
        res.message ? String(res.message) : "",
        res.model ? String(res.model) : "",
      ].filter(Boolean);
      setOcrTest(`${res.ok ? "Ready" : "Unavailable"}${parts.length ? `: ${parts.join(" · ")}` : ""}`);
      toast(res.ok ? "OCR engine is available" : "OCR is not configured", res.ok ? "success" : "error");
    } catch (err) {
      setOcrTest(`Failed: ${(err as Error).message}`);
      toast((err as Error).message, "error");
    } finally {
      setTestingOcr(false);
    }
  };

  const handleReindexStale = async () => {
    if (reindexBusy) return;
    setReindexBusy(true);
    try {
      const res = await reindexStaleEmbeddings();
      toast(`Queued ${res.queued} document(s) for reindex${res.skipped ? ` (${res.skipped} skipped)` : ""}`, "success");
      const fresh = await getAdminSystem({ fresh: true }).catch(() => null);
      if (fresh) setData(fresh);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setReindexBusy(false);
    }
  };

  const handleSave = async () => {
    if (savingLimits || loading || Boolean(systemError) || !data) return;
    const rawMaxMb = maxMbInput.trim();
    const rawMaxPages = maxPagesInput.trim();
    const rawQuotaMb = quotaMbInput.trim();
    const parsedMaxMb = Number(rawMaxMb);
    const parsedMaxPages = Number(rawMaxPages);
    const parsedQuotaMb = Number(rawQuotaMb);
    if (!rawMaxMb || !Number.isFinite(parsedMaxMb) || parsedMaxMb < 1 || parsedMaxMb > 2048) {
      toast("Max file size must be between 1 and 2048 MB.", "error");
      return;
    }
    if (!rawMaxPages || !Number.isFinite(parsedMaxPages) || parsedMaxPages < 1 || parsedMaxPages > 5000) {
      toast("Max pages per PDF must be between 1 and 5000.", "error");
      return;
    }
    if (!rawQuotaMb || !Number.isFinite(parsedQuotaMb) || parsedQuotaMb < 10 || parsedQuotaMb > 102400) {
      toast("Storage per user must be between 10 and 102,400 MB.", "error");
      return;
    }
    setSavingLimits(true);
    try {
      const res = await updateAdminSystem({
        max_upload_mb: Math.round(parsedMaxMb),
        max_pages_per_pdf: Math.round(parsedMaxPages),
        storage_quota_mb: Math.round(parsedQuotaMb),
      });
      setData(res);
      setMaxMb(res.max_upload_mb);
      setMaxMbInput(String(res.max_upload_mb));
      setMaxPages(res.max_pages_per_pdf);
      setMaxPagesInput(String(res.max_pages_per_pdf));
      setQuotaMb(res.storage_quota_mb);
      setQuotaMbInput(String(res.storage_quota_mb));
      toast("System configuration saved", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setSavingLimits(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">
            RAG Engine, Storage &amp; Audit
          </h1>
          <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
            Choose the synthesizer, verify embeddings &amp; OAuth, tune limits, and inspect security events.
          </p>
        </div>
        <button
          type="button"
          disabled={loading || refreshing}
          onClick={() => void loadSystem(true)}
          className="ios-btn-secondary inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", (loading || refreshing) && "animate-spin")} />
          Refresh
        </button>
      </div>

      {systemError ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--danger)]/25 bg-[var(--danger-soft)] px-4 py-3 text-[12.5px] font-medium text-[var(--danger)]">
          <span>{systemError}</span>
          <button
            type="button"
            disabled={loading || refreshing}
            onClick={() => void loadSystem(true)}
            className="ios-btn-secondary shrink-0 rounded-full px-3.5 py-1 text-[12px] font-semibold disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      ) : null}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Left Column */}
        <div className="lg:col-span-6 space-y-5">
          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              AI Synthesizer
            </p>
            <div className="ios-card flex items-center justify-between gap-3 px-4 py-4">
              <div>
                <p className="text-[14.5px] font-semibold">
                  {data?.synthesizer && data.synthesizer !== "local-extractive-rag"
                    ? data.synthesizer
                    : "Local Hybrid RAG"}
                </p>
                <p className="mt-0.5 text-[12px] text-[var(--text-tertiary)]">
                  Configure LLM_BASE_URL, LLM_API_KEY and LLM_MODEL in backend environment to switch providers, then restart the API.
                </p>
              </div>
              <span className="rounded-full bg-[var(--accent-soft)] px-3 py-0.5 text-[11.5px] font-semibold text-[var(--accent)]">
                {data?.synthesizer && data.synthesizer !== "local-extractive-rag" ? "Provider" : "Local"}
              </span>
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Embedding Engine
            </p>
            <div className="ios-card space-y-3 p-4">
              {(() => {
                const emb = data?.embedding_status;
                const staleDocs = emb?.stale_documents ?? 0;
                const staleChunks = emb?.stale_chunks ?? 0;
                const modeLabel = emb?.mode === "provider" ? "Provider" : "Local";
                const details = emb
                  ? [
                      modeLabel,
                      emb.configured_dimension ? `${emb.configured_dimension}-dim` : "",
                      emb.input_type_enabled ? "query/passage" : "",
                      emb.truncate ? `truncate ${emb.truncate}` : "",
                      emb.stored_dimension && emb.configured_dimension && emb.stored_dimension !== emb.configured_dimension
                        ? `DB column vector(${emb.stored_dimension})`
                        : "",
                    ].filter(Boolean).join(" · ")
                  : "Configure EMBEDDING_BASE_URL, EMBEDDING_API_KEY and EMBEDDING_MODEL to switch from the local hash embedder.";
                return (
                  <>
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <p className="break-all text-[14.5px] font-semibold">
                          {emb?.active_model || data?.embedding_backend || "Local hash embedder"}
                        </p>
                        <p className="mt-0.5 text-[12px] text-[var(--text-tertiary)]">{details}</p>
                        <p className={`mt-1 text-[12px] ${staleDocs > 0 ? "text-[var(--warning)]" : "text-[var(--text-tertiary)]"}`}>
                          {staleDocs > 0
                            ? `${staleDocs} document(s) need reindex · ${staleChunks} stale chunk(s)`
                            : "All indexed vectors match the active embedding model."}
                        </p>
                        {data?.reranker_status?.enabled ? (
                          <p className="mt-1 text-[12px] text-[var(--text-tertiary)]">
                            Reranker: {data.reranker_status.backend} · {data.reranker_status.model || "default"}
                          </p>
                        ) : null}
                      </div>
                      <span
                        className={cn(
                          "shrink-0 rounded-full px-3 py-0.5 text-[11.5px] font-semibold",
                          staleDocs > 0
                            ? "bg-[var(--warning-soft)] text-[var(--warning)]"
                            : "bg-[var(--success-soft)] text-[var(--success)]",
                        )}
                      >
                        {staleDocs > 0 ? "Reindex needed" : "Current"}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => void handleEmbeddingTest()}
                        disabled={testingEmbedding}
                        className="ios-btn-secondary rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
                      >
                        {testingEmbedding ? "Testing…" : "Test embedding"}
                      </button>
                      <button
                        type="button"
                        onClick={() => void handleReindexStale()}
                        disabled={reindexBusy}
                        className="ios-btn-primary rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
                      >
                        {reindexBusy ? "Queueing…" : "Reindex stale documents"}
                      </button>
                    </div>
                    {embeddingTest ? (
                      <p className="text-[12px] text-[var(--text-secondary)]">{embeddingTest}</p>
                    ) : null}
                  </>
                );
              })()}
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Scanned PDF OCR
            </p>
            <div className="ios-card space-y-3 p-4">
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <p className="text-[14.5px] font-semibold">
                    {data?.ocr_enabled ? "OCR engine available" : "OCR not configured"}
                  </p>
                  <p className="mt-0.5 text-[12px] text-[var(--text-tertiary)]">
                    {data?.ocr_enabled
                      ? "Scanned PDFs are read with Tesseract or your configured OCR vision model."
                      : "Install Tesseract and pytesseract, or set OCR_MODEL with a vision-capable provider, then restart the API."}
                  </p>
                </div>
                <span
                  className={cn(
                    "shrink-0 rounded-full px-3 py-0.5 text-[11.5px] font-semibold",
                    data?.ocr_enabled
                      ? "bg-[var(--success-soft)] text-[var(--success)]"
                      : "bg-[var(--warning-soft)] text-[var(--warning)]",
                  )}
                >
                  {data?.ocr_enabled ? "Ready" : "Unavailable"}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => void handleOcrTest()}
                  disabled={testingOcr}
                  className="ios-btn-secondary rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
                >
                  {testingOcr ? "Testing…" : "Test OCR"}
                </button>
                {ocrTest ? (
                  <p className="text-[12px] text-[var(--text-secondary)]">{ocrTest}</p>
                ) : null}
              </div>
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Authentication Providers
            </p>
            <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
              <div className="flex items-center justify-between gap-3 px-4 py-4">
                <div className="min-w-0">
                  <p className="text-[14.5px] font-semibold">Firebase Authentication</p>
                  <p className="truncate text-[12px] text-[var(--text-tertiary)]">
                    Google Sign-In ID token verification via Google JWKs
                  </p>
                </div>
                <span className={cn(
                  "rounded-full px-3 py-0.5 text-[11.5px] font-semibold shrink-0",
                  data?.firebase_auth_configured ? "bg-[var(--success-soft)] text-[var(--success)]" : "bg-[var(--warning-soft)] text-[var(--warning)]",
                )}>
                  {data?.firebase_auth_configured ? "Connected" : "Add Keys"}
                </span>
              </div>
              <div className="flex items-center justify-between gap-3 px-4 py-4">
                <div className="min-w-0">
                  <p className="text-[14.5px] font-semibold">Google OAuth 2.0 + PKCE</p>
                  <p className="truncate text-[12px] text-[var(--text-tertiary)]">
                    {data?.google_redirect_uri || (typeof window !== "undefined" ? `${window.location.origin}/auth/callback/google` : "/auth/callback/google")}
                  </p>
                </div>
                <span className={cn(
                  "rounded-full px-3 py-0.5 text-[11.5px] font-semibold shrink-0",
                  data?.google_oauth_configured ? "bg-[var(--success-soft)] text-[var(--success)]" : "bg-[var(--warning-soft)] text-[var(--warning)]",
                )}>
                  {data?.google_oauth_configured ? "Connected" : "Add Keys"}
                </span>
              </div>
            </div>
          </section>
        </div>

        {/* Right Column */}
        <div className="lg:col-span-6 space-y-5">
          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Feature Flags
            </p>
            <div className="ios-card flex items-center justify-between gap-3 px-4 py-4">
              <div>
                <p className="text-[14.5px] font-semibold">Document comparison</p>
                <p className="mt-0.5 text-[12px] text-[var(--text-tertiary)]">
                  {flagError ? `Could not load flag: ${flagError}` : "Enables the Compare page for all users."}
                </p>
              </div>
              {flagError ? (
                <button
                  type="button"
                  disabled={loading || refreshing}
                  onClick={() => void loadSystem(true)}
                  className="ios-btn-secondary rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
                >
                  Retry
                </button>
              ) : (
                <button
                  type="button"
                  disabled={togglingFlag}
                  onClick={() => void toggleCompare()}
                  className={cn(
                    "rounded-full px-3 py-1.5 text-[12px] font-semibold disabled:opacity-50",
                    compareEnabled ? "bg-[var(--success)] text-white" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]",
                  )}
                >
                  {togglingFlag ? "Saving…" : compareEnabled ? "Enabled" : "Disabled"}
                </button>
              )}
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Upload &amp; Storage Limits
            </p>
            <div className="ios-card p-5 space-y-4">
              <div>
                <div className="flex items-center justify-between gap-2 text-[13.5px] font-semibold">
                  <span>Max file size (MB)</span>
                  <input
                    type="number"
                    min={1}
                    max={2048}
                    value={maxMbInput}
                    onChange={(e) => {
                      const val = e.target.value;
                      setMaxMbInput(val);
                      const n = Number(val);
                      if (val.trim() !== "" && Number.isFinite(n)) setMaxMb(Math.max(1, n));
                    }}
                    aria-label="Max file size in MB"
                    className="ios-input w-24 px-2.5 py-1 text-right text-[13px] text-[var(--accent)] tabular-nums"
                  />
                </div>
                <input
                  type="range"
                  min={Math.min(10, Math.max(1, maxMb))}
                  max={Math.max(200, maxMb)}
                  step={10}
                  value={Number.isFinite(maxMb) ? maxMb : 50}
                  onChange={(e) => {
                    const next = Number(e.target.value);
                    setMaxMb(next);
                    setMaxMbInput(String(next));
                  }}
                  aria-label="Max file size slider"
                  className="mt-2 w-full accent-[var(--accent)]"
                />
              </div>
              <div>
                <div className="flex items-center justify-between gap-2 text-[13.5px] font-semibold">
                  <span>Max pages per PDF</span>
                  <input
                    type="number"
                    min={1}
                    max={5000}
                    value={maxPagesInput}
                    onChange={(e) => {
                      const val = e.target.value;
                      setMaxPagesInput(val);
                      const n = Number(val);
                      if (val.trim() !== "" && Number.isFinite(n)) setMaxPages(Math.max(1, n));
                    }}
                    aria-label="Max pages per PDF"
                    className="ios-input w-24 px-2.5 py-1 text-right text-[13px] text-[var(--accent)] tabular-nums"
                  />
                </div>
                <input
                  type="range"
                  min={Math.min(50, Math.max(1, maxPages))}
                  max={Math.max(1000, maxPages)}
                  step={50}
                  value={Number.isFinite(maxPages) ? maxPages : 500}
                  onChange={(e) => {
                    const next = Number(e.target.value);
                    setMaxPages(next);
                    setMaxPagesInput(String(next));
                  }}
                  aria-label="Max pages slider"
                  className="mt-2 w-full accent-[var(--accent)]"
                />
              </div>
              <div>
                <div className="flex items-center justify-between gap-2 text-[13.5px] font-semibold">
                  <span>Storage per user (MB)</span>
                  <input
                    type="number"
                    min={10}
                    max={102400}
                    value={quotaMbInput}
                    onChange={(e) => {
                      const val = e.target.value;
                      setQuotaMbInput(val);
                      const n = Number(val);
                      if (val.trim() !== "" && Number.isFinite(n)) setQuotaMb(Math.max(10, n));
                    }}
                    aria-label="Storage per user in MB"
                    className="ios-input w-24 px-2.5 py-1 text-right text-[13px] text-[var(--accent)] tabular-nums"
                  />
                </div>
                <input
                  type="range"
                  min={Math.min(100, Math.max(10, quotaMb))}
                  max={Math.max(2000, quotaMb)}
                  step={50}
                  value={Number.isFinite(quotaMb) ? quotaMb : 500}
                  onChange={(e) => {
                    const next = Number(e.target.value);
                    setQuotaMb(next);
                    setQuotaMbInput(String(next));
                  }}
                  aria-label="Storage per user slider"
                  className="mt-2 w-full accent-[var(--accent)]"
                />
              </div>
              <button onClick={() => void handleSave()} disabled={savingLimits || loading || Boolean(systemError) || !data} className="ios-btn-primary rounded-full px-4 py-1.5 text-[12.5px] disabled:opacity-50">
                {savingLimits ? "Saving…" : "Save Limits"}
              </button>
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Security &amp; Tenant Audit Log
            </p>
            <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
              {(data?.audit_logs || []).length === 0 ? (
                <p className="px-4 py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">No audit events recorded yet.</p>
              ) : (data?.audit_logs || []).slice(0, 6).map((log) => (
                <div key={log.id} className="flex items-center gap-3 px-4 py-3 text-[12.5px]">
                  <span className="w-16 shrink-0 text-[11px] text-[var(--text-tertiary)] tabular-nums">
                    {formatRelativeTime(log.created_at)}
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-semibold">{log.action}</p>
                    {log.target && <p className="truncate text-[11px] text-[var(--text-tertiary)]">{log.target}</p>}
                  </div>
                  <span className={cn("shrink-0 rounded-full px-2.5 py-0.5 text-[10.5px] font-semibold capitalize", STATUS_BADGE[log.status] || "bg-[var(--bg-secondary)] text-[var(--text-secondary)]")}>
                    {log.status}
                  </span>
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
