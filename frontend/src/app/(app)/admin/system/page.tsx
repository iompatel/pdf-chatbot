"use client";

import React, { useEffect, useState } from "react";
import { useToast } from "@/components/providers";
import { getAdminSystem, listFeatureFlags, reindexStaleEmbeddings, setFeatureFlag, testProvider, updateAdminSystem } from "@/lib/backend";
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
  const [maxPages, setMaxPages] = useState(500);
  const [quotaMb, setQuotaMb] = useState(500);
  const [compareEnabled, setCompareEnabled] = useState(false);
  const [embeddingTest, setEmbeddingTest] = useState("");
  const [ocrTest, setOcrTest] = useState("");
  const [reindexBusy, setReindexBusy] = useState(false);

  useEffect(() => {
    getAdminSystem()
      .then((res) => {
        setData(res);
        setMaxMb(res.max_upload_mb);
        setMaxPages(res.max_pages_per_pdf);
        setQuotaMb(res.storage_quota_mb);
      })
      .catch((err) => toast((err as Error).message, "error"));
    listFeatureFlags()
      .then((res) => {
        const flag = (res.items || []).find((item) => item.key === "document_compare");
        setCompareEnabled(Boolean(flag?.enabled));
      })
      .catch(() => {});
  }, [toast]);

  const toggleCompare = async () => {
    const next = !compareEnabled;
    try {
      await setFeatureFlag("document_compare", next);
      setCompareEnabled(next);
      toast(next ? "Document comparison enabled" : "Document comparison disabled", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  const handleEmbeddingTest = async () => {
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
    }
  };

  const handleOcrTest = async () => {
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
    }
  };

  const handleReindexStale = async () => {
    setReindexBusy(true);
    try {
      const res = await reindexStaleEmbeddings();
      toast(`Queued ${res.queued} document(s) for reindex${res.skipped ? ` (${res.skipped} skipped)` : ""}`, "success");
      const fresh = await getAdminSystem().catch(() => null);
      if (fresh) setData(fresh);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setReindexBusy(false);
    }
  };

  const handleSave = async () => {
    try {
      const res = await updateAdminSystem({
        max_upload_mb: maxMb,
        max_pages_per_pdf: maxPages,
        storage_quota_mb: quotaMb,
      });
      setData(res);
      toast("System configuration saved", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    }
  };

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">
          RAG Engine, Storage &amp; Audit
        </h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
          Choose the synthesizer, verify embeddings &amp; OAuth, tune limits, and inspect security events.
        </p>
      </div>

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
                        className="ios-btn-secondary rounded-full px-3.5 py-1.5 text-[12px] font-semibold"
                      >
                        Test embedding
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
                  className="ios-btn-secondary rounded-full px-3.5 py-1.5 text-[12px] font-semibold"
                >
                  Test OCR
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
                <p className="mt-0.5 text-[12px] text-[var(--text-tertiary)]">Enables the Compare page for all users.</p>
              </div>
              <button
                type="button"
                onClick={() => void toggleCompare()}
                className={compareEnabled ? "rounded-full bg-[var(--success)] px-3 py-1.5 text-[12px] font-semibold text-white" : "rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[12px] font-semibold text-[var(--text-secondary)]"}
              >
                {compareEnabled ? "Enabled" : "Disabled"}
              </button>
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Upload &amp; Storage Limits
            </p>
            <div className="ios-card p-5 space-y-4">
              <div>
                <div className="flex justify-between text-[13.5px] font-semibold">
                  <span>Max file size</span>
                  <span className="text-[var(--accent)] tabular-nums">{maxMb} MB</span>
                </div>
                <input type="range" min={10} max={200} step={10} value={maxMb} onChange={(e) => setMaxMb(Number(e.target.value))} className="mt-2 w-full accent-[var(--accent)]" />
              </div>
              <div>
                <div className="flex justify-between text-[13.5px] font-semibold">
                  <span>Max pages per PDF</span>
                  <span className="text-[var(--accent)] tabular-nums">{maxPages} pages</span>
                </div>
                <input type="range" min={50} max={1000} step={50} value={maxPages} onChange={(e) => setMaxPages(Number(e.target.value))} className="mt-2 w-full accent-[var(--accent)]" />
              </div>
              <div>
                <div className="flex justify-between text-[13.5px] font-semibold">
                  <span>Storage per user</span>
                  <span className="text-[var(--accent)] tabular-nums">{quotaMb} MB</span>
                </div>
                <input type="range" min={100} max={2000} step={50} value={quotaMb} onChange={(e) => setQuotaMb(Number(e.target.value))} className="mt-2 w-full accent-[var(--accent)]" />
              </div>
              <button onClick={() => handleSave()} className="ios-btn-primary rounded-full px-4 py-1.5 text-[12.5px]">
                Save Limits
              </button>
            </div>
          </section>

          <section className="space-y-2">
            <p className="px-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Security &amp; Tenant Audit Log
            </p>
            <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
              {(data?.audit_logs || []).slice(0, 6).map((log) => (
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
