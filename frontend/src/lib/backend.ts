import { apiDownload, apiFetch, ApiError, setApiCacheUserScope } from "@/lib/api";
import { canAccessAdminPath } from "@/lib/permissions";
import type {
  AdminEmbeddingStatus,
  AdminOverview,
  AdminRerankerStatus,
  AdminSystemData,
  AdminUserRow,
  AuditLogRow,
  ChatMessage,
  Citation,
  Collection,
  ConversationDetail,
  ConversationSummary,
  DashboardSummary,
  ImpersonationInfo,
  PdfDocument,
  QABank,
  QuizAttempt,
  QuizQuestion,
  QuizSummary,
  SavedNote,
  SessionInfo,
  ShareLinkInfo,
  SystemInfo,
  User,
  UserPreferences,
  UserRole,
  UserStatus,
} from "@/lib/types";

const API = "/api/v1";
const VALID_USER_STATUSES: readonly UserStatus[] = ["active", "pending_verification", "suspended", "deleted"];
const VALID_DOC_STATUSES: readonly PdfDocument["status"][] = ["queued", "parsing", "ocr", "indexing", "ready", "failed"];

let activeUserId: string | null = null;
let activeUserRole: UserRole | null = null;

export function setActiveUserScope(
  userId: string | null,
  role: UserRole | null,
  impersonatorId: string | null = null,
): void {
  activeUserId = userId;
  activeUserRole = role;
  setApiCacheUserScope(userId, impersonatorId);
}

function notifyCollectionsChanged(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("pdfchat:collections-changed"));
  }
}

function normalizeUserStatus(raw: unknown): UserStatus {
  const s = String(raw || "active");
  return VALID_USER_STATUSES.includes(s as UserStatus) ? (s as UserStatus) : "active";
}

/* ------------------------------------------------------------------ auth / user */

export function normalizePreferences(raw: Record<string, unknown> | null | undefined): UserPreferences {
  const prefs = raw || {};
  const citationCount = Number(prefs.citation_count ?? prefs.top_k ?? 6);
  return {
    theme: (prefs.theme as UserPreferences["theme"]) || "system",
    accent: String(prefs.accent || "blue"),
    response_style: (prefs.response_style as UserPreferences["response_style"]) || "balanced",
    strict_grounding: prefs.strict_grounding !== false,
    inline_citations: prefs.inline_citations !== false,
    top_k: Number.isFinite(citationCount) ? citationCount : 6,
    embedding_backend: String(prefs.embedding_backend || "local"),
    density: (prefs.density as UserPreferences["density"]) || "comfortable",
  };
}

export function normalizeUser(raw: Record<string, unknown>): User {
  const roleRaw = String(raw.role || "user");
  const role: UserRole = ["user", "moderator", "admin", "super_admin"].includes(roleRaw)
    ? (roleRaw as UserRole)
    : "user";
  const prefsRaw = (raw.preferences as Record<string, unknown> | null | undefined) || {};
  const provider = String(
    raw.auth_provider || (prefsRaw.oauth_provider === "google" ? "google" : prefsRaw.oauth_provider === "firebase" ? "firebase" : "password"),
  );
  const quota = Number(raw.storage_quota_b ?? raw.storage_quota_bytes ?? 0);
  return {
    id: String(raw.id),
    email: String(raw.email || ""),
    full_name: String(raw.full_name || "User"),
    avatar_url: (raw.avatar_url as string | null) ?? null,
    auth_provider: provider,
    role,
    status: normalizeUserStatus(raw.status),
    has_password: raw.has_password === undefined ? true : Boolean(raw.has_password),
    force_password_reset: Boolean(raw.force_password_reset),
    email_verified: raw.email_verified === undefined ? true : Boolean(raw.email_verified),
    preferences: normalizePreferences(prefsRaw),
    storage_quota_b: Number.isFinite(quota) ? quota : 0,
    created_at: String(raw.created_at || new Date().toISOString()),
  };
}

export async function getMeWithMeta(): Promise<{ user: User; impersonating: ImpersonationInfo | null }> {
  const data = await apiFetch<{
    user: Record<string, unknown>;
    impersonating?: Record<string, unknown> | null;
  }>(`${API}/me`);
  const imp = data.impersonating;
  const impersonating: ImpersonationInfo | null =
    imp && typeof imp === "object" && typeof imp.impersonator_id === "string"
      ? {
          impersonator_id: imp.impersonator_id,
          impersonator_email: typeof imp.impersonator_email === "string" ? imp.impersonator_email : null,
          impersonator_name: typeof imp.impersonator_name === "string" ? imp.impersonator_name : null,
        }
      : null;
  return { user: normalizeUser(data.user), impersonating };
}

export async function getMe(): Promise<User> {
  const { user } = await getMeWithMeta();
  return user;
}

export async function getSystemInfo(): Promise<SystemInfo> {
  const [providersRes, healthRes] = await Promise.allSettled([
    apiFetch<{ google: boolean; firebase?: boolean; apple: boolean }>(`${API}/auth/providers`),
    apiFetch<Record<string, unknown>>(`${API}/health`),
  ]);
  const configured = providersRes.status === "fulfilled" ? Boolean(providersRes.value.google) : false;
  const firebaseConfigured = providersRes.status === "fulfilled" ? Boolean(providersRes.value.firebase) : false;
  const health = healthRes.status === "fulfilled" ? healthRes.value : {};
  return {
    google_oauth_configured: configured,
    firebase_auth_configured: firebaseConfigured,
    google_redirect_uri:
      typeof window !== "undefined" ? `${window.location.origin}/auth/callback/google` : "",
    llm_provider: String(health.llm_model || (health.ai_mode === "provider" ? "provider" : "local-hybrid-rag")),
    embedding_backend: String(health.embedding_model || health.embedding_mode || "local"),
    max_upload_mb: Number(health.max_upload_mb) || 50,
    max_files_per_batch: Number(health.max_files_per_batch) || 10,
  };
}

export async function getGoogleAuthInfo(): Promise<{
  configured: boolean;
  redirect_uri: string;
  js_origin: string;
}> {
  const providers = await apiFetch<{ google: boolean }>(`${API}/auth/providers`);
  const origin = typeof window !== "undefined" ? window.location.origin : "";
  return {
    configured: Boolean(providers.google),
    redirect_uri: `${origin}/auth/callback/google`,
    js_origin: origin,
  };
}

export async function startGoogleOAuth(): Promise<string | null> {
  const res = await apiFetch<{ oauth_url?: string }>(`${API}/auth/oauth/google`, {
    method: "POST",
    body: JSON.stringify({}),
  });
  return res.oauth_url || null;
}

export type AuthFlowResult =
  | { mfa_required: false; user: User }
  | { mfa_required: true; mfa_token: string };

function normalizeAuthResult(data: Record<string, unknown>): AuthFlowResult {
  if (data.mfa_required && typeof data.mfa_token === "string" && data.mfa_token) {
    return { mfa_required: true, mfa_token: data.mfa_token };
  }
  return {
    mfa_required: false,
    user: normalizeUser((data.user as Record<string, unknown>) || {}),
  };
}

export async function completeGoogleOAuth(code: string, state: string): Promise<AuthFlowResult> {
  const data = await apiFetch<Record<string, unknown>>(
    `${API}/auth/callback/google?code=${encodeURIComponent(code)}&state=${encodeURIComponent(state)}`,
  );
  return normalizeAuthResult(data);
}

export async function completeMfaChallenge(payload: {
  mfa_token: string;
  mfa_code?: string;
  recovery_code?: string;
}): Promise<User> {
  const data = await apiFetch<{ user: Record<string, unknown> }>(`${API}/auth/mfa/challenge`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return normalizeUser(data.user);
}

export async function updatePreferences(patch: Record<string, unknown>): Promise<User> {
  const mapped: Record<string, unknown> = {};
  if ("theme" in patch) mapped.theme = patch.theme;
  if ("accent" in patch) mapped.accent = patch.accent;
  if ("density" in patch) mapped.density = patch.density;
  if ("response_style" in patch) mapped.response_style = patch.response_style;
  if ("strict_grounding" in patch) mapped.strict_grounding = patch.strict_grounding;
  if ("inline_citations" in patch) mapped.inline_citations = patch.inline_citations;
  if ("top_k" in patch) mapped.citation_count = Number(patch.top_k);
  const data = await apiFetch<{ user: Record<string, unknown> }>(`${API}/me`, {
    method: "PATCH",
    body: JSON.stringify({ preferences: mapped }),
  });
  return normalizeUser(data.user);
}

export async function updateProfile(fullName: string, avatarUrl?: string | null): Promise<User> {
  const payload: Record<string, unknown> = { full_name: fullName };
  if (avatarUrl !== undefined) payload.avatar_url = avatarUrl;
  const data = await apiFetch<{ user: Record<string, unknown> }>(`${API}/me`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
  return normalizeUser(data.user);
}

export async function changePassword(currentPassword: string, newPassword: string): Promise<void> {
  await apiFetch(`${API}/me/change-password`, {
    method: "POST",
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
}

export async function requestPasswordChangeLink(): Promise<{
  message: string;
  reset_token?: string;
  reset_url?: string;
  expires_in_minutes?: number;
}> {
  return apiFetch<{
    message: string;
    reset_token?: string;
    reset_url?: string;
    expires_in_minutes?: number;
  }>(`${API}/me/change-password/request-link`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export async function requestEmailVerification(): Promise<{ message: string; verify_token?: string; verify_url?: string }> {
  return apiFetch<{ message: string; verify_token?: string; verify_url?: string }>(`${API}/auth/verify-email/request`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export async function firebaseLogin(
  idToken: string,
  inviteToken?: string | null,
  remember = true,
): Promise<AuthFlowResult> {
  const data = await apiFetch<Record<string, unknown>>(`${API}/auth/firebase`, {
    method: "POST",
    body: JSON.stringify({ id_token: idToken, remember, invite_token: inviteToken || null }),
  });
  return normalizeAuthResult(data);
}

export async function listActivities(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/me/activities`);
}

export async function acceptWorkspaceInvite(token: string): Promise<void> {
  await apiFetch(`${API}/workspaces/invites/accept`, {
    method: "POST",
    body: JSON.stringify({ token }),
  });
}

export async function acceptWorkspaceInviteById(
  inviteId: string,
): Promise<{ workspace: Record<string, unknown> }> {
  return apiFetch<{ workspace: Record<string, unknown> }>(
    `${API}/workspaces/invites/${encodeURIComponent(inviteId)}/accept`,
    { method: "POST" },
  );
}

export async function globalSearch(q: string, scope = "all"): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ q: q.trim(), scope, limit: "40" });
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/search?${sp.toString()}`);
}

export async function compareDocuments(documentIds: string[], criteria?: string[]): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(`${API}/compare`, {
    method: "POST",
    body: JSON.stringify({ document_ids: documentIds, ...(criteria?.length ? { criteria } : {}) }),
  });
}

export async function downloadCompareExport(
  documentIds: string[],
  criteria: string[] | undefined,
  format: "md" | "csv" | "pdf",
): Promise<void> {
  const res = await apiDownload(`${API}/compare/export`, {
    method: "POST",
    body: JSON.stringify({ document_ids: documentIds, criteria: criteria || null, format }),
  });
  const url = URL.createObjectURL(res.blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = res.filename || `document-comparison.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 4000);
}

export async function listFlashcardDecks(): Promise<{ decks: Array<Record<string, unknown>> }> {
  return apiFetch<{ decks: Array<Record<string, unknown>> }>(`${API}/flashcards/decks`);
}

export async function createFlashcardDeck(payload: { title: string; description?: string; document_id?: string | null }) {
  return apiFetch<{ deck: Record<string, unknown> }>(`${API}/flashcards/decks`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function deleteFlashcardDeck(id: string): Promise<void> {
  await apiFetch(`${API}/flashcards/decks/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function generateFlashcards(deckId: string, source: "document" | "saved_note" | "quiz_mistakes", sourceId: string, limit = 12) {
  return apiFetch<{ deck: Record<string, unknown>; created: number }>(`${API}/flashcards/decks/${encodeURIComponent(deckId)}/generate`, {
    method: "POST",
    body: JSON.stringify({ source, source_id: sourceId, limit }),
  });
}

export async function listFlashcards(deckId: string): Promise<{ cards: Array<Record<string, unknown>> }> {
  return apiFetch<{ cards: Array<Record<string, unknown>> }>(`${API}/flashcards/decks/${encodeURIComponent(deckId)}/cards?limit=200`);
}

export async function reviewFlashcard(cardId: string, quality: number): Promise<{ card: Record<string, unknown> }> {
  return apiFetch<{ card: Record<string, unknown> }>(`${API}/flashcards/cards/${encodeURIComponent(cardId)}/review`, {
    method: "POST",
    body: JSON.stringify({ quality }),
  });
}

export async function listWorkspaces(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/workspaces`);
}

export async function createWorkspace(name: string): Promise<{ workspace: Record<string, unknown> }> {
  return apiFetch<{ workspace: Record<string, unknown> }>(`${API}/workspaces`, {
    method: "POST",
    body: JSON.stringify({ name }),
  });
}

export async function getWorkspace(id: string): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(`${API}/workspaces/${encodeURIComponent(id)}`);
}

export async function createWorkspaceInvite(workspaceId: string, email: string, role: "editor" | "viewer" = "viewer"): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(`${API}/workspaces/${encodeURIComponent(workspaceId)}/invites`, {
    method: "POST",
    body: JSON.stringify({ email, role, expires_in_days: 7 }),
  });
}

export async function listWorkspaceInvites(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/workspaces/invites`);
}

export async function revokeWorkspaceInvite(workspaceId: string, inviteId: string): Promise<void> {
  await apiFetch(
    `${API}/workspaces/${encodeURIComponent(workspaceId)}/invites/${encodeURIComponent(inviteId)}`,
    { method: "DELETE" },
  );
}

export async function detachWorkspaceDocument(workspaceId: string, documentId: string): Promise<void> {
  await apiFetch(
    `${API}/workspaces/${encodeURIComponent(workspaceId)}/documents/${encodeURIComponent(documentId)}`,
    { method: "DELETE" },
  );
}

export async function removeWorkspace(workspaceId: string): Promise<void> {
  await apiFetch(`${API}/workspaces/${encodeURIComponent(workspaceId)}`, { method: "DELETE" });
}

export async function listApiKeys(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/developer/api-keys`);
}

export async function createApiKey(name: string, scopes: string[]): Promise<{ api_key: Record<string, unknown>; key: string; secret: string }> {
  return apiFetch<{ api_key: Record<string, unknown>; key: string; secret: string }>(`${API}/developer/api-keys`, {
    method: "POST",
    body: JSON.stringify({ name, scopes }),
  });
}

export async function revokeApiKey(id: string): Promise<void> {
  await apiFetch(`${API}/developer/api-keys/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function listWebhooks(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/developer/webhooks`);
}

export async function createWebhook(url: string, events: string[]): Promise<{ webhook: Record<string, unknown>; secret: string }> {
  return apiFetch<{ webhook: Record<string, unknown>; secret: string }>(`${API}/developer/webhooks`, {
    method: "POST",
    body: JSON.stringify({ url, events, is_active: true }),
  });
}

export async function deleteWebhook(id: string): Promise<void> {
  await apiFetch(`${API}/developer/webhooks/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function listFeatureFlags(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/feature-flags`);
}

export async function setFeatureFlag(key: string, enabled: boolean): Promise<void> {
  try {
    await apiFetch(`${API}/admin/feature-flags/${encodeURIComponent(key)}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    });
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      await apiFetch(`${API}/admin/feature-flags`, {
        method: "POST",
        body: JSON.stringify({ key, name: key.replace(/_/g, " "), enabled, rollout_pct: 100, allowed_roles: [] }),
      });
      return;
    }
    throw err;
  }
}

export async function createShareLink(payload: {
  resource_type: "conversation" | "saved_note" | "quiz" | "document" | "collection";
  resource_id: string;
  password?: string | null;
  expires_in_days?: number | null;
}): Promise<{ share: Record<string, unknown> }> {
  return apiFetch<{ share: Record<string, unknown> }>(`${API}/shares`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function listShares(): Promise<ShareLinkInfo[]> {
  const data = await apiFetch<{ items: ShareLinkInfo[] }>(`${API}/shares`);
  return data.items || [];
}

export async function revokeShare(id: string): Promise<void> {
  await apiFetch(`${API}/shares/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function updateDocument(
  id: string,
  payload: { title?: string; collection_id?: string | null; tags?: string[] },
): Promise<PdfDocument> {
  const res = await apiFetch<{ document: Record<string, unknown> }>(`${API}/documents/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
  if ("collection_id" in payload) notifyCollectionsChanged();
  return normalizeDocument(res.document);
}

export async function downloadDocumentsZip(documentIds: string[]): Promise<void> {
  const res = await apiDownload(`${API}/documents/bulk-zip`, {
    method: "POST",
    body: JSON.stringify({ document_ids: documentIds }),
  });
  const url = URL.createObjectURL(res.blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = res.filename || "pdfchat-documents.zip";
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 4000);
}

export async function deleteCollection(id: string): Promise<void> {
  await apiFetch(`${API}/collections/${encodeURIComponent(id)}`, { method: "DELETE" });
  notifyCollectionsChanged();
}

export async function renameCollection(id: string, name: string): Promise<void> {
  await apiFetch(`${API}/collections/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ name }) });
  notifyCollectionsChanged();
}

export async function listAdminDocuments(search?: string): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (search?.trim()) sp.set("search", search.trim());
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/documents?${sp.toString()}`);
}

export async function deleteAdminDocument(id: string): Promise<void> {
  await apiFetch(`${API}/admin/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function listAdminCollections(search?: string): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (search?.trim()) sp.set("search", search.trim());
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/collections?${sp.toString()}`);
}

export async function deleteAdminCollection(id: string): Promise<void> {
  await apiFetch(`${API}/admin/collections/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function listAdminJobs(status = "all"): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (status && status !== "all") sp.set("status", status);
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/jobs?${sp.toString()}`);
}

export async function adminJobAction(jobId: string, action: "retry" | "cancel"): Promise<void> {
  await apiFetch(`${API}/admin/jobs/${encodeURIComponent(jobId)}/${encodeURIComponent(action)}`, { method: "POST" });
}

export async function adminRetryFailedJobs(): Promise<{ queued: number }> {
  return apiFetch<{ queued: number }>(`${API}/admin/jobs/retry-failed`, { method: "POST" });
}

export async function listAdminAuditLogs(search?: string): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (search?.trim()) sp.set("search", search.trim());
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/audit-logs?${sp.toString()}`);
}

export async function listAdminSessions(search?: string): Promise<{ items: Array<Record<string, unknown>> }> {
  const sp = new URLSearchParams({ limit: "100" });
  if (search?.trim()) sp.set("search", search.trim());
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/sessions?${sp.toString()}`);
}

export async function revokeAdminSession(id: string): Promise<void> {
  await apiFetch(`${API}/admin/sessions/${encodeURIComponent(id)}`, { method: "DELETE" });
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
  return apiFetch<{ user: Record<string, unknown>; temporary_password?: string | null }>(`${API}/admin/users`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function deleteAdminUser(id: string, password: string, mode: "soft" | "hard" = "soft"): Promise<void> {
  await apiFetch(`${API}/admin/users/${encodeURIComponent(id)}?mode=${encodeURIComponent(mode)}`, {
    method: "DELETE",
    body: JSON.stringify({ password }),
  });
}

export async function resetAdminUserPassword(
  id: string,
  forceReset = true,
): Promise<{ reset_token?: string | null; reset_url?: string | null; email_sent?: boolean; message?: string }> {
  return apiFetch<{
    reset_token?: string | null;
    reset_url?: string | null;
    email_sent?: boolean;
    message?: string;
  }>(`${API}/admin/users/${encodeURIComponent(id)}/reset-password`, {
    method: "POST",
    body: JSON.stringify({ force_reset: forceReset }),
  });
}

export async function impersonateAdminUser(id: string): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(`${API}/admin/users/${encodeURIComponent(id)}/impersonate`, { method: "POST" });
}

export async function stopImpersonation(): Promise<{ user: Record<string, unknown> }> {
  return apiFetch<{ user: Record<string, unknown> }>(`${API}/admin/impersonation/stop`, { method: "POST" });
}

export async function listAdminSettings(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/settings`);
}

export async function updateAdminSettings(values: Record<string, unknown>): Promise<void> {
  await apiFetch(`${API}/admin/settings`, { method: "PATCH", body: JSON.stringify({ values }) });
}

export async function listAdminPlans(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/plans`);
}

export async function listAdminAnnouncements(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/announcements`);
}

export async function createAdminAnnouncement(payload: { title: string; body: string; severity?: string }): Promise<void> {
  await apiFetch(`${API}/admin/announcements`, { method: "POST", body: JSON.stringify(payload) });
}

export async function deleteAdminAnnouncement(id: string): Promise<void> {
  await apiFetch(`${API}/admin/announcements/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function listAdminFeedback(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/feedback`);
}

export async function updateAdminFeedback(messageId: string, status: string, adminNote?: string): Promise<void> {
  await apiFetch(`${API}/admin/feedback/${encodeURIComponent(messageId)}`, {
    method: "PATCH",
    body: JSON.stringify({ status, admin_note: adminNote || null }),
  });
}

export async function listPromptTemplates(): Promise<{ items: Array<Record<string, unknown>> }> {
  return apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/prompt-templates`);
}

export async function createPromptTemplate(payload: { slug: string; title: string; category?: string; body: string }): Promise<void> {
  await apiFetch(`${API}/admin/prompt-templates`, { method: "POST", body: JSON.stringify(payload) });
}

export async function deletePromptTemplate(id: string): Promise<void> {
  await apiFetch(`${API}/admin/prompt-templates/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function testProvider(kind: "llm" | "embedding" | "ocr"): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(`${API}/admin/settings/test-connection`, {
    method: "POST",
    body: JSON.stringify({ kind }),
  });
}

export async function downloadFlashcardExport(deckId: string, title: string): Promise<void> {
  const res = await apiDownload(`${API}/flashcards/decks/${encodeURIComponent(deckId)}/export`);
  const url = URL.createObjectURL(res.blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = res.filename || `${title.replace(/[^a-z0-9]+/gi, "_")}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 4000);
}

export async function addWorkspaceMember(workspaceId: string, email: string, role: "editor" | "viewer"): Promise<void> {
  await apiFetch(`${API}/workspaces/${encodeURIComponent(workspaceId)}/members`, {
    method: "POST",
    body: JSON.stringify({ email, role }),
  });
}

export async function removeWorkspaceMember(workspaceId: string, userId: string): Promise<void> {
  await apiFetch(`${API}/workspaces/${encodeURIComponent(workspaceId)}/members/${encodeURIComponent(userId)}`, { method: "DELETE" });
}

export async function attachWorkspaceDocument(workspaceId: string, documentId: string): Promise<void> {
  await apiFetch(`${API}/workspaces/${encodeURIComponent(workspaceId)}/documents/${encodeURIComponent(documentId)}`, { method: "POST" });
}

export async function testWebhook(hookId: string): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(`${API}/developer/webhooks/${encodeURIComponent(hookId)}/test`, { method: "POST" });
}

export async function mfaStatus(): Promise<Record<string, unknown>> {
  return apiFetch<Record<string, unknown>>(`${API}/mfa/status`);
}

export async function mfaSetup(password?: string): Promise<{ secret: string; otpauth_url: string; recovery_codes: string[] }> {
  return apiFetch<{ secret: string; otpauth_url: string; recovery_codes: string[] }>(`${API}/mfa/setup`, {
    method: "POST",
    body: JSON.stringify(password ? { password } : {}),
  });
}

export async function mfaEnable(code: string): Promise<void> {
  await apiFetch(`${API}/mfa/enable`, { method: "POST", body: JSON.stringify({ code }) });
}

export async function mfaDisable(payload: { password?: string; code?: string; recovery_code?: string }): Promise<void> {
  await apiFetch(`${API}/mfa/disable`, { method: "POST", body: JSON.stringify(payload) });
}

export async function mfaRegenerateRecoveryCodes(payload: {
  password?: string;
  code?: string;
  recovery_code?: string;
}): Promise<{ recovery_codes: string[] }> {
  return apiFetch<{ recovery_codes: string[] }>(`${API}/mfa/recovery-codes`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function downloadAccountExport(): Promise<void> {
  const res = await apiDownload(`${API}/me/export`);
  const url = URL.createObjectURL(res.blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = res.filename || "pdfchat-export.json";
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 4000);
}

export async function listSessions(): Promise<SessionInfo[]> {
  const data = await apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/me/sessions`);
  return (data.items || []).map((s) => ({
    id: String(s.id),
    device_label: String(s.device_label || "Unknown device"),
    ip_address: (s.ip_address as string | null) ?? null,
    expires_at: String(s.expires_at || ""),
    created_at: String(s.created_at || ""),
    last_active_at: String(s.last_used_at || s.last_active_at || s.created_at || ""),
    is_current: Boolean(s.is_current),
  }));
}

export async function revokeSession(id: string): Promise<void> {
  await apiFetch(`${API}/me/sessions/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function deleteAccount(password?: string): Promise<void> {
  await apiFetch(`${API}/me`, {
    method: "DELETE",
    body: JSON.stringify(password ? { password } : {}),
  });
}

/* ------------------------------------------------------------------ collections / documents */

export function normalizeCollection(raw: Record<string, unknown>): Collection {
  return {
    id: String(raw.id),
    name: String(raw.name || "Collection"),
    color: String(raw.color || "#007AFF"),
    icon: String(raw.icon || "folder"),
    doc_count: Number(raw.doc_count ?? raw.document_count ?? 0),
    created_at: raw.created_at ? String(raw.created_at) : undefined,
  };
}

export function normalizeDocument(raw: Record<string, unknown>): PdfDocument {
  const statusRaw = String(raw.status || "queued");
  const status: PdfDocument["status"] = VALID_DOC_STATUSES.includes(statusRaw as PdfDocument["status"])
    ? (statusRaw as PdfDocument["status"])
    : "queued";
  const size = Number(raw.size_bytes ?? raw.file_size ?? 0);
  const pages = Number(raw.page_count ?? 0);
  const chunks = Number(raw.chunk_count ?? 0);
  const progress = Number(raw.progress_pct ?? 0);
  return {
    id: String(raw.id),
    title: String(raw.title || raw.original_name || "Untitled"),
    original_name: String(raw.original_name || "document.pdf"),
    size_bytes: Number.isFinite(size) && size >= 0 ? size : 0,
    page_count: Number.isFinite(pages) && pages >= 0 ? Math.floor(pages) : 0,
    chunk_count: Number.isFinite(chunks) && chunks >= 0 ? Math.floor(chunks) : 0,
    word_count: typeof raw.word_count === "number" && Number.isFinite(raw.word_count) ? raw.word_count : undefined,
    is_scanned: Boolean(raw.is_scanned),
    requires_password: Boolean(raw.requires_password),
    status,
    progress_pct: Number.isFinite(progress) ? Math.min(100, Math.max(0, progress)) : 0,
    error_message: (raw.error_message as string | null) ?? null,
    tags: Array.isArray(raw.tags) ? raw.tags.map(String) : [],
    collection_id: (raw.collection_id as string | null) ?? null,
    collection_name: (raw.collection_name as string | null) ?? null,
    collection_color: (raw.collection_color as string | null) ?? null,
    preview_text: typeof raw.preview_text === "string" ? raw.preview_text : "",
    created_at: raw.created_at ? String(raw.created_at) : undefined,
    updated_at: raw.updated_at ? String(raw.updated_at) : undefined,
  };
}

export async function listCollections(): Promise<{ collections: Collection[] }> {
  const data = await apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/collections`);
  return { collections: (data.items || []).map(normalizeCollection) };
}

export async function createCollection(payload: { name: string; color?: string }): Promise<{ collection: Collection }> {
  const data = await apiFetch<{ collection: Record<string, unknown> }>(`${API}/collections`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  notifyCollectionsChanged();
  return { collection: normalizeCollection(data.collection) };
}

export async function listDocuments(
  params: {
    search?: string;
    status?: string;
    collection_id?: string | null;
    sort?: string;
    limit?: number;
  } = {},
  signal?: AbortSignal,
): Promise<{ documents: PdfDocument[] }> {
  const sp = new URLSearchParams();
  if (params.search?.trim()) sp.set("search", params.search.trim());
  if (params.status && params.status !== "all") sp.set("status", params.status);
  if (params.collection_id && params.collection_id !== "all") sp.set("collection_id", params.collection_id);
  sp.set("sort", params.sort || "newest");
  sp.set("limit", String(params.limit || 200));
  const data = await apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/documents?${sp.toString()}`, { signal });
  return { documents: (data.items || []).map(normalizeDocument) };
}

export async function uploadDocuments(files: File[], collectionId?: string | null, signal?: AbortSignal) {
  const form = new FormData();
  files.forEach((file) => form.append("files", file, file.name));
  if (collectionId) form.append("collection_id", collectionId);
  const data = await apiFetch<{
    items: Array<{
      filename: string;
      document: Record<string, unknown> | null;
      duplicate: boolean;
      error: string | null;
      error_code: string | null;
    }>;
  }>(`${API}/documents/upload`, { method: "POST", body: form, signal });
  if (collectionId) notifyCollectionsChanged();
  return {
    results: (data.items || []).map((item) => {
      const doc = item.document ? normalizeDocument(item.document) : undefined;
      const status: "ready" | "duplicate" | "failed" | "error" | "processing" = item.duplicate
        ? "duplicate"
        : item.error || !doc
          ? "error"
          : doc.status === "failed"
            ? "failed"
            : doc.status === "ready"
              ? "ready"
              : "processing";
      return {
        file_name: item.filename,
        status,
        document_id: doc?.id,
        is_scanned: doc?.is_scanned,
        error: item.error || undefined,
        error_code: item.error_code,
        document: doc,
      };
    }),
  };
}

export async function deleteDocuments(documentIds: string[]): Promise<void> {
  await apiFetch(`${API}/documents/bulk`, {
    method: "POST",
    body: JSON.stringify({ action: "delete", document_ids: documentIds }),
  });
  notifyCollectionsChanged();
}

export async function unlockDocument(documentId: string, password: string): Promise<PdfDocument> {
  const data = await apiFetch<{ document: Record<string, unknown> }>(`${API}/documents/${encodeURIComponent(documentId)}/unlock`, {
    method: "POST",
    body: JSON.stringify({ password }),
  });
  return normalizeDocument(data.document);
}

export async function importDocumentFromUrl(url: string, collectionId?: string | null) {
  const res = await apiFetch<{ document: Record<string, unknown>; duplicate?: boolean }>(`${API}/documents/import-url`, {
    method: "POST",
    body: JSON.stringify({ url, collection_id: collectionId || null }),
  });
  if (collectionId) notifyCollectionsChanged();
  return res;
}

/* ------------------------------------------------------------------ dashboard */

export function normalizeCitation(raw: Record<string, unknown>): Citation {
  const rawPage = Number(raw.page_number ?? raw.page ?? 1);
  const page = Number.isFinite(rawPage) && rawPage > 0 ? Math.floor(rawPage) : 1;
  const rawNum = Number(raw.citation_num ?? raw.num);
  const citNum = Number.isFinite(rawNum) && rawNum > 0 ? Math.floor(rawNum) : 1;
  const rawScore = raw.score == null ? null : Number(raw.score);
  return {
    id: raw.id ? String(raw.id) : undefined,
    chunk_id: raw.chunk_id ? String(raw.chunk_id) : null,
    document_id: raw.document_id ? String(raw.document_id) : null,
    document_name: String(raw.document_name || raw.document_title || "Document"),
    page_number: page,
    section_title: (raw.section_title ?? raw.section ?? null) as string | null,
    snippet: String(raw.snippet || ""),
    citation_num: citNum,
    score: rawScore !== null && Number.isFinite(rawScore) ? rawScore : null,
  };
}

export function normalizeMessage(raw: Record<string, unknown>): ChatMessage {
  const citationsRaw = Array.isArray(raw.citations) ? raw.citations : [];
  const roleRaw = String(raw.role || "assistant");
  const role: ChatMessage["role"] = roleRaw === "user" || roleRaw === "system" ? roleRaw : "assistant";
  const rawLatency = raw.latency_ms == null ? null : Number(raw.latency_ms);
  const rawFeedback = raw.feedback == null ? null : Number(raw.feedback);
  return {
    id: String(raw.id),
    role,
    content: String(raw.content || ""),
    mode: (raw.mode as string | null) ?? null,
    model_name: (raw.model_name as string | null) ?? null,
    latency_ms: rawLatency !== null && Number.isFinite(rawLatency) ? rawLatency : null,
    low_confidence: typeof raw.low_confidence === "boolean" ? raw.low_confidence : undefined,
    grounding:
      raw.grounding && typeof raw.grounding === "object"
        ? (raw.grounding as Record<string, unknown>)
        : null,
    feedback: rawFeedback !== null && Number.isFinite(rawFeedback) ? rawFeedback : null,
    followups: Array.isArray(raw.followups)
      ? raw.followups.filter((item) => item != null && String(item).trim() !== "").map(String)
      : Array.isArray(raw.suggested_followups)
        ? raw.suggested_followups.filter((item) => item != null && String(item).trim() !== "").map(String)
        : [],
    citations: citationsRaw.map((c) => normalizeCitation(c as Record<string, unknown>)),
    created_at: String(raw.created_at || new Date().toISOString()),
  };
}

export function normalizeConversationSummary(raw: Record<string, unknown>): ConversationSummary {
  const docs = Array.isArray(raw.documents) ? raw.documents : [];
  return {
    id: String(raw.id),
    title: String(raw.title || "New Chat"),
    scope_mode: (raw.scope_mode as ConversationSummary["scope_mode"]) || "all",
    collection_id: (raw.collection_id as string | null) ?? null,
    is_pinned: Boolean(raw.is_pinned),
    is_archived: Boolean(raw.is_archived),
    last_msg_at: String(raw.last_msg_at || raw.updated_at || raw.created_at || new Date().toISOString()),
    created_at: String(raw.created_at || new Date().toISOString()),
    doc_count: Number(raw.doc_count ?? docs.length ?? 0),
    message_count: Number(raw.message_count ?? 0),
    last_message: (raw.last_message ?? raw.last_message_preview ?? null) as string | null,
    doc_names: docs
      .map((d) => String((d as Record<string, unknown>).title || ""))
      .filter(Boolean),
  };
}

export function normalizeConversationDetail(raw: Record<string, unknown>): ConversationDetail {
  const base = raw.conversation && typeof raw.conversation === "object"
    ? (raw.conversation as Record<string, unknown>)
    : raw;
  const summary = normalizeConversationSummary(base);
  const docsRaw = Array.isArray(raw.documents) ? raw.documents : Array.isArray(base.documents) ? base.documents : [];
  const msgsRaw = Array.isArray(raw.messages) ? raw.messages : Array.isArray(base.messages) ? base.messages : [];
  return {
    id: summary.id,
    title: summary.title,
    scope_mode: summary.scope_mode,
    collection_id: summary.collection_id,
    is_pinned: summary.is_pinned,
    is_archived: summary.is_archived,
    last_msg_at: summary.last_msg_at,
    created_at: summary.created_at,
    documents: docsRaw.map((d) => normalizeDocument(d as Record<string, unknown>)),
    messages: msgsRaw.map((m) => normalizeMessage(m as Record<string, unknown>)),
  };
}

export async function getDashboard(): Promise<DashboardSummary> {
  const [dashRes, statsRes, qaRes, system] = await Promise.all([
    apiFetch<{
      kpis: Record<string, number>;
      recent_documents: Array<Record<string, unknown>>;
      recent_conversations: Array<Record<string, unknown>>;
      collections: Array<Record<string, unknown>>;
    }>(`${API}/dashboard/summary`),
    apiFetch<{ quizzes_taken: number; average_score: number }>(`${API}/quiz/stats`).catch(() => ({
      quizzes_taken: 0,
      average_score: 0,
    })),
    apiFetch<{ banks: unknown[] }>(`${API}/qa`).catch(() => ({ banks: [] })),
    getSystemInfo(),
  ]);
  const k = dashRes.kpis || {};
  return {
    stats: {
      total_docs: Number(k.documents_total || 0),
      ready_docs: Number(k.documents_ready || 0),
      total_pages: Number(k.pages_indexed || 0),
      total_chunks: Number(k.chunks_total || 0),
      total_chats: Number(k.conversations_total || 0),
      total_saved: Number(k.saved_total || 0),
      total_qa_sets: qaRes.banks.length,
      total_quiz_attempts: Number(statsRes.quizzes_taken || 0),
      avg_quiz_score: Number(statsRes.average_score || 0),
      storage_used_b: Number(k.storage_used_bytes || 0),
      storage_quota_b: Number(k.storage_quota_bytes || 0),
    },
    recent_documents: (dashRes.recent_documents || []).map((d) => normalizeDocument(d)),
    recent_chats: (dashRes.recent_conversations || []).map((c) => normalizeConversationSummary(c)),
    collections: (dashRes.collections || []).map((c) => normalizeCollection(c)),
    activities: [],
    system,
  };
}

/* ------------------------------------------------------------------ conversations */

export async function listConversations(
  params: { search?: string; document_id?: string } = {},
  signal?: AbortSignal,
): Promise<{
  conversations: ConversationSummary[];
}> {
  const sp = new URLSearchParams();
  if (params.search?.trim()) sp.set("search", params.search.trim());
  if (params.document_id && params.document_id !== "all") sp.set("document_id", params.document_id);
  sp.set("filter", "all");
  sp.set("limit", "200");
  const data = await apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/conversations?${sp.toString()}`, { signal });
  return { conversations: (data.items || []).map((c) => normalizeConversationSummary(c)) };
}

export async function getConversationDetail(id: string): Promise<{ conversation: ConversationDetail }> {
  const data = await apiFetch<Record<string, unknown>>(`${API}/conversations/${encodeURIComponent(id)}`);
  return { conversation: normalizeConversationDetail(data) };
}

export async function createConversation(payload: {
  title?: string;
  scope_mode: "selected" | "collection" | "all";
  collection_id?: string | null;
  document_ids?: string[];
  allow_workspace?: boolean;
}): Promise<{ conversation: ConversationDetail }> {
  const { allow_workspace: _allow, ...body } = payload;
  const data = await apiFetch<Record<string, unknown>>(`${API}/conversations`, {
    method: "POST",
    body: JSON.stringify(body),
  });
  return { conversation: normalizeConversationDetail(data) };
}

export async function updateConversation(
  id: string,
  payload: {
    title?: string;
    scope_mode?: "selected" | "collection" | "all";
    collection_id?: string | null;
    document_ids?: string[];
    is_pinned?: boolean;
    is_archived?: boolean;
  },
): Promise<{ conversation: ConversationDetail }> {
  const data = await apiFetch<Record<string, unknown>>(`${API}/conversations/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
  return { conversation: normalizeConversationDetail(data) };
}

export async function deleteConversation(id: string): Promise<void> {
  await apiFetch(`${API}/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function downloadConversationExport(id: string, format: "md" | "txt" | "pdf", title: string): Promise<void> {
  const res = await apiDownload(`${API}/conversations/${encodeURIComponent(id)}/export`, {
    method: "POST",
    body: JSON.stringify({ format }),
  });
  const url = URL.createObjectURL(res.blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = res.filename || `${title.replace(/[^a-z0-9]+/gi, "_")}.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 4000);
}

/* ------------------------------------------------------------------ saved notes */

export function normalizeSavedNote(raw: Record<string, unknown>): SavedNote {
  const citations = Array.isArray(raw.citations) ? raw.citations : [];
  return {
    id: String(raw.id),
    message_id: (raw.message_id as string | null) ?? null,
    title: String(raw.title || "Saved answer"),
    content: String(raw.content || ""),
    citations: citations.map((c) => normalizeCitation(c as Record<string, unknown>)),
    tags: Array.isArray(raw.tags) ? (raw.tags as string[]).map(String) : [],
    created_at: String(raw.created_at || new Date().toISOString()),
  };
}

export async function listSavedNotes(search?: string): Promise<{ notes: SavedNote[] }> {
  const sp = new URLSearchParams();
  if (search?.trim()) sp.set("search", search.trim());
  sp.set("limit", "200");
  const data = await apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/saved?${sp.toString()}`);
  return { notes: (data.items || []).map((n) => normalizeSavedNote(n)) };
}

export async function createSavedNote(payload: {
  message_id?: string | null;
  title?: string;
  content?: string;
  citations?: unknown[];
  tags?: string[];
}): Promise<{ note: SavedNote }> {
  const data = await apiFetch<{ note: Record<string, unknown> }>(`${API}/saved`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
  return { note: normalizeSavedNote(data.note) };
}

export async function deleteSavedNote(id: string): Promise<void> {
  await apiFetch(`${API}/saved/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/* ------------------------------------------------------------------ Q&A banks */

export async function listQABanks(search?: string): Promise<{ banks: QABank[] }> {
  const sp = new URLSearchParams();
  if (search?.trim()) sp.set("search", search.trim());
  const data = await apiFetch<{ banks: QABank[] }>(`${API}/qa${sp.toString() ? `?${sp.toString()}` : ""}`);
  return data;
}

export async function getQABank(id: string): Promise<{ bank: QABank }> {
  return apiFetch<{ bank: QABank }>(`${API}/qa/${encodeURIComponent(id)}`);
}

export async function generateQABank(document_ids: string[], style = "detailed", max_items = 40): Promise<{
  bank: QABank;
}> {
  return apiFetch<{ bank: QABank }>(`${API}/qa/generate`, {
    method: "POST",
    body: JSON.stringify({ document_ids, style, max_items }),
  });
}

export async function generateQuizFromQABank(bankId: string): Promise<{ quiz: QuizSummary }> {
  const raw = await apiFetch<Record<string, unknown>>(`${API}/qa/${encodeURIComponent(bankId)}/quiz`, { method: "POST" });
  const quiz = normalizeQuizSummary(raw);
  rememberQuizId(quiz.id);
  return { quiz };
}

export async function bookmarkQAItem(itemId: string, bookmarked: boolean): Promise<void> {
  await apiFetch(`${API}/qa/items/${encodeURIComponent(itemId)}`, {
    method: "PATCH",
    body: JSON.stringify({ bookmarked }),
  });
}

export async function deleteQABank(id: string): Promise<void> {
  await apiFetch(`${API}/qa/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function downloadQABankExport(id: string, format: "md" | "pdf", title: string): Promise<void> {
  const res = await apiDownload(`${API}/qa/${encodeURIComponent(id)}/export`, {
    method: "POST",
    body: JSON.stringify({ format }),
  });
  const url = URL.createObjectURL(res.blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = res.filename || `${title.replace(/[^a-z0-9]+/gi, "_")}.${format}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 4000);
}

/* ------------------------------------------------------------------ quiz */

function normalizeQuizQuestion(raw: Record<string, unknown>, index: number): QuizQuestion {
  const qtypeRaw = String(raw.question_type || "mcq");
  const isTf = qtypeRaw === "true_false";
  const isShort = qtypeRaw === "short_answer";
  const optionsRaw = (raw.options && typeof raw.options === "object" ? raw.options : {}) as Record<string, string>;
  const options = isTf
    ? ["True", "False"]
    : isShort
      ? []
      : Object.keys(optionsRaw)
          .sort()
          .map((key) => String(optionsRaw[key]));
  const correctIndex = isTf
    ? typeof raw.correct_answer_bool === "boolean"
      ? raw.correct_answer_bool
        ? 0
        : 1
      : typeof raw.correct_answer_index === "number"
        ? raw.correct_answer_index
        : -1
    : isShort
      ? -1
      : Number(raw.correct_answer_index ?? raw.correct_index ?? -1);
  return {
    id: String(raw.id || `q_${index}`),
    question_num: index + 1,
    document_id: (raw.document_id as string | null) ?? null,
    document_name: String(raw.source_document || raw.document_name || ""),
    page_number: Number(raw.source_page ?? raw.page_number ?? 1) || 1,
    question_type: isTf ? "tf" : isShort ? "short" : "mcq",
    prompt: String(raw.question || raw.prompt || ""),
    options,
    correct_index: Number.isFinite(correctIndex) ? correctIndex : -1,
    correct_answer: String(raw.answer_text || raw.correct_answer || ""),
    explanation: String(raw.explanation || ""),
    topic: (raw.topic as string | null) ?? null,
    selected_index: null,
    is_correct: undefined,
  };
}

function normalizeQuizSummary(raw: Record<string, unknown>): QuizSummary {
  const config = (raw.config && typeof raw.config === "object" ? raw.config : {}) as Record<string, unknown>;
  const questionsRaw = Array.isArray(raw.questions) ? raw.questions : [];
  const result = raw.result && typeof raw.result === "object" ? (raw.result as Record<string, unknown>) : null;
  const questionCount = Number(raw.total_questions || questionsRaw.length || 0);
  const includeTimer = Boolean(config.include_timer);
  return {
    id: String(raw.quiz_id || raw.id || ""),
    title: String(raw.title || "Practice Quiz"),
    source_label: String(raw.source_label || (config.source_scope === "all_pdfs" ? "All PDFs" : "Selected PDFs")),
    document_ids: Array.isArray(config.selected_pdf_ids) ? (config.selected_pdf_ids as string[]) : [],
    difficulty: String(config.difficulty || "medium"),
    quiz_type: String(config.question_type || "mcq"),
    question_count: questionCount,
    time_limit_sec: includeTimer ? Math.max(60, (questionCount || 6) * 60) : 0,
    include_timer: includeTimer,
    is_pinned: false,
    created_at: String(raw.created_at || raw.started_at || new Date().toISOString()),
    status: String(raw.status || "in_progress"),
    latest_score: result ? Number(result.percentage ?? 0) : null,
    latest_passed: result ? Boolean(result.passed) : null,
    attempt_count: raw.status === "completed" ? 1 : 0,
    questions: questionsRaw.map((q, idx) => normalizeQuizQuestion(q as Record<string, unknown>, idx)),
  };
}

function resultToAttempt(
  result: Record<string, unknown>,
  quizId: string,
  title: string,
): QuizAttempt {
  const details = Array.isArray(result.questions_details) ? result.questions_details : [];
  const byPage = new Map<number, { correct: number; total: number }>();
  for (const raw of details) {
    const q = raw as Record<string, unknown>;
    const page = Number(q.source_page || 1) || 1;
    const entry = byPage.get(page) || { correct: 0, total: 0 };
    entry.total += 1;
    if (q.is_correct) entry.correct += 1;
    byPage.set(page, entry);
  }
  const page_breakdown = Array.from(byPage.entries()).map(([page, stat]) => ({
    label: `p.${page}`,
    page_number: page,
    correct: stat.correct,
    total: stat.total,
    accuracy_pct: Math.round((stat.correct / Math.max(1, stat.total)) * 100),
  }));
  const score = Number(result.score || 0);
  const total = Number(result.total || 0);
  const percentage = Number(result.percentage ?? (total ? (score / total) * 100 : 0));
  const review_details = details.map((raw) => {
    const q = raw as Record<string, unknown>;
    return {
      id: String(q.id || ""),
      question: String(q.question || ""),
      selected_answer: q.selected_answer == null ? null : String(q.selected_answer),
      correct_answer: String(q.correct_answer || ""),
      is_correct: Boolean(q.is_correct),
      explanation: String(q.explanation || ""),
      source_page: q.source_page == null ? null : Number(q.source_page),
      source_document: q.source_document == null ? null : String(q.source_document),
    };
  });
  return {
    id: String(result.attempt_id || quizId),
    quiz_id: String(result.attempt_id || quizId),
    quiz_title: title || "Practice Quiz",
    score_pct: Math.round(percentage),
    correct_count: score,
    total_count: total,
    passed: Boolean(result.passed ?? percentage >= 70),
    time_taken_sec: Number(result.time_taken_seconds || 0),
    page_breakdown,
    review_details,
    created_at: new Date().toISOString(),
  };
}

const QUIZ_STORE_KEY = "pdfchat_quiz_ids_v2";

function quizStoreKey(userId: string | null = activeUserId): string | null {
  return userId ? `${QUIZ_STORE_KEY}:${userId}` : null;
}

export function clearStoredQuizIds(userId?: string | null): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(QUIZ_STORE_KEY);
    const key = quizStoreKey(userId ?? activeUserId);
    if (key) window.localStorage.removeItem(key);
  } catch {
    // ignore storage errors
  }
}

function writeStoredQuizIds(ids: string[]): void {
  if (typeof window === "undefined") return;
  const key = quizStoreKey();
  if (!key) return;
  try {
    window.localStorage.setItem(key, JSON.stringify(ids.slice(0, 20)));
  } catch {
    // ignore storage errors
  }
}

function rememberQuizId(id: string) {
  if (typeof window === "undefined" || !id) return;
  const key = quizStoreKey();
  if (!key) return;
  try {
    const ids = storedQuizIds();
    if (ids.includes(id)) return;
    ids.unshift(id);
    writeStoredQuizIds(ids);
  } catch {
    // ignore storage errors
  }
}

function forgetQuizId(id: string) {
  if (typeof window === "undefined" || !id) return;
  const key = quizStoreKey();
  if (!key) return;
  try {
    const ids = storedQuizIds().filter((item) => item !== id);
    writeStoredQuizIds(ids);
  } catch {
    // ignore storage errors
  }
}

function storedQuizIds(): string[] {
  if (typeof window === "undefined") return [];
  const key = quizStoreKey();
  if (!key) return [];
  try {
    const raw = window.localStorage.getItem(key);
    const parsed = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === "string" && v.length > 0) : [];
  } catch {
    return [];
  }
}

export async function generateQuiz(payload: {
  document_ids: string[];
  count: number;
  difficulty: "easy" | "medium" | "hard" | "mixed";
  quiz_type: "mcq" | "tf" | "mixed";
}): Promise<{ quiz: QuizSummary }> {
  const docIds = Array.from(new Set(payload.document_ids || [])).filter(Boolean);
  const questionType =
    payload.quiz_type === "tf" ? "true_false" : payload.quiz_type === "mixed" ? "mixed" : "mcq";
  const body = {
    question_count: Math.min(30, Math.max(5, payload.count || 10)),
    difficulty: payload.difficulty || "mixed",
    question_type: questionType,
    include_timer: false,
    source_scope: docIds.length === 1 ? "single_pdf" : "all_pdfs",
    selected_pdf_ids: docIds,
    collection_id: null,
  };
  const raw = await apiFetch<Record<string, unknown>>(`${API}/quiz/generate`, {
    method: "POST",
    body: JSON.stringify(body),
  });
  const quiz = normalizeQuizSummary(raw);
  rememberQuizId(quiz.id);
  return { quiz };
}

export async function getQuizAttempt(quizId: string): Promise<{ quiz: QuizSummary; attempt: QuizAttempt | null }> {
  const raw = await apiFetch<Record<string, unknown>>(`${API}/quiz/${encodeURIComponent(quizId)}`);
  const quiz = normalizeQuizSummary(raw);
  const result = raw.result && typeof raw.result === "object" ? (raw.result as Record<string, unknown>) : null;
  const attempt = result ? resultToAttempt(result, quiz.id, quiz.title) : null;
  if (attempt?.passed !== undefined) quiz.latest_score = attempt.score_pct;
  rememberQuizId(quizId);
  return { quiz, attempt };
}

export async function submitQuiz(
  quizId: string,
  answers: Record<string, string | number>,
  quiz: QuizSummary,
): Promise<{ attempt: QuizAttempt }> {
  const converted: Record<string, unknown> = {};
  const questions = quiz.questions || [];
  for (const q of questions) {
    const value = answers[q.id];
    if (value === undefined || value === null) continue;
    if (q.question_type === "tf") {
      const tfNorm = String(value).trim().toLowerCase();
      if (!["0", "1", "true", "false"].includes(tfNorm)) {
        continue;
      }
      converted[q.id] = tfNorm === "0" || tfNorm === "true";
    } else if (q.question_type === "short") {
      const trimmed = String(value).trim();
      if (!trimmed) continue;
      converted[q.id] = trimmed;
    } else {
      if (typeof value === "string" && value.trim() === "") continue;
      const idx = typeof value === "number" ? value : Number(value);
      if (!Number.isFinite(idx) || !Number.isInteger(idx) || idx < 0) continue;
      converted[q.id] = idx;
    }
  }
  const raw = await apiFetch<Record<string, unknown>>(`${API}/quiz/${encodeURIComponent(quizId)}/submit`, {
    method: "POST",
    body: JSON.stringify({ answers: converted }),
  });
  return { attempt: resultToAttempt(raw, quizId, quiz.title) };
}

export async function listQuizAttempts(): Promise<{ attempts: QuizAttempt[] }> {
  const data = await apiFetch<{
    items: Array<{
      id: string;
      score: number;
      total: number;
      percentage: number;
      passed: boolean;
      source_titles: string[];
      completed_at?: string | null;
      started_at?: string | null;
      time_taken_seconds?: number | null;
      quiz_id?: string;
    }>;
  }>(`${API}/quiz/history?limit=100`);
  return {
    attempts: (data.items || []).map((item) => ({
      id: item.id,
      quiz_id: item.quiz_id || item.id,
      quiz_title: (item.source_titles || []).join(" + ") || "Practice Quiz",
      score_pct: Math.round(Number(item.percentage || 0)),
      correct_count: Number(item.score || 0),
      total_count: Number(item.total || 0),
      passed: Boolean(item.passed),
      time_taken_sec: Number(item.time_taken_seconds || 0),
      page_breakdown: [],
      created_at: String(item.completed_at || item.started_at || new Date().toISOString()),
    })),
  };
}

export async function listQuizSummaries(): Promise<QuizSummary[]> {
  const ids = storedQuizIds();
  const [results, history] = await Promise.all([
    Promise.allSettled(ids.map((id) => getQuizAttempt(id))),
    listQuizAttempts().catch(() => ({ attempts: [] })),
  ]);
  const out: QuizSummary[] = [];
  const seen = new Set<string>();
  const staleIds: string[] = [];
  results.forEach((result, idx) => {
    if (result.status === "fulfilled") {
      out.push(result.value.quiz);
      seen.add(result.value.quiz.id);
    } else if (
      result.reason instanceof ApiError &&
      (result.reason.status === 404 || result.reason.status === 403)
    ) {
      staleIds.push(ids[idx]);
    }
  });
  if (staleIds.length > 0) {
    const staleSet = new Set(staleIds);
    writeStoredQuizIds(ids.filter((id) => !staleSet.has(id)));
  }
  for (const attempt of history.attempts) {
    if (seen.has(attempt.quiz_id)) continue;
    seen.add(attempt.quiz_id);
    out.push({
      id: attempt.quiz_id,
      title: attempt.quiz_title,
      source_label: "Completed attempt",
      document_ids: [],
      difficulty: "mixed",
      quiz_type: "mcq",
      question_count: attempt.total_count,
      time_limit_sec: 0,
      include_timer: false,
      is_pinned: false,
      created_at: attempt.created_at,
      status: "completed",
      latest_score: attempt.score_pct,
      latest_passed: attempt.passed,
      attempt_count: 1,
    });
  }
  return out;
}

export async function generateWeakAreasQuiz(): Promise<{ quiz: QuizSummary }> {
  const raw = await apiFetch<Record<string, unknown>>(`${API}/quiz/weak-areas`, { method: "POST" });
  const quiz = normalizeQuizSummary(raw);
  rememberQuizId(quiz.id);
  return { quiz };
}

export async function deleteQuiz(quizId: string): Promise<void> {
  await apiFetch(`${API}/quiz/${encodeURIComponent(quizId)}`, { method: "DELETE" });
  forgetQuizId(quizId);
}

/* ------------------------------------------------------------------ admin */

export async function getAdminOverview(
  roleOrOptions?: UserRole | null | { includeAnalytics?: boolean },
): Promise<AdminOverview> {
  const includeAnalytics =
    typeof roleOrOptions === "string"
      ? canAccessAdminPath(roleOrOptions, "/admin/ai")
      : roleOrOptions && typeof roleOrOptions === "object" && roleOrOptions.includeAnalytics !== undefined
        ? roleOrOptions.includeAnalytics
        : activeUserRole !== null
          ? canAccessAdminPath(activeUserRole, "/admin/ai")
          : false;
  const emptySeries = Promise.resolve({ points: [] as Array<{ date: string; value: number }> });
  const [overview, queriesRes, quizzesRes, jobsRes] = await Promise.all([
    apiFetch<Record<string, any>>(`${API}/admin/overview`),
    includeAnalytics
      ? apiFetch<{ points: Array<{ date: string; value: number }> }>(
          `${API}/admin/analytics/timeseries?metric=messages&range=7d`,
        ).catch(() => ({ points: [] }))
      : emptySeries,
    includeAnalytics
      ? apiFetch<{ points: Array<{ date: string; value: number }> }>(
          `${API}/admin/analytics/timeseries?metric=quizzes_generated&range=7d`,
        ).catch(() => ({ points: [] }))
      : emptySeries,
    apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/jobs?limit=5`).catch(() => ({ items: [] })),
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
  const active = Number(byStatus.queued || 0) + Number(byStatus.parsing || 0) + Number(byStatus.ocr || 0) + Number(byStatus.indexing || 0);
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

export async function listAdminUsers(search?: string, filterBy = "all"): Promise<{ users: AdminUserRow[] }> {
  const sp = new URLSearchParams();
  if (search?.trim()) sp.set("search", search.trim());
  sp.set("limit", "200");
  const data = await apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/users?${sp.toString()}`);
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
      auth_provider: prefsRaw.oauth_provider === "google" ? "google" : prefsRaw.oauth_provider === "firebase" ? "firebase" : "password",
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
    await apiFetch(`${API}/admin/users/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) });
  }
  if (payload.status === "suspended") {
    await apiFetch(`${API}/admin/users/${encodeURIComponent(id)}/suspend`, {
      method: "POST",
      body: JSON.stringify({ reason: "Suspended from admin console" }),
    });
  } else if (payload.status === "active") {
    await apiFetch(`${API}/admin/users/${encodeURIComponent(id)}/activate`, { method: "POST", body: JSON.stringify({}) });
  }
}

export async function revokeAdminUserSessions(id: string): Promise<void> {
  await apiFetch(`${API}/admin/users/${encodeURIComponent(id)}/revoke-sessions`, { method: "POST" });
}

function settingsMap(items: Array<Record<string, unknown>>): Record<string, unknown> {
  const map: Record<string, unknown> = {};
  for (const item of items) {
    map[String(item.key)] = item.value;
  }
  return map;
}

export async function getAdminSystem(): Promise<AdminSystemData> {
  const [settingsRes, providers, logsRes, healthRes] = await Promise.all([
    apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/settings`),
    apiFetch<{ google: boolean; firebase?: boolean }>(`${API}/auth/providers`).catch(() => ({ google: false, firebase: false })),
    apiFetch<{ items: Array<Record<string, unknown>> }>(`${API}/admin/audit-logs?limit=6`).catch(() => ({ items: [] })),
    apiFetch<{
      embeddings?: AdminEmbeddingStatus;
      reranker?: AdminRerankerStatus | null;
      system?: { ocr_enabled?: boolean; llm_enabled?: boolean; ai_mode?: string };
    }>(`${API}/admin/system/health-detail`).catch(() => null),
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
          rawEmbedding.needs_reindex ?? (Number(rawEmbedding.stale_chunks ?? 0) > 0 || Number(rawEmbedding.stale_documents ?? 0) > 0),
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
    google_oauth_configured: Boolean(providers.google),
    firebase_auth_configured: Boolean(providers.firebase),
    google_redirect_uri:
      typeof window !== "undefined" ? `${window.location.origin}/auth/callback/google` : "",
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
  return apiFetch(`${API}/admin/embeddings/reindex-stale`, { method: "POST" });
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
  return apiFetch<RagPlaygroundResult>(`${API}/admin/rag/playground`, {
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
  await apiFetch(`${API}/admin/settings`, {
    method: "PATCH",
    body: JSON.stringify({ values }),
  });
  return getAdminSystem();
}

export async function getPublicShare(
  token: string,
  password?: string,
): Promise<{ resource: Record<string, unknown>; view_count: number; expires_at?: string | null; shared_at?: string }> {
  let res: Response;
  try {
    res = await fetch(`${API}/share/${encodeURIComponent(token)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      credentials: "omit",
      cache: "no-store",
      body: JSON.stringify(password ? { password } : {}),
    });
  } catch {
    throw new ApiError("Can't reach the server. Check your connection and try again.", 0);
  }
  if (!res.ok) {
    let message = "This share link could not be opened.";
    try {
      const data = (await res.json()) as { detail?: unknown } | null;
      if (typeof data?.detail === "string") message = data.detail;
    } catch {
      // ignore
    }
    throw new ApiError(message, res.status);
  }
  return res.json();
}

export { ApiError };
