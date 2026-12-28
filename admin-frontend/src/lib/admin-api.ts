export class ApiError extends Error {
  status: number;
  data?: Record<string, unknown>;
  constructor(message: string, status: number, data?: Record<string, unknown>) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

const API_BASE = "/api/v1/admin";

export function getAdminCsrfToken(): string {
  if (typeof document === "undefined") return "";
  const match = document.cookie.match(/(?:^|;\s*)pdfchat_admin_csrf=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : "";
}

let sessionExpiredHandler: (() => void) | null = null;
let forbiddenHandler: (() => void) | null = null;
let refreshPromise: Promise<boolean> | null = null;
let cacheEpoch = 0;
const inflightGets = new Map<string, Promise<unknown>>();
const responseCache = new Map<string, { data: unknown; expiresAt: number }>();
const DEFAULT_GET_CACHE_TTL_MS = 20_000;
const MAX_CACHE_ENTRIES = 100;
const TRANSIENT_STATUSES = new Set([502, 503, 504]);
const AUTH_MUTATION_RE = /\/admin\/auth\/(login|refresh|logout|mfa\/setup|mfa\/enable|mfa\/recovery-codes|password)/;

export interface AdminFetchInit extends RequestInit {
  bypassCache?: boolean;
}

export function clearAdminCache(): void {
  cacheEpoch += 1;
  responseCache.clear();
  inflightGets.clear();
}

function setCachedResponse(path: string, data: unknown): void {
  const now = Date.now();
  if (responseCache.size >= MAX_CACHE_ENTRIES && !responseCache.has(path)) {
    for (const [key, entry] of responseCache) {
      if (entry.expiresAt <= now) responseCache.delete(key);
    }
    if (responseCache.size >= MAX_CACHE_ENTRIES) {
      const oldestKey = responseCache.keys().next().value;
      if (oldestKey !== undefined) responseCache.delete(oldestKey);
    }
  }
  responseCache.set(path, { data, expiresAt: now + DEFAULT_GET_CACHE_TTL_MS });
}

function transientRetryDelayMs(): number {
  return 250 + Math.floor(Math.random() * 250);
}

function sleepWithSignal(ms: number, signal?: AbortSignal | null): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
      return;
    }
    const onAbort = () => {
      clearTimeout(timer);
      reject(signal?.reason ?? new DOMException("Aborted", "AbortError"));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

export function setSessionExpiredHandler(handler: (() => void) | null) {
  sessionExpiredHandler = handler;
}

export function setForbiddenHandler(handler: (() => void) | null) {
  forbiddenHandler = handler;
}

export async function tryRefreshAdminSession(): Promise<boolean> {
  if (typeof window === "undefined") return false;
  if (!refreshPromise) {
    refreshPromise = (async () => {
      try {
        const headers: Record<string, string> = { Accept: "application/json" };
        const csrf = getAdminCsrfToken();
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
    const csrf = getAdminCsrfToken();
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }
  return headers;
}

async function errorFromResponse(res: Response): Promise<ApiError> {
  let msg =
    res.status === 502 || res.status === 503 || res.status === 504
      ? `The backend server is waking up or temporarily unavailable (HTTP ${res.status}). Wait a few seconds and retry.`
      : `Request failed (${res.status})`;
  let payload: Record<string, unknown> | undefined;
  try {
    const data = (await res.json()) as Record<string, unknown> | null;
    if (data && typeof data === "object") {
      payload = data;
      if (typeof data.detail === "string") {
        msg = data.detail;
      } else if (Array.isArray(data.detail)) {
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
      } else if (typeof data.message === "string") {
        msg = data.message;
      }
    }
  } catch {
    // ignore
  }
  return new ApiError(msg, res.status, payload);
}

async function performFetch<T>(
  path: string,
  init: RequestInit = {},
  retried = false,
  transientRetried = false,
): Promise<T> {
  if (!path.startsWith(`${API_BASE}/`)) {
    throw new ApiError("Blocked non-admin API call from isolated Admin Console.", 403);
  }
  const method = (init.method || "GET").toUpperCase();
  const headers = prepareHeaders(init, method);
  const canTransientRetry =
    method === "GET" && !transientRetried && !AUTH_MUTATION_RE.test(path) && !init.signal?.aborted;

  let res: Response;
  let networkError = false;
  try {
    res = await fetch(path, {
      ...init,
      headers,
      credentials: "include",
      cache: "no-store",
    });
  } catch (error) {
    if ((error instanceof DOMException && error.name === "AbortError") || init.signal?.aborted) throw error;
    networkError = true;
    res = undefined as unknown as Response;
  }

  if (networkError) {
    if (canTransientRetry) {
      await sleepWithSignal(transientRetryDelayMs(), init.signal);
      return performFetch<T>(path, init, retried, true);
    }
    throw new ApiError("Can't reach the admin API. Check your connection and retry.", 0);
  }

  if (TRANSIENT_STATUSES.has(res.status) && canTransientRetry) {
    void res.body?.cancel?.().catch(() => {});
    await sleepWithSignal(transientRetryDelayMs(), init.signal);
    return performFetch<T>(path, init, retried, true);
  }

  const isAuthCall = /\/admin\/auth\/(login|refresh|logout|mfa\/setup|mfa\/enable)/.test(path);
  if (res.status === 401 && !isAuthCall) {
    if (!retried && getAdminCsrfToken()) {
      const refreshed = await tryRefreshAdminSession();
      if (refreshed) return performFetch<T>(path, init, true, transientRetried);
    }
    clearAdminCache();
    sessionExpiredHandler?.();
  }
  if (res.status === 403 && !isAuthCall) {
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

export async function apiFetch<T>(path: string, init: AdminFetchInit = {}): Promise<T> {
  const { bypassCache = false, ...fetchInit } = init;
  const method = (fetchInit.method || "GET").toUpperCase();
  const isAuthPath = path.startsWith(`${API_BASE}/auth/`);
  // Any mutation invalidates cached GET responses so tabs stay accurate without manual reloads.
  if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    clearAdminCache();
    return performFetch<T>(path, fetchInit);
  }
  const epoch = cacheEpoch;
  if (!fetchInit.signal && !isAuthPath && !bypassCache) {
    const cached = responseCache.get(path);
    if (cached && cached.expiresAt > Date.now()) {
      return cached.data as T;
    }
  }
  // Coalesce identical concurrent GET requests so rapid renders never duplicate work.
  if (!fetchInit.signal && !bypassCache) {
    const existing = inflightGets.get(path);
    if (existing) return existing as Promise<T>;
    const promise = performFetch<T>(path, fetchInit)
      .then((data) => {
        if (!isAuthPath && epoch === cacheEpoch) {
          setCachedResponse(path, data);
        }
        return data;
      })
      .finally(() => {
        if (inflightGets.get(path) === promise) {
          inflightGets.delete(path);
        }
      });
    inflightGets.set(path, promise);
    return promise;
  }
  const data = await performFetch<T>(path, fetchInit);
  if (!fetchInit.signal && !isAuthPath && epoch === cacheEpoch) {
    setCachedResponse(path, data);
  }
  return data;
}
