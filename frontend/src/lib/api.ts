export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

const API_BASE = "/api/v1";

export function getCsrfToken(): string {
  if (typeof document === "undefined") return "";
  const match = document.cookie.match(/(?:^|;\s*)pdfchat_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}

export function setSessionExpiredHandler(handler: (() => void) | null) {
  sessionExpiredHandler = handler;
}

export function setForbiddenHandler(handler: (() => void) | null) {
  forbiddenHandler = handler;
}

let sessionExpiredHandler: (() => void) | null = null;
let forbiddenHandler: (() => void) | null = null;
let refreshPromise: Promise<boolean> | null = null;

export async function tryRefreshSession(): Promise<boolean> {
  if (typeof window === "undefined") return false;
  if (!refreshPromise) {
    refreshPromise = (async () => {
      try {
        const headers: Record<string, string> = { Accept: "application/json" };
        const csrf = getCsrfToken();
        if (csrf) headers["X-CSRF-Token"] = csrf;
        const res = await fetch(`${API_BASE}/auth/refresh`, {
          method: "POST",
          credentials: "include",
          headers,
        });
        return res.ok;
      } catch {
        return false;
      } finally {
        window.setTimeout(() => {
          refreshPromise = null;
        }, 50);
      }
    })();
  }
  return refreshPromise;
}

function prepareHeaders(init: RequestInit, method: string): Headers {
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (!headers.has("Accept")) headers.set("Accept", "application/json");
  if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    const csrf = getCsrfToken();
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }
  return headers;
}

async function errorFromResponse(res: Response): Promise<ApiError> {
  let msg = `Request failed (${res.status})`;
  try {
    const data = (await res.json()) as { detail?: unknown; message?: unknown } | null;
    if (typeof data?.detail === "string") {
      msg = data.detail;
    } else if (Array.isArray(data?.detail)) {
      const messages = data.detail
        .map((item: unknown) => {
          if (typeof item === "string") return item;
          if (item && typeof item === "object") {
            const rec = item as Record<string, unknown>;
            return typeof rec.msg === "string" ? rec.msg.replace(/^Value error,\s*/i, "") : "";
          }
          return "";
        })
        .filter(Boolean);
      if (messages.length) msg = messages.join(" ");
    } else if (typeof data?.message === "string") {
      msg = data.message;
    }
  } catch {
    // ignore non-json error body
  }
  return new ApiError(msg, res.status);
}

export async function apiFetch<T>(path: string, init: RequestInit = {}, retried = false): Promise<T> {
  const method = (init.method || "GET").toUpperCase();
  const headers = prepareHeaders(init, method);

  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      headers,
      credentials: "include",
      cache: "no-store",
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError("Can't reach the server. Check your connection and make sure the API is running.", 0);
  }

  const isAuthCall =
    /\/auth\/(login|register|refresh|forgot-password|reset-password|oauth|callback|firebase|demo|verify-email|logout)/.test(path) ||
    /\/auth\/mfa\//.test(path) ||
    /\/mfa\/(disable|recovery-codes|verify|setup|enable)/.test(path);
  if (res.status === 401 && !isAuthCall) {
    if (!retried) {
      const refreshed = await tryRefreshSession();
      if (refreshed) return apiFetch<T>(path, init, true);
    }
    sessionExpiredHandler?.();
  }
  if (res.status === 403 && path.startsWith(`${API_BASE}/admin/`)) {
    forbiddenHandler?.();
  }

  if (!res.ok) throw await errorFromResponse(res);
  if (res.status === 204) return undefined as T;

  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return res.json() as Promise<T>;
  }
  return res as unknown as T;
}

export interface DownloadResult {
  blob: Blob;
  filename: string | null;
  contentType: string;
}

export async function apiDownload(path: string, init: RequestInit = {}, retried = false): Promise<DownloadResult> {
  const method = (init.method || "GET").toUpperCase();
  const headers = prepareHeaders(init, method);
  headers.delete("Accept");
  let res: Response;
  try {
    res = await fetch(path, { ...init, headers, credentials: "include", cache: "no-store" });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError("Can't reach the server. Check your connection and try again.", 0);
  }
  if (res.status === 401) {
    if (!retried) {
      const refreshed = await tryRefreshSession();
      if (refreshed) return apiDownload(path, init, true);
    }
    sessionExpiredHandler?.();
  }
  if (!res.ok) throw await errorFromResponse(res);
  const disposition = res.headers.get("content-disposition") || "";
  let filename: string | null = null;
  const star = disposition.match(/filename\*=UTF-8''([^;]+)/i);
  const plain = disposition.match(/filename="?([^";]+)"?/i);
  if (star) {
    try {
      filename = decodeURIComponent(star[1]);
    } catch {
      filename = star[1];
    }
  } else if (plain) {
    filename = plain[1];
  }
  return { blob: await res.blob(), filename, contentType: res.headers.get("content-type") || "" };
}

export interface StreamCallbacks {
  onUserSaved?: (data: { message_id: string; title: string }) => void;
  onSources?: (data: {
    sources: Array<{
      num: number;
      chunk_id: string;
      document_id: string;
      document_name: string;
      page_number: number;
      section_title?: string | null;
      snippet: string;
      score: number;
    }>;
    max_confidence: number;
    doc_count: number;
    low_confidence?: boolean;
    mode?: string;
  }) => void;
  onCitation?: (data: { num: number; offset: number }) => void;
  onToken?: (text: string) => void;
  onReplace?: (content: string) => void;
  onDone?: (data: {
    message_id: string;
    title: string;
    model_name: string;
    latency_ms: number;
    low_confidence?: boolean;
    grounding?: Record<string, unknown> | null;
    followups: string[];
    citations: Array<{
      id: string;
      chunk_id: string;
      document_id: string;
      document_name: string;
      page_number: number;
      section_title?: string | null;
      snippet: string;
      citation_num: number;
      score: number;
    }>;
  }) => void;
  onError?: (msg: string) => void;
}

export async function streamChatMessage(
  conversationId: string,
  content: string,
  mode: string,
  callbacks: StreamCallbacks,
  signal?: AbortSignal,
  regenerate = false,
  retried = false,
): Promise<void> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  const csrf = getCsrfToken();
  if (csrf) headers["X-CSRF-Token"] = csrf;

  let res: Response;
  try {
    res = await fetch(
      `${API_BASE}/conversations/${encodeURIComponent(conversationId)}/${regenerate ? "regenerate" : "messages"}`,
      {
        method: "POST",
        headers,
        credentials: "include",
        body: regenerate ? undefined : JSON.stringify({ content, mode }),
        signal,
      },
    );
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    callbacks.onError?.("Can't reach the server. Check your connection and try again.");
    return;
  }

  if (res.status === 401) {
    if (!retried) {
      const refreshed = await tryRefreshSession();
      if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
      if (refreshed) {
        return streamChatMessage(conversationId, content, mode, callbacks, signal, regenerate, true);
      }
    }
    sessionExpiredHandler?.();
  }

  if (!res.ok || !res.body) {
    const err = await errorFromResponse(res);
    callbacks.onError?.(err.message || `Stream error (${res.status})`);
    return;
  }

  type DoneCitation = NonNullable<Parameters<NonNullable<StreamCallbacks["onDone"]>>[0]>["citations"][number];
  let sourcesAccumulated: DoneCitation[] = [];

  const mapCitation = (item: unknown, idx: number): DoneCitation => {
    const src = (item && typeof item === "object" ? item : {}) as Record<string, unknown>;
    const chunkId = String(src.chunk_id || "");
    const rawNum = Number(src.citation_num ?? src.num);
    const citNum = Number.isFinite(rawNum) && rawNum > 0 ? Math.floor(rawNum) : idx + 1;
    const rawPage = Number(src.page_number ?? src.page ?? 1);
    const rawScore = Number(src.score ?? 0);
    return {
      id: String(src.id || chunkId || idx),
      chunk_id: chunkId,
      document_id: String(src.document_id || ""),
      document_name: String(src.document_name || src.document_title || "Document"),
      page_number: Number.isFinite(rawPage) && rawPage > 0 ? Math.floor(rawPage) : 1,
      section_title: (src.section_title ?? src.section ?? null) as string | null,
      snippet: String(src.snippet || ""),
      citation_num: citNum,
      score: Number.isFinite(rawScore) ? rawScore : 0,
    };
  };

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  const handleBlock = (block: string) => {
    let event = "message";
    let dataStr = "";
    for (const rawLine of block.split("\n")) {
      const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
      if (line.startsWith("event:")) {
        event = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataStr += (dataStr ? "\n" : "") + line.slice(5).trim();
      }
    }
    if (!dataStr) return;
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(dataStr) as Record<string, unknown>;
    } catch {
      return;
    }
    if (event === "sources") {
      const rawSources = Array.isArray(parsed.sources) ? parsed.sources : [];
      sourcesAccumulated = rawSources.map(mapCitation);
      const docIds = new Set(sourcesAccumulated.map((s) => s.document_id).filter(Boolean));
      const maxConfidence = sourcesAccumulated.reduce((max, s) => Math.max(max, s.score), 0);
      const lowConfidence = typeof parsed.low_confidence === "boolean" ? parsed.low_confidence : undefined;
      const modeVal = typeof parsed.mode === "string" ? parsed.mode : undefined;
      callbacks.onSources?.({
        sources: sourcesAccumulated.map((s) => ({
          num: s.citation_num,
          chunk_id: s.chunk_id,
          document_id: s.document_id,
          document_name: s.document_name,
          page_number: s.page_number,
          section_title: s.section_title,
          snippet: s.snippet,
          score: s.score,
        })),
        max_confidence: maxConfidence,
        doc_count: docIds.size,
        ...(lowConfidence !== undefined ? { low_confidence: lowConfidence } : {}),
        ...(modeVal !== undefined ? { mode: modeVal } : {}),
      });
    } else if (event === "citation") {
      const num = Number(parsed.num);
      const offset = Number(parsed.offset);
      if (Number.isFinite(num) && num > 0) {
        callbacks.onCitation?.({ num, offset: Number.isFinite(offset) ? offset : 0 });
      }
    } else if (event === "token") {
      callbacks.onToken?.(typeof parsed.text === "string" ? parsed.text : "");
    } else if (event === "replace") {
      callbacks.onReplace?.(typeof parsed.content === "string" ? parsed.content : "");
    } else if (event === "done") {
      const followups = Array.isArray(parsed.suggested_followups)
        ? (parsed.suggested_followups as unknown[]).map(String)
        : Array.isArray(parsed.followups)
          ? (parsed.followups as unknown[]).map(String)
          : [];
      const lowConfidence = typeof parsed.low_confidence === "boolean" ? parsed.low_confidence : undefined;
      const citations = Array.isArray(parsed.citations)
        ? (parsed.citations as unknown[]).map(mapCitation)
        : lowConfidence === true
          ? []
          : sourcesAccumulated;
      const grounding =
        parsed.grounding && typeof parsed.grounding === "object"
          ? (parsed.grounding as Record<string, unknown>)
          : parsed.grounding === null
            ? null
            : undefined;
      const rawLatency = Number(parsed.latency_ms ?? 0);
      callbacks.onDone?.({
        message_id: String(parsed.message_id || ""),
        title: String(parsed.title || ""),
        model_name: String(parsed.model_name || "local-extractive"),
        latency_ms: Number.isFinite(rawLatency) ? rawLatency : 0,
        ...(lowConfidence !== undefined ? { low_confidence: lowConfidence } : {}),
        ...(grounding !== undefined ? { grounding } : {}),
        followups,
        citations,
      });
    } else if (event === "error") {
      callbacks.onError?.(String(parsed.message || "Error"));
    }
  };

  try {
    while (true) {
      if (signal?.aborted) {
        await reader.cancel().catch(() => {});
        throw new DOMException("Aborted", "AbortError");
      }
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split(/\r?\n\r?\n/);
      buffer = blocks.pop() ?? "";
      for (const block of blocks) {
        if (block.trim()) handleBlock(block);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) handleBlock(buffer);
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      await reader.cancel().catch(() => {});
      throw error;
    }
    callbacks.onError?.("The connection was interrupted while streaming the answer.");
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // ignore if already released
    }
  }
}
