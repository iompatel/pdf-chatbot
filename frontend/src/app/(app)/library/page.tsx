"use client";

import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useRouter, useSearchParams } from "next/navigation";
import { AnimatePresence, motion } from "motion/react";
import {
  Check,
  FileText,
  FolderPlus,
  Grid2x2,
  List,
  Search,
  Upload,
} from "lucide-react";
import { useAuth, useToast } from "@/components/providers";
import { EmptyState, ModalSheet, PromptDialog, StatusBadge } from "@/components/ui/primitives";
import SaveButton from "@/components/kokonutui/save-button";

const MultiPdfDropzone = dynamic(
  () => import("@/components/pdf/MultiPdfDropzone").then((m) => m.MultiPdfDropzone),
  {
    ssr: false,
    loading: () => (
      <div className="h-36 animate-pulse rounded-[24px] bg-[var(--bg-secondary)]" />
    ),
  },
);
import {
  createCollection,
  createConversation,
  deleteDocuments,
  downloadDocumentsZip,
  generateQABank,
  generateQuiz,
  importDocumentFromUrl,
  listCollections,
  listDocuments,
  unlockDocument,
  updateDocument,
} from "@/lib/backend";
import type { Collection, PdfDocument } from "@/lib/types";
import { cn, formatBytes } from "@/lib/utils";

function LibraryInner() {
  const router = useRouter();
  const params = useSearchParams();
  const { toast } = useToast();
  const { system } = useAuth();

  const [docs, setDocs] = useState<PdfDocument[]>([]);
  const [collections, setCollections] = useState<Collection[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState(false);
  const [unlockDoc, setUnlockDoc] = useState<PdfDocument | null>(null);
  const [renameDoc, setRenameDoc] = useState<PdfDocument | null>(null);
  const [importOpen, setImportOpen] = useState(false);

  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [collFilter, setCollFilter] = useState(params.get("collection") || "all");
  const [sort, setSort] = useState("newest");
  const [viewMode, setViewMode] = useState<"grid" | "list">("grid");

  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [uploadOpen, setUploadOpen] = useState(params.get("upload") === "1");
  const [newCollOpen, setNewCollOpen] = useState(params.get("newCollection") === "1");
  const [newCollName, setNewCollName] = useState("");
  const loadReqIdRef = useRef(0);
  const collReqIdRef = useRef(0);
  const docsAbortRef = useRef<AbortController | null>(null);
  const pollDelayRef = useRef(2000);
  const busyActionRef = useRef(false);

  const paramCollection = params.get("collection");
  const paramUpload = params.get("upload");
  const paramNewCollection = params.get("newCollection");
  useEffect(() => {
    setCollFilter(paramCollection || "all");
  }, [paramCollection]);
  useEffect(() => {
    if (paramUpload === "1") setUploadOpen(true);
  }, [paramUpload]);
  useEffect(() => {
    if (paramNewCollection === "1") setNewCollOpen(true);
  }, [paramNewCollection]);

  useEffect(() => {
    const trimmed = query.trim();
    if (!trimmed) {
      setDebouncedQuery("");
      return;
    }
    const t = window.setTimeout(() => setDebouncedQuery(trimmed), 200);
    return () => window.clearTimeout(t);
  }, [query]);

  const loadCollections = useCallback(async () => {
    const reqId = ++collReqIdRef.current;
    try {
      const cRes = await listCollections();
      if (reqId !== collReqIdRef.current) return;
      setCollections(cRes.collections);
    } catch (err) {
      if (reqId !== collReqIdRef.current) return;
      toast((err as Error).message || "Failed to load collections", "error");
    }
  }, [toast]);

  const loadDocuments = useCallback(async (opts?: { silent?: boolean }) => {
    docsAbortRef.current?.abort();
    const controller = new AbortController();
    docsAbortRef.current = controller;
    const reqId = ++loadReqIdRef.current;
    if (!opts?.silent) setLoadError(null);
    try {
      const dRes = await listDocuments(
        {
          search: debouncedQuery,
          collection_id: collFilter !== "all" ? collFilter : null,
          sort,
        },
        controller.signal,
      );
      if (reqId !== loadReqIdRef.current) return;
      setDocs(dRes.documents);
      setLoadError(null);
    } catch (err) {
      if ((err as Error).name === "AbortError" || reqId !== loadReqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load library";
      if (!opts?.silent) {
        setLoadError(msg);
        toast(msg, "error");
      }
    } finally {
      if (reqId === loadReqIdRef.current) setLoading(false);
    }
  }, [debouncedQuery, collFilter, sort, toast]);

  const loadAll = useCallback(async () => {
    await Promise.all([loadDocuments(), loadCollections()]);
  }, [loadDocuments, loadCollections]);

  useEffect(() => {
    void loadCollections();
  }, [loadCollections]);

  useEffect(() => {
    void loadDocuments();
    return () => {
      docsAbortRef.current?.abort();
    };
  }, [loadDocuments]);

  useEffect(() => {
    const onRealtime = (event: Event) => {
      const detail = (event as CustomEvent<{ type?: string }>).detail;
      if (detail?.type === "document.updated") {
        void loadDocuments({ silent: true });
      } else if (detail?.type === "collection.updated") {
        void loadCollections();
        void loadDocuments({ silent: true });
      }
    };
    window.addEventListener("pdfchat:realtime", onRealtime);
    return () => window.removeEventListener("pdfchat:realtime", onRealtime);
  }, [loadDocuments, loadCollections]);

  const hasProcessing = useMemo(
    () => docs.some((doc) => ["queued", "parsing", "ocr", "indexing"].includes(doc.status)),
    [docs],
  );
  useEffect(() => {
    if (!hasProcessing) {
      pollDelayRef.current = 2000;
      return;
    }
    let stopped = false;
    let timerId: number | null = null;

    const clearTimer = () => {
      if (timerId !== null) {
        window.clearTimeout(timerId);
        timerId = null;
      }
    };

    const scheduleNext = () => {
      clearTimer();
      if (stopped || document.visibilityState !== "visible") return;
      const delay = pollDelayRef.current;
      timerId = window.setTimeout(async () => {
        timerId = null;
        if (stopped || document.visibilityState !== "visible") return;
        await loadDocuments({ silent: true });
        pollDelayRef.current = Math.min(15000, Math.round(pollDelayRef.current * 1.5));
        scheduleNext();
      }, delay);
    };

    const handleVisibility = () => {
      if (stopped) return;
      if (document.visibilityState !== "visible") {
        clearTimer();
        return;
      }
      pollDelayRef.current = 2000;
      void loadDocuments({ silent: true });
      scheduleNext();
    };

    document.addEventListener("visibilitychange", handleVisibility);
    scheduleNext();
    return () => {
      stopped = true;
      clearTimer();
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, [hasProcessing, loadDocuments]);

  const handleUnlock = (doc: PdfDocument) => {
    setUnlockDoc(doc);
  };

  const unlockWithPassword = async (doc: PdfDocument, password: string) => {
    if (!password || busyActionRef.current) return;
    busyActionRef.current = true;
    setBusyAction(true);
    try {
      const updated = await unlockDocument(doc.id, password);
      setUnlockDoc(null);
      setDocs((prev) => prev.map((d) => (d.id === doc.id ? updated : d)));
      pollDelayRef.current = 2000;
      toast("Document unlocked and queued for indexing", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const handleRename = (doc: PdfDocument) => {
    setRenameDoc(doc);
  };

  const renameDocumentTo = async (doc: PdfDocument, title: string) => {
    const trimmed = title.trim();
    if (!trimmed || trimmed === doc.title) {
      setRenameDoc(null);
      return;
    }
    if (busyActionRef.current) return;
    busyActionRef.current = true;
    setBusyAction(true);
    try {
      const updated = await updateDocument(doc.id, { title: trimmed });
      setRenameDoc(null);
      setDocs((prev) => prev.map((d) => (d.id === doc.id ? updated : d)));
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const handleImportUrl = () => {
    setImportOpen(true);
  };

  const importFromUrl = async (url: string) => {
    if (!url.trim() || busyActionRef.current) return;
    busyActionRef.current = true;
    setBusyAction(true);
    try {
      await importDocumentFromUrl(url.trim(), collFilter !== "all" ? collFilter : null);
      setImportOpen(false);
      pollDelayRef.current = 2000;
      toast("Import started", "success");
      await loadAll();
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const handleZip = async () => {
    if (selectedIds.length === 0 || busyActionRef.current) return;
    busyActionRef.current = true;
    setBusyAction(true);
    try {
      await downloadDocumentsZip(selectedIds);
      toast("ZIP download started", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const handleCardKeyDown = (e: React.KeyboardEvent, id: string) => {
    if (e.target !== e.currentTarget) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      toggleSelect(id);
    }
  };

  const handleStartChat = async (ids: string[], compare = false) => {
    if (busyActionRef.current) return;
    busyActionRef.current = true;
    setBusyAction(true);
    try {
      const res = await createConversation({
        title: compare ? `Compare ${ids.length} PDFs` : undefined,
        scope_mode: "selected",
        document_ids: ids,
      });
      router.push(`/chat/${res.conversation.id}${compare ? "?prompt=compare" : ""}`);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const handleExtractAllQA = async (ids: string[]) => {
    if (busyActionRef.current) return;
    busyActionRef.current = true;
    setBusyAction(true);
    try {
      const res = await generateQABank(ids, "detailed", 36);
      toast(`Generated ${res.bank.total_items} Q&As!`, "success");
      router.push(`/qa?bank=${res.bank.id}`);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const handleCreateQuiz = async (ids: string[]) => {
    if (busyActionRef.current) return;
    busyActionRef.current = true;
    setBusyAction(true);
    try {
      const res = await generateQuiz({
        document_ids: ids,
        count: 10,
        difficulty: "mixed",
        quiz_type: "mcq",
      });
      toast("Quiz ready!", "success");
      router.push(`/quiz?quizId=${res.quiz.id}`);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const handleBatchDelete = async () => {
    if (busyActionRef.current || !window.confirm(`Delete ${selectedIds.length} selected PDF(s)?`)) return;
    busyActionRef.current = true;
    setBusyAction(true);
    const idsToDelete = [...selectedIds];
    const deleteSet = new Set(idsToDelete);
    try {
      await deleteDocuments(idsToDelete);
      const removedByColl = new Map<string, number>();
      for (const doc of docs) {
        if (deleteSet.has(doc.id) && doc.collection_id) {
          removedByColl.set(doc.collection_id, (removedByColl.get(doc.collection_id) || 0) + 1);
        }
      }
      setDocs((prev) => prev.filter((d) => !deleteSet.has(d.id)));
      if (removedByColl.size > 0) {
        setCollections((prev) =>
          prev.map((c) => {
            const dec = removedByColl.get(c.id);
            return dec ? { ...c, doc_count: Math.max(0, c.doc_count - dec) } : c;
          }),
        );
      }
      toast(`Deleted ${idsToDelete.length} PDF(s)`, "info");
      setSelectedIds([]);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const handleCreateCollection = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busyActionRef.current || !newCollName.trim()) return;
    busyActionRef.current = true;
    setBusyAction(true);
    try {
      const created = await createCollection({ name: newCollName.trim(), color: "#0071E3" });
      setCollections((prev) =>
        prev.some((c) => c.id === created.collection.id) ? prev : [...prev, created.collection],
      );
      toast("Collection created", "success");
      setNewCollName("");
      setNewCollOpen(false);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const pendingCollectionName = useRef("");

  const handleAssignCollection = async (doc: PdfDocument, collectionId: string | null) => {
    if (busyActionRef.current) return;
    busyActionRef.current = true;
    setBusyAction(true);
    try {
      let targetId = collectionId;
      let createdCollection: Collection | null = null;
      if (targetId && !collections.some((c) => c.id === targetId)) {
        const name = pendingCollectionName.current.trim();
        pendingCollectionName.current = "";
        if (!name) {
          toast("Create the collection from the Library toolbar first.", "info");
          return;
        }
        const created = await createCollection({ name, color: "#0071E3" });
        createdCollection = created.collection;
        targetId = created.collection.id;
      }
      const updated = await updateDocument(doc.id, { collection_id: targetId });
      const prevCollId = doc.collection_id;
      if (createdCollection) {
        setCollections((prev) => [
          ...prev.map((c) =>
            c.id === prevCollId ? { ...c, doc_count: Math.max(0, c.doc_count - 1) } : c,
          ),
          { ...createdCollection, doc_count: 1 },
        ]);
      } else if (prevCollId !== targetId) {
        setCollections((prev) =>
          prev.map((c) => {
            if (c.id === prevCollId) return { ...c, doc_count: Math.max(0, c.doc_count - 1) };
            if (c.id === targetId) return { ...c, doc_count: c.doc_count + 1 };
            return c;
          }),
        );
      }
      setDocs((prev) =>
        collFilter !== "all" && targetId !== collFilter
          ? prev.filter((d) => d.id !== doc.id)
          : prev.map((d) => (d.id === doc.id ? updated : d)),
      );
      toast(targetId ? "Saved to collection" : "Removed from collection", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyActionRef.current = false;
      setBusyAction(false);
    }
  };

  const readyCount = useMemo(
    () => docs.filter((d) => d.status === "ready").length,
    [docs],
  );
  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const saveCollections = useMemo(
    () =>
      collections.map((c) => ({
        id: c.id,
        name: c.name,
        count: c.doc_count,
        color: "bg-[var(--bg-secondary)]",
      })),
    [collections],
  );

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">
          Library
        </h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
          Select PDFs to chat, compare, or generate Q&amp;As and quizzes.
        </p>
      </div>

      <div className="ios-card flex flex-wrap items-center gap-2.5 p-3">
        <div className="flex flex-1 flex-wrap items-center gap-1.5 min-w-[200px]">
          <button
            onClick={() => setCollFilter("all")}
            className={cn(
              "rounded-full px-3.5 py-1.5 text-[12.5px] font-semibold transition",
              collFilter === "all" ? "bg-[var(--accent)] text-white" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]",
            )}
          >
            All
          </button>
          {collections.map((c) => (
            <button
              key={c.id}
              onClick={() => setCollFilter(c.id)}
              className={cn(
                "rounded-full px-3.5 py-1.5 text-[12.5px] font-semibold transition",
                collFilter === c.id ? "bg-[var(--accent)] text-white" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]",
              )}
            >
              {c.name}
            </button>
          ))}
          <button
            onClick={() => setNewCollOpen(true)}
            className="rounded-full bg-[var(--bg-secondary)] p-1.5 text-[var(--text-secondary)] hover:text-[var(--accent)]"
            title="New collection"
            aria-label="New collection"
          >
            <FolderPlus className="h-4 w-4" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-tertiary)]" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search PDFs"
              className="ios-input rounded-full py-1.5 pl-8 pr-3 text-[13px] w-40 sm:w-48"
            />
          </div>
          <select
            value={sort}
            onChange={(e) => setSort(e.target.value)}
            className="rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[12.5px] font-semibold outline-none"
          >
            <option value="newest">Recent</option>
            <option value="name">Name</option>
            <option value="pages">Pages</option>
          </select>
          <div className="flex rounded-full bg-[var(--bg-secondary)] p-0.5">
            <button aria-label="Grid view" onClick={() => setViewMode("grid")} className={cn("rounded-full p-1.5", viewMode === "grid" && "bg-[var(--bg-surface)] shadow-sm text-[var(--accent)]")}>
              <Grid2x2 className="h-3.5 w-3.5" />
            </button>
            <button aria-label="List view" onClick={() => setViewMode("list")} className={cn("rounded-full p-1.5", viewMode === "list" && "bg-[var(--bg-surface)] shadow-sm text-[var(--accent)]")}>
              <List className="h-3.5 w-3.5" />
            </button>
          </div>
          <button
            onClick={() => void handleImportUrl()}
            className="ios-btn-secondary inline-flex items-center gap-1.5 rounded-full px-4 py-1.5 text-[13px]"
          >
            Import URL
          </button>
          <button
            onClick={() => setUploadOpen(true)}
            className="ios-btn-primary inline-flex items-center gap-1.5 rounded-full px-4 py-1.5 text-[13px]"
          >
            <Upload className="h-3.5 w-3.5" />
            + Upload PDFs
          </button>
        </div>
      </div>

      <div className="ios-card px-5 py-3.5 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px]">
          <div className="flex flex-wrap items-center gap-4">
            <span className="font-bold">Pipeline</span>
            <span className="inline-flex items-center gap-1.5 text-[var(--text-secondary)]">
              <span className="h-2 w-2 rounded-full bg-[var(--success)]" /> Uploading
            </span>
            <span className="inline-flex items-center gap-1.5 text-[var(--text-secondary)]">
              <span className="h-2 w-2 rounded-full bg-[var(--success)]" /> Parsing
            </span>
            <span className="inline-flex items-center gap-1.5 text-[var(--text-secondary)]">
              <span className="h-2 w-2 rounded-full bg-[var(--accent)]" /> Indexing
            </span>
            <span className="inline-flex items-center gap-1.5 text-[var(--text-secondary)]">
              <span className="h-2 w-2 rounded-full bg-[var(--success)]" /> Ready
            </span>
          </div>
          <span className="tabular-nums font-medium text-[var(--text-tertiary)]">
            {readyCount} of {docs.length} ready
          </span>
        </div>
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-secondary)]">
          <div
            className="h-full rounded-full bg-[var(--accent)] transition-all"
            style={{ width: `${docs.length ? Math.round((readyCount / docs.length) * 100) : 0}%` }}
          />
        </div>
      </div>

      {loading ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4 gap-3 sm:gap-4">
          {[1, 2, 3].map((i) => <div key={i} className="ios-card h-36 animate-pulse" />)}
        </div>
      ) : loadError && docs.length === 0 ? (
        <div className="ios-card p-6 text-center space-y-3">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{loadError}</p>
          <button
            type="button"
            onClick={() => {
              setLoading(true);
              void loadAll();
            }}
            className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold"
          >
            Retry
          </button>
        </div>
      ) : docs.length === 0 ? (
        <EmptyState
          icon={<FileText className="h-6 w-6" />}
          title="No PDFs yet"
          description="Click + Upload PDFs to add study notes, contracts, or research papers."
          action={
            <button onClick={() => setUploadOpen(true)} className="ios-btn-primary rounded-full px-5 py-2.5 text-[14px]">
              Upload PDFs
            </button>
          }
        />
      ) : viewMode === "grid" ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-4 gap-3 sm:gap-4">
          {docs.map((doc) => {
            const selected = selectedSet.has(doc.id);
            return (
              <div
                key={doc.id}
                role="checkbox"
                aria-checked={selected}
                tabIndex={0}
                onClick={() => toggleSelect(doc.id)}
                onKeyDown={(e) => handleCardKeyDown(e, doc.id)}
                className={cn(
                  "ios-card relative flex cursor-pointer items-start gap-3.5 p-4 transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]",
                  selected && "ring-2 ring-[var(--accent)] border-[var(--accent)]",
                )}
              >
                <div className="flex h-16 w-12 shrink-0 flex-col items-center justify-center rounded-xl bg-[var(--bg-secondary)] border border-[var(--separator)]">
                  <div className="space-y-1.5 w-7">
                    <div className="h-0.5 w-full rounded bg-[var(--text-tertiary)]/55" />
                    <div className="h-0.5 w-4/5 rounded bg-[var(--text-tertiary)]/40" />
                    <div className="h-0.5 w-full rounded bg-[var(--text-tertiary)]/40" />
                    <div className="h-0.5 w-2/3 rounded bg-[var(--text-tertiary)]/30" />
                  </div>
                </div>

                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="flex items-start justify-between gap-2">
                    <p className="truncate text-[14.5px] font-semibold leading-tight">{doc.title}</p>
                    <div
                      className={cn(
                        "flex h-5 w-5 shrink-0 items-center justify-center rounded-[6px] border transition",
                        selected ? "bg-[var(--accent)] border-[var(--accent)] text-white" : "border-[var(--separator)] bg-[var(--bg-secondary)]",
                      )}
                    >
                      {selected && <Check className="h-3.5 w-3.5 stroke-[3]" />}
                    </div>
                  </div>
                  <p className="text-[12px] text-[var(--text-tertiary)] tabular-nums">
                    {doc.page_count} pages · {doc.collection_name || "General"}
                  </p>
                  <StatusBadge status={doc.status} isScanned={doc.is_scanned} />
                  {doc.requires_password ? (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleUnlock(doc);
                      }}
                      className="rounded-full bg-[var(--warning-soft)] px-2.5 py-1 text-[11px] font-semibold text-[var(--warning)]"
                    >
                      Unlock PDF
                    </button>
                  ) : null}
                  <div className="flex items-center justify-between gap-2 pt-1" onClick={(e) => e.stopPropagation()}>
                    <p className="text-[11px] text-[var(--text-tertiary)] tabular-nums">
                      {doc.chunk_count || 0} chunks · {formatBytes(doc.size_bytes)}
                    </p>
                    {saveCollections.length > 0 ? (
                      <SaveButton
                        key={`${doc.id}-${saveCollections.length}`}
                        collections={saveCollections}
                        defaultCollection={doc.collection_id || undefined}
                        defaultSaved={Boolean(doc.collection_id)}
                        onSave={(id) => void handleAssignCollection(doc, id)}
                        onMove={(id) => void handleAssignCollection(doc, id)}
                        onRemove={() => void handleAssignCollection(doc, null)}
                        onCollectionCreate={(name) => {
                          pendingCollectionName.current = name;
                        }}
                        className="origin-right scale-[0.78]"
                      />
                    ) : null}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
          {docs.map((doc) => {
            const selected = selectedSet.has(doc.id);
            return (
              <div
                key={doc.id}
                role="checkbox"
                aria-checked={selected}
                tabIndex={0}
                onClick={() => toggleSelect(doc.id)}
                onKeyDown={(e) => handleCardKeyDown(e, doc.id)}
                className="flex cursor-pointer items-center gap-3 px-4 py-3 hover:bg-[var(--bg-secondary)]/55 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)]"
              >
                <div className={cn("flex h-5 w-5 shrink-0 items-center justify-center rounded-[6px] border", selected ? "bg-[var(--accent)] border-[var(--accent)] text-white" : "border-[var(--separator)]")}>
                  {selected && <Check className="h-3.5 w-3.5 stroke-[3]" />}
                </div>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-[14px] font-semibold">{doc.title}</p>
                  <p className="text-[12px] text-[var(--text-tertiary)] tabular-nums">{doc.page_count} pages · {doc.collection_name || "General"} · {formatBytes(doc.size_bytes)}</p>
                </div>
                <div onClick={(e) => e.stopPropagation()} className="shrink-0">
                  {saveCollections.length > 0 ? (
                    <SaveButton
                      key={`list-${doc.id}-${saveCollections.length}`}
                      collections={saveCollections}
                      defaultCollection={doc.collection_id || undefined}
                      defaultSaved={Boolean(doc.collection_id)}
                      onSave={(id) => void handleAssignCollection(doc, id)}
                      onMove={(id) => void handleAssignCollection(doc, id)}
                      onRemove={() => void handleAssignCollection(doc, null)}
                      onCollectionCreate={(name) => {
                        pendingCollectionName.current = name;
                      }}
                      className="origin-right scale-[0.78]"
                    />
                  ) : null}
                </div>
                <StatusBadge status={doc.status} isScanned={doc.is_scanned} />
                {doc.requires_password ? (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      void handleUnlock(doc);
                    }}
                    className="rounded-full bg-[var(--warning-soft)] px-2.5 py-1 text-[11px] font-semibold text-[var(--warning)]"
                  >
                    Unlock
                  </button>
                ) : null}
              </div>
            );
          })}
        </div>
      )}

      <AnimatePresence>
        {selectedIds.length > 0 && (
          <motion.div
            initial={{ opacity: 0, y: 34, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 24, scale: 0.96 }}
            transition={{ type: "spring", stiffness: 400, damping: 32 }}
            className="fixed bottom-20 lg:bottom-6 left-1/2 z-40 flex -translate-x-1/2 flex-wrap items-center justify-center gap-2 ios-glass-strong rounded-[22px] px-5 py-3 max-w-[95vw]"
          >
            <div className="pr-3">
              <p className="text-[13.5px] font-bold tabular-nums">{selectedIds.length} selected</p>
              <button onClick={() => setSelectedIds([])} className="text-[11px] text-[var(--text-tertiary)] hover:underline">
                Clear selection
              </button>
            </div>
            <button disabled={busyAction} onClick={() => handleStartChat(selectedIds, false)} className="ios-btn-primary rounded-full px-4 py-1.5 text-[12.5px]">
              Chat
            </button>
            <button
              disabled={busyAction || selectedIds.length < 2}
              onClick={() => handleStartChat(selectedIds, true)}
              className="rounded-full bg-[var(--accent)] px-4 py-1.5 text-[12.5px] font-semibold text-white disabled:opacity-40"
            >
              Compare
            </button>
            <button disabled={busyAction} onClick={() => handleExtractAllQA(selectedIds)} className="rounded-full bg-[var(--bg-secondary)] px-4 py-1.5 text-[12.5px] font-semibold border border-[var(--separator)] hover:bg-[var(--accent-soft)] hover:text-[var(--accent)]">
              All Q&amp;A
            </button>
            <button disabled={busyAction} onClick={() => handleCreateQuiz(selectedIds)} className="rounded-full bg-[var(--bg-secondary)] px-4 py-1.5 text-[12.5px] font-semibold border border-[var(--separator)] hover:bg-[var(--accent-soft)] hover:text-[var(--accent)]">
              Quiz
            </button>
            <button disabled={busyAction} onClick={() => void handleZip()} className="rounded-full bg-[var(--bg-secondary)] px-4 py-1.5 text-[12.5px] font-semibold border border-[var(--separator)]">
              ZIP
            </button>
            <button disabled={busyAction} onClick={() => { const doc = docs.find((d) => selectedIds.includes(d.id)); if (doc) void handleRename(doc); }} className="rounded-full bg-[var(--bg-secondary)] px-4 py-1.5 text-[12.5px] font-semibold border border-[var(--separator)] disabled:opacity-40" hidden={selectedIds.length !== 1}>
              Rename
            </button>
            <button disabled={busyAction} onClick={handleBatchDelete} className="rounded-full bg-[var(--danger-soft)] px-4 py-1.5 text-[12.5px] font-semibold text-[var(--danger)]">
              Delete
            </button>
          </motion.div>
        )}
      </AnimatePresence>

      <ModalSheet open={uploadOpen} onClose={() => setUploadOpen(false)} title="Upload Multiple PDFs" maxWidth="max-w-xl">
        <MultiPdfDropzone collections={collections} defaultCollectionId={collFilter !== "all" ? collFilter : undefined} maxFileSizeMb={system?.max_upload_mb || 50} onUploaded={() => { pollDelayRef.current = 2000; void loadAll(); }} />
      </ModalSheet>

      <ModalSheet open={newCollOpen} onClose={() => setNewCollOpen(false)} title="New Collection" maxWidth="max-w-md">
        <form onSubmit={handleCreateCollection} className="space-y-4">
          <input required autoFocus value={newCollName} onChange={(e) => setNewCollName(e.target.value)} placeholder="e.g., Research, Contracts, Study Notes" className="ios-input w-full px-3.5 py-2.5 text-[14.5px]" />
          <button type="submit" disabled={busyAction} className="ios-btn-primary w-full rounded-full py-2.5 text-[14.5px] disabled:opacity-50">{busyAction ? "Creating…" : "Create Collection"}</button>
        </form>
      </ModalSheet>

      <PromptDialog
        open={!!unlockDoc}
        onClose={() => setUnlockDoc(null)}
        title={`Unlock “${unlockDoc?.original_name || "document"}”`}
        description="Enter the PDF password to unlock and index it."
        inputType="password"
        placeholder="PDF password"
        required
        confirmLabel="Unlock"
        onSubmit={(value) => (unlockDoc ? unlockWithPassword(unlockDoc, value) : undefined)}
      />
      <PromptDialog
        open={!!renameDoc}
        onClose={() => setRenameDoc(null)}
        title="Rename document"
        defaultValue={renameDoc?.title || ""}
        required
        confirmLabel="Save"
        onSubmit={(value) => (renameDoc ? renameDocumentTo(renameDoc, value) : undefined)}
      />
      <PromptDialog
        open={importOpen}
        onClose={() => setImportOpen(false)}
        title="Import from URL"
        description="Paste a public PDF or document URL."
        inputType="url"
        placeholder="https://example.com/document.pdf"
        required
        confirmLabel="Import"
        onSubmit={(value) => importFromUrl(value)}
      />
    </div>
  );
}

export default function LibraryPage() {
  return (
    <Suspense fallback={<div className="p-8 text-[14px] text-[var(--text-tertiary)]">Loading library...</div>}>
      <LibraryInner />
    </Suspense>
  );
}
