"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Check, FileText, GitCompareArrows, Layers, MessageSquarePlus } from "lucide-react";
import { useToast } from "@/components/providers";
import { EmptyState, SegmentedControl } from "@/components/ui/primitives";
import { createConversation, listCollections, listDocuments } from "@/lib/backend";
import type { Collection, PdfDocument } from "@/lib/types";
import { cn, formatBytes } from "@/lib/utils";

export default function NewChatLauncherPage() {
  const router = useRouter();
  const { toast } = useToast();
  const [docs, setDocs] = useState<PdfDocument[]>([]);
  const [collections, setCollections] = useState<Collection[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [scopeMode, setScopeMode] = useState<"selected" | "collection" | "all">("selected");
  const [selectedDocIds, setSelectedDocIds] = useState<string[]>([]);
  const [selectedCollId, setSelectedCollId] = useState<string>("");
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    let cancelled = false;
    Promise.all([listDocuments({ status: "ready" }), listCollections()])
      .then(([d, c]) => {
        if (cancelled) return;
        setDocs(d.documents);
        setCollections(c.collections);
        setSelectedDocIds(d.documents.slice(0, 2).map((x) => x.id));
        if (c.collections[0]) setSelectedCollId(c.collections[0].id);
        setLoadError(null);
      })
      .catch((err) => {
        if (cancelled) return;
        const msg = (err as Error).message || "Failed to load documents and collections.";
        setLoadError(msg);
        toast(msg, "error");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [toast]);

  const toggleDoc = (id: string) => {
    setSelectedDocIds((p) => (p.includes(id) ? p.filter((x) => x !== id) : [...p, id]));
  };

  const launch = async (compare = false) => {
    if (creating) return;
    if (scopeMode === "selected" && selectedDocIds.length === 0) {
      toast("Select at least one PDF, or switch scope to All Library.", "error");
      return;
    }
    if (scopeMode === "collection" && !selectedCollId) {
      toast("Select a collection before starting a chat.", "error");
      return;
    }
    if (scopeMode === "all" && docs.length === 0) {
      toast("Upload and index at least one PDF first.", "error");
      return;
    }
    setCreating(true);
    try {
      const res = await createConversation({
        title: compare ? `Compare ${selectedDocIds.length} PDFs` : undefined,
        scope_mode: scopeMode,
        collection_id: scopeMode === "collection" ? selectedCollId : null,
        document_ids: scopeMode === "selected" ? selectedDocIds : [],
      });
      router.push(`/chat/${res.conversation.id}${compare ? "?prompt=compare" : ""}`);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setCreating(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-4xl px-4 py-8 sm:px-6 space-y-6">
      <div className="text-center">
        <h1 className="apple-title text-[32px] sm:text-[40px]">
          New chat
        </h1>
        <p className="mt-1 text-[14px] text-[var(--text-secondary)]">
          Choose documents to search.
        </p>
      </div>

      <div className="flex justify-center">
        <SegmentedControl
          layoutId="chat-scope-seg"
          value={scopeMode}
          onChange={setScopeMode}
          options={[
            { value: "selected", label: "Selected PDFs" },
            { value: "collection", label: "Collection" },
            { value: "all", label: "All Library" },
          ]}
        />
      </div>

      {loadError ? (
        <div className="ios-card p-6 text-center space-y-2">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{loadError}</p>
        </div>
      ) : loading ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {[1, 2].map((i) => <div key={i} className="ios-card h-20 animate-pulse" />)}
        </div>
      ) : scopeMode === "selected" ? (
        docs.length === 0 ? (
          <EmptyState
            icon={<FileText className="h-6 w-6" />}
            title="No ready PDFs"
            description="Upload and index a PDF in your Library before starting a chat."
            action={<Link href="/library" className="ios-btn-primary rounded-full px-5 py-2 text-[13.5px]">Go to Library</Link>}
          />
        ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {docs.map((doc) => {
            const active = selectedDocIds.includes(doc.id);
            return (
              <button
                key={doc.id}
                type="button"
                onClick={() => toggleDoc(doc.id)}
                className={cn(
                  "ios-card flex items-center gap-3 p-4 text-left transition-all",
                  active && "ring-2 ring-[var(--accent)] border-[var(--accent)]",
                )}
              >
                <div
                  className={cn(
                    "flex h-6 w-6 shrink-0 items-center justify-center rounded-full border",
                    active ? "bg-[var(--accent)] border-[var(--accent)] text-white" : "border-[var(--separator)]",
                  )}
                >
                  {active && <Check className="h-3.5 w-3.5 stroke-[3]" />}
                </div>
                <FileText className="h-5 w-5 shrink-0 text-[var(--danger)]" />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[14.5px] font-semibold">{doc.title}</p>
                  <p className="text-[12px] text-[var(--text-tertiary)] tabular-nums">
                    {doc.page_count}p · {formatBytes(doc.size_bytes)}
                  </p>
                </div>
              </button>
            );
          })}
        </div>
        )
      ) : scopeMode === "collection" ? (
        collections.length === 0 ? (
          <EmptyState
            icon={<Layers className="h-6 w-6" />}
            title="No collections yet"
            description="Create a collection in your Library to chat across grouped PDFs."
            action={<Link href="/library?newCollection=1" className="ios-btn-primary rounded-full px-5 py-2 text-[13.5px]">Create Collection</Link>}
          />
        ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {collections.map((c) => (
            <button
              key={c.id}
              type="button"
              onClick={() => setSelectedCollId(c.id)}
              className={cn(
                "ios-card flex items-center gap-3 p-4 text-left transition",
                selectedCollId === c.id && "ring-2 ring-[var(--accent)]",
              )}
            >
              <div
                className="flex h-10 w-10 items-center justify-center rounded-xl"
                style={{ backgroundColor: `${c.color}20`, color: c.color }}
              >
                <Layers className="h-5 w-5" />
              </div>
              <div>
                <p className="text-[15px] font-semibold">{c.name}</p>
                <p className="text-[12px] text-[var(--text-tertiary)]">{c.doc_count} PDFs</p>
              </div>
            </button>
          ))}
        </div>
        )
      ) : (
        <div className="ios-card p-6 text-center">
          <p className="text-[15px] font-semibold">Search across all {docs.length} ready PDFs</p>
          <p className="mt-1 text-[13px] text-[var(--text-secondary)]">
            {docs.length === 0
              ? "Upload and index PDFs in your Library first."
              : "Reciprocal Rank Fusion balances dense semantic similarity and exact keyword matches across your entire library."}
          </p>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-center gap-3 pt-2">
        <button
          disabled={
            creating ||
            loading ||
            (scopeMode === "selected" && selectedDocIds.length === 0) ||
            (scopeMode === "collection" && !selectedCollId) ||
            (scopeMode === "all" && docs.length === 0)
          }
          onClick={() => void launch(false)}
          className="ios-btn-primary inline-flex items-center gap-2 px-6 py-3 text-[15px] disabled:opacity-40"
        >
          <MessageSquarePlus className="h-4.5 w-4.5" />
          {creating ? "Starting…" : "Start chat"}
        </button>
        {scopeMode === "selected" && selectedDocIds.length >= 2 && (
          <button
            disabled={creating}
            onClick={() => void launch(true)}
            className="ios-btn-secondary inline-flex items-center gap-2 px-5 py-3 text-[14.5px] disabled:opacity-40"
          >
            <GitCompareArrows className="h-4.5 w-4.5 text-[var(--accent)]" />
            Compare {selectedDocIds.length} PDFs
          </button>
        )}
      </div>
    </div>
  );
}
