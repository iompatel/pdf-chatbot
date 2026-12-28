"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Search } from "lucide-react";
import { useToast } from "@/components/providers";
import { EmptyState, SegmentedControl } from "@/components/ui/primitives";
import {
  deleteConversation,
  deleteQABank,
  downloadConversationExport,
  listConversations,
  listDocuments,
  listQABanks,
  listQuizAttempts,
  updateConversation,
} from "@/lib/backend";
import type { ConversationSummary, PdfDocument, QABank, QuizAttempt } from "@/lib/types";
import { formatRelativeTime, groupLabelForDate } from "@/lib/utils";

type TabType = "chats" | "qa" | "quizzes";

export default function HistoryPage() {
  const { toast } = useToast();
  const [tab, setTab] = useState<TabType>("chats");
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [docFilter, setDocFilter] = useState("all");

  const [chats, setChats] = useState<ConversationSummary[]>([]);
  const [banks, setBanks] = useState<QABank[]>([]);
  const [attempts, setAttempts] = useState<QuizAttempt[]>([]);
  const [docs, setDocs] = useState<PdfDocument[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const busyRef = useRef(false);
  const chatsReqIdRef = useRef(0);
  const chatsAbortRef = useRef<AbortController | null>(null);
  const banksReqIdRef = useRef(0);
  const attemptsLoadedRef = useRef(false);
  const lastChatsKeyRef = useRef<string | null>(null);
  const lastBanksQueryRef = useRef<string | null>(null);

  useEffect(() => {
    const trimmed = query.trim();
    if (!trimmed) {
      setDebouncedQuery("");
      return;
    }
    const t = window.setTimeout(() => setDebouncedQuery(trimmed), 200);
    return () => window.clearTimeout(t);
  }, [query]);

  useEffect(() => {
    let cancelled = false;
    listDocuments()
      .then((res) => {
        if (!cancelled) setDocs(res.documents);
      })
      .catch((err) => {
        if (!cancelled) toast((err as Error).message, "error");
      });
    return () => {
      cancelled = true;
    };
  }, [toast]);

  const loadChats = useCallback(async (force = false) => {
    const key = `${debouncedQuery}::${docFilter}`;
    if (!force && lastChatsKeyRef.current === key) {
      setLoading(false);
      setLoadError(null);
      return;
    }
    chatsAbortRef.current?.abort();
    const controller = new AbortController();
    chatsAbortRef.current = controller;
    const reqId = ++chatsReqIdRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const cRes = await listConversations(
        {
          search: debouncedQuery,
          document_id: docFilter !== "all" ? docFilter : undefined,
        },
        controller.signal,
      );
      if (reqId !== chatsReqIdRef.current) return;
      lastChatsKeyRef.current = key;
      setChats(cRes.conversations);
    } catch (err) {
      if ((err as Error).name === "AbortError" || reqId !== chatsReqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load chats";
      setLoadError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === chatsReqIdRef.current) setLoading(false);
    }
  }, [debouncedQuery, docFilter, toast]);

  const loadBanks = useCallback(async (force = false) => {
    if (!force && lastBanksQueryRef.current === debouncedQuery) {
      setLoading(false);
      setLoadError(null);
      return;
    }
    const reqId = ++banksReqIdRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const bRes = await listQABanks(debouncedQuery);
      if (reqId !== banksReqIdRef.current) return;
      lastBanksQueryRef.current = debouncedQuery;
      setBanks(bRes.banks);
    } catch (err) {
      if (reqId !== banksReqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load Q&A banks";
      setLoadError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === banksReqIdRef.current) setLoading(false);
    }
  }, [debouncedQuery, toast]);

  const loadAttempts = useCallback(async (force = false) => {
    if (!force && attemptsLoadedRef.current) {
      setLoading(false);
      setLoadError(null);
      return;
    }
    setLoading(true);
    setLoadError(null);
    try {
      const aRes = await listQuizAttempts();
      attemptsLoadedRef.current = true;
      setAttempts(aRes.attempts);
    } catch (err) {
      const msg = (err as Error).message || "Failed to load quiz attempts";
      setLoadError(msg);
      toast(msg, "error");
    } finally {
      setLoading(false);
    }
  }, [toast]);

  const reloadActiveTab = useCallback(() => {
    if (tab === "chats") void loadChats(true);
    else if (tab === "qa") void loadBanks(true);
    else void loadAttempts(true);
  }, [tab, loadChats, loadBanks, loadAttempts]);

  useEffect(() => {
    if (tab === "chats") {
      void loadChats();
      return () => {
        chatsAbortRef.current?.abort();
      };
    }
    if (tab === "qa") {
      void loadBanks();
      return;
    }
    void loadAttempts();
  }, [tab, loadChats, loadBanks, loadAttempts]);

  useEffect(() => {
    const onRealtime = (event: Event) => {
      const type = (event as CustomEvent<{ type?: string }>).detail?.type;
      if (tab === "chats" && type === "conversation.updated") void loadChats(true);
      else if (tab === "qa" && type === "document.updated") void loadBanks(true);
      else if (tab === "quizzes" && type === "quiz.updated") void loadAttempts(true);
    };
    window.addEventListener("pdfchat:realtime", onRealtime);
    return () => window.removeEventListener("pdfchat:realtime", onRealtime);
  }, [tab, loadChats, loadBanks, loadAttempts]);

  const filteredAttempts = useMemo(() => {
    const needle = debouncedQuery.toLowerCase();
    if (!needle) return attempts;
    return attempts.filter((a) => a.quiz_title.toLowerCase().includes(needle));
  }, [attempts, debouncedQuery]);

  const groupedChats = useMemo(() => {
    const order = ["Pinned", "Today", "Yesterday", "Last 7 Days", "Older"];
    const map: Record<string, ConversationSummary[]> = {};
    for (const cv of chats) {
      const grp = cv.is_pinned ? "Pinned" : groupLabelForDate(cv.last_msg_at);
      if (!map[grp]) map[grp] = [];
      map[grp].push(cv);
    }
    return order.filter((k) => map[k]?.length).map((k) => ({ label: k, items: map[k] }));
  }, [chats]);

  const handlePinChat = async (cv: ConversationSummary) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusyId(cv.id);
    const nextPinned = !cv.is_pinned;
    try {
      await updateConversation(cv.id, { is_pinned: nextPinned });
      setChats((prev) => prev.map((item) => (item.id === cv.id ? { ...item, is_pinned: nextPinned } : item)));
      toast(cv.is_pinned ? "Unpinned" : "Pinned", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyRef.current = false;
      setBusyId(null);
    }
  };

  const handleDeleteChat = async (id: string) => {
    if (busyRef.current || !window.confirm("Delete this conversation?")) return;
    busyRef.current = true;
    setBusyId(id);
    try {
      await deleteConversation(id);
      setChats((prev) => prev.filter((item) => item.id !== id));
      toast("Deleted", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyRef.current = false;
      setBusyId(null);
    }
  };

  const handleDeleteBank = async (id: string) => {
    if (busyRef.current || !window.confirm("Delete this Q&A bank?")) return;
    busyRef.current = true;
    setBusyId(id);
    try {
      await deleteQABank(id);
      setBanks((prev) => prev.filter((item) => item.id !== id));
      toast("Deleted Q&A bank", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyRef.current = false;
      setBusyId(null);
    }
  };

  const handleExportChat = async (cv: ConversationSummary) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusyId(cv.id);
    try {
      await downloadConversationExport(cv.id, "md", cv.title);
      toast("Exported .md", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyRef.current = false;
      setBusyId(null);
    }
  };

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">
          History
        </h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
          Chats, Q&amp;A banks, and quiz attempts.
        </p>
      </div>

      <div className="flex justify-center">
        <SegmentedControl
          className="w-full max-w-md"
          layoutId="unified-history-seg"
          value={tab}
          onChange={setTab}
          options={[
            { value: "chats", label: "Chats" },
            { value: "qa", label: "Q&A Banks" },
            { value: "quizzes", label: "Quizzes" },
          ]}
        />
      </div>

      {/* Search & PDF Filter */}
      <div className="flex flex-wrap items-center gap-2.5">
        <div className="relative flex-1 min-w-[220px]">
          <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--text-tertiary)]" />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search chats, Q&A banks, and quizzes..."
            className="ios-input rounded-full w-full py-2.5 pl-10 pr-4 text-[14px]"
          />
        </div>
        {tab === "chats" ? (
          <select
            value={docFilter}
            onChange={(e) => setDocFilter(e.target.value)}
            aria-label="Filter chats by PDF"
            className="rounded-full bg-[var(--bg-surface)] border border-[var(--separator)] px-4 py-2.5 text-[13px] font-semibold outline-none"
          >
            <option value="all">PDF: All PDFs</option>
            {docs.map((d) => <option key={d.id} value={d.id}>{d.title}</option>)}
          </select>
        ) : null}
      </div>

      {loading ? (
        <div className="ios-card h-40 animate-pulse" />
      ) : loadError ? (
        <div className="ios-card p-6 text-center space-y-3">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{loadError}</p>
          <button
            type="button"
            onClick={reloadActiveTab}
            className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold"
          >
            Retry
          </button>
        </div>
      ) : tab === "chats" ? (
        groupedChats.length === 0 ? (
          <EmptyState icon={<Search className="h-6 w-6" />} title="No chats found" description="Start a new PDF chat to populate your history." />
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {groupedChats.map((grp) => (
              <section key={grp.label} className="space-y-2">
                <h2 className="px-1 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">
                  {grp.label}
                </h2>
                <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
                  {grp.items.map((cv) => (
                    <div key={cv.id} className="flex items-center justify-between gap-2 px-4 py-3">
                      <Link href={`/chat/${cv.id}`} className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <p className="truncate text-[14px] font-semibold hover:text-[var(--accent)] transition">{cv.title}</p>
                          {cv.is_archived ? (
                            <span className="shrink-0 rounded-full bg-[var(--bg-secondary)] px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
                              Archived
                            </span>
                          ) : null}
                        </div>
                        <p className="truncate text-[11.5px] text-[var(--text-tertiary)]">
                          {cv.doc_names.slice(0, 2).join(", ") || "All PDFs"} · {formatRelativeTime(cv.last_msg_at)}
                        </p>
                      </Link>
                      <div className="flex shrink-0 items-center gap-2 text-[11.5px] font-semibold">
                        <button disabled={busyId === cv.id} onClick={() => void handlePinChat(cv)} className="text-[var(--accent)] hover:underline disabled:opacity-40">
                          {cv.is_pinned ? "Unpin" : "Pin"}
                        </button>
                        <button disabled={busyId === cv.id} onClick={() => void handleExportChat(cv)} className="text-[var(--accent)] hover:underline disabled:opacity-40">
                          Export
                        </button>
                        <button disabled={busyId === cv.id} onClick={() => void handleDeleteChat(cv.id)} className="text-[var(--danger)] hover:underline disabled:opacity-40">
                          Delete
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              </section>
            ))}
          </div>
        )
      ) : tab === "qa" ? (
        banks.length === 0 ? (
          <EmptyState icon={<Search className="h-6 w-6" />} title="No Q&A banks yet" description="Use All Q&A to scan any PDF and save revision cards." />
        ) : (
          <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
            {banks.map((b) => (
              <div key={b.id} className="flex items-center justify-between gap-3 px-4 py-3.5">
                <Link href={`/qa?bank=${b.id}`} className="min-w-0 flex-1">
                  <p className="truncate text-[14.5px] font-semibold hover:text-[var(--accent)]">{b.title}</p>
                  <p className="text-[12px] text-[var(--text-tertiary)] tabular-nums">
                    Saved Q&amp;A bank · {b.total_items} Q&amp;As · {b.total_pages} pages · {formatRelativeTime(b.created_at)}
                  </p>
                </Link>
                <div className="flex shrink-0 items-center gap-3 text-[12px] font-semibold">
                  <Link href={`/qa?bank=${b.id}`} className="text-[var(--accent)] hover:underline">Open</Link>
                  <button disabled={busyId === b.id} onClick={() => void handleDeleteBank(b.id)} className="text-[var(--danger)] hover:underline disabled:opacity-40">Delete</button>
                </div>
              </div>
            ))}
          </div>
        )
      ) : filteredAttempts.length === 0 ? (
        <EmptyState icon={<Search className="h-6 w-6" />} title="No quiz attempts yet" description="Take a quiz from your PDFs to track scores and progress." />
      ) : (
        <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
          {filteredAttempts.map((a) => (
            <div key={a.id} className="flex items-center justify-between gap-3 px-4 py-3.5">
              <div className="min-w-0 flex-1">
                <p className="truncate text-[14.5px] font-semibold">{a.quiz_title}</p>
                <p className="text-[12px] text-[var(--text-tertiary)] tabular-nums">
                  {a.correct_count}/{a.total_count} correct · {formatRelativeTime(a.created_at)}
                </p>
              </div>
              <span
                className="rounded-full px-3 py-0.5 text-[12px] font-bold text-white tabular-nums"
                style={{ backgroundColor: a.passed ? "var(--success)" : "var(--warning)" }}
              >
                {a.score_pct}%
              </span>
              <Link href={`/quiz?quizId=${a.quiz_id}`} className="text-[12.5px] font-semibold text-[var(--accent)] hover:underline">
                View Results
              </Link>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
