"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { BookOpen, FileCheck2, FileWarning, Folder, Layers, Sparkles } from "lucide-react";
import NotificationStack, { type StackNotification } from "@/components/kokonutui/notification-stack";
import { useAuth } from "@/components/providers";
import { invalidateApiCacheByPrefix } from "@/lib/api";

export interface RealtimePayload {
  type: string;
  ts?: number;
  action?: string;
  document_id?: string;
  title?: string;
  status?: string;
  name?: string;
  score?: number;
  total?: number;
  [key: string]: unknown;
}

interface NotificationContextValue {
  pushNotification: (note: Omit<StackNotification, "id" | "time"> & { id?: string; time?: string }) => void;
  dismissNotification: (id: string) => void;
  clearNotifications: () => void;
}

const NotificationContext = createContext<NotificationContextValue>({
  pushNotification: () => {},
  dismissNotification: () => {},
  clearNotifications: () => {},
});

export function useNotifications() {
  return useContext(NotificationContext);
}

const MAX_STACK_ITEMS = 6;
const EVENT_PREFIXES: Record<string, string[]> = {
  "document.updated": ["/api/v1/documents", "/api/v1/dashboard", "/api/v1/collections", "/api/v1/search"],
  "collection.updated": ["/api/v1/collections", "/api/v1/documents", "/api/v1/dashboard"],
  "saved.updated": ["/api/v1/saved", "/api/v1/dashboard"],
  "quiz.updated": ["/api/v1/quiz", "/api/v1/dashboard"],
  "flashcard.updated": ["/api/v1/flashcards", "/api/v1/dashboard"],
  "workspace.updated": ["/api/v1/workspaces", "/api/v1/documents"],
  "conversation.updated": ["/api/v1/conversations", "/api/v1/dashboard"],
  "profile.updated": ["/api/v1/me"],
};

const REALTIME_EVENTS = Object.keys(EVENT_PREFIXES);

function shortTime(): string {
  try {
    return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  } catch {
    return "now";
  }
}

function buildNotification(payload: RealtimePayload): StackNotification | null {
  const id = `${payload.type}-${payload.ts || Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
  const time = shortTime();

  if (payload.type === "document.updated") {
    if (payload.status === "ready") {
      return {
        id,
        app: "Library",
        title: payload.title ? String(payload.title) : "PDF ready to chat",
        body: "Indexing finished — ask questions right away without reloading.",
        time,
        icon: (
          <span className="flex size-8 items-center justify-center rounded-lg bg-emerald-500 text-white">
            <FileCheck2 className="size-4" />
          </span>
        ),
      };
    }
    if (payload.status === "failed") {
      return {
        id,
        app: "Library",
        title: payload.title ? `Failed: ${String(payload.title)}` : "Indexing failed",
        body: "Open Library to inspect the error or retry.",
        time,
        icon: (
          <span className="flex size-8 items-center justify-center rounded-lg bg-rose-500 text-white">
            <FileWarning className="size-4" />
          </span>
        ),
      };
    }
    return null;
  }

  if (payload.type === "quiz.updated" && payload.action === "completed") {
    return {
      id,
      app: "Quiz",
      title: "Quiz graded",
      body: `Score: ${payload.score ?? 0}/${payload.total ?? 0}`,
      time,
      icon: (
        <span className="flex size-8 items-center justify-center rounded-lg bg-indigo-500 text-white">
          <Sparkles className="size-4" />
        </span>
      ),
    };
  }

  if (payload.type === "flashcard.updated" && payload.action === "created") {
    return {
      id,
      app: "Flashcards",
      title: payload.title ? String(payload.title) : "New deck created",
      body: "Ready for spaced-repetition study.",
      time,
      icon: (
        <span className="flex size-8 items-center justify-center rounded-lg bg-amber-500 text-white">
          <Layers className="size-4" />
        </span>
      ),
    };
  }

  if (payload.type === "collection.updated" && payload.action === "created") {
    return {
      id,
      app: "Collections",
      title: payload.name ? String(payload.name) : "Collection added",
      body: "Your library sidebar updated live.",
      time,
      icon: (
        <span className="flex size-8 items-center justify-center rounded-lg bg-sky-500 text-white">
          <Folder className="size-4" />
        </span>
      ),
    };
  }

  if (payload.type === "saved.updated" && payload.action === "created") {
    return {
      id,
      app: "Saved",
      title: payload.title ? String(payload.title) : "Answer saved",
      body: "Added to your Saved notes.",
      time,
      icon: (
        <span className="flex size-8 items-center justify-center rounded-lg bg-blue-500 text-white">
          <BookOpen className="size-4" />
        </span>
      ),
    };
  }

  return null;
}

export function RealtimeProvider({ children }: { children: React.ReactNode }) {
  const { user, refreshUser } = useAuth();
  const [notes, setNotes] = useState<StackNotification[]>([]);
  const retryRef = useRef(0);
  const timerRef = useRef<number | null>(null);
  const refreshUserRef = useRef(refreshUser);
  refreshUserRef.current = refreshUser;

  const pushNotification = useCallback(
    (note: Omit<StackNotification, "id" | "time"> & { id?: string; time?: string }) => {
      const full: StackNotification = {
        ...note,
        id: note.id || `note-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        time: note.time || shortTime(),
      };
      setNotes((prev) => [full, ...prev.filter((n) => n.id !== full.id)].slice(0, MAX_STACK_ITEMS));
    },
    [],
  );

  const dismissNotification = useCallback((id: string) => {
    setNotes((prev) => prev.filter((n) => n.id !== id));
  }, []);

  const clearNotifications = useCallback(() => {
    setNotes([]);
  }, []);

  useEffect(() => {
    if (!user?.id || typeof window === "undefined" || typeof EventSource === "undefined") {
      setNotes([]);
      return;
    }

    let closed = false;
    let source: EventSource | null = null;

    const handleEvent = (raw: MessageEvent<string>, eventType: string) => {
      let parsed: RealtimePayload = { type: eventType };
      try {
        const data = JSON.parse(raw.data || "{}") as Record<string, unknown>;
        parsed = { ...data, type: eventType };
      } catch {
        // ignore malformed frames
      }
      const prefixes = EVENT_PREFIXES[eventType] || [];
      for (const prefix of prefixes) {
        invalidateApiCacheByPrefix(prefix);
      }
      if (eventType === "collection.updated" || eventType === "document.updated") {
        window.dispatchEvent(new Event("pdfchat:collections-changed"));
      }
      if (eventType === "profile.updated") {
        void refreshUserRef.current();
      }
      window.dispatchEvent(new CustomEvent<RealtimePayload>("pdfchat:realtime", { detail: parsed }));
      const card = buildNotification(parsed);
      if (card) {
        setNotes((prev) => [card, ...prev.filter((n) => n.id !== card.id)].slice(0, MAX_STACK_ITEMS));
      }
    };

    const connect = () => {
      if (closed) return;
      if (source) {
        source.close();
        source = null;
      }
      const es = new EventSource("/api/v1/events/stream", { withCredentials: true });
      source = es;

      es.addEventListener("connected", () => {
        retryRef.current = 0;
      });

      for (const evt of REALTIME_EVENTS) {
        es.addEventListener(evt, (e) => handleEvent(e as MessageEvent<string>, evt));
      }

      es.onerror = () => {
        es.close();
        source = null;
        if (closed) return;
        const attempt = Math.min(retryRef.current++, 5);
        const delay = Math.min(30_000, 1000 * 2 ** attempt) + Math.floor(Math.random() * 500);
        if (timerRef.current !== null) window.clearTimeout(timerRef.current);
        timerRef.current = window.setTimeout(connect, delay);
      };
    };

    const onVisibility = () => {
      if (document.visibilityState === "visible" && !source && !closed) {
        retryRef.current = 0;
        connect();
      }
    };

    connect();
    document.addEventListener("visibilitychange", onVisibility);

    return () => {
      closed = true;
      document.removeEventListener("visibilitychange", onVisibility);
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      if (source) {
        source.close();
        source = null;
      }
    };
  }, [user?.id]);

  const ctx = useMemo(
    () => ({ pushNotification, dismissNotification, clearNotifications }),
    [pushNotification, dismissNotification, clearNotifications],
  );

  return (
    <NotificationContext.Provider value={ctx}>
      {children}
      {notes.length > 0 && (
        <aside
          aria-label="Live notifications"
          className="pointer-events-none fixed right-3 top-3 z-50 w-[min(22rem,calc(100vw-1.5rem))] pr-[env(safe-area-inset-right)] pt-[env(safe-area-inset-top)]"
        >
          <div className="pointer-events-auto">
            <NotificationStack
              hideWhenEmpty
              notifications={notes}
              onDismiss={dismissNotification}
              className="w-full max-w-none"
            />
          </div>
        </aside>
      )}
    </NotificationContext.Provider>
  );
}
