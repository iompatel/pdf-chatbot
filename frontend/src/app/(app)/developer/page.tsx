"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { Copy, KeyRound, Plus, Trash2, Webhook, X } from "lucide-react";
import { useToast } from "@/components/providers";
import {
  createApiKey,
  createWebhook,
  deleteWebhook,
  listApiKeys,
  listWebhooks,
  revokeApiKey,
  testWebhook,
} from "@/lib/backend";

const WEBHOOK_EVENTS = ["document.ingested", "document.failed", "quiz.completed", "message.created", "share.created"];

export default function DeveloperPage() {
  const { toast } = useToast();
  const [keys, setKeys] = useState<Array<Record<string, unknown>>>([]);
  const [hooks, setHooks] = useState<Array<Record<string, unknown>>>([]);
  const [keyName, setKeyName] = useState("");
  const [keyScope, setKeyScope] = useState("read");
  const [newKey, setNewKey] = useState("");
  const [hookUrl, setHookUrl] = useState("");
  const [hookEvents, setHookEvents] = useState<string[]>(["document.ingested"]);
  const [newSecret, setNewSecret] = useState("");
  const [creatingKey, setCreatingKey] = useState(false);
  const [creatingHook, setCreatingHook] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const reqIdRef = useRef(0);
  const creatingKeyRef = useRef(false);
  const creatingHookRef = useRef(false);
  const busyRef = useRef(false);
  const testingRef = useRef(false);

  const load = useCallback(async () => {
    const reqId = ++reqIdRef.current;
    setLoading(true);
    setLoadError(null);
    try {
      const [k, w] = await Promise.all([listApiKeys(), listWebhooks()]);
      if (reqId !== reqIdRef.current) return;
      setKeys(k.items || []);
      setHooks(w.items || []);
    } catch (err) {
      if (reqId !== reqIdRef.current) return;
      const msg = (err as Error).message || "Failed to load developer settings";
      setLoadError(msg);
      toast(msg, "error");
    } finally {
      if (reqId === reqIdRef.current) setLoading(false);
    }
  }, [toast]);

  useEffect(() => {
    void load();
  }, [load]);

  const copySecret = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value);
      toast(`${label} copied`, "success");
    } catch {
      toast("Clipboard access unavailable", "error");
    }
  };

  const createKey = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!keyName.trim() || creatingKeyRef.current) return;
    creatingKeyRef.current = true;
    setCreatingKey(true);
    try {
      const res = await createApiKey(keyName.trim(), [keyScope]);
      setNewKey(res.key);
      setKeyName("");
      if (res.api_key && res.api_key.id) {
        setKeys((prev) => [res.api_key, ...prev]);
      } else {
        await load();
      }
      toast("API key created", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      creatingKeyRef.current = false;
      setCreatingKey(false);
    }
  };

  const createHook = async (e: React.FormEvent) => {
    e.preventDefault();
    if (creatingHookRef.current) return;
    const trimmedUrl = hookUrl.trim();
    if (!trimmedUrl) return;
    let parsed: URL;
    try {
      parsed = new URL(trimmedUrl);
    } catch {
      toast("Enter a valid https:// webhook URL.", "error");
      return;
    }
    if (parsed.protocol !== "https:") {
      toast("Webhook URLs must use https://.", "error");
      return;
    }
    if (hookEvents.length === 0) {
      toast("Select at least one webhook event.", "error");
      return;
    }
    creatingHookRef.current = true;
    setCreatingHook(true);
    try {
      const res = await createWebhook(parsed.toString(), hookEvents);
      setNewSecret(res.secret);
      setHookUrl("");
      if (res.webhook && res.webhook.id) {
        setHooks((prev) => [res.webhook, ...prev]);
      } else {
        await load();
      }
      toast("Webhook created", "success");
    } catch (err) {
      toast((err as Error).message, "error");
    } finally {
      creatingHookRef.current = false;
      setCreatingHook(false);
    }
  };

  return (
    <div className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-7 lg:px-8 space-y-5">
      <div>
        <h1 className="apple-title text-[34px] sm:text-[44px]">Developer Tools</h1>
        <p className="mt-0.5 text-[14px] text-[var(--text-secondary)]">API keys with scopes and signed webhooks.</p>
      </div>
      {loadError && keys.length === 0 && hooks.length === 0 ? (
        <div className="ios-card p-6 text-center space-y-3">
          <p className="text-[14px] font-semibold text-[var(--danger)]">{loadError}</p>
          <button
            type="button"
            onClick={() => void load()}
            className="ios-btn-secondary rounded-full px-4 py-1.5 text-[12.5px] font-semibold"
          >
            Retry
          </button>
        </div>
      ) : null}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <section className="space-y-3">
          <h2 className="flex items-center gap-2 text-[17px] font-bold"><KeyRound className="h-4 w-4 text-[var(--accent)]" /> API Keys</h2>
          <form onSubmit={createKey} className="ios-card flex flex-wrap gap-2 p-3">
            <input value={keyName} onChange={(e) => setKeyName(e.target.value)} placeholder="Key name" className="ios-input flex-1 min-w-[140px] px-3 py-2 text-[13px]" />
            <select value={keyScope} onChange={(e) => setKeyScope(e.target.value)} aria-label="API key scope" className="rounded-full bg-[var(--bg-secondary)] px-3 py-2 text-[12.5px] font-semibold">
              {["read", "write", "documents", "chat", "quiz"].map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            <button type="submit" disabled={creatingKey || !keyName.trim()} aria-label="Create API key" className="ios-btn-primary rounded-full px-3.5 py-2 text-[12.5px] disabled:opacity-50"><Plus className="inline h-3.5 w-3.5" /></button>
          </form>
          {newKey ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[var(--accent-soft)] px-3.5 py-2.5 text-[12px] text-[var(--accent)]">
              <p className="min-w-0 flex-1 break-all">New key (copy now): <span className="font-mono font-semibold">{newKey}</span></p>
              <div className="flex shrink-0 items-center gap-1.5">
                <button type="button" onClick={() => void copySecret(newKey, "API key")} className="inline-flex items-center gap-1 rounded-full bg-[var(--bg-surface)] px-2.5 py-1 text-[11px] font-semibold border border-[var(--separator)]"><Copy className="h-3 w-3" /> Copy</button>
                <button type="button" onClick={() => setNewKey("")} aria-label="Dismiss API key" className="rounded-full p-1 hover:bg-[var(--accent)]/15"><X className="h-3.5 w-3.5" /></button>
              </div>
            </div>
          ) : null}
          <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
            {keys.map((key) => {
              const kid = String(key.id);
              return (
              <div key={kid} className="flex items-center justify-between gap-3 px-4 py-3">
                <div className="min-w-0">
                  <p className="truncate text-[13.5px] font-semibold">{String(key.name || "")}</p>
                  <p className="truncate text-[11.5px] text-[var(--text-tertiary)]">{String(key.prefix || "")} · {((key.scopes as string[]) || []).join(", ")}</p>
                </div>
                <button
                  disabled={busyId === kid}
                  onClick={async () => {
                    if (busyRef.current || !window.confirm(`Revoke API key “${String(key.name || kid)}”?`)) return;
                    busyRef.current = true;
                    setBusyId(kid);
                    try {
                      await revokeApiKey(kid);
                      setKeys((prev) => prev.filter((item) => String(item.id) !== kid));
                      toast("Key revoked", "info");
                    } catch (err) {
                      toast((err as Error).message, "error");
                    } finally {
                      busyRef.current = false;
                      setBusyId(null);
                    }
                  }}
                  aria-label={`Revoke API key ${String(key.name || kid)}`}
                  className="text-[var(--danger)] disabled:opacity-40"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
              );
            })}
            {!loading && keys.length === 0 ? <p className="px-4 py-5 text-center text-[12.5px] text-[var(--text-tertiary)]">No API keys.</p> : null}
            {loading && keys.length === 0 ? <div className="h-14 animate-pulse bg-[var(--bg-secondary)]/50" /> : null}
          </div>
        </section>
        <section className="space-y-3">
          <h2 className="flex items-center gap-2 text-[17px] font-bold"><Webhook className="h-4 w-4 text-[var(--accent)]" /> Webhooks</h2>
          <form onSubmit={createHook} className="ios-card space-y-2.5 p-3">
            <input type="url" value={hookUrl} onChange={(e) => setHookUrl(e.target.value)} placeholder="https://example.com/webhook" className="ios-input w-full px-3 py-2 text-[13px]" />
            <div className="flex flex-wrap gap-1.5">
              {WEBHOOK_EVENTS.map((evt) => {
                const active = hookEvents.includes(evt);
                return (
                  <button key={evt} type="button" onClick={() => setHookEvents((prev) => active ? prev.filter((x) => x !== evt) : [...prev, evt])} className={`rounded-full px-2.5 py-1 text-[11px] font-semibold ${active ? "bg-[var(--accent)] text-white" : "bg-[var(--bg-secondary)] text-[var(--text-secondary)]"}`}>
                    {evt}
                  </button>
                );
              })}
            </div>
            <button type="submit" disabled={creatingHook || !hookUrl.trim() || hookEvents.length === 0} className="ios-btn-primary rounded-full px-4 py-2 text-[12.5px] disabled:opacity-50">
              {creatingHook ? "Adding…" : "Add webhook"}
            </button>
          </form>
          {newSecret ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl bg-[var(--accent-soft)] px-3.5 py-2.5 text-[12px] text-[var(--accent)]">
              <p className="min-w-0 flex-1 break-all">Signing secret (copy now): <span className="font-mono font-semibold">{newSecret}</span></p>
              <div className="flex shrink-0 items-center gap-1.5">
                <button type="button" onClick={() => void copySecret(newSecret, "Signing secret")} className="inline-flex items-center gap-1 rounded-full bg-[var(--bg-surface)] px-2.5 py-1 text-[11px] font-semibold border border-[var(--separator)]"><Copy className="h-3 w-3" /> Copy</button>
                <button type="button" onClick={() => setNewSecret("")} aria-label="Dismiss signing secret" className="rounded-full p-1 hover:bg-[var(--accent)]/15"><X className="h-3.5 w-3.5" /></button>
              </div>
            </div>
          ) : null}
          <div className="ios-card overflow-hidden divide-y divide-[var(--separator)]">
            {hooks.map((hook) => {
              const hid = String(hook.id);
              return (
              <div key={hid} className="flex items-center justify-between gap-3 px-4 py-3">
                <div className="min-w-0">
                  <p className="truncate text-[13.5px] font-semibold">{String(hook.url || "")}</p>
                  <p className="truncate text-[11.5px] text-[var(--text-tertiary)]">{((hook.events as string[]) || []).join(", ")}</p>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    disabled={testingId === hid}
                    onClick={async () => {
                      if (testingRef.current) return;
                      testingRef.current = true;
                      setTestingId(hid);
                      try {
                        const res = await testWebhook(hid);
                        const delivery = (res.delivery as Record<string, unknown>) || {};
                        toast(delivery.success ? "Webhook delivered" : `Webhook test failed (${String(delivery.status_code || "error")})`, delivery.success ? "success" : "error");
                      } catch (err) {
                        toast((err as Error).message, "error");
                      } finally {
                        testingRef.current = false;
                        setTestingId(null);
                      }
                    }}
                    className="text-[11px] font-semibold text-[var(--accent)] hover:underline disabled:opacity-40"
                  >
                    {testingId === hid ? "Testing…" : "Test"}
                  </button>
                  <button
                    disabled={busyId === hid}
                    onClick={async () => {
                      if (busyRef.current || !window.confirm(`Delete webhook “${String(hook.url || hid)}”?`)) return;
                      busyRef.current = true;
                      setBusyId(hid);
                      try {
                        await deleteWebhook(hid);
                        setHooks((prev) => prev.filter((item) => String(item.id) !== hid));
                        toast("Webhook deleted", "info");
                      } catch (err) {
                        toast((err as Error).message, "error");
                      } finally {
                        busyRef.current = false;
                        setBusyId(null);
                      }
                    }}
                    aria-label={`Delete webhook ${String(hook.url || hid)}`}
                    className="text-[var(--danger)] disabled:opacity-40"
                  >
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
              </div>
              );
            })}
            {!loading && hooks.length === 0 ? <p className="px-4 py-5 text-center text-[12.5px] text-[var(--text-tertiary)]">No webhooks.</p> : null}
            {loading && hooks.length === 0 ? <div className="h-14 animate-pulse bg-[var(--bg-secondary)]/50" /> : null}
          </div>
        </section>
      </div>
    </div>
  );
}
