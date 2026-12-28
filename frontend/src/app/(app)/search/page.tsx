"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Search as SearchIcon } from "lucide-react";
import { EmptyState } from "@/components/ui/primitives";
import { apiFetch } from "@/lib/api";

export default function SearchPage() {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Array<Record<string, unknown>>>([]);
  const [loading, setLoading] = useState(false);
  const [searched, setSearched] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const reqIdRef = useRef(0);

  const run = useCallback(async (q: string) => {
    abortRef.current?.abort();
    const trimmed = q.trim();
    if (!trimmed) {
      reqIdRef.current += 1;
      setItems([]);
      setSearched(false);
      setError(null);
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    abortRef.current = controller;
    const reqId = ++reqIdRef.current;
    setLoading(true);
    setError(null);
    try {
      const sp = new URLSearchParams({ q: trimmed, scope: "all", limit: "40" });
      const res = await apiFetch<{ items: Array<Record<string, unknown>> }>(
        `/api/v1/search?${sp.toString()}`,
        { signal: controller.signal },
      );
      if (reqId !== reqIdRef.current) return;
      setItems(res.items || []);
      setSearched(true);
    } catch (err) {
      if ((err as Error).name === "AbortError" || reqId !== reqIdRef.current) return;
      setItems([]);
      setSearched(true);
      setError((err as Error).message || "Search failed. Please try again.");
    } finally {
      if (reqId === reqIdRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!query.trim()) {
      void run(query);
      return;
    }
    const t = setTimeout(() => void run(query), 200);
    return () => {
      clearTimeout(t);
      abortRef.current?.abort();
    };
  }, [query, run]);

  const hrefFor = (item: Record<string, unknown>) => {
    const jump = String(item.jump_url || "/dashboard");
    const qIdx = jump.indexOf("?");
    const qs = qIdx >= 0 ? jump.slice(qIdx) : "";
    if (jump.startsWith("/library")) return `/library${qs}`;
    if (jump.startsWith("/chat")) return jump;
    if (jump.startsWith("/saved")) return `/saved${qs}`;
    if (jump.startsWith("/quiz/")) {
      const quizId = jump.slice(0, qIdx >= 0 ? qIdx : jump.length).split("/").filter(Boolean).pop();
      return quizId ? `/quiz?quizId=${encodeURIComponent(quizId)}` : "/quiz";
    }
    if (jump.startsWith("/quiz")) return `/quiz${qs}`;
    if (item.document_id) {
      const sp = new URLSearchParams({ doc: String(item.document_id) });
      if (item.page_number) sp.set("page", String(item.page_number));
      return `/library?${sp.toString()}`;
    }
    if (item.note_id) return `/saved?note=${encodeURIComponent(String(item.note_id))}`;
    return "/dashboard";
  };

  return (
    <div className="mx-auto w-full max-w-4xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">Global Search</h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">
          Search passages, chats, saved notes, and quizzes across your library.
        </p>
      </div>
      <div className="relative">
        <SearchIcon className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--text-tertiary)]" />
        <input
          autoFocus
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search your workspace..."
          className="ios-input w-full rounded-full py-2.5 pl-10 pr-4 text-[14.5px]"
        />
      </div>
      {loading ? (
        <div className="ios-card h-32 animate-pulse" />
      ) : error ? (
        <div className="ios-card p-6 text-center space-y-2">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{error}</p>
          <button
            type="button"
            onClick={() => void run(query)}
            className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold"
          >
            Retry
          </button>
        </div>
      ) : !searched ? (
        <EmptyState icon={<SearchIcon className="h-6 w-6" />} title="Search everything" description="Type a phrase to search document text, chats, notes, and quizzes." />
      ) : items.length === 0 ? (
        <EmptyState icon={<SearchIcon className="h-6 w-6" />} title="No matches" description="Try a shorter or different search phrase." />
      ) : (
        <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
          {items.map((item, idx) => (
            <Link key={`${item.kind}-${item.id}-${idx}`} href={hrefFor(item)} className="block px-4 py-3.5 hover:bg-[var(--bg-secondary)]/55">
              <div className="flex items-center gap-2">
                <span className="rounded-full bg-[var(--accent-soft)] px-2 py-0.5 text-[10.5px] font-semibold uppercase tracking-wider text-[var(--accent)]">
                  {String(item.kind || "item")}
                </span>
                <p className="truncate text-[14px] font-semibold">{String(item.title || "")}</p>
              </div>
              {item.subtitle ? <p className="mt-1 text-[11.5px] text-[var(--text-tertiary)]">{String(item.subtitle)}</p> : null}
              {item.snippet ? <p className="mt-1.5 line-clamp-2 text-[12.5px] text-[var(--text-secondary)]">{String(item.snippet)}</p> : null}
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}
