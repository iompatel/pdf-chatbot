"use client";

import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import {
  ArrowLeft,
  ArrowUp,
  Archive,
  Bookmark,
  Check,
  Copy,
  Download,
  FileText,
  Loader2,
  PanelLeft,
  Pencil,
  Pin,
  Plus,
  MessageSquareText,
  Quote,
  Share2,
  Star,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { useToast } from "@/components/providers";
import { MessageMarkdown } from "@/components/chat/MessageMarkdown";
import { ModalSheet, PromptDialog, SegmentedControl } from "@/components/ui/primitives";
import LiquidGlassButton from "@/components/kokonutui/liquid-glass-button";
import { apiFetch, ApiError, streamChatMessage } from "@/lib/api";
import {
  createSavedNote,
  createShareLink,
  deleteConversation,
  downloadConversationExport,
  getConversationDetail,
  listDocuments,
  updateConversation,
} from "@/lib/backend";
import type { ChatMessage, Citation, ConversationDetail, PdfDocument } from "@/lib/types";
import { cn } from "@/lib/utils";

const PdfViewer = dynamic(
  () => import("@/components/pdf/PdfViewer").then((m) => m.PdfViewer),
  {
    ssr: false,
    loading: () => (
      <div className="flex h-full items-center justify-center bg-[var(--bg-secondary)]/50 text-[13px] text-[var(--text-tertiary)]">
        Loading PDF viewer...
      </div>
    ),
  },
);

const HelpfulRating = dynamic(
  () => import("@/components/kokonutui/helpful-rating"),
  {
    ssr: false,
    loading: () => (
      <div className="flex h-36 items-center justify-center text-[13px] text-[var(--text-tertiary)]">
        Loading rating form...
      </div>
    ),
  },
);

const MODES: { id: "auto" | "summarize" | "compare" | "quotes" | "bullets"; label: string }[] = [
  { id: "auto", label: "Auto" },
  { id: "summarize", label: "Summarize" },
  { id: "compare", label: "Compare" },
  { id: "quotes", label: "Exact Quotes" },
  { id: "bullets", label: "Key Points" },
];

function formatModelLabel(modelName: string | null | undefined): string {
  if (!modelName || modelName === "local-extractive" || modelName === "local-hybrid-rag") {
    return "Local";
  }
  if (modelName === "local-extractive (provider fallback)") {
    return "Local (fallback)";
  }
  if (modelName === "grounded-refusal") {
    return "Grounded";
  }
  return modelName;
}

function ChatWorkspaceInner() {
  const params = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const router = useRouter();
  const { toast } = useToast();
  const convId = params.id;

  const [conv, setConv] = useState<ConversationDetail | null>(null);
  const [allDocs, setAllDocs] = useState<PdfDocument[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [showPdfDesktop, setShowPdfDesktop] = useState(true);
  const [mobileTab, setMobileTab] = useState<"chat" | "pdf">("chat");
  const [activeDocId, setActiveDocId] = useState<string | null>(null);
  const [activePage, setActivePage] = useState<number>(1);
  const [highlightSnippet, setHighlightSnippet] = useState<string | null>(null);

  const [input, setInput] = useState("");
  const [mode, setMode] = useState<"auto" | "summarize" | "compare" | "quotes" | "bullets">("auto");
  const [streaming, setStreaming] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [streamingSources, setStreamingSources] = useState<Citation[]>([]);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [ratingMsgId, setRatingMsgId] = useState<string | null>(null);
  const [mutating, setMutating] = useState(false);

  const [addPdfOpen, setAddPdfOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const streamingRef = useRef(false);
  const activeStreamIdRef = useRef(0);
  const loadReqIdRef = useRef(0);
  const mutatingRef = useRef(false);
  const bookmarkRef = useRef(false);
  const feedbackRef = useRef(false);
  const exportRef = useRef(false);
  const shareRef = useRef(false);
  const appliedPromptConvRef = useRef<string | null>(null);
  const messagesScrollRef = useRef<HTMLDivElement>(null);
  const isNearBottomRef = useRef(true);
  const forceScrollRef = useRef(false);
  const bottomRef = useRef<HTMLDivElement>(null);

  const loadWorkspace = useCallback(async () => {
    const reqId = ++loadReqIdRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const [cRes, dRes] = await Promise.all([
        getConversationDetail(convId),
        listDocuments({ status: "ready" }),
      ]);
      if (reqId !== loadReqIdRef.current) return;
      setConv(cRes.conversation);
      setAllDocs(dRes.documents);

      const viewerPool =
        cRes.conversation.scope_mode === "all"
          ? dRes.documents
          : cRes.conversation.documents;
      if (viewerPool.length > 0) {
        setActiveDocId((prev) => prev && viewerPool.some((d) => d.id === prev) ? prev : viewerPool[0].id);
      } else {
        setActiveDocId(null);
      }
      forceScrollRef.current = true;
    } catch (err) {
      if (reqId !== loadReqIdRef.current) return;
      const msg = (err as Error).message || "Conversation not found";
      if (err instanceof ApiError && err.status === 404) {
        toast(msg, "error");
        router.replace("/history");
        return;
      }
      setLoadError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === loadReqIdRef.current) setLoading(false);
    }
  }, [convId, router, toast]);

  useEffect(() => {
    void loadWorkspace();
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
      streamingRef.current = false;
      activeStreamIdRef.current += 1;
      setStreaming(false);
      setStreamingText("");
      setStreamingSources([]);
    };
  }, [loadWorkspace]);

  const promptParam = searchParams.get("prompt");
  useEffect(() => {
    if (promptParam === "compare" && appliedPromptConvRef.current !== convId) {
      appliedPromptConvRef.current = convId;
      setMode("compare");
      setInput("Compare the key concepts, metrics, and differences across these PDFs.");
    }
  }, [promptParam, convId]);

  useEffect(() => {
    if (forceScrollRef.current || isNearBottomRef.current) {
      bottomRef.current?.scrollIntoView({ behavior: forceScrollRef.current ? "auto" : "smooth" });
      forceScrollRef.current = false;
    }
  }, [conv?.messages.length, streamingText]);

  const handleMessagesScroll = () => {
    const el = messagesScrollRef.current;
    if (!el) return;
    isNearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  };

  const viewerDocs = useMemo(
    () => (conv ? (conv.scope_mode === "all" ? allDocs : conv.documents) : []),
    [conv, allDocs],
  );

  const handleViewerDocChange = useCallback((id: string) => {
    setActiveDocId(id);
    setHighlightSnippet(null);
  }, []);

  const handleClearHighlight = useCallback(() => {
    setHighlightSnippet(null);
  }, []);

  const handleCitationClick = useCallback((cit: Citation) => {
    const targetDoc = cit.document_id
      ? viewerDocs.find((d) => d.id === cit.document_id)
      : viewerDocs.find((d) => d.title === cit.document_name);
    if (!targetDoc) {
      toast("Cited document is not in this conversation's PDF scope.", "info");
      return;
    }
    setActiveDocId(targetDoc.id);
    setActivePage(cit.page_number || 1);
    setHighlightSnippet(cit.snippet);
    setShowPdfDesktop(true);
    setMobileTab("pdf");
  }, [viewerDocs, toast]);

  const handleSend = async (customText?: string, customMode?: typeof mode, regenerate = false) => {
    const text = regenerate ? "" : (customText ?? input).trim();
    if ((!text && !regenerate) || streamingRef.current || !conv) return;
    const useMode = customMode ?? mode;
    const targetConvId = conv.id;
    const snapshotMessages = conv.messages;

    if (!regenerate) setInput("");
    streamingRef.current = true;
    const streamId = ++activeStreamIdRef.current;
    setStreaming(true);
    setStreamingText("");
    setStreamingSources([]);
    forceScrollRef.current = true;

    const tempUserMsg: ChatMessage | null = regenerate
      ? null
      : {
          id: `temp-u-${Date.now()}`,
          role: "user",
          content: text,
          mode: useMode,
          followups: [],
          citations: [],
          created_at: new Date().toISOString(),
        };

    setConv((prev) => {
      if (!prev || prev.id !== targetConvId) return prev;
      if (tempUserMsg) return { ...prev, messages: [...prev.messages, tempUserMsg] };
      const messages = [...prev.messages];
      if (messages.length && messages[messages.length - 1].role === "assistant") messages.pop();
      return { ...prev, messages };
    });

    const controller = new AbortController();
    abortRef.current = controller;
    let accumulated = "";
    let userSaved = false;
    let doneReceived = false;
    let hadError = false;

    try {
      await streamChatMessage(
        targetConvId,
        text,
        useMode,
        {
          onUserSaved: (data) => {
            if (streamId !== activeStreamIdRef.current) return;
            userSaved = true;
            if (!tempUserMsg) return;
            setConv((prev) =>
              prev && prev.id === targetConvId
                ? {
                    ...prev,
                    title: data.title,
                    messages: prev.messages.map((m) =>
                      m.id === tempUserMsg.id ? { ...m, id: data.message_id } : m,
                    ),
                  }
                : prev,
            );
          },
          onSources: (data) => {
            if (streamId !== activeStreamIdRef.current) return;
            setStreamingSources(
              data.sources.map((s) => ({
                chunk_id: s.chunk_id,
                document_id: s.document_id,
                document_name: s.document_name,
                page_number: s.page_number,
                section_title: s.section_title,
                snippet: s.snippet,
                citation_num: s.num,
                score: s.score,
              })),
            );
          },
          onToken: (tok) => {
            if (streamId !== activeStreamIdRef.current) return;
            accumulated += tok;
            setStreamingText(accumulated);
          },
          onReplace: (content) => {
            if (streamId !== activeStreamIdRef.current) return;
            accumulated = content;
            setStreamingText(content);
          },
          onDone: (data) => {
            if (streamId !== activeStreamIdRef.current) return;
            doneReceived = true;
            const assistantMsg: ChatMessage = {
              id: data.message_id || `msg-${Date.now()}`,
              role: "assistant",
              content: accumulated || "I couldn't find this in the selected PDFs.",
              mode: useMode,
              model_name: data.model_name,
              latency_ms: typeof data.latency_ms === "number" ? data.latency_ms : null,
              low_confidence: data.low_confidence,
              grounding: data.grounding ?? null,
              followups: data.followups || [],
              citations: data.citations || [],
              created_at: new Date().toISOString(),
            };
            setConv((prev) =>
              prev && prev.id === targetConvId
                ? {
                    ...prev,
                    title: data.title || prev.title,
                    messages: [...prev.messages, assistantMsg],
                  }
                : prev,
            );
          },
          onError: (msg) => {
            if (streamId !== activeStreamIdRef.current) return;
            hadError = true;
            toast(msg, "error");
          },
        },
        controller.signal,
        regenerate,
      );
      if (hadError && !doneReceived && streamId === activeStreamIdRef.current) {
        if (regenerate) {
          setConv((prev) => (prev && prev.id === targetConvId ? { ...prev, messages: snapshotMessages } : prev));
        } else if (!userSaved && tempUserMsg) {
          setConv((prev) =>
            prev && prev.id === targetConvId
              ? { ...prev, messages: prev.messages.filter((m) => m.id !== tempUserMsg.id) }
              : prev,
          );
          setInput((curr) => curr || text);
        }
      }
    } catch (err) {
      if (streamId === activeStreamIdRef.current) {
        if (regenerate && !doneReceived) {
          setConv((prev) => (prev && prev.id === targetConvId ? { ...prev, messages: snapshotMessages } : prev));
        } else if (!regenerate && !userSaved && tempUserMsg) {
          setConv((prev) =>
            prev && prev.id === targetConvId
              ? { ...prev, messages: prev.messages.filter((m) => m.id !== tempUserMsg.id) }
              : prev,
          );
          setInput((curr) => curr || text);
        }
        if ((err as Error).name !== "AbortError") {
          toast((err as Error).message || "Streaming failed", "error");
        }
      }
    } finally {
      if (streamId === activeStreamIdRef.current) {
        setStreaming(false);
        setStreamingText("");
        setStreamingSources([]);
        streamingRef.current = false;
        abortRef.current = null;
      }
    }
  };

  const [shareOpen, setShareOpen] = useState(false);
  const [shareLinkDialog, setShareLinkDialog] = useState<string | null>(null);
  const [renameOpen, setRenameOpen] = useState(false);

  const handleShareConversation = () => {
    if (!conv) return;
    setShareOpen(true);
  };

  const createConversationShare = async (password: string) => {
    if (!conv || shareRef.current) return;
    const trimmedPw = password.trim();
    if (trimmedPw.length > 0 && trimmedPw.length < 8) {
      toast("Share password must be at least 8 characters.", "error");
      return;
    }
    shareRef.current = true;
    try {
      const res = await createShareLink({
        resource_type: "conversation",
        resource_id: conv.id,
        password: trimmedPw || null,
      });
      const token = String(res.share.token || "").trim();
      if (!token) {
        toast("Share link could not be generated.", "error");
        return;
      }
      const url = `${window.location.origin}/share/${encodeURIComponent(token)}`;
      setShareOpen(false);
      try {
        await navigator.clipboard.writeText(url);
        toast("Share link copied", "success");
      } catch {
        setShareLinkDialog(url);
      }
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      shareRef.current = false;
    }
  };

  const handleTogglePin = async () => {
    if (!conv || mutatingRef.current) return;
    mutatingRef.current = true;
    setMutating(true);
    try {
      const res = await updateConversation(conv.id, { is_pinned: !conv.is_pinned });
      setConv((prev) => (prev && prev.id === conv.id ? res.conversation : prev));
      toast(res.conversation.is_pinned ? "Chat pinned" : "Chat unpinned", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      mutatingRef.current = false;
      setMutating(false);
    }
  };

  const handleRenameConversation = () => {
    if (!conv) return;
    setRenameOpen(true);
  };

  const renameConversationTo = async (title: string) => {
    if (!conv || mutatingRef.current) return;
    const trimmed = title.trim();
    if (!trimmed || trimmed === conv.title) {
      setRenameOpen(false);
      return;
    }
    mutatingRef.current = true;
    setMutating(true);
    try {
      const res = await updateConversation(conv.id, { title: trimmed });
      setConv((prev) => (prev && prev.id === conv.id ? res.conversation : prev));
      setRenameOpen(false);
      toast("Conversation renamed", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      mutatingRef.current = false;
      setMutating(false);
    }
  };

  const handleArchiveConversation = async () => {
    if (!conv || mutatingRef.current) return;
    mutatingRef.current = true;
    setMutating(true);
    try {
      await updateConversation(conv.id, { is_archived: true });
      toast("Conversation archived", "info");
      router.push("/history");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      mutatingRef.current = false;
      setMutating(false);
    }
  };

  const handleDeleteConversation = async () => {
    if (!conv || mutatingRef.current || !window.confirm("Delete this conversation permanently?")) return;
    mutatingRef.current = true;
    setMutating(true);
    try {
      await deleteConversation(conv.id);
      toast("Conversation deleted", "info");
      router.push("/history");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      mutatingRef.current = false;
      setMutating(false);
    }
  };

  const handleUpdateScopeDocs = async (nextIds: string[]) => {
    if (!conv || mutatingRef.current) return;
    mutatingRef.current = true;
    setMutating(true);
    try {
      const res = await updateConversation(conv.id, { scope_mode: "selected", document_ids: nextIds });
      setConv((prev) => (prev && prev.id === conv.id ? res.conversation : prev));
      if (nextIds.length > 0 && (!activeDocId || !nextIds.includes(activeDocId))) {
        setActiveDocId(nextIds[0]);
        setActivePage(1);
      }
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      mutatingRef.current = false;
      setMutating(false);
    }
  };

  const handleBookmark = async (msg: ChatMessage) => {
    if (bookmarkRef.current) return;
    bookmarkRef.current = true;
    try {
      await createSavedNote({
        message_id: msg.id.startsWith("temp-") ? null : msg.id,
        title: conv?.title || "Saved RAG Answer",
        content: msg.content,
        citations: msg.citations,
        tags: conv?.documents.slice(0, 2).map((d) => d.title) || [],
      });
      toast("Saved to Bookmarks", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      bookmarkRef.current = false;
    }
  };

  const handleFeedback = async (msgId: string, val: 1 | -1) => {
    if (feedbackRef.current) return;
    feedbackRef.current = true;
    const targetConvId = conv?.id;
    try {
      await apiFetch(`/api/v1/messages/${encodeURIComponent(msgId)}/feedback`, {
        method: "PATCH",
        body: JSON.stringify({ feedback: val }),
      });
      setConv((prev) =>
        prev && prev.id === targetConvId
          ? {
              ...prev,
              messages: prev.messages.map((m) => (m.id === msgId ? { ...m, feedback: val } : m)),
            }
          : prev,
      );
      toast("Thanks for the feedback!", "info");
    } catch (err) {
      toast((err as Error).message || "Could not save feedback", "error");
    } finally {
      feedbackRef.current = false;
    }
  };

  const handleExport = async (format: "md" | "txt" | "pdf") => {
    if (!conv || exportRef.current) return;
    exportRef.current = true;
    try {
      await downloadConversationExport(conv.id, format, conv.title);
      setExportOpen(false);
      toast(`Exported as .${format}`, "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      exportRef.current = false;
    }
  };

  if (loading) {
    return (
      <div className="flex h-full items-center justify-center">
        <Loader2 className="h-6 w-6 animate-spin text-[var(--accent)]" />
      </div>
    );
  }

  if (!conv) {
    return (
      <div className="flex h-full items-center justify-center px-4">
        <div className="ios-card w-full max-w-md space-y-3 p-6 text-center">
          <p className="text-[14.5px] font-semibold text-[var(--danger)]">
            {loadError || "Could not load conversation."}
          </p>
          <div className="flex flex-wrap justify-center gap-2">
            <button
              type="button"
              onClick={() => void loadWorkspace()}
              className="ios-btn-primary rounded-full px-4 py-2 text-[13px]"
            >
              Retry
            </button>
            <Link href="/history" className="ios-btn-secondary rounded-full px-4 py-2 text-[13px]">
              Back to History
            </Link>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col overflow-hidden bg-[var(--bg-canvas)]">
      {/* Top Workspace Header */}
      <header className="flex shrink-0 items-center justify-between gap-2 border-b border-[var(--separator)] ios-glass px-3.5 py-2.5 z-20">
        <div className="flex min-w-0 items-center gap-2">
          <Link
            href="/history"
            className="flex h-8.5 w-8.5 shrink-0 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            aria-label="Back to history"
          >
            <ArrowLeft className="h-4 w-4" />
          </Link>
          <div className="min-w-0">
            <h1 className="truncate text-[14.5px] font-semibold leading-tight">{conv.title}</h1>
            <p className="truncate text-[11.5px] text-[var(--text-tertiary)]">
              {conv.scope_mode === "all"
                ? `Searching all ${allDocs.length} PDFs`
                : `${conv.documents.length} PDF${conv.documents.length === 1 ? "" : "s"} in scope`}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            onClick={() => setShowPdfDesktop((v) => !v)}
            className={cn(
              "hidden lg:flex h-8.5 items-center gap-1.5 rounded-full px-3 text-[12px] font-semibold border transition",
              showPdfDesktop
                ? "bg-[var(--accent-soft)] text-[var(--accent)] border-transparent"
                : "bg-[var(--bg-secondary)] text-[var(--text-secondary)] border-[var(--separator)]",
            )}
          >
            <PanelLeft className="h-3.5 w-3.5" />
            PDF
          </button>
          <button
            onClick={handleTogglePin}
            disabled={mutating}
            className={cn(
              "flex h-8.5 w-8.5 items-center justify-center rounded-full transition disabled:opacity-50",
              conv.is_pinned ? "bg-[var(--warning-soft)] text-[var(--warning)]" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]",
            )}
            title={conv.is_pinned ? "Unpin" : "Pin conversation"}
            aria-label={conv.is_pinned ? "Unpin conversation" : "Pin conversation"}
          >
            <Pin className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={() => void handleShareConversation()}
            className="flex h-8.5 w-8.5 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            title="Share chat"
            aria-label="Share chat"
          >
            <Share2 className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={() => setExportOpen(true)}
            className="flex h-8.5 w-8.5 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            title="Export chat"
            aria-label="Export chat"
          >
            <Download className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={() => void handleRenameConversation()}
            className="flex h-8.5 w-8.5 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            title="Rename chat"
            aria-label="Rename chat"
          >
            <Pencil className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={() => void handleArchiveConversation()}
            disabled={mutating}
            className="flex h-8.5 w-8.5 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:opacity-50"
            title="Archive chat"
            aria-label="Archive chat"
          >
            <Archive className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={() => void handleDeleteConversation()}
            disabled={mutating}
            className="flex h-8.5 w-8.5 items-center justify-center rounded-full bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--danger)] disabled:opacity-50"
            title="Delete chat"
            aria-label="Delete chat"
          >
            <Trash2 className="h-3.5 w-3.5" />
          </button>
        </div>
      </header>

      {/* Mobile iOS Segmented Control: Chat | PDF */}
      <div className="flex lg:hidden justify-center border-b border-[var(--separator)] bg-[var(--bg-surface)] px-4 py-2 shrink-0">
        <SegmentedControl
          className="w-full max-w-xs"
          layoutId="mobile-chat-pdf-toggle"
          value={mobileTab}
          onChange={setMobileTab}
          options={[
            { value: "chat", label: "Chat" },
            { value: "pdf", label: `PDF (${viewerDocs.length})` },
          ]}
        />
      </div>

      {/* Main Split Workspace */}
      <div className="flex flex-1 min-h-0 overflow-hidden">
        {/* Left: Interactive PDF Viewer */}
        <div
          className={cn(
            "min-h-0 border-r border-[var(--separator)] bg-[var(--bg-surface)]",
            mobileTab === "pdf" ? "flex flex-1 flex-col lg:w-[46%] lg:flex-none" : "hidden",
            showPdfDesktop ? "lg:flex lg:w-[46%] lg:flex-col" : "lg:hidden",
          )}
        >
          <PdfViewer
            documents={viewerDocs}
            activeDocId={activeDocId}
            activePage={activePage}
            highlightSnippet={highlightSnippet}
            onChangeDoc={handleViewerDocChange}
            onChangePage={setActivePage}
            onClearHighlight={handleClearHighlight}
          />
        </div>

        {/* Right: Chat Thread + Scope Chips + Floating Composer */}
        <div
          className={cn(
            "flex min-h-0 flex-1 flex-col bg-[var(--bg-canvas)]",
            mobileTab === "pdf" && "hidden lg:flex",
          )}
        >
          {/* Active Multi-PDF Source Chips Bar */}
          <div className="flex shrink-0 items-center gap-1.5 overflow-x-auto border-b border-[var(--separator)] bg-[var(--bg-surface)]/70 px-3.5 py-2">
            {conv.scope_mode === "all" ? (
              <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-[var(--accent-soft)] px-3 py-1 text-[12px] font-semibold text-[var(--accent)]">
                <FileText className="h-3 w-3" />
                All Library ({allDocs.length} PDFs)
              </span>
            ) : (
              conv.documents.map((doc) => (
                <span
                  key={doc.id}
                  className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-[var(--accent-soft)] pl-2.5 pr-1.5 py-1 text-[12px] font-semibold text-[var(--accent)]"
                >
                  <button
                    onClick={() => {
                      setActiveDocId(doc.id);
                      setActivePage(1);
                      setShowPdfDesktop(true);
                      setMobileTab("pdf");
                    }}
                    className="max-w-[140px] truncate hover:underline"
                  >
                    {doc.title}
                  </button>
                  <button
                    onClick={() =>
                      handleUpdateScopeDocs(conv.documents.filter((d) => d.id !== doc.id).map((d) => d.id))
                    }
                    className="rounded-full p-0.5 hover:bg-[var(--accent)]/20"
                    aria-label={`Remove ${doc.title}`}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </span>
              ))
            )}
            <button
              onClick={() => setAddPdfOpen(true)}
              className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--bg-secondary)] px-2.5 py-1 text-[12px] font-semibold text-[var(--text-secondary)] border border-[var(--separator)] hover:text-[var(--accent)]"
            >
              <Plus className="h-3 w-3" />
              PDFs
            </button>
          </div>

          {/* Scrollable Messages */}
          <div
            ref={messagesScrollRef}
            onScroll={handleMessagesScroll}
            className="flex-1 overflow-y-auto px-4 py-5 space-y-5 pb-[calc(10rem+env(safe-area-inset-bottom))] lg:pb-6"
          >
            {conv.messages.length === 0 && !streaming && (
              <div className="mx-auto max-w-md pt-6 text-center space-y-4">
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-[var(--accent-soft)] text-[var(--accent)]">
                  <MessageSquareText className="h-6 w-6" />
                </div>
                <div>
                  <h2 className="text-[18px] font-bold tracking-tight">Ask about your PDFs</h2>
                  <p className="mt-1 text-[13.5px] text-[var(--text-secondary)]">
                    Answers link to the source page.
                  </p>
                </div>
                <div className="flex flex-wrap justify-center gap-2">
                  {[
                    "Summarize the main points",
                    "Compare metrics across these PDFs",
                    "Show exact quotes with page numbers",
                  ].map((s) => (
                    <button
                      key={s}
                      onClick={() => handleSend(s)}
                      className="rounded-full bg-[var(--bg-surface)] border border-[var(--separator)] px-3.5 py-2 text-[12.5px] font-medium hover:border-[var(--accent)] hover:text-[var(--accent)] transition"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {conv.messages.map((msg) => (
              <div
                key={msg.id}
                className={cn("flex", msg.role === "user" ? "justify-end" : "justify-start")}
              >
                {msg.role === "user" ? (
                  <div className="max-w-[82%] rounded-[20px] rounded-br-[6px] bg-[var(--accent)] px-4 py-2.5 text-[14.5px] leading-relaxed text-white">
                    {msg.content}
                  </div>
                ) : (
                  <div className="w-full max-w-[92%] space-y-2.5">
                    <div className="ios-card px-4.5 py-3.5">
                      <MessageMarkdown
                        content={msg.content}
                        citations={msg.citations}
                        onCitationClick={handleCitationClick}
                      />

                      {/* Sources Chips */}
                      {msg.citations && msg.citations.length > 0 && (
                        <div className="mt-3.5 flex flex-wrap gap-1.5 border-t border-[var(--separator)] pt-3">
                          {msg.citations.map((cit, idx) => (
                            <button
                              key={`${msg.id}-c-${cit.citation_num}-${idx}`}
                              onClick={() => handleCitationClick(cit)}
                              className="inline-flex items-center gap-1.5 rounded-full bg-[var(--bg-secondary)] px-2.5 py-1 text-[11.5px] font-medium text-[var(--text-secondary)] border border-[var(--separator)] hover:border-[var(--accent)] hover:text-[var(--accent)] transition"
                            >
                              <span className="inline-flex h-4 min-w-[16px] items-center justify-center rounded-full bg-[var(--accent-soft)] px-1 text-[10px] font-bold text-[var(--accent)] tabular-nums">
                                {cit.citation_num}
                              </span>
                              <span className="max-w-[130px] truncate">{cit.document_name}</span>
                              <span className="tabular-nums opacity-70">p.{cit.page_number}</span>
                            </button>
                          ))}
                        </div>
                      )}
                    </div>

                    {/* Message Actions */}
                    <div className="flex flex-wrap items-center gap-1.5 px-1 text-[var(--text-tertiary)]">
                      <LiquidGlassButton
                        label="Share"
                        icon={Share2}
                        side="top"
                        align="start"
                        menuWidth={206}
                        className="scale-[0.86] origin-left -ml-1.5"
                        actions={[
                          { id: "copy", label: "Copy answer", icon: Copy, done: "Copied" },
                          { id: "citations", label: "Copy citations", icon: Quote, done: "Copied" },
                        ]}
                        onSelect={(id) => {
                          if (id === "copy") {
                            void navigator.clipboard
                              .writeText(msg.content)
                              .then(() => {
                                setCopiedId(msg.id);
                                toast("Copied answer", "success");
                                setTimeout(() => setCopiedId(null), 1500);
                              })
                              .catch(() => toast("Could not copy answer", "info"));
                          } else {
                            const citations = (msg.citations || [])
                              .map((c) => `[${c.citation_num}] ${c.document_name} · p.${c.page_number}`)
                              .join("\n");
                            if (!citations) {
                              toast("No citations on this answer", "info");
                              return;
                            }
                            void navigator.clipboard
                              .writeText(citations)
                              .then(() => toast("Copied citations", "success"))
                              .catch(() => toast("Could not copy citations", "info"));
                          }
                        }}
                      />
                      {msg.id === conv.messages[conv.messages.length - 1]?.id && !streaming && (
                        <button
                          onClick={() => void handleSend(undefined, undefined, true)}
                          className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11.5px] hover:bg-[var(--bg-surface)] hover:text-[var(--accent)]"
                        >
                          Regenerate
                        </button>
                      )}
                      <button
                        onClick={() => handleBookmark(msg)}
                        className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11.5px] hover:bg-[var(--bg-surface)] hover:text-[var(--accent)]"
                      >
                        <Bookmark className="h-3.5 w-3.5" />
                        Save
                      </button>
                      <button
                        onClick={() => setRatingMsgId(msg.id)}
                        className={cn(
                          "inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11.5px] hover:bg-[var(--bg-surface)] hover:text-[var(--accent)]",
                          msg.feedback === 1 && "text-[var(--success)]",
                          msg.feedback === -1 && "text-[var(--danger)]",
                        )}
                        aria-label="Rate answer"
                      >
                        <Star className="h-3.5 w-3.5" />
                        {msg.feedback != null ? "Rated" : "Rate"}
                      </button>
                      {copiedId === msg.id && (
                        <span className="inline-flex items-center gap-1 text-[11px] text-[var(--success)]">
                          <Check className="h-3 w-3" /> Copied
                        </span>
                      )}
                      {msg.latency_ms != null && (
                        <span className="ml-auto tabular-nums text-[11px]">
                          {formatModelLabel(msg.model_name)} · {msg.latency_ms}ms
                        </span>
                      )}
                    </div>

                    {/* Suggested Follow-ups */}
                    {msg.followups && msg.followups.length > 0 && msg.id === conv.messages[conv.messages.length - 1]?.id && !streaming && (
                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {msg.followups.map((f) => (
                          <button
                            key={f}
                            onClick={() => handleSend(f)}
                            className="rounded-full bg-[var(--accent-soft)] px-3 py-1.5 text-[12px] font-medium text-[var(--accent)] hover:bg-[var(--accent)] hover:text-white transition"
                          >
                            {f}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))}

            {/* Live Streaming Bubble */}
            {streaming && (
              <div className="w-full max-w-[92%] ios-card px-4.5 py-3.5 space-y-2">
                {streamingText ? (
                  <MessageMarkdown
                    content={streamingText}
                    citations={streamingSources}
                    onCitationClick={handleCitationClick}
                  />
                ) : (
                  <div className="flex items-center gap-2 text-[13px] text-[var(--text-secondary)]">
                    <Loader2 className="h-4 w-4 animate-spin text-[var(--accent)]" />
                    Searching PDFs...
                  </div>
                )}
              </div>
            )}
            <div ref={bottomRef} />
          </div>

          {/* Floating Frosted iOS Composer */}
          <div className="fixed bottom-[calc(64px+env(safe-area-inset-bottom))] left-0 right-0 z-20 px-3 pb-2 lg:static lg:px-4 lg:pb-4 lg:pt-2">
            {/* Mode Chips */}
            <div className="mb-2 flex items-center gap-1.5 overflow-x-auto no-scrollbar">
              {MODES.map((m) => (
                <button
                  key={m.id}
                  type="button"
                  onClick={() => setMode(m.id)}
                  className={cn(
                    "shrink-0 rounded-full px-3 py-1 text-[11.5px] font-semibold transition border",
                    mode === m.id
                      ? "bg-[var(--accent)] text-white border-transparent"
                      : "ios-glass text-[var(--text-secondary)] hover:text-[var(--text-primary)]",
                  )}
                >
                  {m.label}
                </button>
              ))}
            </div>

            <form
              onSubmit={(e) => {
                e.preventDefault();
                handleSend();
              }}
              className="ios-glass-strong flex items-end gap-2 rounded-[24px] p-1.5 pl-3.5"
            >
              <textarea
                rows={1}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    handleSend();
                  }
                }}
                placeholder={
                  conv.scope_mode === "all"
                    ? "Ask across all uploaded PDFs..."
                    : `Ask across ${conv.documents.length} selected PDF${conv.documents.length === 1 ? "" : "s"}...`
                }
                className="max-h-28 min-h-[38px] flex-1 resize-none bg-transparent py-2 text-[14.5px] leading-snug outline-none placeholder:text-[var(--text-tertiary)]"
              />
              {streaming ? (
                <button
                  type="button"
                  onClick={() => abortRef.current?.abort()}
                  className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[var(--danger)] text-white"
                  aria-label="Stop"
                >
                  <Square className="h-3.5 w-3.5 fill-current" />
                </button>
              ) : (
                <button
                  type="submit"
                  disabled={!input.trim()}
                  className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-[var(--accent)] text-white transition active:scale-95 disabled:opacity-35"
                  aria-label="Send message"
                >
                  <ArrowUp className="h-4.5 w-4.5 stroke-[2.5]" />
                </button>
              )}
            </form>
          </div>
        </div>
      </div>

      {/* Add / Switch Scoped PDFs Sheet */}
      <ModalSheet
        open={addPdfOpen}
        onClose={() => setAddPdfOpen(false)}
        title="Manage Chat PDFs"
        subtitle="Toggle which PDFs this chat searches."
      >
        <div className="space-y-2">
          <button
            disabled={mutating}
            onClick={async () => {
              if (mutatingRef.current) return;
              mutatingRef.current = true;
              setMutating(true);
              try {
                const res = await updateConversation(conv.id, { scope_mode: "all", document_ids: [] });
                setConv((prev) => (prev && prev.id === conv.id ? res.conversation : prev));
                setAddPdfOpen(false);
                toast("Switched to All Library scope", "info");
              } catch (err) {
                toast((err as Error).message, "error");
              } finally {
                mutatingRef.current = false;
                setMutating(false);
              }
            }}
            className="flex w-full items-center justify-between rounded-2xl bg-[var(--accent-soft)] px-4 py-3 text-[14px] font-semibold text-[var(--accent)] disabled:opacity-50"
          >
            <span>Search All Library ({allDocs.length} PDFs)</span>
            {conv.scope_mode === "all" && <Check className="h-4 w-4" />}
          </button>

          <div className="divide-y divide-[var(--separator)] rounded-2xl border border-[var(--separator)] overflow-hidden">
            {allDocs.map((doc) => {
              const active = conv.scope_mode === "selected" && conv.documents.some((d) => d.id === doc.id);
              return (
                <button
                  key={doc.id}
                  onClick={() => {
                    const currentIds = conv.scope_mode === "selected" ? conv.documents.map((d) => d.id) : [];
                    const next = active ? currentIds.filter((x) => x !== doc.id) : [...currentIds, doc.id];
                    handleUpdateScopeDocs(next);
                  }}
                  className="flex w-full items-center gap-3 px-4 py-3 text-left text-[13.5px] hover:bg-[var(--bg-secondary)]"
                >
                  <FileText className="h-4 w-4 shrink-0 text-[var(--danger)]" />
                  <span className="flex-1 truncate font-medium">{doc.title}</span>
                  <span className="tabular-nums text-[11.5px] text-[var(--text-tertiary)]">{doc.page_count}p</span>
                  <div
                    className={cn(
                      "flex h-5 w-5 items-center justify-center rounded-full border",
                      active ? "bg-[var(--accent)] border-[var(--accent)] text-white" : "border-[var(--separator)]",
                    )}
                  >
                    {active && <Check className="h-3 w-3 stroke-[3]" />}
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      </ModalSheet>

      {/* Helpful rating sheet */}
      <ModalSheet
        open={!!ratingMsgId}
        onClose={() => setRatingMsgId(null)}
        title="Rate this answer"
        subtitle="Helps improve future answers."
        maxWidth="max-w-xl"
      >
        {ratingMsgId && (
          <HelpfulRating
            question="Was this answer helpful?"
            onSubmit={(feedback) => {
              const msgId = ratingMsgId;
              setRatingMsgId(null);
              void handleFeedback(msgId, feedback.rating >= 4 ? 1 : -1);
            }}
          />
        )}
      </ModalSheet>

      {/* Export Sheet */}
      <ModalSheet open={exportOpen} onClose={() => setExportOpen(false)} title="Export Conversation" maxWidth="max-w-sm">
        <div className="space-y-2">
          {[
            { fmt: "md" as const, label: "Markdown (.md)", desc: "Best for Notion, Obsidian & GitHub" },
            { fmt: "pdf" as const, label: "PDF Document (.pdf)", desc: "Formatted printable report with citations" },
            { fmt: "txt" as const, label: "Plain Text (.txt)", desc: "Lightweight universal transcript" },
          ].map((opt) => (
            <button
              key={opt.fmt}
              onClick={() => handleExport(opt.fmt)}
              className="flex w-full items-center justify-between rounded-2xl bg-[var(--bg-secondary)] px-4 py-3 text-left hover:bg-[var(--accent-soft)] transition"
            >
              <div>
                <p className="text-[14px] font-semibold">{opt.label}</p>
                <p className="text-[12px] text-[var(--text-secondary)]">{opt.desc}</p>
              </div>
              <Download className="h-4 w-4 text-[var(--accent)]" />
            </button>
          ))}
        </div>
      </ModalSheet>

      <PromptDialog
        open={shareOpen}
        onClose={() => setShareOpen(false)}
        title="Share conversation"
        description="Optionally protect the link with a password (min 8 characters if set)."
        inputType="password"
        placeholder="Optional share password (8+ chars)"
        confirmLabel="Create link"
        onSubmit={(value) => createConversationShare(value)}
      />
      <PromptDialog
        open={!!shareLinkDialog}
        onClose={() => setShareLinkDialog(null)}
        title="Share link"
        description="Clipboard access is unavailable. Copy this link manually."
        readOnly
        defaultValue={shareLinkDialog || ""}
        confirmLabel="Done"
        onSubmit={() => setShareLinkDialog(null)}
      />
      <PromptDialog
        open={renameOpen}
        onClose={() => setRenameOpen(false)}
        title="Rename conversation"
        defaultValue={conv?.title || ""}
        required
        confirmLabel="Save"
        onSubmit={(value) => renameConversationTo(value)}
      />
    </div>
  );
}

export default function ChatWorkspacePage() {
  return (
    <Suspense
      fallback={
        <div className="flex h-full items-center justify-center">
          <Loader2 className="h-6 w-6 animate-spin text-[var(--accent)]" />
        </div>
      }
    >
      <ChatWorkspaceInner />
    </Suspense>
  );
}
