import { apiFetch, ApiError, clearAdminCache } from "@/lib/admin-api";
import { canAccessAdminPath } from "@/lib/permissions";
import type {
  AdminEmbeddingStatus,
  AdminOverview,
  AdminRerankerStatus,
  AdminSystemData,
  AdminUserRow,
  AuditLogRow,
  User,
  UserRole,
  UserStatus,
} from "@/lib/types";

const API = "/api/v1/admin";

function normalizeUserStatus(raw: unknown): UserStatus {
  const value = String(raw || "active");
  if (value === "suspended" || value === "pending_verification" || value === "deleted") {
    return value;
  }
  return "active";
}

function normalizeUser(raw: Record<string, unknown>): User {
  const roleRaw = String(raw.role || "user");
  const role: UserRole = ["user", "moderator", "admin", "super_admin"].includes(roleRaw)
    ? (roleRaw as UserRole)
    : "user";
  return {
    id: String(raw.id || ""),
    email: String(raw.email || ""),
    full_name: String(raw.full_name || raw.email || "Staff"),
    avatar_url: (raw.avatar_url as string | null) ?? null,
    auth_provider: "password",
    role,
    status: normalizeUserStatus(raw.status),
    has_password: Boolean(raw.has_password ?? true),
    force_password_reset: Boolean(raw.force_password_reset),
    email_verified: Boolean(raw.email_verified ?? true),
    storage_quota_b: Number(raw.storage_quota_bytes ?? raw.storage_quota_b ?? 0),
    preferences: ((raw.preferences && typeof raw.preferences === "object"
      ? raw.preferences
      : {}) as unknown) as User["preferences"],
    created_at: String(raw.created_at || new Date().toISOString()),
  };
}

let activeAdminRole: UserRole | null = null;

export function setActiveAdminRole(role: UserRole | null) {
  activeAdminRole = role;
}

/* ------------------------------------------------------------------ isolated admin auth */

export async function adminLogin(payload: {
  email: string;
  password: string;
  mfa_code?: string;
  recovery_code?: string;
}): Promise<{ user: User; mfa_enabled: boolean }> {
  const data = await apiFetch<{ user: Record<string, unknown>; mfa_enabled?: boolean }>(`${API}/auth/login`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return { user: normalizeUser(data.user), mfa_enabled: Boolean(data.mfa_enabled) };
}

export async function adminMfaSetup(setupToken: string): Promise<{
  secret: string;
  otpauth_url: string;
  recovery_codes: string[];
}> {
  return apiFetch(`${API}/auth/mfa/setup`, {
    method: "POST",
    body: JSON.stringify({ setup_token: setupToken }),
  });
}

export async function adminMfaEnable(setupToken: string, code: string): Promise<{ user: User }> {
  const data = await apiFetch<{ user: Record<string, unknown> }>(`${API}/auth/mfa/enable`, {
    method: "POST",
    body: JSON.stringify({ setup_token: setupToken, code }),
  });
  return { user: normalizeUser(data.user) };
}

export interface AdminReadOptions {
  fresh?: boolean;
}

export async function adminLogout(): Promise<void> {
  try {
    await apiFetch(`${API}/auth/logout`, { method: "POST" });
  } finally {
    clearAdminCache();
  }
}

export async function getAdminMe(): Promise<{ user: User; mfa_enabled: boolean; remaining_recovery_codes: number }> {
  const data = await apiFetch<{
    user: Record<string, unknown>;
    mfa_enabled?: boolean;
    remaining_recovery_codes?: number;
  }>(`${API}/auth/me`);
  return {
    user: normalizeUser(data.user),
    mfa_enabled: Boolean(data.mfa_enabled),
    remaining_recovery_codes: Number(data.remaining_recovery_codes || 0),
  };
}

export async function getAdminMfaStatus(options?: AdminReadOptions): Promise<{
  enabled: boolean;
  required: boolean;
  remaining_recovery_codes: number;
}> {
  return apiFetch(`${API}/auth/mfa/status`, options?.fresh ? { bypassCache: true } : undefined);
}

export async function regenerateAdminRecoveryCodes(
  password: string,
  mfaCode: string,
): Promise<{ recovery_codes: string[] }> {
  return apiFetch(`${API}/auth/mfa/recovery-codes`, {
    method: "POST",
    body: JSON.stringify({ password, mfa_code: mfaCode }),
  });
}

export async function changeAdminPassword(payload: {
  current_password: string;
  new_password: string;
  mfa_code?: string;
  recovery_code?: string;
}): Promise<void> {
  await apiFetch(`${API}/auth/password`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

/* ------------------------------------------------------------------ admin console APIs */

export async function listFeatureFlags(
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/feature-flags`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function setFeatureFlag(key: string, enabled: boolean): Promise<void> {
  try {
    await apiFetch(`${API}/feature-flags/${encodeURIComponent(key)}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    });
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      await apiFetch(`${API}/feature-flags`, {
        method: "POST",
        body: JSON.stringify({ key, name: key.replace(/_/g, " "), enabled, rollout_pct: 100, allowed_roles: [] }),
      });
      return;
    }
    throw err;
  }
}

export async function listAdminDocuments(
  search?: string,
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (search?.trim()) sp.set("search", search.trim());
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/documents?${sp.toString()}`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function deleteAdminDocument(id: string): Promise<void> {
  await apiFetch(`${API}/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function listAdminCollections(
  search?: string,
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (search?.trim()) sp.set("search", search.trim());
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/collections?${sp.toString()}`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function deleteAdminCollection(id: string): Promise<void> {
  await apiFetch(`${API}/collections/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function listAdminJobs(
  status = "all",
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (status && status !== "all") sp.set("status", status);
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/jobs?${sp.toString()}`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function adminJobAction(jobId: string, action: "retry" | "cancel"): Promise<void> {
  await apiFetch(`${API}/jobs/${encodeURIComponent(jobId)}/${encodeURIComponent(action)}`, { method: "POST" });
}

export async function adminRetryFailedJobs(): Promise<{ queued: number }> {
  return apiFetch<{ queued: number }>(`${API}/jobs/retry-failed`, { method: "POST" });
}

export async function listAdminAuditLogs(
  search?: string,
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (search?.trim()) sp.set("search", search.trim());
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/audit-logs?${sp.toString()}`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function listAdminSessions(
  search?: string,
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (search?.trim()) sp.set("search", search.trim());
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/sessions?${sp.toString()}`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function revokeAdminSession(id: string): Promise<void> {
  await apiFetch(`${API}/sessions/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function createAdminUser(payload: {
  email: string;
  full_name: string;
  password?: string;
  role?: UserRole;
  plan_tier?: string;
  storage_quota_bytes?: number;
  force_password_reset?: boolean;
}): Promise<{ user: Record<string, unknown>; temporary_password?: string | null }> {
  return apiFetch<{ user: Record<string, unknown>; temporary_password?: string | null }>(`${API}/users`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function deleteAdminUser(id: string, password: string, mode: "soft" | "hard" = "soft"): Promise<void> {
  await apiFetch(`${API}/users/${encodeURIComponent(id)}?mode=${encodeURIComponent(mode)}`, {
    method: "DELETE",
    body: JSON.stringify({ password }),
  });
}

export async function resetAdminUserPassword(
  id: string,
  forceReset = true,
): Promise<{ reset_token?: string | null; reset_url?: string | null; email_sent?: boolean; message?: string }> {
  return apiFetch(`${API}/users/${encodeURIComponent(id)}/reset-password`, {
    method: "POST",
    body: JSON.stringify({ force_reset: forceReset }),
  });
}

export async function impersonateAdminUser(id: string): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(`${API}/users/${encodeURIComponent(id)}/impersonate`, { method: "POST" });
}

export async function listAdminSettings(
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/settings`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function updateAdminSettings(values: Record<string, unknown>): Promise<void> {
  await apiFetch(`${API}/settings`, { method: "PATCH", body: JSON.stringify({ values }) });
}

export async function listAdminPlans(
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/plans`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function listAdminAnnouncements(
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/announcements`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function createAdminAnnouncement(payload: { title: string; body: string; severity?: string }): Promise<void> {
  await apiFetch(`${API}/announcements`, { method: "POST", body: JSON.stringify(payload) });
}

export async function deleteAdminAnnouncement(id: string): Promise<void> {
  await apiFetch(`${API}/announcements/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function listAdminFeedback(
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/feedback`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function updateAdminFeedback(messageId: string, status: string, adminNote?: string): Promise<void> {
  await apiFetch(`${API}/feedback/${encodeURIComponent(messageId)}`, {
    method: "PATCH",
    body: JSON.stringify({ status, admin_note: adminNote || null }),
  });
}

export async function listPromptTemplates(
  options?: AdminReadOptions,
): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/prompt-templates`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
}

export async function createPromptTemplate(payload: { slug: string; title: string; category?: string; body: string }): Promise<void> {
  await apiFetch(`${API}/prompt-templates`, { method: "POST", body: JSON.stringify(payload) });
}

export async function deletePromptTemplate(id: string): Promise<void> {
  await apiFetch(`${API}/prompt-templates/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function testProvider(kind: "llm" | "embedding" | "ocr"): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(`${API}/settings/test-connection`, {
    method: "POST",
    body: JSON.stringify({ kind }),
  });
}

export async function getAdminOverview(
  roleOrOptions?: UserRole | null | { includeAnalytics?: boolean; fresh?: boolean },
): Promise<AdminOverview> {
  const fetchInit =
    roleOrOptions && typeof roleOrOptions === "object" && roleOrOptions.fresh
      ? { bypassCache: true }
      : undefined;
  const includeAnalytics =
    typeof roleOrOptions === "string"
      ? canAccessAdminPath(roleOrOptions, "/ai")
      : roleOrOptions && typeof roleOrOptions === "object" && roleOrOptions.includeAnalytics !== undefined
        ? roleOrOptions.includeAnalytics
        : activeAdminRole !== null
          ? canAccessAdminPath(activeAdminRole, "/ai")
          : false;
  const emptySeries = Promise.resolve({ points: [] as Array<{ date: string; value: number }> });
  const [overview, queriesRes, quizzesRes, jobsRes] = await Promise.all([
    apiFetch<Record<string, any>>(`${API}/overview`, fetchInit),
    includeAnalytics
      ? apiFetch<{ points: Array<{ date: string; value: number }> }>(
          `${API}/analytics/timeseries?metric=messages&range=7d`,
          fetchInit,
        ).catch(() => ({ points: [] }))
      : emptySeries,
    includeAnalytics
      ? apiFetch<{ points: Array<{ date: string; value: number }> }>(
          `${API}/analytics/timeseries?metric=quizzes_generated&range=7d`,
          fetchInit,
        ).catch(() => ({ points: [] }))
      : emptySeries,
    apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/jobs?limit=5`, fetchInit).catch(() => ({ items: [] })),
  ]);
  const byDate = new Map<string, { day: string; queries: number; quizzes: number }>();
  for (const point of queriesRes.points || []) {
    byDate.set(point.date, { day: point.date.slice(5), queries: Number(point.value || 0), quizzes: 0 });
  }
  for (const point of quizzesRes.points || []) {
    const entry = byDate.get(point.date) || { day: point.date.slice(5), queries: 0, quizzes: 0 };
    entry.quizzes = Number(point.value || 0);
    byDate.set(point.date, entry);
  }
  const trend = Array.from(byDate.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([, value]) => value);
  const byStatus = (overview.documents?.by_status || {}) as Record<string, number>;
  const active =
    Number(byStatus.queued || 0) +
    Number(byStatus.parsing || 0) +
    Number(byStatus.ocr || 0) +
    Number(byStatus.indexing || 0);
  const failed = Number(byStatus.failed || 0);
  const ai = overview.ai || {};
  const system = overview.system || {};
  const jobs = (jobsRes.items || []).map((job) => ({
    id: String(job.id || job.document_id || ""),
    title: String(job.document_title || job.document_original_name || "Document"),
    original_name: String(job.document_original_name || job.document_title || "Document"),
    status: String(job.status || "queued"),
    progress_pct: Number(job.progress_pct || 0),
    page_count: Number(job.page_count || 0),
    updated_at: String(job.finished_at || job.started_at || job.created_at || new Date().toISOString()),
  }));
  return {
    kpis: {
      total_users: Number(overview.users?.total || 0),
      total_docs: Number(overview.documents?.total || 0),
      total_storage_b: Number(overview.storage?.used_bytes || 0),
      uptime_pct: system.status === "ok" ? "Healthy" : "Degraded",
      avg_ttft_s: Number(ai.avg_latency_ms ? (Number(ai.avg_latency_ms) / 1000).toFixed(2) : 0),
      total_queries: Number(overview.content?.messages || 0),
      total_quiz_attempts: Number(ai.quizzes_total || 0),
    },
    trend,
    queue: {
      health: failed === 0 ? "Healthy" : `${failed} failed`,
      active,
      failed,
      indexed_today: Number(overview.documents?.ready || 0),
      items: jobs,
    },
  };
}

export async function listAdminUsers(
  search?: string,
  filterBy = "all",
  options?: AdminReadOptions,
): Promise<{ users: AdminUserRow[] }> {
  const sp = new URLSearchParams();
  if (search?.trim()) sp.set("search", search.trim());
  sp.set("limit", "200");
  const data = await apiFetch<{ items: Array<Record<string, unknown>> }>(
    `${API}/users?${sp.toString()}`,
    options?.fresh ? { bypassCache: true } : undefined,
  );
  const rows: AdminUserRow[] = (data.items || []).map((item) => {
    const roleRaw = String(item.role || "user");
    const role: UserRole = ["user", "moderator", "admin", "super_admin"].includes(roleRaw)
      ? (roleRaw as UserRole)
      : "user";
    const quota = Number(item.storage_quota_bytes || 0);
    const used = Number(item.storage_used_bytes ?? 0);
    const status = normalizeUserStatus(item.status);
    const prefsRaw = (item.preferences && typeof item.preferences === "object"
      ? item.preferences
      : {}) as Record<string, unknown>;
    return {
      id: String(item.id),
      email: String(item.email || ""),
      full_name: String(item.full_name || "User"),
      auth_provider:
        prefsRaw.oauth_provider === "google"
          ? "google"
          : prefsRaw.oauth_provider === "firebase"
            ? "firebase"
            : "password",
      role,
      status,
      storage_quota_b: Number.isFinite(quota) ? quota : 0,
      storage_used_b: Number.isFinite(used) ? used : 0,
      doc_count: Number(item.documents_count ?? 0),
      active_sessions: 0,
      created_at: String(item.created_at || new Date().toISOString()),
    };
  });
  let filtered = rows;
  if (filterBy === "users") filtered = rows.filter((u) => u.role === "user");
  else if (filterBy === "admins")
    filtered = rows.filter((u) => ["moderator", "admin", "super_admin"].includes(u.role));
  else if (filterBy === "google") filtered = rows.filter((u) => u.auth_provider === "google");
  else if (filterBy === "suspended") filtered = rows.filter((u) => u.status === "suspended");
  else if (filterBy === "pending_verification") filtered = rows.filter((u) => u.status === "pending_verification");
  else if (filterBy === "deleted") filtered = rows.filter((u) => u.status === "deleted");
  return { users: filtered };
}

export async function updateAdminUser(
  id: string,
  payload: { role?: UserRole; quotaMb?: number; status?: "active" | "suspended" },
): Promise<void> {
  const body: Record<string, unknown> = {};
  if (payload.role !== undefined) body.role = payload.role;
  if (payload.quotaMb !== undefined) body.storage_quota_bytes = Math.max(0, Math.round(payload.quotaMb * 1024 * 1024));
  if (Object.keys(body).length > 0) {
    await apiFetch(`${API}/users/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) });
  }
  if (payload.status === "suspended") {
    await apiFetch(`${API}/users/${encodeURIComponent(id)}/suspend`, {
      method: "POST",
      body: JSON.stringify({ reason: "Suspended from admin console" }),
    });
  } else if (payload.status === "active") {
    await apiFetch(`${API}/users/${encodeURIComponent(id)}/activate`, { method: "POST", body: JSON.stringify({}) });
  }
}

export async function revokeAdminUserSessions(id: string): Promise<void> {
  await apiFetch(`${API}/users/${encodeURIComponent(id)}/revoke-sessions`, { method: "POST" });
}

function settingsMap(items: Array<Record<string, unknown>>): Record<string, unknown> {
  const map: Record<string, unknown> = {};
  for (const item of items) {
    map[String(item.key)] = item.value;
  }
  return map;
}

export async function getAdminSystem(options?: AdminReadOptions): Promise<AdminSystemData> {
  const fetchInit = options?.fresh ? { bypassCache: true } : undefined;
  const [settingsRes, logsRes, healthRes] = await Promise.all([
    apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/settings`, fetchInit),
    apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/audit-logs?limit=6`, fetchInit).catch(() => ({ items: [] })),
    apiFetch<{
      embeddings?: AdminEmbeddingStatus;
      reranker?: AdminRerankerStatus | null;
      system?: { ocr_enabled?: boolean; llm_enabled?: boolean; ai_mode?: string };
    }>(`${API}/system/health-detail`, fetchInit).catch(() => null),
  ]);
  const map = settingsMap(settingsRes.items || []);
  const llmModel = String(map.llm_model || "").trim();
  const aiActive =
    healthRes?.system?.ai_mode !== undefined
      ? healthRes.system.ai_mode === "provider"
      : healthRes?.system?.llm_enabled !== undefined
        ? Boolean(healthRes.system.llm_enabled)
        : Boolean(String(map.llm_base_url || "").trim() && String(map.llm_api_key || "").trim());
  const synthesizer =
    aiActive && llmModel && !llmModel.includes("local")
      ? llmModel.includes("gemini")
        ? `gemini:${llmModel}`
        : `openai:${llmModel}`
      : aiActive
        ? "provider"
        : "local-extractive-rag";
  const audit_logs: AuditLogRow[] = (logsRes.items || []).map((log) => {
    const targetParts = [log.target_type, log.target_id].filter(Boolean).map(String);
    return {
      id: String(log.id),
      actor_email: String(log.actor_email || "system"),
      action: String(log.action || ""),
      target: targetParts.length ? targetParts.join(" · ") : null,
      status: String(log.status || "recorded"),
      created_at: String(log.created_at || new Date().toISOString()),
    };
  });
  const rawEmbedding = healthRes?.embeddings ?? null;
  const embedding_status: AdminEmbeddingStatus | null = rawEmbedding
    ? {
        ...rawEmbedding,
        stale_chunks: Number(rawEmbedding.stale_chunks ?? 0),
        stale_documents: Number(rawEmbedding.stale_documents ?? 0),
        needs_reindex: Boolean(
          rawEmbedding.needs_reindex ??
            (Number(rawEmbedding.stale_chunks ?? 0) > 0 || Number(rawEmbedding.stale_documents ?? 0) > 0),
        ),
      }
    : null;
  return {
    synthesizer,
    embedding_backend:
      embedding_status?.active_model || String(map.embedding_model || map.embedding_backend || "local"),
    embedding_mode: embedding_status?.mode || String(map.embedding_backend || "local"),
    embedding_status,
    reranker_status: healthRes?.reranker ?? null,
    ocr_enabled: Boolean(healthRes?.system?.ocr_enabled),
    google_oauth_configured: false,
    firebase_auth_configured: false,
    google_redirect_uri: "",
    max_upload_mb: Number(map.max_file_mb || 50),
    max_pages_per_pdf: Number(map.max_pages || 500),
    storage_quota_mb: Number(map.default_storage_quota_mb || 500),
    audit_logs,
  };
}

export async function reindexStaleEmbeddings(): Promise<{
  queued: number;
  skipped: number;
  active_model: string;
}> {
  return apiFetch(`${API}/embeddings/reindex-stale`, { method: "POST" });
}

export interface RagPlaygroundChunk {
  chunk_id: string;
  document_id: string;
  document_name: string;
  chunk_index?: number;
  page: number;
  section: string | null;
  snippet: string;
  dense_score: number;
  dense_rank: number | null;
  keyword_score: number;
  keyword_rank: number | null;
  rrf_score: number;
  coverage: number;
  score: number;
  rerank_score: number | null;
}

export interface RagPlaygroundResult {
  query: string;
  sufficient_evidence: boolean;
  refusal: boolean;
  refusal_decision: string;
  best_dense: number;
  best_keyword: number;
  best_coverage: number;
  keyword_hit: boolean;
  terms: string[];
  embedding_model?: string;
  reranker?: { enabled: boolean; backend: string };
  document_ids: string[];
  user_id: string;
  results: RagPlaygroundChunk[];
}

export async function runRagPlayground(payload: {
  query: string;
  document_ids?: string[];
  user_id?: string;
  top_n?: number;
}): Promise<RagPlaygroundResult> {
  return apiFetch<RagPlaygroundResult>(`${API}/rag/playground`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateAdminSystem(payload: {
  max_upload_mb?: number;
  max_pages_per_pdf?: number;
  storage_quota_mb?: number;
}): Promise<AdminSystemData> {
  const values: Record<string, unknown> = {};
  if (payload.max_upload_mb !== undefined) values.max_file_mb = Math.round(payload.max_upload_mb);
  if (payload.max_pages_per_pdf !== undefined) values.max_pages = Math.round(payload.max_pages_per_pdf);
  if (payload.storage_quota_mb !== undefined) values.default_storage_quota_mb = Math.round(payload.storage_quota_mb);
  await apiFetch(`${API}/settings`, {
    method: "PATCH",
    body: JSON.stringify({ values }),
  });
  return getAdminSystem();
}
