"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, FileText } from "lucide-react";
import { useToast } from "@/components/providers";
import { EmptyState, PromptDialog, StatusBadge } from "@/components/ui/primitives";
import { apiFetch } from "@/lib/api";
import { createConversation, deleteCollection, normalizeDocument, renameCollection } from "@/lib/backend";
import type { PdfDocument } from "@/lib/types";

export default function CollectionDetailPage() {
  const params = useParams<{ id: string }>();
  const id = typeof params.id === "string" ? params.id : "";
  const router = useRouter();
  const { toast } = useToast();
  const [name, setName] = useState("Collection");
  const [docs, setDocs] = useState<PdfDocument[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const reqIdRef = useRef(0);
  const busyRef = useRef(false);

  const load = useCallback(async () => {
    if (!id) {
      setError("Collection not found.");
      setLoading(false);
      return;
    }
    const reqId = ++reqIdRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await apiFetch<{ collection: Record<string, unknown>; documents: Array<Record<string, unknown>> }>(
        `/api/v1/collections/${encodeURIComponent(id)}`,
      );
      if (reqId !== reqIdRef.current) return;
      setName(String(res.collection.name || "Collection"));
      setDocs((res.documents || []).map((d) => normalizeDocument(d)));
    } catch (err) {
      if (reqId !== reqIdRef.current) return;
      const msg = (err as Error).message || "Collection not found.";
      setError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === reqIdRef.current) setLoading(false);
    }
  }, [id, toast]);

  useEffect(() => {
    void load();
  }, [load]);

  const startChat = async () => {
    if (!id || busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    try {
      const res = await createConversation({
        scope_mode: "collection",
        collection_id: id,
        document_ids: [],
        title: name,
      });
      router.push(`/chat/${res.conversation.id}`);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  if (!loading && error) {
    return (
      <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
        <Link href="/library" className="inline-flex items-center gap-1.5 text-[13px] font-semibold text-[var(--accent)] hover:underline">
          <ArrowLeft className="h-3.5 w-3.5" /> Library
        </Link>
        <EmptyState
          icon={<FileText className="h-6 w-6" />}
          title="Collection unavailable"
          description={error}
          action={
            <div className="flex flex-wrap justify-center gap-2">
              {id ? (
                <button
                  type="button"
                  onClick={() => void load()}
                  className="ios-btn-secondary rounded-full px-5 py-2 text-[13.5px]"
                >
                  Retry
                </button>
              ) : null}
              <Link href="/library" className="ios-btn-primary rounded-full px-5 py-2 text-[13.5px]">
                Back to Library
              </Link>
            </div>
          }
        />
      </div>
    );
  }

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <Link href="/library" className="inline-flex items-center gap-1.5 text-[13px] font-semibold text-[var(--accent)] hover:underline">
            <ArrowLeft className="h-3.5 w-3.5" /> Library
          </Link>
          <h1 className="mt-2 text-[30px] font-bold tracking-tight">{name}</h1>
          <p className="text-[13.5px] text-[var(--text-secondary)]">{docs.length} document{docs.length === 1 ? "" : "s"}</p>
        </div>
        <div className="flex items-center gap-2">
          <button
            disabled={busy || loading}
            onClick={() => setRenameOpen(true)}
            className="ios-btn-secondary rounded-full px-4 py-2 text-[13px] disabled:opacity-50"
          >
            Rename
          </button>
          <button
            disabled={busy || loading}
            onClick={async () => {
              if (busyRef.current || !window.confirm("Delete this collection? Documents stay in your library.")) return;
              busyRef.current = true;
              setBusy(true);
              try {
                await deleteCollection(id);
                router.replace("/library");
              } catch (err) {
                toast((err as Error).message, "error");
              } finally {
                busyRef.current = false;
                setBusy(false);
              }
            }}
            className="rounded-full bg-[var(--danger-soft)] px-4 py-2 text-[13px] font-semibold text-[var(--danger)] disabled:opacity-50"
          >
            Delete
          </button>
          <button disabled={busy || loading} onClick={() => void startChat()} className="ios-btn-primary rounded-full px-5 py-2 text-[13.5px] disabled:opacity-50">
            Chat with collection
          </button>
        </div>
      </div>
      {loading ? (
        <div className="ios-card h-32 animate-pulse" />
      ) : docs.length === 0 ? (
        <EmptyState icon={<FileText className="h-6 w-6" />} title="No documents in this collection" description="Move documents into this collection from the Library." />
      ) : (
        <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
          {docs.map((doc) => (
            <div key={doc.id} className="flex items-center gap-3 px-4 py-3">
              <FileText className="h-4 w-4 shrink-0 text-[var(--accent)]" />
              <div className="min-w-0 flex-1">
                <p className="truncate text-[14px] font-semibold">{doc.title}</p>
                <p className="text-[11.5px] text-[var(--text-tertiary)]">{doc.page_count} pages · {doc.chunk_count || 0} chunks</p>
              </div>
              <StatusBadge status={doc.status} isScanned={doc.is_scanned} />
            </div>
          ))}
        </div>
      )}
      <PromptDialog
        open={renameOpen}
        onClose={() => setRenameOpen(false)}
        title="Rename collection"
        defaultValue={name}
        required
        confirmLabel="Save"
        onSubmit={async (value) => {
          if (busyRef.current) return;
          const next = value.trim();
          if (!next || next === name) {
            setRenameOpen(false);
            return;
          }
          busyRef.current = true;
          setBusy(true);
          try {
            await renameCollection(id, next);
            setName(next);
            setRenameOpen(false);
            toast("Collection renamed", "success");
          } catch (err) {
            toast((err as Error).message, "error");
          } finally {
            busyRef.current = false;
            setBusy(false);
          }
        }}
      />
    </div>
  );
}
