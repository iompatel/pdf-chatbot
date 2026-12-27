"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { FileText, Folder, Trash2 } from "lucide-react";
import { useToast } from "@/components/AdminProviders";
import {
  deleteAdminCollection,
  deleteAdminDocument,
  listAdminCollections,
  listAdminDocuments,
} from "@/lib/admin-backend";

export default function AdminContentPage() {
  const { toast } = useToast();
  const [docs, setDocs] = useState<Array<Record<string, unknown>>>([]);
  const [collections, setCollections] = useState<Array<Record<string, unknown>>>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const reqIdRef = useRef(0);

  const load = useCallback(async () => {
    const reqId = ++reqIdRef.current;
    try {
      const [d, c] = await Promise.all([listAdminDocuments(search), listAdminCollections(search)]);
      if (reqId !== reqIdRef.current) return;
      setDocs(d.items || []);
      setCollections(c.items || []);
    } catch (err) {
      if (reqId !== reqIdRef.current) return;
      toast((err as Error).message, "error");
    } finally {
      if (reqId === reqIdRef.current) setLoading(false);
    }
  }, [search, toast]);

  useEffect(() => {
    const t = setTimeout(() => void load(), 150);
    return () => clearTimeout(t);
  }, [load]);

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">Content Moderation</h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">Review and remove documents and collections across tenants.</p>
      </div>
      <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search content..." className="ios-input w-full max-w-sm px-3.5 py-2 text-[13.5px]" />
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <section className="ios-card overflow-hidden">
          <p className="border-b border-[var(--separator)] px-4 py-3 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">Documents ({docs.length})</p>
          <div className="divide-y divide-[var(--separator)] max-h-[60vh] overflow-y-auto">
            {loading && docs.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">Loading documents…</p>
            ) : docs.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">No documents found.</p>
            ) : docs.map((doc) => {
              const docId = String(doc.id);
              return (
              <div key={docId} className="flex items-center gap-3 px-4 py-3">
                <FileText className="h-4 w-4 shrink-0 text-[var(--accent)]" />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13px] font-semibold">{String(doc.title || "")}</p>
                  <p className="truncate text-[11px] text-[var(--text-tertiary)]">{String((doc.owner as Record<string, unknown>)?.email || doc.owner_id || "")} · {String(doc.status || "")}</p>
                </div>
                <button
                  disabled={deletingId === docId}
                  onClick={async () => {
                    if (!window.confirm("Delete this document?")) return;
                    setDeletingId(docId);
                    try {
                      await deleteAdminDocument(docId);
                      await load();
                      toast("Document deleted", "info");
                    } catch (err) {
                      toast((err as Error).message, "error");
                    } finally {
                      setDeletingId(null);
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
            {loading && collections.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">Loading collections…</p>
            ) : collections.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">No collections found.</p>
            ) : collections.map((col) => {
              const colId = String(col.id);
              return (
              <div key={colId} className="flex items-center gap-3 px-4 py-3">
                <Folder className="h-4 w-4 shrink-0 text-[var(--accent)]" />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[13px] font-semibold">{String(col.name || "")}</p>
                  <p className="truncate text-[11px] text-[var(--text-tertiary)]">{String((col.owner as Record<string, unknown>)?.email || "")} · {String(col.document_count ?? 0)} docs</p>
                </div>
                <button
                  disabled={deletingId === colId}
                  onClick={async () => {
                    if (!window.confirm("Delete this collection?")) return;
                    setDeletingId(colId);
                    try {
                      await deleteAdminCollection(colId);
                      await load();
                      toast("Collection deleted", "info");
                    } catch (err) {
                      toast((err as Error).message, "error");
                    } finally {
                      setDeletingId(null);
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
