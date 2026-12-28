"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { motion } from "motion/react";
import { FileText, ChevronRight } from "lucide-react";
import { useAuth, useToast } from "@/components/providers";
import { MultiPdfDropzone } from "@/components/pdf/MultiPdfDropzone";
import { EmptyState, SkeletonCard, StatusBadge } from "@/components/ui/primitives";
import { createConversation, getDashboard } from "@/lib/backend";
import type { DashboardSummary } from "@/lib/types";
import { formatRelativeTime, getGreeting } from "@/lib/utils";

export default function DashboardPage() {
  const { user, system } = useAuth();
  const { toast } = useToast();
  const router = useRouter();
  const [data, setData] = useState<DashboardSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [startingDocId, setStartingDocId] = useState<string | null>(null);
  const loadReqIdRef = useRef(0);
  const hasDataRef = useRef(false);
  const startingRef = useRef(false);

  const load = useCallback(async () => {
    const reqId = ++loadReqIdRef.current;
    setError(null);
    if (!hasDataRef.current) setLoading(true);
    try {
      const res = await getDashboard();
      if (reqId !== loadReqIdRef.current) return;
      hasDataRef.current = true;
      setData(res);
    } catch (err) {
      if (reqId !== loadReqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load dashboard";
      setError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === loadReqIdRef.current) setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const onRealtime = () => {
      void load();
    };
    window.addEventListener("pdfchat:realtime", onRealtime);
    return () => window.removeEventListener("pdfchat:realtime", onRealtime);
  }, [load]);

  const startChatWithDocs = async (docIds: string[], title?: string) => {
    if (startingRef.current) return;
    startingRef.current = true;
    setStartingDocId(docIds[0] || "all");
    try {
      const res = await createConversation({
        title,
        scope_mode: docIds.length ? "selected" : "all",
        document_ids: docIds,
      });
      router.push(`/chat/${res.conversation.id}`);
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      startingRef.current = false;
      setStartingDocId(null);
    }
  };

  const firstName = user?.full_name.split(" ")[0] || "there";

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-6">
      {/* Large Title Header */}
      <div className="flex flex-wrap items-end justify-between gap-5 pt-2">
        <div>
          <h1 className="apple-title text-[38px] sm:text-[54px]">
            {getGreeting()}, {firstName}
          </h1>
          <p className="mt-2 max-w-lg text-[15px] text-[var(--text-secondary)]">
            Your library at a glance.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/qa" className="ios-btn-secondary px-4 py-2 text-[13px] font-medium">
            All Q&amp;A
          </Link>
          <Link href="/quiz" className="ios-btn-primary px-4 py-2 text-[13px]">
            Take Quiz
          </Link>
        </div>
      </div>

      {/* Quick Multi-PDF Upload Bar */}
      <MultiPdfDropzone
        collections={data?.collections || []}
        maxFileSizeMb={system?.max_upload_mb || 50}
        onUploaded={() => load()}
        compact
      />

      {loading ? (
        <div className="grid grid-cols-1 min-[380px]:grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
          {[1, 2, 3, 4].map((i) => <SkeletonCard key={i} />)}
        </div>
      ) : error && !data ? (
        <div className="ios-card p-6 text-center space-y-3">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{error}</p>
          <button
            type="button"
            onClick={() => void load()}
            className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold"
          >
            Retry
          </button>
        </div>
      ) : data && (
        <div className="grid grid-cols-1 min-[380px]:grid-cols-2 lg:grid-cols-4 gap-3 sm:gap-4">
          <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ ease: [0.23, 1, 0.32, 1], duration: 0.5 }} className="ios-card apple-card-hover p-4 sm:p-5">
            <p className="apple-eyebrow text-[10px]">PDFs in library</p>
            <p className="mt-2.5 text-[30px] sm:text-[38px] font-semibold tracking-[-0.05em] tabular-nums leading-none">
              {data.stats.total_docs}
            </p>
            <p className="mt-3 text-[12px] font-medium text-[var(--success)]">
              {data.stats.ready_docs} ready for RAG
            </p>
          </motion.div>

          <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.05, ease: [0.23, 1, 0.32, 1], duration: 0.5 }} className="ios-card apple-card-hover p-4 sm:p-5">
            <p className="apple-eyebrow text-[10px]">Pages indexed</p>
            <p className="mt-2.5 text-[30px] sm:text-[38px] font-semibold tracking-[-0.05em] tabular-nums leading-none">
              {data.stats.total_pages.toLocaleString()}
            </p>
            <p className="mt-3 text-[12px] text-[var(--text-tertiary)] tabular-nums">
              {data.stats.total_chunks} searchable chunks
            </p>
          </motion.div>

          <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.1, ease: [0.23, 1, 0.32, 1], duration: 0.5 }} className="ios-card apple-card-hover p-4 sm:p-5">
            <p className="apple-eyebrow text-[10px]">Q&amp;A sets</p>
            <p className="mt-2.5 text-[30px] sm:text-[38px] font-semibold tracking-[-0.05em] tabular-nums leading-none">
              {data.stats.total_qa_sets ?? 0}
            </p>
            <p className="mt-3 text-[12px] text-[var(--text-tertiary)]">
              Extracted from PDFs
            </p>
          </motion.div>

          <motion.div initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.15, ease: [0.23, 1, 0.32, 1], duration: 0.5 }} className="ios-card apple-card-hover p-4 sm:p-5">
            <p className="apple-eyebrow text-[10px]">Avg quiz score</p>
            <p className="mt-2.5 text-[30px] sm:text-[38px] font-semibold tracking-[-0.05em] tabular-nums leading-none">
              {data.stats.total_quiz_attempts ? `${data.stats.avg_quiz_score ?? 0}%` : "—"}
            </p>
            <p className="mt-3 text-[12px] font-medium text-[var(--success)] tabular-nums">
              {data.stats.total_quiz_attempts ?? 0} attempt{(data.stats.total_quiz_attempts ?? 0) === 1 ? "" : "s"} logged
            </p>
          </motion.div>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Recent PDFs */}
        <section className="lg:col-span-7 space-y-3">
          <div className="flex items-center justify-between px-0.5">
            <h2 className="text-[18px] font-bold tracking-tight">Recent PDFs</h2>
            <Link href="/library" className="text-[13px] font-semibold text-[var(--accent)] hover:underline">
              See all
            </Link>
          </div>
          {!loading && data && data.recent_documents.length === 0 ? (
            <EmptyState
              icon={<FileText className="h-6 w-6" />}
              title="No PDFs uploaded"
              description="Upload a PDF to start chatting."
            />
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
              {(data?.recent_documents || []).slice(0, 4).map((doc) => (
                <button
                  key={doc.id}
                  onClick={() => void startChatWithDocs([doc.id], doc.title)}
                  disabled={doc.status !== "ready" || startingDocId !== null}
                  className="ios-card apple-card-hover flex items-start gap-3.5 p-4 text-left disabled:opacity-55"
                >
                  <div className="flex h-12 w-10 shrink-0 flex-col items-center justify-center rounded-xl bg-[var(--bg-secondary)] border border-[var(--separator)]">
                    <div className="space-y-1 w-6">
                      <div className="h-0.5 w-full rounded bg-[var(--text-tertiary)]/55" />
                      <div className="h-0.5 w-4/5 rounded bg-[var(--text-tertiary)]/40" />
                      <div className="h-0.5 w-full rounded bg-[var(--text-tertiary)]/40" />
                    </div>
                  </div>
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <p className="truncate text-[14.5px] font-semibold leading-tight">{doc.title}</p>
                    <p className="text-[12px] text-[var(--text-tertiary)] tabular-nums">
                      {doc.page_count} pages · {doc.collection_name || "General"}
                    </p>
                    <StatusBadge status={doc.status} isScanned={doc.is_scanned} />
                  </div>
                </button>
              ))}
            </div>
          )}
        </section>

        {/* Recent Chats */}
        <section className="lg:col-span-5 space-y-3">
          <div className="flex items-center justify-between px-0.5">
            <h2 className="text-[18px] font-bold tracking-tight">Recent Chats</h2>
            <Link href="/history" className="text-[13px] font-semibold text-[var(--accent)] hover:underline">
              History
            </Link>
          </div>
          <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
            {(data?.recent_chats || []).length === 0 ? (
              <p className="px-4 py-10 text-center text-[13px] text-[var(--text-tertiary)]">
                No conversations yet.
              </p>
            ) : (
              (data?.recent_chats || []).slice(0, 4).map((cv) => (
                <Link
                  key={cv.id}
                  href={`/chat/${cv.id}`}
                  className="flex items-center justify-between gap-3 px-4 py-3.5 hover:bg-[var(--bg-secondary)]/55 transition"
                >
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-[14px] font-semibold">{cv.title}</p>
                    <p className="mt-0.5 truncate text-[12px] text-[var(--text-tertiary)]">
                      {cv.scope_mode === "all" ? "All PDFs" : `${cv.doc_count} PDF${cv.doc_count === 1 ? "" : "s"}`} · {formatRelativeTime(cv.last_msg_at)}
                    </p>
                  </div>
                  <ChevronRight className="h-4 w-4 shrink-0 text-[var(--text-tertiary)]" />
                </Link>
              ))
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
