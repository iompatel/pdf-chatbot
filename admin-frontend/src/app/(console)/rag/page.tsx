"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { useToast } from "@/components/AdminProviders";
import {
  listAdminDocuments,
  listAdminSettings,
  runRagPlayground,
  updateAdminSettings,
  type RagPlaygroundResult,
} from "@/lib/admin-backend";

const TUNING_FIELDS: Array<{
  key: string;
  label: string;
  type: "number" | "bool";
  step?: number;
  min?: number;
  max?: number;
}> = [
  { key: "dense_top_k", label: "Dense top K", type: "number", min: 1, max: 100 },
  { key: "keyword_top_k", label: "Keyword top K", type: "number", min: 1, max: 100 },
  { key: "rerank_top_n", label: "Rerank top N", type: "number", min: 1, max: 30 },
  { key: "max_chunks_per_doc", label: "Max chunks / doc", type: "number", min: 1, max: 20 },
  { key: "min_evidence_score", label: "Min evidence score", type: "number", step: 0.01, min: 0, max: 1 },
  { key: "rag_context_token_budget", label: "Context token budget", type: "number", step: 100, min: 400, max: 32000 },
  { key: "retrieval_mmr_lambda", label: "MMR lambda (1 = off)", type: "number", step: 0.05, min: 0, max: 1 },
  { key: "rag_expand_neighbors", label: "Expand neighbor chunks", type: "bool" },
  { key: "rag_multi_query_enabled", label: "Multi-query expansion (LLM)", type: "bool" },
];

export default function AdminRagPlaygroundPage() {
  const { toast } = useToast();
  const [docs, setDocs] = useState<Array<Record<string, unknown>>>([]);
  const [docsLoading, setDocsLoading] = useState(true);
  const [docsError, setDocsError] = useState<string | null>(null);
  const [docSearch, setDocSearch] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [topN, setTopN] = useState(8);
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [result, setResult] = useState<RagPlaygroundResult | null>(null);
  const [tuning, setTuning] = useState<Record<string, string | boolean>>({});
  const [tuningLoaded, setTuningLoaded] = useState(false);
  const [tuningError, setTuningError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const docsReqIdRef = useRef(0);
  const tuningReqIdRef = useRef(0);
  const didDocsMountRef = useRef(false);

  const loadDocs = useCallback(async (search: string, fresh = false) => {
    const reqId = ++docsReqIdRef.current;
    setDocsLoading(true);
    try {
      const res = await listAdminDocuments(search, fresh ? { fresh: true } : undefined);
      if (reqId !== docsReqIdRef.current) return;
      setDocs(res.items || []);
      setDocsError(null);
    } catch (err) {
      if (reqId !== docsReqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load documents.";
      setDocsError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === docsReqIdRef.current) setDocsLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    if (!didDocsMountRef.current) {
      didDocsMountRef.current = true;
      void loadDocs(docSearch, false);
      return;
    }
    const t = setTimeout(() => {
      void loadDocs(docSearch, false);
    }, 250);
    return () => {
      clearTimeout(t);
    };
  }, [docSearch, loadDocs]);

  const loadTuning = useCallback(async (fresh = false) => {
    const reqId = ++tuningReqIdRef.current;
    setTuningError(null);
    try {
      const res = await listAdminSettings(fresh ? { fresh: true } : undefined);
      if (reqId !== tuningReqIdRef.current) return;
      const map: Record<string, string | boolean> = {};
      for (const item of res.items || []) {
        const key = String(item.key);
        if (!TUNING_FIELDS.some((field) => field.key === key)) continue;
        const value = item.value;
        map[key] = typeof value === "boolean" ? value : String(value ?? "");
      }
      setTuning(map);
      setTuningLoaded(true);
      setTuningError(null);
    } catch (err) {
      if (reqId !== tuningReqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load retrieval settings.";
      setTuningError(msg);
      toast(msg, "error");
    }
  }, [toast]);

  useEffect(() => {
    void loadTuning(false);
    return () => {
      docsReqIdRef.current += 1;
      tuningReqIdRef.current += 1;
    };
  }, [loadTuning]);

  const readyDocs = useMemo(() => docs.filter((doc) => String(doc.status) === "ready"), [docs]);
  const selectedSet = useMemo(() => new Set(selected), [selected]);

  const toggleDoc = (id: string) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]));
  };

  const run = async () => {
    if (running) return;
    if (!query.trim()) {
      toast("Enter a query first", "info");
      return;
    }
    setRunning(true);
    setRunError(null);
    try {
      const res = await runRagPlayground({
        query: query.trim(),
        document_ids: selected,
        top_n: topN,
      });
      setResult(res);
    } catch (err) {
      const msg = (err as Error).message || "Retrieval failed.";
      setRunError(msg);
      toast(msg, "error");
    } finally {
      setRunning(false);
    }
  };

  const saveTuning = async () => {
    if (saving || !tuningLoaded || tuningError) return;
    const values: Record<string, unknown> = {};
    for (const field of TUNING_FIELDS) {
      const raw = tuning[field.key];
      if (raw === undefined) continue;
      if (field.type === "bool") {
        values[field.key] = Boolean(raw);
      } else {
        const trimmed = String(raw).trim();
        if (!trimmed) {
          toast(`${field.label} cannot be empty.`, "error");
          return;
        }
        const num = Number(trimmed);
        if (!Number.isFinite(num)) {
          toast(`${field.label} must be a valid number.`, "error");
          return;
        }
        if (field.min !== undefined && num < field.min) {
          toast(`${field.label} must be at least ${field.min}.`, "error");
          return;
        }
        if (field.max !== undefined && num > field.max) {
          toast(`${field.label} must be at most ${field.max}.`, "error");
          return;
        }
        values[field.key] = num;
      }
    }
    if (Object.keys(values).length === 0) {
      toast("No retrieval settings loaded to save.", "error");
      return;
    }
    setSaving(true);
    try {
      await updateAdminSettings(values);
      toast("Retrieval settings saved", "success");
      await loadTuning(true);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">RAG Playground</h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
          Inspect retrieval scores, evidence decisions and tune the hybrid search settings.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <div className="lg:col-span-8 space-y-5">
          <section className="ios-card space-y-3 p-4">
            <p className="text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">Retrieval query</p>
            <div className="flex flex-wrap gap-2">
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void run();
                }}
                placeholder="Ask something across the selected documents..."
                className="ios-input min-w-[220px] flex-1 px-3.5 py-2 text-[13.5px]"
              />
              <label className="flex items-center gap-1.5 text-[12px] text-[var(--text-secondary)]">
                Top N
                <input
                  type="number"
                  min={1}
                  max={30}
                  value={topN}
                  onChange={(e) => setTopN(Math.max(1, Math.min(30, Number(e.target.value) || 8)))}
                  className="ios-input w-16 px-2 py-1.5 text-[12.5px]"
                />
              </label>
              <button
                type="button"
                onClick={() => void run()}
                disabled={running}
                className="ios-btn-primary inline-flex items-center gap-1.5 rounded-full px-4 py-2 text-[13px] font-semibold disabled:opacity-50"
              >
                {running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                Retrieve
              </button>
            </div>
            {runError ? (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[var(--danger-soft)] px-3.5 py-2.5 text-[12.5px] font-medium text-[var(--danger)]">
                <span>{runError}</span>
                <button
                  type="button"
                  disabled={running}
                  onClick={() => void run()}
                  className="ios-btn-secondary rounded-full px-3 py-1 text-[11.5px] font-semibold disabled:opacity-50"
                >
                  Retry
                </button>
              </div>
            ) : null}
            <div className="rounded-[11px] border border-[var(--separator)] p-3">
              <p className="mb-2 text-[12px] text-[var(--text-tertiary)]">
                Documents ({readyDocs.length} ready). Leave all unchecked to search your own ready documents. Selecting
                documents from multiple owners returns an error.
              </p>
              <input
                value={docSearch}
                onChange={(e) => setDocSearch(e.target.value)}
                placeholder="Filter documents..."
                className="ios-input mb-2 w-full px-3 py-1.5 text-[12.5px]"
              />
              <div className="max-h-44 space-y-1 overflow-y-auto">
                {docsError ? (
                  <div className="flex items-center justify-between gap-2 px-1 py-2 text-[12px] text-[var(--danger)]">
                    <span>{docsError}</span>
                    <button
                      type="button"
                      disabled={docsLoading}
                      onClick={() => void loadDocs(docSearch, true)}
                      className="ios-btn-secondary rounded-full px-3 py-1 text-[11.5px] font-semibold disabled:opacity-50"
                    >
                      Retry
                    </button>
                  </div>
                ) : docsLoading && readyDocs.length === 0 ? (
                  <p className="px-1 py-2 text-[12px] text-[var(--text-tertiary)]">Loading documents…</p>
                ) : readyDocs.length === 0 ? (
                  <p className="px-1 py-2 text-[12px] text-[var(--text-tertiary)]">No ready documents found.</p>
                ) : (
                  readyDocs.map((doc) => {
                    const id = String(doc.id);
                    const owner = (doc.owner as Record<string, unknown> | undefined)?.email || doc.owner_id || "";
                    return (
                      <label key={id} className="flex cursor-pointer items-center gap-2 rounded-lg px-1.5 py-1 text-[12.5px] hover:bg-[var(--bg-secondary)]">
                        <input type="checkbox" checked={selectedSet.has(id)} onChange={() => toggleDoc(id)} />
                        <span className="truncate font-medium">{String(doc.title || doc.original_name || id)}</span>
                        <span className="truncate text-[11px] text-[var(--text-tertiary)]">{String(owner)}</span>
                      </label>
                    );
                  })
                )}
              </div>
            </div>
          </section>

          {result ? (
            <section className="ios-card space-y-3 p-4">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`rounded-full px-3 py-0.5 text-[11.5px] font-semibold ${
                    result.refusal
                      ? "bg-[var(--warning-soft)] text-[var(--warning)]"
                      : "bg-[var(--success-soft)] text-[var(--success)]"
                  }`}
                >
                  {result.refusal ? "Refuse (insufficient evidence)" : "Answer (sufficient evidence)"}
                </span>
                <span className="text-[12px] text-[var(--text-tertiary)]">
                  dense {result.best_dense} · keyword {result.best_keyword} · coverage {result.best_coverage}
                  {result.embedding_model ? ` · ${result.embedding_model}` : ""}
                  {result.reranker ? ` · reranker ${result.reranker.enabled ? result.reranker.backend : "off"}` : ""}
                </span>
              </div>
              <p className="text-[12px] text-[var(--text-tertiary)]">
                Query terms: {result.terms.length ? result.terms.join(", ") : "—"} · Chunks returned: {result.results.length}
              </p>
              <div className="divide-y divide-[var(--separator)]">
                {result.results.map((chunk, index) => (
                  <div key={`${chunk.chunk_id}-${index}`} className="space-y-1.5 py-3">
                    <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
                      <span className="font-bold text-[var(--accent)]">#{index + 1}</span>
                      <span className="font-semibold">{chunk.document_name}</span>
                      <span className="text-[var(--text-tertiary)]">
                        p.{chunk.page}
                        {chunk.section ? ` · ${chunk.section}` : ""}
                      </span>
                    </div>
                    <p className="text-[12.5px] text-[var(--text-secondary)]">{chunk.snippet}</p>
                    <div className="flex flex-wrap gap-1.5 text-[11px] text-[var(--text-tertiary)]">
                      <span className="rounded-full bg-[var(--bg-secondary)] px-2 py-0.5">dense {chunk.dense_score} {chunk.dense_rank ? `(r${chunk.dense_rank})` : ""}</span>
                      <span className="rounded-full bg-[var(--bg-secondary)] px-2 py-0.5">keyword {chunk.keyword_score} {chunk.keyword_rank ? `(r${chunk.keyword_rank})` : ""}</span>
                      <span className="rounded-full bg-[var(--bg-secondary)] px-2 py-0.5">rrf {chunk.rrf_score}</span>
                      <span className="rounded-full bg-[var(--bg-secondary)] px-2 py-0.5">score {chunk.score}</span>
                      <span className="rounded-full bg-[var(--bg-secondary)] px-2 py-0.5">coverage {chunk.coverage}</span>
                      {chunk.rerank_score !== null && chunk.rerank_score !== undefined ? (
                        <span className="rounded-full bg-[var(--bg-secondary)] px-2 py-0.5">rerank {chunk.rerank_score}</span>
                      ) : null}
                    </div>
                  </div>
                ))}
                {result.results.length === 0 ? (
                  <p className="py-4 text-center text-[12.5px] text-[var(--text-tertiary)]">
                    No chunks matched. The answer would be refused.
                  </p>
                ) : null}
              </div>
            </section>
          ) : null}
        </div>

        <div className="lg:col-span-4 space-y-3">
          <section className="ios-card space-y-3 p-4">
            <div className="flex items-center justify-between gap-2">
              <p className="text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">Retrieval tuning</p>
              {tuningError ? (
                <button
                  type="button"
                  onClick={() => void loadTuning(true)}
                  className="inline-flex items-center gap-1 text-[11.5px] font-semibold text-[var(--accent)] hover:underline"
                >
                  <RefreshCw className="h-3 w-3" /> Retry
                </button>
              ) : null}
            </div>
            {tuningError ? (
              <p className="rounded-xl bg-[var(--danger-soft)] px-3 py-2 text-[12px] text-[var(--danger)]">{tuningError}</p>
            ) : null}
            {TUNING_FIELDS.map((field) => (
              <label key={field.key} className="flex items-center justify-between gap-3 text-[12.5px]">
                <span className="text-[var(--text-secondary)]">{field.label}</span>
                {field.type === "bool" ? (
                  <input
                    type="checkbox"
                    checked={Boolean(tuning[field.key])}
                    onChange={(e) => setTuning((prev) => ({ ...prev, [field.key]: e.target.checked }))}
                  />
                ) : (
                  <input
                    type="number"
                    step={field.step ?? 1}
                    min={field.min}
                    max={field.max}
                    value={String(tuning[field.key] ?? "")}
                    onChange={(e) => setTuning((prev) => ({ ...prev, [field.key]: e.target.value }))}
                    className="ios-input w-28 px-2 py-1 text-right text-[12.5px]"
                  />
                )}
              </label>
            ))}
            <button
              type="button"
              onClick={() => void saveTuning()}
              disabled={saving || !tuningLoaded || Boolean(tuningError)}
              className="ios-btn-primary w-full rounded-full px-4 py-2 text-[13px] font-semibold disabled:opacity-50"
            >
              {saving ? "Saving…" : "Save retrieval settings"}
            </button>
          </section>
          <section className="ios-card space-y-2 p-4 text-[12px] text-[var(--text-tertiary)]">
            <p className="font-semibold text-[var(--text-secondary)]">NVIDIA NIM presets</p>
            <p>
              Embeddings: set <code>EMBEDDING_BASE_URL=https://integrate.api.nvidia.com/v1</code>,{" "}
              <code>EMBEDDING_MODEL</code> to an embedding model available on your account (list IDs with{" "}
              <code>GET /v1/models</code>), its matching <code>EMBEDDING_DIM</code>,{" "}
              <code>EMBEDDING_INPUT_TYPE=true</code> and <code>EMBEDDING_TRUNCATE=END</code> when supported.
            </p>
            <p>
              Reranker: set <code>RERANKER_ENABLED=true</code>, <code>RERANKER_BACKEND=provider</code>,{" "}
              <code>RERANKER_MODEL</code> to a ranking model available on your account and reuse the provider base URL/key.
            </p>
            <p>After changing embedding models or dimensions, run &quot;Reindex stale documents&quot; in RAG Engine.</p>
          </section>
        </div>
      </div>
    </div>
  );
}
