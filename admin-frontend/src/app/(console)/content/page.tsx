"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { FileText, Folder, RefreshCw, Trash2 } from "lucide-react";
import { useToast } from "@/components/AdminProviders";
import {
  deleteAdminCollection,
  deleteAdminDocument,
  listAdminCollections,
  listAdminDocuments,
} from "@/lib/admin-backend";
import { cn } from "@/lib/utils";

export default function AdminContentPage() {
  const { toast } = useToast();
  const [docs, setDocs] = useState<Array<Record<string, unknown>>>([]);
  const [collections, setCollections] = useState<Array<Record<string, unknown>>>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [docsError, setDocsError] = useState<string | null>(null);
  const [collectionsError, setCollectionsError] = useState<string | null>(null);
  const [deletingKey, setDeletingKey] = useState<string | null>(null);
  const reqIdRef = useRef(0);
  const didMountRef = useRef(false);

  const load = useCallback(async (fresh = false) => {
    const reqId = ++reqIdRef.current;
    if (fresh) setRefreshing(true);
    const opts = fresh ? { fresh: true } : undefined;
    const [dRes, cRes] = await Promise.allSettled([
      listAdminDocuments(search, opts),
      listAdminCollections(search, opts),
    ]);
    if (reqId !== reqIdRef.current) return;
    let firstErr: string | null = null;
    if (dRes.status === "fulfilled") {
      setDocs(dRes.value.items || []);
      setDocsError(null);
    } else {
      const msg = (dRes.reason as Error)?.message || "Failed to load documents.";
      setDocsError(msg);
      firstErr = firstErr || msg;
    }
    if (cRes.status === "fulfilled") {
      setCollections(cRes.value.items || []);
      setCollectionsError(null);
    } else {
      const msg = (cRes.reason as Error)?.message || "Failed to load collections.";
      setCollectionsError(msg);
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

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">Content Moderation</h1>
          <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">Review and remove documents and collections across tenants.</p>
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
      <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search content..." className="ios-input w-full max-w-sm px-3.5 py-2 text-[13.5px]" />
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <section className="ios-card overflow-hidden">
          <p className="border-b border-[var(--separator)] px-4 py-3 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">Documents ({docs.length})</p>
          <div className="divide-y divide-[var(--separator)] max-h-[60vh] overflow-y-auto">
            {docsError ? (
              <div className="px-4 py-6 text-center space-y-2">
                <p className="text-[12.5px] font-semibold text-[var(--danger)]">{docsError}</p>
                <button
                  type="button"
                  disabled={refreshing}
                  onClick={() => void load(true)}
                  className="ios-btn-secondary rounded-full px-3.5 py-1 text-[12px] font-semibold disabled:opacity-50"
                >
                  Retry
                </button>
              </div>
            ) : loading && docs.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">Loading documents…</p>
            ) : docs.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">No documents found.</p>
            ) : docs.map((doc) => {
              const docId = String(doc.id);
              const dKey = `doc:${docId}`;
              return (
              <div key={docId} className="flex items-center gap-3 px-4 py-3">
                <FileText className="h-4 w-4 shrink-0 text-[var(--accent)]" />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13px] font-semibold">{String(doc.title || "")}</p>
                  <p className="truncate text-[11px] text-[var(--text-tertiary)]">{String((doc.owner as Record<string, unknown>)?.email || doc.owner_id || "")} · {String(doc.status || "")}</p>
                </div>
                <button
                  disabled={deletingKey !== null}
                  onClick={async () => {
                    if (deletingKey !== null) return;
                    if (!window.confirm("Delete this document?")) return;
                    setDeletingKey(dKey);
                    try {
                      await deleteAdminDocument(docId);
                      await load(true);
                      toast("Document deleted", "info");
                    } catch (err) {
                      toast((err as Error).message, "error");
                    } finally {
                      setDeletingKey(null);
                    }
                  }}
                  aria-label={`Delete document ${String(doc.title || docId)}`}
                  className="text-[var(--danger)] disabled:opacity-40"
                ><Trash2 className="h-4 w-4" /></button>
              </div>
              );
            })}
          </div>
        </section>
        <section className="ios-card overflow-hidden">
          <p className="border-b border-[var(--separator)] px-4 py-3 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">Collections ({collections.length})</p>
          <div className="divide-y divide-[var(--separator)] max-h-[60vh] overflow-y-auto">
            {collectionsError ? (
              <div className="px-4 py-6 text-center space-y-2">
                <p className="text-[12.5px] font-semibold text-[var(--danger)]">{collectionsError}</p>
                <button
                  type="button"
                  disabled={refreshing}
                  onClick={() => void load(true)}
                  className="ios-btn-secondary rounded-full px-3.5 py-1 text-[12px] font-semibold disabled:opacity-50"
                >
                  Retry
                </button>
              </div>
            ) : loading && collections.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">Loading collections…</p>
            ) : collections.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">No collections found.</p>
            ) : collections.map((col) => {
              const colId = String(col.id);
              const dKey = `col:${colId}`;
              return (
              <div key={colId} className="flex items-center gap-3 px-4 py-3">
                <Folder className="h-4 w-4 shrink-0 text-[var(--accent)]" />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13px] font-semibold">{String(col.name || "")}</p>
                  <p className="truncate text-[11px] text-[var(--text-tertiary)]">{String((col.owner as Record<string, unknown>)?.email || "")} · {String(col.document_count ?? 0)} docs</p>
                </div>
                <button
                  disabled={deletingKey !== null}
                  onClick={async () => {
                    if (deletingKey !== null) return;
                    if (!window.confirm("Delete this collection?")) return;
                    setDeletingKey(dKey);
                    try {
                      await deleteAdminCollection(colId);
                      await load(true);
                      toast("Collection deleted", "info");
                    } catch (err) {
                      toast((err as Error).message, "error");
                    } finally {
                      setDeletingKey(null);
                    }
                  }}
                  aria-label={`Delete collection ${String(col.name || colId)}`}
                  className="text-[var(--danger)] disabled:opacity-40"
                ><Trash2 className="h-4 w-4" /></button>
              </div>
              );
            })}
          </div>
        </section>
      </div>
    </div>
  );
}
