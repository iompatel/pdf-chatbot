export interface UserPreferences {
  theme: "light" | "dark" | "system";
  accent: string;
  response_style: "concise" | "balanced" | "detailed";
  strict_grounding: boolean;
  inline_citations?: boolean;
  top_k: number;
  embedding_backend: string;
  density: "comfortable" | "compact";
  avatar_seed?: string | null;
}

export type UserRole = "user" | "moderator" | "admin" | "super_admin";
export type UserStatus = "active" | "pending_verification" | "suspended" | "deleted";

export interface ImpersonationInfo {
  impersonator_id: string;
  impersonator_email?: string | null;
  impersonator_name?: string | null;
}

export interface User {
  id: string;
  email: string;
  full_name: string;
  avatar_url?: string | null;
  auth_provider: string;
  role?: UserRole;
  status?: UserStatus;
  has_password: boolean;
  force_password_reset?: boolean;
  email_verified?: boolean;
  preferences: UserPreferences;
  storage_quota_b: number;
  created_at: string;
}

export interface ShareLinkInfo {
  id: string;
  resource_type: string;
  resource_id: string;
  has_password: boolean;
  expires_at?: string | null;
  revoked_at?: string | null;
  view_count: number;
  created_at?: string | null;
  active: boolean;
}

export interface SystemInfo {
  google_oauth_configured: boolean;
  firebase_auth_configured?: boolean;
  google_redirect_uri: string;
  llm_provider: string;
  embedding_backend: string;
  max_upload_mb?: number;
  max_files_per_batch?: number;
}

export interface Collection {
  id: string;
  name: string;
  color: string;
  icon: string;
  doc_count: number;
  created_at?: string;
}

export interface PdfDocument {
  id: string;
  title: string;
  original_name: string;
  size_bytes: number;
  page_count: number;
  chunk_count?: number;
  word_count?: number;
  is_scanned?: boolean;
  requires_password?: boolean;
  status: "queued" | "parsing" | "ocr" | "indexing" | "ready" | "failed";
  progress_pct?: number;
  error_message?: string | null;
  tags?: string[];
  collection_id?: string | null;
  collection_name?: string | null;
  collection_color?: string | null;
  preview_text?: string;
  created_at?: string;
  updated_at?: string;
}

export interface Citation {
  id?: string;
  chunk_id?: string | null;
  document_id?: string | null;
  document_name: string;
  page_number: number;
  section_title?: string | null;
  snippet: string;
  citation_num: number;
  score?: number | null;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  mode?: string | null;
  model_name?: string | null;
  latency_ms?: number | null;
  low_confidence?: boolean;
  grounding?: Record<string, unknown> | null;
  feedback?: number | null;
  followups: string[];
  citations: Citation[];
  created_at: string;
}

export interface ConversationSummary {
  id: string;
  title: string;
  scope_mode: "selected" | "collection" | "all";
  collection_id?: string | null;
  is_pinned: boolean;
  is_archived: boolean;
  last_msg_at: string;
  created_at: string;
  doc_count: number;
  message_count: number;
  last_message?: string | null;
  doc_names: string[];
}

export interface ConversationDetail {
  id: string;
  title: string;
  scope_mode: "selected" | "collection" | "all";
  collection_id?: string | null;
  is_pinned: boolean;
  is_archived: boolean;
  last_msg_at: string;
  created_at: string;
  documents: PdfDocument[];
  messages: ChatMessage[];
}

export interface SavedNote {
  id: string;
  message_id?: string | null;
  title: string;
  content: string;
  citations: Partial<Citation>[];
  tags: string[];
  created_at: string;
}

export interface ActivityItem {
  id: string;
  kind: string;
  title: string;
  detail?: string | null;
  status: "info" | "success" | "warning" | "error";
  is_read: boolean;
  created_at: string;
}

export interface DashboardSummary {
  stats: {
    total_docs: number;
    ready_docs: number;
    total_pages: number;
    total_chunks: number;
    total_chats: number;
    total_saved: number;
    total_qa_sets?: number;
    total_quiz_attempts?: number;
    avg_quiz_score?: number;
    storage_used_b: number;
    storage_quota_b: number;
  };
  recent_documents: PdfDocument[];
  recent_chats: ConversationSummary[];
  collections: Collection[];
  activities: ActivityItem[];
  system: SystemInfo;
}

export interface UploadResult {
  file_name: string;
  status: "ready" | "duplicate" | "failed" | "error" | "processing";
  document_id?: string;
  is_scanned?: boolean;
  error?: string;
  error_code?: string | null;
  document?: PdfDocument;
}

export interface SessionInfo {
  id: string;
  device_label: string;
  ip_address?: string | null;
  expires_at: string;
  created_at: string;
  last_active_at: string;
  is_current: boolean;
}

// --- All Q&A Bank ---
export interface QAItem {
  id: string;
  bank_id: string;
  document_id?: string | null;
  document_name: string;
  page_number: number;
  section_title?: string | null;
  question: string;
  answer: string;
  quote?: string | null;
  bookmarked: boolean;
  item_order: number;
}

export interface QABank {
  id: string;
  title: string;
  document_ids: string[];
  scope_label: string;
  style: string;
  total_pages: number;
  total_items: number;
  is_pinned: boolean;
  created_at: string;
  items?: QAItem[];
}

// --- Interactive Quiz ---
export interface QuizQuestion {
  id: string;
  question_num: number;
  document_id?: string | null;
  document_name: string;
  page_number: number;
  question_type: "mcq" | "tf" | "short";
  prompt: string;
  options: string[];
  correct_index: number;
  correct_answer: string;
  explanation: string;
  topic?: string | null;
  selected_index?: number | null;
  is_correct?: boolean;
}

export interface QuizSummary {
  id: string;
  title: string;
  source_label: string;
  document_ids: string[];
  difficulty: string;
  quiz_type: string;
  question_count: number;
  time_limit_sec: number;
  include_timer?: boolean;
  is_pinned: boolean;
  created_at: string;
  status?: string;
  latest_score?: number | null;
  latest_passed?: boolean | null;
  attempt_count?: number;
  questions?: QuizQuestion[];
}

export interface PageBreakdown {
  label: string;
  page_number: number;
  correct: number;
  total: number;
  accuracy_pct: number;
}

export interface QuizAttempt {
  id: string;
  quiz_id: string;
  quiz_title: string;
  source_label?: string;
  difficulty?: string;
  quiz_type?: string;
  score_pct: number;
  correct_count: number;
  total_count: number;
  passed: boolean;
  time_taken_sec: number;
  page_breakdown: PageBreakdown[];
  review?: QuizQuestion[];
  review_details?: Array<{
    id: string;
    question: string;
    selected_answer?: string | null;
    correct_answer?: string;
    is_correct: boolean;
    explanation?: string;
    source_page?: number | null;
    source_document?: string | null;
  }>;
  created_at: string;
}

// --- Admin Console ---
export interface AdminOverview {
  kpis: {
    total_users: number;
    total_docs: number;
    total_storage_b: number;
    uptime_pct: string;
    avg_ttft_s: number;
    total_queries: number;
    total_quiz_attempts: number;
  };
  trend: { day: string; queries: number; quizzes: number }[];
  queue: {
    health: string;
    active: number;
    failed: number;
    indexed_today: number;
    items: {
      id: string;
      title: string;
      original_name: string;
      status: string;
      progress_pct: number;
      page_count: number;
      updated_at: string;
    }[];
  };
}

export interface AdminUserRow {
  id: string;
  email: string;
  full_name: string;
  auth_provider: string;
  role: UserRole;
  status: UserStatus;
  storage_quota_b: number;
  storage_used_b: number;
  doc_count: number;
  active_sessions: number;
  created_at: string;
}

export interface AuditLogRow {
  id: string;
  actor_email: string;
  action: string;
  target?: string | null;
  status: string;
  created_at: string;
}

export interface AdminEmbeddingStatus {
  active_model: string;
  mode: string;
  stale_chunks: number;
  stale_documents: number;
  needs_reindex: boolean;
  configured_dimension: number | null;
  stored_dimension: number | null;
  input_type_enabled: boolean;
  truncate: string | null;
}

export interface AdminRerankerStatus {
  enabled: boolean;
  backend: string;
  model: string | null;
}

export interface AdminSystemData {
  synthesizer: string;
  embedding_backend: string;
  embedding_mode?: string;
  embedding_status?: AdminEmbeddingStatus | null;
  reranker_status?: AdminRerankerStatus | null;
  ocr_enabled: boolean;
  google_oauth_configured: boolean;
  firebase_auth_configured?: boolean;
  google_redirect_uri: string;
  max_upload_mb: number;
  max_pages_per_pdf: number;
  storage_quota_mb: number;
  audit_logs: AuditLogRow[];
}
