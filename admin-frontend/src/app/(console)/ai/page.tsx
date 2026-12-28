"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { FileText, Megaphone, MessageSquareWarning, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useToast } from "@/components/AdminProviders";
import {
  createAdminAnnouncement,
  createPromptTemplate,
  deleteAdminAnnouncement,
  deletePromptTemplate,
  listAdminAnnouncements,
  listAdminFeedback,
  listAdminPlans,
  listPromptTemplates,
  testProvider,
  updateAdminFeedback,
} from "@/lib/admin-backend";
import { cn } from "@/lib/utils";

export default function AdminAiPage() {
  const { toast } = useToast();
  const [feedback, setFeedback] = useState<Array<Record<string, unknown>>>([]);
  const [templates, setTemplates] = useState<Array<Record<string, unknown>>>([]);
  const [announcements, setAnnouncements] = useState<Array<Record<string, unknown>>>([]);
  const [plans, setPlans] = useState<Array<Record<string, unknown>>>([]);
  const [notesById, setNotesById] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadErrors, setLoadErrors] = useState<string[]>([]);
  const [tpl, setTpl] = useState({ slug: "", title: "", category: "general", body: "" });
  const [ann, setAnn] = useState({ title: "", body: "", severity: "info" });
  const [providerResult, setProviderResult] = useState<string>("");
  const [testingKind, setTestingKind] = useState<string | null>(null);
  const [busyFeedbackId, setBusyFeedbackId] = useState<string | null>(null);
  const [savingTpl, setSavingTpl] = useState(false);
  const [savingAnn, setSavingAnn] = useState(false);
  const [deletingKey, setDeletingKey] = useState<string | null>(null);
  const reqIdRef = useRef(0);

  const load = useCallback(async (fresh = false) => {
    const reqId = ++reqIdRef.current;
    if (fresh) setRefreshing(true);
    const opts = fresh ? { fresh: true } : undefined;
    const labels = ["feedback", "prompt templates", "announcements", "plans"];
    const results = await Promise.allSettled([
      listAdminFeedback(opts),
      listPromptTemplates(opts),
      listAdminAnnouncements(opts),
      listAdminPlans(opts),
    ]);
    if (reqId !== reqIdRef.current) return;
    const errors: string[] = [];
    if (results[0].status === "fulfilled") setFeedback(results[0].value.items || []);
    else errors.push(`Failed to load ${labels[0]}: ${(results[0].reason as Error)?.message || "error"}`);
    if (results[1].status === "fulfilled") setTemplates(results[1].value.items || []);
    else errors.push(`Failed to load ${labels[1]}: ${(results[1].reason as Error)?.message || "error"}`);
    if (results[2].status === "fulfilled") setAnnouncements(results[2].value.items || []);
    else errors.push(`Failed to load ${labels[2]}: ${(results[2].reason as Error)?.message || "error"}`);
    if (results[3].status === "fulfilled") setPlans(results[3].value.items || []);
    else errors.push(`Failed to load ${labels[3]}: ${(results[3].reason as Error)?.message || "error"}`);
    setLoadErrors(errors);
    setLoading(false);
    setRefreshing(false);
    if (errors.length > 0) {
      toast(errors[0], "error");
    }
  }, [toast]);

  useEffect(() => {
    void load(false);
    return () => {
      reqIdRef.current += 1;
    };
  }, [load]);

  const feedbackNote = async (id: string, status: string) => {
    if (busyFeedbackId) return;
    const itemNote = (notesById[id] || "").trim();
    setBusyFeedbackId(id);
    try {
      await updateAdminFeedback(id, status, itemNote || undefined);
      setNotesById((prev) => ({ ...prev, [id]: "" }));
      await load();
      toast("Feedback updated", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      setBusyFeedbackId(null);
    }
  };

  return (
    <div className="mx-auto w-full max-w-6xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-[32px] sm:text-[36px] font-bold tracking-[-0.03em] leading-tight">AI, Plans &amp; Announcements</h1>
          <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">Provider health, prompt templates, feedback triage, plans, and announcements.</p>
        </div>
        <button
          type="button"
          disabled={loading || refreshing}
          onClick={() => void load(true)}
          className="ios-btn-secondary inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] font-semibold disabled:opacity-50"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} />
          Refresh
        </button>
      </div>

      {loadErrors.length > 0 ? (
        <div className="flex flex-wrap items-start justify-between gap-3 rounded-2xl border border-[var(--danger)]/25 bg-[var(--danger-soft)] px-4 py-3 text-[12.5px] text-[var(--danger)]">
          <div className="space-y-1">
            {loadErrors.map((errMsg, idx) => (
              <p key={idx}>{errMsg}</p>
            ))}
          </div>
          <button
            type="button"
            disabled={refreshing}
            onClick={() => void load(true)}
            className="ios-btn-secondary shrink-0 rounded-full px-3.5 py-1 text-[12px] font-semibold disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      ) : null}

      <section className="ios-card flex flex-wrap items-center gap-3 p-4">
        <p className="text-[13px] font-semibold">Provider connection tests</p>
        {(["llm", "embedding", "ocr"] as const).map((kind) => (
          <button
            key={kind}
            disabled={testingKind !== null}
            onClick={async () => {
              if (testingKind !== null) return;
              setTestingKind(kind);
              try {
                const res = await testProvider(kind);
                const parts = [
                  res.message ? String(res.message) : "",
                  res.model ? `model ${String(res.model)}` : "",
                  res.native_dimension ? `${String(res.native_dimension)} dims` : "",
                  res.latency_ms !== undefined && res.latency_ms !== null ? `${String(res.latency_ms)} ms` : "",
                ].filter(Boolean);
                setProviderResult(`${kind}: ${res.ok ? "OK" : "failed"}${parts.length ? ` — ${parts.join(" · ")}` : ""}`);
                toast(`${kind} test complete`, res.ok ? "success" : "error");
              } catch (err) {
                toast((err as Error).message, "error");
              } finally {
                setTestingKind(null);
              }
            }}
            className="ios-btn-secondary rounded-full px-3.5 py-1.5 text-[12px] font-semibold capitalize disabled:opacity-50"
          >
            {testingKind === kind ? `Testing ${kind}…` : `Test ${kind}`}
          </button>
        ))}
        {providerResult ? <p className="w-full text-[12px] text-[var(--text-secondary)]">{providerResult}</p> : null}
      </section>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <section className="ios-card overflow-hidden">
          <p className="flex items-center gap-1.5 border-b border-[var(--separator)] px-4 py-3 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">
            <MessageSquareWarning className="h-3.5 w-3.5" /> Feedback triage ({feedback.length})
          </p>
          <div className="max-h-[55vh] divide-y divide-[var(--separator)] overflow-y-auto">
            {feedback.map((f) => {
              const msgId = String(f.message_id);
              const reviewStatus = String(f.review_status || "open");
              const existingNote = f.admin_note ? String(f.admin_note) : "";
              const isBusy = busyFeedbackId === msgId;
              return (
              <div key={msgId} className="space-y-2 px-4 py-3 text-[12.5px]">
                <p className="font-semibold">{String((f.user as Record<string, unknown>)?.email || "")} · {reviewStatus}</p>
                <p className="text-[var(--text-secondary)]">{String(f.content || "")}</p>
                {existingNote ? (
                  <p className="rounded-xl bg-[var(--bg-secondary)] px-2.5 py-1.5 text-[11.5px] text-[var(--text-secondary)]">
                    <span className="font-semibold">Admin note:</span> {existingNote}
                  </p>
                ) : null}
                <input
                  value={notesById[msgId] || ""}
                  onChange={(e) => setNotesById((prev) => ({ ...prev, [msgId]: e.target.value }))}
                  placeholder="Optional admin note for this feedback"
                  className="ios-input w-full px-2.5 py-1.5 text-[12px]"
                />
                <div className="flex flex-wrap gap-1.5">
                  {["open", "reviewed", "resolved"].map((status) => (
                    <button
                      key={status}
                      disabled={isBusy}
                      onClick={() => void feedbackNote(msgId, status)}
                      className={cn("rounded-full px-2.5 py-1 text-[11px] font-semibold disabled:opacity-50", reviewStatus === status ? "bg-[var(--accent)] text-white" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]")}
                    >
                      {status}
                    </button>
                  ))}
                </div>
              </div>
              );
            })}
            {feedback.length === 0 ? (
              <p className="px-4 py-8 text-center text-[12.5px] text-[var(--text-tertiary)]">
                {loading ? "Loading feedback…" : "No feedback yet."}
              </p>
            ) : null}
          </div>
        </section>

        <section className="space-y-5">
          <div className="ios-card overflow-hidden">
            <p className="flex items-center gap-1.5 border-b border-[var(--separator)] px-4 py-3 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">
              <FileText className="h-3.5 w-3.5" /> Prompt templates ({templates.length})
            </p>
            <div className="max-h-[30vh] divide-y divide-[var(--separator)] overflow-y-auto">
              {templates.map((t) => {
                const tid = String(t.id);
                const dKey = `tpl:${tid}`;
                return (
                <div key={tid} className="flex items-center justify-between gap-3 px-4 py-2.5 text-[12.5px]">
                  <div className="min-w-0">
                    <p className="truncate font-semibold">{String(t.title || "")}</p>
                    <p className="truncate text-[11px] text-[var(--text-tertiary)]">{String(t.slug || "")} · {String(t.category || "")}</p>
                  </div>
                  <button
                    disabled={deletingKey !== null}
                    onClick={async () => {
                      if (deletingKey !== null) return;
                      if (!window.confirm(`Delete prompt template “${String(t.title || t.slug || "")}”?`)) return;
                      setDeletingKey(dKey);
                      try {
                        await deletePromptTemplate(tid);
                        await load(true);
                        toast("Template deleted", "info");
                      } catch (err) {
                        toast((err as Error).message, "error");
                      } finally {
                        setDeletingKey(null);
                      }
                    }}
                    aria-label={`Delete template ${String(t.title || t.slug || "")}`}
                    className="text-[var(--danger)] disabled:opacity-40"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
                );
              })}
              {templates.length === 0 ? (
                <p className="px-4 py-5 text-center text-[12px] text-[var(--text-tertiary)]">
                  {loading ? "Loading templates…" : "No prompt templates yet."}
                </p>
              ) : null}
            </div>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                if (savingTpl) return;
                const slug = tpl.slug.trim();
                const title = tpl.title.trim();
                const category = tpl.category.trim();
                const body = tpl.body.trim();
                if (!/^[a-z0-9][a-z0-9_-]{1,79}$/.test(slug)) {
                  toast("Slug must be 2-80 lowercase letters, numbers, hyphens, or underscores.", "error");
                  return;
                }
                if (title.length < 2 || body.length < 2) {
                  toast("Title and body must be at least 2 characters.", "error");
                  return;
                }
                if (!category || category.length > 40) {
                  toast("Category must be between 1 and 40 characters.", "error");
                  return;
                }
                setSavingTpl(true);
                try {
                  await createPromptTemplate({ slug, title, category, body });
                  setTpl({ slug: "", title: "", category: "general", body: "" });
                  await load();
                  toast("Template created", "success");
                } catch (err) {
                  toast((err as Error).message, "error");
                } finally {
                  setSavingTpl(false);
                }
              }}
              className="space-y-2 border-t border-[var(--separator)] p-3"
            >
              <div className="flex flex-wrap gap-2">
                <input required value={tpl.slug} onChange={(e) => setTpl({ ...tpl, slug: e.target.value })} placeholder="slug (e.g. study-summary)" className="ios-input flex-1 min-w-[120px] px-3 py-2 text-[12.5px]" />
                <input required value={tpl.title} onChange={(e) => setTpl({ ...tpl, title: e.target.value })} placeholder="title" className="ios-input flex-1 min-w-[120px] px-3 py-2 text-[12.5px]" />
                <input required maxLength={40} value={tpl.category} onChange={(e) => setTpl({ ...tpl, category: e.target.value })} placeholder="category" className="ios-input w-28 px-3 py-2 text-[12.5px]" />
              </div>
              <textarea required value={tpl.body} onChange={(e) => setTpl({ ...tpl, body: e.target.value })} placeholder="Template body" rows={2} className="ios-input w-full px-3 py-2 text-[12.5px]" />
              <button type="submit" disabled={savingTpl} className="ios-btn-primary inline-flex items-center gap-1 rounded-full px-3.5 py-1.5 text-[12px] disabled:opacity-50"><Plus className="h-3.5 w-3.5" /> {savingTpl ? "Adding…" : "Add template"}</button>
            </form>
          </div>

          <div className="ios-card overflow-hidden">
            <p className="flex items-center gap-1.5 border-b border-[var(--separator)] px-4 py-3 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">
              <Megaphone className="h-3.5 w-3.5" /> Announcements ({announcements.length})
            </p>
            <div className="max-h-[26vh] divide-y divide-[var(--separator)] overflow-y-auto">
              {announcements.map((a) => {
                const aid = String(a.id);
                const dKey = `ann:${aid}`;
                return (
                <div key={aid} className="flex items-center justify-between gap-3 px-4 py-2.5 text-[12.5px]">
                  <div className="min-w-0">
                    <p className="truncate font-semibold">{String(a.title || "")}</p>
                    <p className="truncate text-[11px] text-[var(--text-tertiary)]">{String(a.severity || "info")} · {a.is_active === false ? "inactive" : "active"}</p>
                  </div>
                  <button
                    disabled={deletingKey !== null}
                    onClick={async () => {
                      if (deletingKey !== null) return;
                      if (!window.confirm(`Delete announcement “${String(a.title || "")}”?`)) return;
                      setDeletingKey(dKey);
                      try {
                        await deleteAdminAnnouncement(aid);
                        await load(true);
                        toast("Announcement deleted", "info");
                      } catch (err) {
                        toast((err as Error).message, "error");
                      } finally {
                        setDeletingKey(null);
                      }
                    }}
                    aria-label={`Delete announcement ${String(a.title || "")}`}
                    className="text-[var(--danger)] disabled:opacity-40"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
                );
              })}
              {announcements.length === 0 ? (
                <p className="px-4 py-5 text-center text-[12px] text-[var(--text-tertiary)]">
                  {loading ? "Loading announcements…" : "No announcements yet."}
                </p>
              ) : null}
            </div>
            <form
              onSubmit={async (e) => {
                e.preventDefault();
                if (savingAnn) return;
                const title = ann.title.trim();
                const body = ann.body.trim();
                if (!title || !body) {
                  toast("Title and message are required.", "error");
                  return;
                }
                setSavingAnn(true);
                try {
                  await createAdminAnnouncement({ title, body, severity: ann.severity });
                  setAnn({ title: "", body: "", severity: "info" });
                  await load();
                  toast("Announcement published", "success");
                } catch (err) {
                  toast((err as Error).message, "error");
                } finally {
                  setSavingAnn(false);
                }
              }}
              className="space-y-2 border-t border-[var(--separator)] p-3"
            >
              <div className="flex gap-2">
                <input required value={ann.title} onChange={(e) => setAnn({ ...ann, title: e.target.value })} placeholder="Title" className="ios-input flex-1 min-w-0 px-3 py-2 text-[12.5px]" />
                <select value={ann.severity} onChange={(e) => setAnn({ ...ann, severity: e.target.value })} className="rounded-full bg-[var(--bg-secondary)] px-3 py-2 text-[12px] font-semibold">
                  <option value="info">Info</option>
                  <option value="warning">Warning</option>
                  <option value="critical">Critical</option>
                </select>
              </div>
              <textarea required value={ann.body} onChange={(e) => setAnn({ ...ann, body: e.target.value })} placeholder="Message" rows={2} className="ios-input w-full px-3 py-2 text-[12.5px]" />
              <button type="submit" disabled={savingAnn} className="ios-btn-primary inline-flex items-center gap-1 rounded-full px-3.5 py-1.5 text-[12px] disabled:opacity-50"><Plus className="h-3.5 w-3.5" /> {savingAnn ? "Publishing…" : "Publish"}</button>
            </form>
          </div>
        </section>
      </div>

      <section className="ios-card overflow-hidden">
        <p className="border-b border-[var(--separator)] px-4 py-3 text-[11px] font-bold uppercase tracking-wider text-[var(--text-tertiary)]">Plans ({plans.length})</p>
        <div className="divide-y divide-[var(--separator)]">
          {plans.length === 0 ? (
            <p className="px-4 py-6 text-center text-[12.5px] text-[var(--text-tertiary)]">
              {loading ? "Loading plans…" : "No plans found."}
            </p>
          ) : plans.map((p) => (
            <div key={String(p.id || p.slug)} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-[13px]">
              <div>
                <p className="font-semibold">{String(p.name || "")}</p>
                <p className="text-[11.5px] text-[var(--text-tertiary)]">{String(p.slug || "")} · {Math.round(Number(p.storage_quota_bytes || 0) / (1024 * 1024))} MB storage · {String(p.daily_chat_limit ?? 0)} chats/day</p>
              </div>
              <span className={cn("rounded-full px-2.5 py-0.5 text-[11px] font-semibold", p.is_active === false ? "bg-[var(--bg-secondary)] text-[var(--text-secondary)]" : "bg-[var(--success-soft)] text-[var(--success)]")}>
                {p.is_active === false ? "inactive" : "active"}
              </span>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
