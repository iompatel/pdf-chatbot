from __future__ import annotations

import hashlib
import hmac
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

API_DIR = Path(__file__).resolve().parents[2]
ROOT_DIR = API_DIR.parent  # repository root (backend/ and frontend/ live here)

DEFAULT_SECRET_KEY = "dev-only-change-me-in-production-7f3b4c1e9a2d"
DEV_OR_TEST_ENVIRONMENTS = frozenset({"development", "dev", "local", "test"})


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables / .env files."""

    model_config = SettingsConfigDict(
        env_file=(ROOT_DIR / ".env", API_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "PDF Chatbot (RAG)"
    environment: str = "development"
    api_prefix: str = "/api/v1"
    frontend_url: str = "http://localhost:3000"
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    log_level: str = "INFO"
    maintenance_mode: bool = False
    signup_open: bool = True
    invite_only: bool = False
    enforce_mfa_roles: str = ""
    log_json: bool = False
    metrics_enabled: bool = True
    metrics_token: str = ""
    redis_url: str = ""
    embedding_backend: str = "hash"  # hash | local_model
    local_embedding_model: str = ""
    reranker_enabled: bool = False
    reranker_backend: str = "local"  # local | provider
    reranker_base_url: str = ""
    reranker_api_key: str = ""
    reranker_model: str = ""
    reranker_timeout_s: float = 15.0
    url_import_timeout_s: int = 15
    url_import_max_bytes: int = 26214400

    # SMTP / email (optional; local-first mode logs emails instead)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "no-reply@pdfchat.local"
    smtp_tls: bool = True
    # HTTPS transactional email providers (recommended on hosts like Render Free that block outbound SMTP)
    brevo_api_key: str = ""
    resend_api_key: str = ""

    # Auth / sessions
    secret_key: str = DEFAULT_SECRET_KEY
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 30
    cookie_secure: bool = False
    rate_limit_enabled: bool = True
    trust_proxy_headers: bool = False
    # Only peers in these CIDRs may supply X-Forwarded-For / X-Real-IP when proxy headers are trusted.
    trusted_proxy_cidrs: str = (
        "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,"
        "::1/128,fc00::/7,fe80::/10"
    )
    trusted_proxy_hops: int = 1

    # Isolated Admin Auth (separate key, cookies, origin, mandatory MFA)
    admin_login_enabled: bool = True
    admin_secret_key: str = ""
    admin_frontend_url: str = "http://localhost:3002"
    admin_cors_origins: str = ""
    admin_access_token_expire_minutes: int = 15
    admin_session_expire_hours: int = 8
    admin_ip_allowlist: str = ""
    admin_require_mfa: bool = True
    admin_impersonation_enabled: bool = False

    # Database / storage
    database_url: str = f"sqlite:///{(API_DIR / 'data' / 'pdfchat.db').as_posix()}"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_recycle_s: int = 1800
    data_dir: str = str(API_DIR / "data")
    storage_backend: str = "local"  # local | s3
    s3_endpoint_url: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_bucket: str = "pdfchat"
    s3_region: str = "us-east-1"

    # Uploads / ingestion
    max_file_mb: int = 50
    max_pages: int = 500
    max_files_per_batch: int = 10
    default_storage_quota_mb: int = 500
    ingestion_workers: int = 2
    ingestion_mode: str = "thread"  # thread | inline | redis (requires REDIS_URL)
    chunk_target_tokens: int = 600
    chunk_overlap_tokens: int = 100

    # AI provider (all optional). Any OpenAI-compatible endpoint works.
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_fallback_models: str = ""
    llm_timeout_s: float = 45.0
    llm_cache_ttl_s: float = 120.0
    retrieval_cache_ttl_s: float = 45.0
    max_concurrent_requests: int = 200
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    embedding_dim: int = 1536
    embedding_input_type: bool = False  # send input_type=query/passage (NVIDIA NIM & other asymmetric models)
    embedding_truncate: str = ""  # e.g. "END" for providers with input token limits
    embedding_batch_size: int = 48
    ocr_model: str = ""
    ocr_base_url: str = ""
    ocr_api_key: str = ""
    local_stream_delay_ms: int = 14

    # Retrieval tuning
    dense_top_k: int = 25
    keyword_top_k: int = 25
    rrf_k: int = 60
    rerank_top_n: int = 8
    max_chunks_per_doc: int = 3
    min_evidence_score: float = 0.16
    min_keyword_coverage: float = 0.4
    min_evidence_matches: int = 2
    rag_context_token_budget: int = 6000
    rag_expand_neighbors: bool = True
    rag_multi_query_enabled: bool = False
    rag_multi_query_count: int = 3
    retrieval_mmr_lambda: float = 1.0  # 1.0 = off; lower values diversify near-duplicate chunks
    table_boost: float = 1.15

    # Optional OAuth (left unset in local-first mode; endpoints degrade gracefully)
    oauth_google_client_id: str = ""
    oauth_google_client_secret: str = ""
    oauth_apple_client_id: str = ""

    # Optional Firebase Authentication (add keys in a later session)
    firebase_project_id: str = ""
    firebase_service_account_file: str = ""
    firebase_service_account_json: str = ""

    version: str = "1.0.0"

    @property
    def normalized_environment(self) -> str:
        return (self.environment or "").strip().lower()

    @property
    def is_dev_or_test(self) -> bool:
        return self.normalized_environment in DEV_OR_TEST_ENVIRONMENTS

    @property
    def is_production(self) -> bool:
        """Default-safe: any environment outside dev/local/test gets strict production guardrails."""
        return not self.is_dev_or_test

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def admin_cors_origin_list(self) -> list[str]:
        raw = self.admin_cors_origins.strip() or self.admin_frontend_url.strip()
        return [origin.strip().rstrip("/") for origin in raw.split(",") if origin.strip()]

    @property
    def admin_secret_configured(self) -> bool:
        key = self.admin_secret_key.strip()
        return len(key) >= 32 and key != self.secret_key.strip()

    @property
    def resolved_admin_secret_key(self) -> str:
        key = self.admin_secret_key.strip()
        if key:
            return key
        # Dev/test domain-separated derivation so admin tokens never verify with SECRET_KEY.
        # Production endpoints fail closed unless ADMIN_SECRET_KEY is explicitly configured.
        return hmac.new(
            self.secret_key.encode("utf-8"),
            b"pdfchat-admin-jwt-domain-v1",
            hashlib.sha256,
        ).hexdigest()

    @property
    def admin_ip_allowlist_entries(self) -> list[str]:
        return [entry.strip() for entry in self.admin_ip_allowlist.split(",") if entry.strip()]

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024

    @property
    def default_storage_quota_bytes(self) -> int:
        return self.default_storage_quota_mb * 1024 * 1024

    @property
    def data_path(self) -> Path:
        path = Path(self.data_dir)
        if not path.is_absolute():
            path = API_DIR / path
        return path

    @property
    def upload_path(self) -> Path:
        return self.data_path / "uploads"

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_base_url.strip() and self.llm_api_key.strip() and self.llm_model.strip())

    @property
    def provider_embedding_enabled(self) -> bool:
        if self.embedding_base_url.strip():
            base = self.embedding_base_url.strip()
            key = self.embedding_api_key.strip()
        else:
            base = self.llm_base_url.strip()
            key = self.embedding_api_key.strip() or self.llm_api_key.strip()
        return bool(base and key and self.embedding_model.strip())

    @property
    def ocr_provider_enabled(self) -> bool:
        if self.ocr_base_url.strip():
            base = self.ocr_base_url.strip()
            key = self.ocr_api_key.strip()
        elif self.llm_base_url.strip():
            base = self.llm_base_url.strip()
            key = self.ocr_api_key.strip() or self.llm_api_key.strip()
        else:
            base = self.embedding_base_url.strip()
            key = self.ocr_api_key.strip() or self.embedding_api_key.strip()
        return bool(base and key and self.ocr_model.strip())

    @property
    def firebase_configured(self) -> bool:
        return bool(self.firebase_project_id.strip())

    @property
    def ai_mode(self) -> str:
        if self.llm_enabled:
            return "provider"
        return "local"

    @property
    def embedding_mode(self) -> str:
        if self.provider_embedding_enabled:
            return "provider"
        return "local"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if "*" in settings.cors_origin_list:
        raise RuntimeError(
            "CORS_ORIGINS must not contain '*' when credentialed CORS (allow_credentials=True) is enabled."
        )
    if "*" in settings.admin_cors_origin_list:
        raise RuntimeError(
            "ADMIN_CORS_ORIGINS must not contain '*' when credentialed CORS is enabled."
        )
    if settings.is_production:
        if settings.secret_key == DEFAULT_SECRET_KEY or len(settings.secret_key.strip()) < 32:
            raise RuntimeError(
                "SECRET_KEY must be set to a strong value (32+ characters) in non-development environments."
            )
        if settings.admin_secret_key.strip() and not settings.admin_secret_configured:
            raise RuntimeError(
                "ADMIN_SECRET_KEY must be at least 32 characters and distinct from SECRET_KEY."
            )
        if not settings.cookie_secure:
            raise RuntimeError("COOKIE_SECURE must be true in non-development environments.")
    return settings
