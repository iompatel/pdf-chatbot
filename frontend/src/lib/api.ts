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

// User-scoped in-memory SWR GET cache & in-flight deduplication
const CACHE_FRESH_TTL_MS = 20_000;
const CACHE_STALE_TTL_MS = 60_000;
const MAX_CACHE_ENTRIES = 120;
const MAX_GET_RETRIES = 2;
const GET_RETRY_DELAYS_MS = [250, 600] as const;
const GET_RETRY_JITTER_MS = [150, 250] as const;

interface CacheEntry {
  data: unknown;
  freshUntil: number;
  staleUntil: number;
}

let cacheUserId: string | null = null;
let cacheImpersonatorId: string | null = null;
let cacheGeneration = 0;
let scopeEpoch = 0;
const responseCache = new Map<string, CacheEntry>();
const inflightGets = new Map<string, Promise<unknown>>();

export function clearApiCache(): void {
  cacheGeneration += 1;
  responseCache.clear();
  inflightGets.clear();
}

export function invalidateApiCacheByPrefix(prefix: string): void {
  cacheGeneration += 1;
  for (const key of Array.from(responseCache.keys())) {
    if (key.startsWith(prefix)) responseCache.delete(key);
  }
  for (const key of Array.from(inflightGets.keys())) {
    if (key.startsWith(prefix)) inflightGets.delete(key);
  }
}

export function setApiCacheUserScope(userId: string | null, impersonatorId: string | null = null): void {
  if (userId === cacheUserId && impersonatorId === cacheImpersonatorId) return;
  const switchingAwayOrBetweenUsers =
    cacheUserId !== null || userId === null || cacheImpersonatorId !== impersonatorId;
  cacheUserId = userId;
  cacheImpersonatorId = impersonatorId;
  if (switchingAwayOrBetweenUsers) {
    scopeEpoch += 1;
    clearApiCache();
  }
}

function isAuthFlowCall(path: string): boolean {
  return (
    /\/auth\/(login|register|refresh|forgot-password|reset-password|oauth|callback|firebase|verify-email|logout)/.test(
      path,
    ) ||
    /\/auth\/mfa\//.test(path) ||
    /\/mfa\/(disable|recovery-codes|verify|setup|enable)/.test(path)
  );
}

function isAuthOrMfaPath(path: string): boolean {
  return /\/auth(\/|\?|$)/.test(path) || /\/mfa(\/|\?|$)/.test(path);
}

function isCacheExcludedPath(path: string): boolean {
  return (
    isAuthOrMfaPath(path) ||
    /\/admin(\/|\?|$)/.test(path) ||
    /\/share(\/|\?|$)/.test(path)
  );
}

function isPublicHealthPath(path: string): boolean {
  return path === `${API_BASE}/health`;
}

function isCurrentUserPath(path: string): boolean {
  return /^\/api\/v1\/me(\?|$)/.test(path);
}

function isStreamOrBinaryPath(path: string, headers: Headers): boolean {
  const accept = (headers.get("Accept") || "").toLowerCase();
  if (
    accept.includes("text/event-stream") ||
    accept.includes("application/octet-stream") ||
    accept.includes("application/pdf") ||
    accept.includes("application/zip")
  ) {
    return true;
  }
  return /\/(stream|events|export|download|file|bulk-zip)(\/|\?|$)/.test(path);
}

function hasCustomAuthHeader(headers: Headers): boolean {
  return headers.has("Authorization") || headers.has("X-API-Key");
}

function canCacheGet(path: string, init: RequestInit, headers: Headers): boolean {
  if (init.signal) return false;
  if (init.cache === "no-store" || init.cache === "reload" || init.cache === "no-cache") return false;
  if (hasCustomAuthHeader(headers)) return false;
  if (isCacheExcludedPath(path) || isCurrentUserPath(path) || isStreamOrBinaryPath(path, headers)) {
    return false;
  }
  const accept = (headers.get("Accept") || "").toLowerCase();
  if (accept && !accept.includes("application/json")) return false;
  if (isPublicHealthPath(path)) return true;
  return cacheUserId !== null;
}

function canDedupeGet(path: string, init: RequestInit, headers: Headers): boolean {
  if (init.signal) return false;
  if (init.cache === "reload" || init.cache === "no-cache") return false;
  if (hasCustomAuthHeader(headers)) return false;
  if (isAuthOrMfaPath(path) || /\/share(\/|\?|$)/.test(path) || isStreamOrBinaryPath(path, headers)) {
    return false;
  }
  const accept = (headers.get("Accept") || "").toLowerCase();
  if (accept && !accept.includes("application/json")) return false;
  return true;
}

function canRetryGet(path: string, init: RequestInit, headers: Headers): boolean {
  if (isAuthOrMfaPath(path) || /\/share(\/|\?|$)/.test(path) || isStreamOrBinaryPath(path, headers)) {
    return false;
  }
  return !init.signal?.aborted;
}

function buildCacheKey(path: string): string {
  if (isPublicHealthPath(path)) return `public:${path}`;
  return `user:${cacheUserId ?? "anon"}:${cacheImpersonatorId ?? ""}:${path}`;
}

function cloneValue<T>(value: T): T {
  if (value === null || typeof value !== "object") return value;
  try {
    if (typeof structuredClone === "function") return structuredClone(value);
  } catch {
    // fall through for non-cloneable objects (e.g. Response)
  }
  return value;
}

function readCache(key: string): { entry: CacheEntry; isFresh: boolean } | null {
  const entry = responseCache.get(key);
  if (!entry) return null;
  const now = Date.now();
  if (now >= entry.staleUntil) {
    responseCache.delete(key);
    return null;
  }
  // Touch entry for simple LRU eviction ordering
  responseCache.delete(key);
  responseCache.set(key, entry);
  return { entry, isFresh: now < entry.freshUntil };
}

function writeCache(key: string, data: unknown, expectedGen: number): void {
  if (expectedGen !== cacheGeneration) return;
  const now = Date.now();
  if (responseCache.has(key)) responseCache.delete(key);
  while (responseCache.size >= MAX_CACHE_ENTRIES) {
    const oldestKey = responseCache.keys().next().value;
    if (oldestKey === undefined) break;
    responseCache.delete(oldestKey);
  }
  responseCache.set(key, {
    data: cloneValue(data),
    freshUntil: now + CACHE_FRESH_TTL_MS,
    staleUntil: now + CACHE_STALE_TTL_MS,
  });
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

function isTransientStatus(status: number): boolean {
  return status === 502 || status === 503 || status === 504;
}

function getRetryDelayMs(attempt: number): number {
  const base = GET_RETRY_DELAYS_MS[attempt] ?? GET_RETRY_DELAYS_MS[GET_RETRY_DELAYS_MS.length - 1];
  const jitter = GET_RETRY_JITTER_MS[attempt] ?? GET_RETRY_JITTER_MS[GET_RETRY_JITTER_MS.length - 1];
  return base + Math.floor(Math.random() * jitter);
}

function sleepWithAbort(ms: number, signal?: AbortSignal | null): Promise<void> {
  if (!signal) return new Promise((resolve) => setTimeout(resolve, ms));
  if (signal.aborted) return Promise.reject(new DOMException("Aborted", "AbortError"));
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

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
  let msg = isTransientStatus(res.status)
    ? `The server is waking up or temporarily unavailable (HTTP ${res.status}). Wait a few seconds and retry.`
    : `Request failed (${res.status})`;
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

interface FetchResult<T> {
  data: T;
  isJson: boolean;
}

async function executeFetch<T>(
  path: string,
  init: RequestInit,
  headers: Headers,
  authRetried: boolean,
  transientAttempt: number,
  allowRetry: boolean,
  expectedScopeEpoch: number,
): Promise<FetchResult<T>> {
  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      headers,
      credentials: "include",
      cache: "no-store",
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    if (
      allowRetry &&
      transientAttempt < MAX_GET_RETRIES &&
      expectedScopeEpoch === scopeEpoch &&
      !init.signal?.aborted
    ) {
      await sleepWithAbort(getRetryDelayMs(transientAttempt), init.signal);
      if (expectedScopeEpoch === scopeEpoch) {
        return executeFetch<T>(
          path,
          init,
          headers,
          authRetried,
          transientAttempt + 1,
          allowRetry,
          expectedScopeEpoch,
        );
      }
    }
    throw new ApiError("Can't reach the server. Check your connection and make sure the API is running.", 0);
  }

  if (
    allowRetry &&
    isTransientStatus(res.status) &&
    transientAttempt < MAX_GET_RETRIES &&
    expectedScopeEpoch === scopeEpoch &&
    !init.signal?.aborted
  ) {
    await res.body?.cancel().catch(() => {});
    await sleepWithAbort(getRetryDelayMs(transientAttempt), init.signal);
    if (expectedScopeEpoch === scopeEpoch) {
      return executeFetch<T>(
        path,
        init,
        headers,
        authRetried,
        transientAttempt + 1,
        allowRetry,
        expectedScopeEpoch,
      );
    }
  }

  const isAuthCall = isAuthFlowCall(path);
  if (res.status === 401 && !isAuthCall) {
    if (expectedScopeEpoch !== scopeEpoch) {
      throw await errorFromResponse(res);
    }
    if (!authRetried) {
      const refreshed = await tryRefreshSession();
      if (init.signal?.aborted) throw new DOMException("Aborted", "AbortError");
      if (expectedScopeEpoch !== scopeEpoch) {
        throw await errorFromResponse(res);
      }
      if (refreshed) {
        return executeFetch<T>(
          path,
          init,
          headers,
          true,
          transientAttempt,
          allowRetry,
          expectedScopeEpoch,
        );
      }
    }
    scopeEpoch += 1;
    clearApiCache();
    sessionExpiredHandler?.();
  }
  if (res.status === 403 && path.startsWith(`${API_BASE}/admin/`) && expectedScopeEpoch === scopeEpoch) {
    forbiddenHandler?.();
  }

  if (!res.ok) throw await errorFromResponse(res);
  if (res.status === 204) return { data: undefined as T, isJson: false };

  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return { data: (await res.json()) as T, isJson: true };
  }
  return { data: res as unknown as T, isJson: false };
}

function startGetRequest<T>(
  path: string,
  init: RequestInit,
  headers: Headers,
  cacheKey: string,
  storeInCache: boolean,
  dedupe: boolean,
  allowRetry: boolean,
  retried: boolean,
): Promise<T> {
  if (dedupe) {
    const existing = inflightGets.get(cacheKey);
    if (existing) {
      return existing.then((val) => cloneValue(val) as T);
    }
  }
  const capturedGen = cacheGeneration;
  const capturedScope = scopeEpoch;
  const promise = executeFetch<T>(path, init, headers, retried, 0, allowRetry, capturedScope)
    .then((result) => {
      if (storeInCache && result.isJson) {
        writeCache(cacheKey, result.data, capturedGen);
      }
      return result.data;
    });

  if (dedupe) {
    const tracked = promise.finally(() => {
      if (inflightGets.get(cacheKey) === tracked) {
        inflightGets.delete(cacheKey);
      }
    });
    inflightGets.set(cacheKey, tracked);
    return tracked.then((val) => cloneValue(val) as T);
  }
  return promise;
}

export async function apiFetch<T>(path: string, init: RequestInit = {}, retried = false): Promise<T> {
  const method = (init.method || "GET").toUpperCase();
  const headers = prepareHeaders(init, method);

  if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    // Invalidate cached GETs before and after mutations so no stale reads slip through.
    clearApiCache();
    try {
      const result = await executeFetch<T>(path, init, headers, retried, 0, false, scopeEpoch);
      return result.data;
    } finally {
      clearApiCache();
    }
  }

  if (method !== "GET") {
    const result = await executeFetch<T>(path, init, headers, retried, 0, false, scopeEpoch);
    return result.data;
  }

  const cacheable = canCacheGet(path, init, headers);
  const dedupeable = canDedupeGet(path, init, headers);
  const retryable = canRetryGet(path, init, headers);
  const cacheKey = buildCacheKey(path);

  if (cacheable) {
    const hit = readCache(cacheKey);
    if (hit) {
      if (!hit.isFresh && !inflightGets.has(cacheKey)) {
        void startGetRequest<T>(path, init, headers, cacheKey, true, true, retryable, retried).catch(() => {
          // Keep stale data on transient background revalidation failure; 401 still triggers expiry handler.
        });
      }
      return cloneValue(hit.entry.data) as T;
    }
  }

  return startGetRequest<T>(path, init, headers, cacheKey, cacheable, dedupeable, retryable, retried);
}

export interface DownloadResult {
  blob: Blob;
  filename: string | null;
  contentType: string;
}

async function apiDownloadInternal(
  path: string,
  init: RequestInit,
  retried: boolean,
  expectedScopeEpoch: number,
): Promise<DownloadResult> {
  const method = (init.method || "GET").toUpperCase();
  const headers = prepareHeaders(init, method);
  headers.delete("Accept");
  if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    clearApiCache();
  }
  let res: Response;
  try {
    res = await fetch(path, { ...init, headers, credentials: "include", cache: "no-store" });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError("Can't reach the server. Check your connection and try again.", 0);
  }
  if (res.status === 401) {
    if (expectedScopeEpoch !== scopeEpoch) {
      throw await errorFromResponse(res);
    }
    if (!retried) {
      const refreshed = await tryRefreshSession();
      if (init.signal?.aborted) throw new DOMException("Aborted", "AbortError");
      if (expectedScopeEpoch !== scopeEpoch) {
        throw await errorFromResponse(res);
      }
      if (refreshed) return apiDownloadInternal(path, init, true, expectedScopeEpoch);
    }
    scopeEpoch += 1;
    clearApiCache();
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

export async function apiDownload(path: string, init: RequestInit = {}, retried = false): Promise<DownloadResult> {
  return apiDownloadInternal(path, init, retried, scopeEpoch);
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

async function streamChatMessageInternal(
  conversationId: string,
  content: string,
  mode: string,
  callbacks: StreamCallbacks,
  signal: AbortSignal | undefined,
  regenerate: boolean,
  retried: boolean,
  expectedScopeEpoch: number,
): Promise<void> {
  clearApiCache();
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
    if (isAbortError(error)) throw error;
    callbacks.onError?.("Can't reach the server. Check your connection and try again.");
    return;
  }

  if (res.status === 401) {
    if (expectedScopeEpoch !== scopeEpoch) {
      const err = await errorFromResponse(res);
      callbacks.onError?.(err.message || `Stream error (${res.status})`);
      return;
    }
    if (!retried) {
      const refreshed = await tryRefreshSession();
      if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
      if (expectedScopeEpoch !== scopeEpoch) {
        const err = await errorFromResponse(res);
        callbacks.onError?.(err.message || `Stream error (${res.status})`);
        return;
      }
      if (refreshed) {
        return streamChatMessageInternal(
          conversationId,
          content,
          mode,
          callbacks,
          signal,
          regenerate,
          true,
          expectedScopeEpoch,
        );
      }
    }
    scopeEpoch += 1;
    clearApiCache();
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
      if (expectedScopeEpoch === scopeEpoch) clearApiCache();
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

export async function streamChatMessage(
  conversationId: string,
  content: string,
  mode: string,
  callbacks: StreamCallbacks,
  signal?: AbortSignal,
  regenerate = false,
  retried = false,
): Promise<void> {
  return streamChatMessageInternal(conversationId, content, mode, callbacks, signal, regenerate, retried, scopeEpoch);
}
