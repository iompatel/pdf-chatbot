"use client";

import React, { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Bookmark, Download, FileText, Loader2, Minus, Plus } from "lucide-react";
import { useToast } from "@/components/providers";
import { EmptyState, SegmentedControl } from "@/components/ui/primitives";
import {
  bookmarkQAItem,
  deleteQABank,
  downloadQABankExport,
  generateQABank,
  generateQuizFromQABank,
  getQABank,
  listDocuments,
  listQABanks,
} from "@/lib/backend";
import type { PdfDocument, QABank, QAItem } from "@/lib/types";
import { cn } from "@/lib/utils";

function QAPageInner() {
  const router = useRouter();
  const params = useSearchParams();
  const { toast } = useToast();

  const [docs, setDocs] = useState<PdfDocument[]>([]);
  const [banks, setBanks] = useState<QABank[]>([]);
  const [activeBank, setActiveBank] = useState<QABank | null>(null);
  const [selectedDocId, setSelectedDocId] = useState<string>("all");
  const [style, setStyle] = useState<"detailed" | "short" | "flashcards">("detailed");
  const [generating, setGenerating] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [creatingQuiz, setCreatingQuiz] = useState(false);
  const [bookmarkingId, setBookmarkingId] = useState<string | null>(null);

  const [revealMode, setRevealMode] = useState<"reveal" | "hide">("reveal");
  const [openIds, setOpenIds] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const bankReqIdRef = useRef(0);
  const actionRef = useRef(false);
  const bookmarkRef = useRef(false);

  const reqBank = params.get("bank");

  const applyBankDetail = useCallback((bank: QABank) => {
    setActiveBank(bank);
    const firstId = bank.items?.[0]?.id;
    setOpenIds(firstId ? { [firstId]: true } : {});
    setRevealMode("hide");
  }, []);

  const loadBankDetail = useCallback(async (bankId: string) => {
    const reqId = ++bankReqIdRef.current;
    try {
      const res = await getQABank(bankId);
      if (reqId !== bankReqIdRef.current) return;
      applyBankDetail(res.bank);
    } catch (err) {
      if (reqId !== bankReqIdRef.current) return;
      toast((err as Error).message, "error");
    }
  }, [applyBankDetail, toast]);

  const loadInitial = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      if (reqBank) {
        const [dRes, bRes, detailRes] = await Promise.all([
          listDocuments({ status: "ready" }),
          listQABanks(),
          getQABank(reqBank).catch(() => null),
        ]);
        setDocs(dRes.documents);
        setBanks(bRes.banks);
        if (detailRes) {
          applyBankDetail(detailRes.bank);
        } else if (bRes.banks[0]?.id) {
          await loadBankDetail(bRes.banks[0].id);
        }
      } else {
        const [dRes, bRes] = await Promise.all([
          listDocuments({ status: "ready" }),
          listQABanks().then(async (res) => {
            const firstId = res.banks[0]?.id;
            const detail = firstId ? await getQABank(firstId).catch(() => null) : null;
            return { res, detail };
          }),
        ]);
        setDocs(dRes.documents);
        setBanks(bRes.res.banks);
        if (bRes.detail) applyBankDetail(bRes.detail.bank);
      }
    } catch (err) {
      const msg = (err as Error).message || "Failed to load Q&A workspace";
      setLoadError(msg);
      toast(msg, "error");
    } finally {
      setLoading(false);
    }
  }, [reqBank, applyBankDetail, loadBankDetail, toast]);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  const handleGenerate = async () => {
    if (actionRef.current) return;
    const docIds = selectedDocId === "all" ? docs.map((d) => d.id) : [selectedDocId];
    if (docIds.length === 0) {
      toast("Upload and index a PDF before extracting Q&As.", "info");
      return;
    }
    actionRef.current = true;
    setGenerating(true);
    try {
      const res = await generateQABank(docIds, style, 40);
      setBanks((prev) => [res.bank, ...prev]);
      setActiveBank(res.bank);
      setRevealMode("reveal");
      const nextOpen: Record<string, boolean> = {};
      (res.bank.items || []).forEach((it) => { nextOpen[it.id] = true; });
      setOpenIds(nextOpen);
      toast(`Extracted ${res.bank.total_items} Q&As across ${res.bank.total_pages} pages!`, "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      actionRef.current = false;
      setGenerating(false);
    }
  };

  const handleToggleItem = (id: string) => {
    setOpenIds((p) => ({ ...p, [id]: !p[id] }));
  };

  const handleRevealChange = (m: "reveal" | "hide") => {
    setRevealMode(m);
    if (!activeBank?.items) return;
    const next: Record<string, boolean> = {};
    if (m === "reveal") {
      activeBank.items.forEach((it) => { next[it.id] = true; });
    }
    setOpenIds(next);
  };

  const handleBookmark = async (item: QAItem) => {
    if (bookmarkRef.current) return;
    bookmarkRef.current = true;
    const next = !item.bookmarked;
    setBookmarkingId(item.id);
    try {
      await bookmarkQAItem(item.id, next);
      setActiveBank((prev) =>
        prev
          ? { ...prev, items: prev.items?.map((x) => (x.id === item.id ? { ...x, bookmarked: next } : x)) }
          : prev,
      );
      toast(next ? "Bookmarked Q&A" : "Removed bookmark", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      bookmarkRef.current = false;
      setBookmarkingId(null);
    }
  };

  const handleExport = async (fmt: "pdf" | "md") => {
    if (!activeBank || actionRef.current) return;
    actionRef.current = true;
    setExporting(true);
    try {
      await downloadQABankExport(activeBank.id, fmt, activeBank.title);
      toast(`Exported Q&A bank as .${fmt}`, "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      actionRef.current = false;
      setExporting(false);
    }
  };

  const handleCreateQuiz = async () => {
    if (!activeBank || actionRef.current) return;
    actionRef.current = true;
    setCreatingQuiz(true);
    try {
      const res = await generateQuizFromQABank(activeBank.id);
      toast("Created quiz from this Q&A bank!", "success");
      router.push(`/quiz?quizId=${res.quiz.id}`);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      actionRef.current = false;
      setCreatingQuiz(false);
    }
  };

  const handleDeleteBank = async () => {
    if (!activeBank || actionRef.current) return;
    if (!window.confirm(`Delete Q&A bank “${activeBank.title}”?`)) return;
    actionRef.current = true;
    setDeleting(true);
    const deleteId = activeBank.id;
    try {
      await deleteQABank(deleteId);
      const remaining = banks.filter((b) => b.id !== deleteId);
      setBanks(remaining);
      setActiveBank(null);
      if (remaining[0]) await loadBankDetail(remaining[0].id);
      toast("Q&A bank deleted", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      actionRef.current = false;
      setDeleting(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">
          Q&amp;A
        </h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
          Extract questions and answers from a PDF.
        </p>
      </div>

      <div className="ios-card flex flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="text-[15px] font-bold tracking-tight">All Q&amp;A Bank</span>
          <select
            value={selectedDocId}
            onChange={(e) => setSelectedDocId(e.target.value)}
            aria-label="Select source PDF"
            className="rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[12.5px] font-semibold outline-none"
          >
            <option value="all">Source: All PDFs</option>
            {docs.map((d) => (
              <option key={d.id} value={d.id}>{d.title}</option>
            ))}
          </select>
          <select
            value={style}
            onChange={(e) => setStyle(e.target.value as typeof style)}
            aria-label="Select Q&A style"
            className="rounded-full bg-[var(--bg-secondary)] px-3 py-1.5 text-[12.5px] font-semibold outline-none"
          >
            <option value="detailed">Detailed</option>
            <option value="short">Short Answers</option>
            <option value="flashcards">Flashcards</option>
          </select>
          <button
            disabled={generating || docs.length === 0}
            onClick={() => void handleGenerate()}
            className="inline-flex items-center gap-1.5 rounded-full bg-[var(--accent-soft)] px-3.5 py-1.5 text-[12.5px] font-semibold text-[var(--accent)] hover:bg-[var(--accent)] hover:text-white transition disabled:opacity-40"
          >
            {generating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
            Extract All
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl
            layoutId="qa-reveal-seg"
            value={revealMode}
            onChange={handleRevealChange}
            options={[
              { value: "reveal", label: "Reveal all" },
              { value: "hide", label: "Hide all" },
            ]}
          />
          <button onClick={() => void handleExport("pdf")} disabled={!activeBank || exporting} className="ios-btn-secondary inline-flex items-center gap-1 rounded-full px-3 py-1.5 text-[12.5px] font-semibold disabled:opacity-40">
            <Download className="h-3.5 w-3.5" />
            PDF
          </button>
          <button onClick={() => void handleExport("md")} disabled={!activeBank || exporting} className="ios-btn-secondary rounded-full px-3 py-1.5 text-[12.5px] font-semibold disabled:opacity-40">
            MD
          </button>
          <button
            onClick={() => void handleDeleteBank()}
            disabled={!activeBank || deleting}
            className="rounded-full bg-[var(--danger-soft)] px-3 py-1.5 text-[12.5px] font-semibold text-[var(--danger)] disabled:opacity-40"
          >
            {deleting ? "Deleting…" : "Delete"}
          </button>
          <button onClick={() => void handleCreateQuiz()} disabled={!activeBank || creatingQuiz} className="ios-btn-primary rounded-full px-4 py-1.5 text-[12.5px] disabled:opacity-40">
            {creatingQuiz ? "Creating…" : "Create Quiz"}
          </button>
        </div>
      </div>

      {/* Bank Switcher Pills */}
      {banks.length > 1 && (
        <div className="flex items-center gap-2 overflow-x-auto pb-1">
          {banks.map((b) => (
            <button
              key={b.id}
              onClick={() => void loadBankDetail(b.id)}
              className={cn(
                "shrink-0 rounded-full px-3.5 py-1.5 text-[12px] font-semibold border transition",
                activeBank?.id === b.id
                  ? "bg-[var(--accent)] text-white border-transparent"
                  : "bg-[var(--bg-surface)] text-[var(--text-secondary)] border-[var(--separator)]",
              )}
            >
              {b.title} ({b.total_items})
            </button>
          ))}
        </div>
      )}

      {activeBank && (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-2xl bg-[var(--accent-soft)] border border-[var(--accent)]/15 px-5 py-3.5">
          <p className="text-[13.5px] font-semibold text-[var(--accent)] tabular-nums">
            Scanned {activeBank.total_pages}/{activeBank.total_pages} pages · {activeBank.total_items} Q&amp;As generated
          </p>
          <div className="h-1.5 w-full sm:w-64 overflow-hidden rounded-full bg-[var(--bg-surface)] border border-[var(--separator)]">
            <div className="h-full w-full rounded-full bg-[var(--success)]" />
          </div>
        </div>
      )}

      {/* Collapsible Q&A Accordion Cards */}
      {loading ? (
        <div className="space-y-3">
          {[1, 2, 3].map((i) => <div key={i} className="ios-card h-20 animate-pulse" />)}
        </div>
      ) : loadError && !activeBank ? (
        <div className="ios-card p-6 text-center space-y-3">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{loadError}</p>
          <button
            type="button"
            onClick={() => void loadInitial()}
            className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold"
          >
            Retry
          </button>
        </div>
      ) : !activeBank || !activeBank.items?.length ? (
        <EmptyState
          icon={<FileText className="h-6 w-6" />}
          title="No Q&A banks yet"
          description="Pick a PDF and select Extract All."
        />
      ) : (
        <div className="space-y-3">
          {activeBank.items.map((item) => {
            const isOpen = !!openIds[item.id];
            return (
              <div key={item.id} className="ios-card overflow-hidden">
                <button
                  onClick={() => handleToggleItem(item.id)}
                  className="flex w-full items-center justify-between gap-3 px-5 py-4 text-left"
                >
                  <div className="min-w-0 flex-1">
                    <p className="text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
                      {item.section_title || `Page ${item.page_number}`} · {item.document_name}
                    </p>
                    <h3 className="mt-0.5 text-[15.5px] font-semibold tracking-tight leading-snug">
                      {item.question}
                    </h3>
                  </div>
                  <div className="flex shrink-0 items-center gap-2.5">
                    <span className="rounded-full bg-[var(--accent)] px-3 py-1 text-[11.5px] font-semibold text-white tabular-nums">
                      Page {item.page_number}
                    </span>
                    <span className="text-[var(--text-tertiary)]">
                      {isOpen ? <Minus className="h-4 w-4" /> : <Plus className="h-4 w-4" />}
                    </span>
                  </div>
                </button>
                {isOpen && (
                  <div className="border-t border-[var(--separator)] px-5 pb-4 pt-3 space-y-2.5">
                    <p className="text-[14px] leading-relaxed text-[var(--text-primary)]">{item.answer}</p>
                    <div className="flex items-center justify-between gap-3 pt-1">
                      <p className="truncate text-[12px] text-[var(--text-tertiary)]">
                        Source · {item.document_name}, p. {item.page_number}: &ldquo;{item.quote}&rdquo;
                      </p>
                      <button
                        disabled={bookmarkingId === item.id}
                        onClick={() => void handleBookmark(item)}
                        className={cn(
                          "inline-flex shrink-0 items-center gap-1 rounded-full px-2.5 py-1 text-[11.5px] font-semibold disabled:opacity-50",
                          item.bookmarked ? "bg-[var(--warning-soft)] text-[var(--warning)]" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]",
                        )}
                      >
                        <Bookmark className="h-3 w-3" />
                        {item.bookmarked ? "Saved" : "Save"}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

export default function AllQAPage() {
  return (
    <Suspense fallback={<div className="p-8 text-[14px] text-[var(--text-tertiary)]">Loading All Q&amp;A...</div>}>
      <QAPageInner />
    </Suspense>
  );
}
