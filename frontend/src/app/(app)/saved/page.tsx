"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Bookmark, Copy, Link2, Search, Share2, Trash2 } from "lucide-react";
import { useToast } from "@/components/providers";
import { MessageMarkdown } from "@/components/chat/MessageMarkdown";
import { EmptyState, PromptDialog } from "@/components/ui/primitives";
import LiquidGlassButton from "@/components/kokonutui/liquid-glass-button";
import UndoButton from "@/components/kokonutui/undo-button";
import { createShareLink, deleteSavedNote, listSavedNotes } from "@/lib/backend";
import type { SavedNote } from "@/lib/types";
import { formatRelativeTime } from "@/lib/utils";

export default function SavedPage() {
  const { toast } = useToast();
  const [notes, setNotes] = useState<SavedNote[]>([]);
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [shareNoteId, setShareNoteId] = useState<string | null>(null);
  const [shareLinkDialog, setShareLinkDialog] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const reqIdRef = useRef(0);
  const busyRef = useRef(false);
  const shareBusyRef = useRef(false);

  useEffect(() => {
    const trimmed = query.trim();
    if (!trimmed) {
      setDebouncedQuery("");
      return;
    }
    const t = window.setTimeout(() => setDebouncedQuery(trimmed), 200);
    return () => window.clearTimeout(t);
  }, [query]);

  const load = useCallback(async () => {
    const reqId = ++reqIdRef.current;
    setLoadError(null);
    try {
      const res = await listSavedNotes(debouncedQuery);
      if (reqId !== reqIdRef.current) return;
      setNotes(res.notes);
    } catch (err) {
      if (reqId !== reqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load saved notes";
      setLoadError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === reqIdRef.current) setLoading(false);
    }
  }, [debouncedQuery, toast]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleDelete = async (id: string) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusyId(id);
    try {
      await deleteSavedNote(id);
      setNotes((prev) => prev.filter((n) => n.id !== id));
      toast("Bookmark removed", "info");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      busyRef.current = false;
      setBusyId(null);
    }
  };

  const handleShare = (id: string) => {
    setShareNoteId(id);
  };

  const createNoteShare = async (password: string) => {
    if (!shareNoteId || shareBusyRef.current) return;
    const trimmedPw = password.trim();
    if (trimmedPw.length > 0 && trimmedPw.length < 8) {
      toast("Share password must be at least 8 characters.", "error");
      return;
    }
    shareBusyRef.current = true;
    try {
      const res = await createShareLink({
        resource_type: "saved_note",
        resource_id: shareNoteId,
        password: trimmedPw || null,
      });
      const token = String(res.share.token || "").trim();
      if (!token) {
        toast("Share link could not be generated.", "error");
        return;
      }
      const url = `${window.location.origin}/share/${encodeURIComponent(token)}`;
      setShareNoteId(null);
      try {
        await navigator.clipboard.writeText(url);
        toast("Share link copied to clipboard", "success");
      } catch {
        setShareLinkDialog(url);
      }
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      shareBusyRef.current = false;
    }
  };

  const safeCopyContent = async (text: string) => {
    try {
      if (!navigator.clipboard) throw new Error("Clipboard unavailable");
      await navigator.clipboard.writeText(text);
      toast("Copied answer", "success");
    } catch {
      toast("Could not copy answer", "error");
    }
  };

  return (
    <div className="mx-auto w-full max-w-4xl px-4 py-6 sm:px-6 lg:px-8 space-y-5">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">
          Saved
        </h1>
        <p className="mt-0.5 text-[13.5px] text-[var(--text-secondary)]">
          Bookmarked answers and their sources.
        </p>
      </div>

      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--text-tertiary)]" />
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search saved notes..."
          className="ios-input w-full py-2.5 pl-9 pr-3 text-[14px]"
        />
      </div>

      {loading ? (
        <div className="ios-card h-36 animate-pulse" />
      ) : loadError && notes.length === 0 ? (
        <div className="ios-card p-6 text-center space-y-3">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{loadError}</p>
          <button
            type="button"
            onClick={() => {
              setLoading(true);
              void load();
            }}
            className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold"
          >
            Retry
          </button>
        </div>
      ) : notes.length === 0 ? (
        <EmptyState
          icon={<Bookmark className="h-6 w-6" />}
          title="No saved answers yet"
          description="Save an answer from a chat to find it here."
        />
      ) : (
        <div className="space-y-4">
          {notes.map((n) => (
            <div key={n.id} className="ios-card p-5 space-y-3">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h3 className="text-[16px] font-semibold tracking-tight">{n.title}</h3>
                  <p className="text-[12px] text-[var(--text-tertiary)]">{formatRelativeTime(n.created_at)}</p>
                </div>
                <div className="flex items-center gap-1.5">
                  <LiquidGlassButton
                    label="Share"
                    icon={Share2}
                    align="end"
                    menuWidth={210}
                    actions={[
                      { id: "link", label: "Create share link", icon: Link2, done: "Opened" },
                      { id: "copy", label: "Copy answer", icon: Copy, done: "Copied" },
                    ]}
                    onSelect={(id) => {
                      if (id === "link") {
                        handleShare(n.id);
                      } else {
                        void safeCopyContent(n.content);
                      }
                    }}
                  />
                  <UndoButton
                    label="Remove"
                    doneLabel="Removed"
                    icon={Trash2}
                    duration={4000}
                    pauseOnHover={false}
                    resetAfter={1200}
                    onCommit={() => {
                      void handleDelete(n.id);
                    }}
                    className="h-8 border-[var(--separator)] bg-transparent text-[12px] text-[var(--text-tertiary)]"
                  />
                </div>
              </div>
              <MessageMarkdown content={n.content} />
              {(n.tags?.length > 0 || n.citations?.length > 0) && (
                <div className="flex flex-wrap gap-1.5 border-t border-[var(--separator)] pt-3">
                  {n.citations?.map((c, idx) => (
                    <span
                      key={idx}
                      className="rounded-full bg-[var(--accent-soft)] px-2.5 py-0.5 text-[11px] font-semibold text-[var(--accent)]"
                    >
                      {c.document_name} · p.{c.page_number}
                    </span>
                  ))}
                  {n.tags?.map((t) => (
                    <span
                      key={t}
                      className="rounded-full bg-[var(--bg-secondary)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--text-secondary)]"
                    >
                      #{t}
                    </span>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
      <PromptDialog
        open={!!shareNoteId}
        onClose={() => setShareNoteId(null)}
        title="Share saved note"
        description="Optionally protect the link with a password (min 8 characters if set)."
        inputType="password"
        placeholder="Optional share password (8+ chars)"
        confirmLabel="Create link"
        onSubmit={(value) => createNoteShare(value)}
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
    </div>
  );
}
