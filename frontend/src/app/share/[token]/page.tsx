"use client";

import React, { Suspense, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { Loader2, Lock, ShieldCheck } from "lucide-react";
import { MessageMarkdown } from "@/components/chat/MessageMarkdown";
import { getPublicShare } from "@/lib/backend";

interface ShareMessage {
  id: string;
  role: string;
  content: string;
  created_at?: string;
}

function ShareInner() {
  const params = useParams<{ token: string }>();
  const token = typeof params.token === "string" ? params.token : "";
  const [data, setData] = useState<{ resource: Record<string, unknown>; view_count: number } | null>(null);
  const [password, setPassword] = useState("");
  const [needsPassword, setNeedsPassword] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const reqIdRef = useRef(0);
  const submittingRef = useRef(false);

  const load = useCallback(
    async (pw?: string) => {
      if (pw !== undefined && submittingRef.current) return;
      if (pw !== undefined) submittingRef.current = true;
      const reqId = ++reqIdRef.current;
      setLoading(true);
      setError(null);
      try {
        const res = await getPublicShare(token, pw);
        if (reqId !== reqIdRef.current) return;
        setData(res);
        setNeedsPassword(false);
      } catch (err) {
        if (reqId !== reqIdRef.current) return;
        const message = (err as Error).message || "Could not open this share link.";
        if (message === "password_required") {
          setNeedsPassword(true);
        } else if (message === "invalid_password") {
          setNeedsPassword(true);
          setError("Incorrect password. Please try again.");
        } else {
          setError(message);
        }
      } finally {
        if (pw !== undefined) submittingRef.current = false;
        if (reqId === reqIdRef.current) setLoading(false);
      }
    },
    [token],
  );

  useEffect(() => {
    if (token) void load();
  }, [load, token]);

  const resource = data?.resource || {};
  const type = String(resource.type || "");

  return (
    <div className="min-h-screen bg-[var(--bg-canvas)] px-4 py-10">
      <div className="mx-auto max-w-3xl space-y-5">
        <div className="flex items-center justify-between">
          <Link href="/" className="flex items-center gap-2.5">
            <span className="text-[15px] font-bold tracking-tight">PDF Chatbot</span>
          </Link>
          <span className="text-[12px] text-[var(--text-tertiary)]">Shared view</span>
        </div>

        {loading ? (
          <div className="ios-card flex items-center justify-center gap-2 py-20 text-[14px] text-[var(--text-secondary)]">
            <Loader2 className="h-5 w-5 animate-spin text-[var(--accent)]" />
            Loading shared content…
          </div>
        ) : needsPassword ? (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void load(password);
            }}
            className="ios-card mx-auto max-w-md space-y-4 p-6 text-center"
          >
            <Lock className="mx-auto h-9 w-9 text-[var(--accent)]" />
            <h1 className="text-[19px] font-bold">Password protected</h1>
            <p className="text-[13.5px] text-[var(--text-secondary)]">Enter the password to view this shared item.</p>
            <input
              type="password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="ios-input w-full px-3.5 py-2.5 text-[14.5px]"
              placeholder="Share password"
            />
            {error && <p className="text-[13px] text-[var(--danger)]">{error}</p>}
            <button type="submit" className="ios-btn-primary w-full rounded-full py-2.5 text-[14px]">Unlock</button>
          </form>
        ) : error ? (
          <div className="ios-card mx-auto max-w-md p-6 text-center space-y-3">
            <p className="text-[15px] font-semibold text-[var(--danger)]">{error}</p>
            <div className="flex flex-wrap justify-center gap-2">
              {token ? (
                <button
                  type="button"
                  onClick={() => void load()}
                  className="ios-btn-primary rounded-full px-4 py-2 text-[13px]"
                >
                  Retry
                </button>
              ) : null}
              <Link href="/login" className="ios-btn-secondary inline-block rounded-full px-4 py-2 text-[13px]">Sign in</Link>
            </div>
          </div>
        ) : data ? (
          <div className="ios-card space-y-4 p-6">
            <div className="flex items-center gap-2 text-[12px] font-semibold text-[var(--accent)]">
              <ShieldCheck className="h-4 w-4" />
              {type.replace("_", " ")} · {data.view_count} view{data.view_count === 1 ? "" : "s"}
            </div>
            {type === "conversation" && (
              <div className="space-y-4">
                <h1 className="text-[22px] font-bold tracking-tight">{String(resource.title || "Shared conversation")}</h1>
                {((resource.messages as ShareMessage[]) || []).map((msg) => (
                  <div key={msg.id} className={msg.role === "user" ? "ml-auto max-w-[85%] rounded-2xl bg-[var(--accent)] px-4 py-2 text-[14px] text-white" : "max-w-[92%] rounded-2xl bg-[var(--bg-secondary)] px-4 py-3"}>
                    {msg.role === "user" ? msg.content : <MessageMarkdown content={msg.content} />}
                  </div>
                ))}
              </div>
            )}
            {type === "saved_note" && (
              <div>
                <h1 className="text-[22px] font-bold tracking-tight">{String(resource.title || "Shared note")}</h1>
                <div className="mt-4"><MessageMarkdown content={String(resource.content || "")} /></div>
              </div>
            )}
            {type === "quiz" && (
              <div className="space-y-3">
                <h1 className="text-[22px] font-bold tracking-tight">{String(resource.title || "Shared quiz")}</h1>
                <p className="text-[13.5px] text-[var(--text-secondary)]">Score: {String(resource.score ?? 0)} / {String(resource.total ?? 0)} ({String(resource.percentage ?? 0)}%)</p>
                {((resource.questions as Array<Record<string, unknown>>) || []).map((q, idx) => (
                  <div key={String(q.id || idx)} className="rounded-2xl border border-[var(--separator)] p-4">
                    <p className="text-[14px] font-semibold">{idx + 1}. {String(q.question || "")}</p>
                  </div>
                ))}
              </div>
            )}
            {type === "document" && (
              <div className="space-y-3">
                <h1 className="text-[22px] font-bold tracking-tight">{String(resource.title || "Shared document")}</h1>
                <p className="text-[13px] text-[var(--text-tertiary)]">{String(resource.page_count || 0)} pages</p>
                {resource.summary_text ? <p className="text-[14px] leading-relaxed">{String(resource.summary_text)}</p> : null}
                <div className="flex flex-wrap gap-1.5">
                  {((resource.tags as string[]) || []).map((tag) => (
                    <span key={tag} className="rounded-full bg-[var(--accent-soft)] px-2.5 py-0.5 text-[11.5px] font-semibold text-[var(--accent)]">#{tag}</span>
                  ))}
                </div>
              </div>
            )}
            {type === "collection" && (
              <div className="space-y-3">
                <h1 className="text-[22px] font-bold tracking-tight">{String(resource.name || "Shared collection")}</h1>
                {((resource.documents as Array<Record<string, unknown>>) || []).map((doc) => (
                  <div key={String(doc.id)} className="rounded-2xl border border-[var(--separator)] p-4">
                    <p className="text-[14.5px] font-semibold">{String(doc.title || "Document")}</p>
                    {doc.summary_text ? <p className="mt-1 text-[13px] text-[var(--text-secondary)]">{String(doc.summary_text)}</p> : null}
                  </div>
                ))}
              </div>
            )}
          </div>
        ) : null}
      </div>
    </div>
  );
}

export default function SharePage() {
  return (
    <Suspense fallback={null}>
      <ShareInner />
    </Suspense>
  );
}
