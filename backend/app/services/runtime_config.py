from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import threading
import time
from datetime import timezone
from functools import lru_cache
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import event, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models import SystemSetting, utcnow

logger = logging.getLogger(__name__)

SECRET_KEYS = {
    "llm_api_key",
    "embedding_api_key",
    "reranker_api_key",
    "ocr_api_key",
    "smtp_password",
    "brevo_api_key",
    "resend_api_key",
    "s3_secret_access_key",
}

SETTING_CATEGORIES: dict[str, str] = {
    "llm_base_url": "providers",
    "llm_api_key": "providers",
    "llm_model": "providers",
    "embedding_base_url": "providers",
    "embedding_api_key": "providers",
    "embedding_model": "providers",
    "embedding_backend": "providers",
    "local_embedding_model": "providers",
    "embedding_input_type": "providers",
    "embedding_truncate": "providers",
    "embedding_batch_size": "providers",
    "reranker_enabled": "providers",
    "reranker_backend": "providers",
    "reranker_base_url": "providers",
    "reranker_api_key": "providers",
    "reranker_model": "providers",
    "reranker_timeout_s": "providers",
    "ocr_model": "providers",
    "ocr_base_url": "providers",
    "ocr_api_key": "providers",
    "dense_top_k": "retrieval",
    "keyword_top_k": "retrieval",
    "rrf_k": "retrieval",
    "rerank_top_n": "retrieval",
    "max_chunks_per_doc": "retrieval",
    "min_evidence_score": "retrieval",
    "min_keyword_coverage": "retrieval",
    "min_evidence_matches": "retrieval",
    "rag_context_token_budget": "retrieval",
    "rag_expand_neighbors": "retrieval",
    "rag_multi_query_enabled": "retrieval",
    "rag_multi_query_count": "retrieval",
    "retrieval_mmr_lambda": "retrieval",
    "table_boost": "retrieval",
    "max_file_mb": "uploads",
    "max_pages": "uploads",
    "max_files_per_batch": "uploads",
    "chunk_target_tokens": "uploads",
    "chunk_overlap_tokens": "uploads",
    "default_storage_quota_mb": "uploads",
    "rate_limit_enabled": "platform",
    "signup_open": "platform",
    "invite_only": "platform",
    "maintenance_mode": "platform",
    "enforce_mfa_roles": "platform",
    "smtp_host": "email",
    "smtp_port": "email",
    "smtp_user": "email",
    "smtp_password": "email",
    "smtp_from": "email",
    "smtp_tls": "email",
    "brevo_api_key": "email",
    "resend_api_key": "email",
}

DEFAULT_KEYS = list(SETTING_CATEGORIES.keys())
_DEFAULT_KEY_SET = frozenset(DEFAULT_KEYS)
_LLM_RESET_KEYS = frozenset({"llm_base_url", "llm_api_key", "llm_model"})
_EMBEDDER_RESET_KEYS = frozenset(
    {
        "embedding_base_url",
        "embedding_api_key",
        "embedding_model",
        "embedding_backend",
        "local_embedding_model",
        "embedding_input_type",
        "embedding_truncate",
        "embedding_batch_size",
        "llm_base_url",
        "llm_api_key",
    }
)

_cache_lock = threading.Lock()
_apply_lock = threading.Lock()
_cache: dict[str, Any] | None = None
_cache_at = 0.0
_cache_generation = 0
_cache_snapshot_id = 0
_applied_snapshot_id = -1
_applied_settings_id = 0
_CACHE_TTL_SECONDS = 5.0
_original_defaults: dict[str, Any] | None = None


def _original_default(key: str) -> Any:
    """Environment-level default captured before any runtime overrides mutate Settings."""
    global _original_defaults
    with _cache_lock:
        if _original_defaults is None:
            settings = get_settings()
            _original_defaults = {k: getattr(settings, k, None) for k in DEFAULT_KEYS}
        return _original_defaults.get(key)


# --------------------------------------------------------------------------- secret encryption


@lru_cache(maxsize=4)
def _derive_key_for(secret_key: str) -> bytes:
    return hashlib.sha256(("pdfchat-secret:" + secret_key).encode("utf-8")).digest()


def _derive_key() -> bytes:
    """Legacy v1 key derivation (kept only to read existing enc:v1 values)."""
    return _derive_key_for(get_settings().secret_key)


@lru_cache(maxsize=4)
def _aead_key_for(secret_key: str) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=b"pdfchat-secret-v2",
    )
    return hkdf.derive(secret_key.encode("utf-8"))


def _aead_key() -> bytes:
    return _aead_key_for(get_settings().secret_key)


def _keystream(nonce: bytes, length: int) -> bytes:
    key = _derive_key()
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
    return bytes(out[:length])


def encrypt_secret(value: str) -> str:
    """Encrypt a secret at rest with AES-256-GCM."""
    raw = (value or "").encode("utf-8")
    nonce = os.urandom(12)
    cipher = AESGCM(_aead_key()).encrypt(nonce, raw, b"pdfchat-secret-v2")
    return "enc:v2:" + base64.urlsafe_b64encode(nonce + cipher).decode("ascii")


def _decrypt_secret_strict(stored: str | None) -> tuple[str, bool]:
    """Decrypt a secret, returning (plaintext, ok). ok is False on decryption/tamper failure."""
    if not stored:
        return "", True
    if stored.startswith("enc:v2:"):
        try:
            blob = base64.urlsafe_b64decode(stored[len("enc:v2:") :].encode("ascii"))
            if len(blob) < 28:
                raise ValueError("Ciphertext too short")
            nonce, cipher = blob[:12], blob[12:]
            return AESGCM(_aead_key()).decrypt(nonce, cipher, b"pdfchat-secret-v2").decode("utf-8"), True
        except Exception:
            logger.warning("Failed to decrypt enc:v2 secret value")
            return "", False
    if not stored.startswith("enc:v1:"):
        return stored, True
    try:
        blob = base64.urlsafe_b64decode(stored[len("enc:v1:") :].encode("ascii"))
        if len(blob) < 48:
            raise ValueError("Legacy ciphertext too short")
        nonce, mac, cipher = blob[:16], blob[16:48], blob[48:]
        expected = hmac.new(_derive_key(), nonce + cipher, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected):
            logger.warning("Failed to verify enc:v1 secret MAC")
            return "", False
        plain = bytes(b ^ k for b, k in zip(cipher, _keystream(nonce, len(cipher))))
        return plain.decode("utf-8"), True
    except Exception:
        logger.warning("Failed to decrypt enc:v1 secret value")
        return "", False


def decrypt_secret(stored: str | None) -> str:
    value, _ok = _decrypt_secret_strict(stored)
    return value


def mask_secret(value: Any) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 12:
        return "••••••••"
    return f"••••{text[-4:]}"


# --------------------------------------------------------------------------- settings access


def invalidate_cache() -> None:
    global _cache, _cache_at, _cache_generation, _applied_snapshot_id, _applied_settings_id
    with _cache_lock:
        _cache = None
        _cache_at = 0.0
        _cache_generation += 1
        _applied_snapshot_id = -1
        _applied_settings_id = 0


def _schedule_post_commit_invalidation(db: Session) -> None:
    if db.info.get("_runtime_cfg_invalidation_hooked"):
        return
    db.info["_runtime_cfg_invalidation_hooked"] = True

    def _on_after_commit(session: Session) -> None:
        session.info["_runtime_cfg_invalidation_hooked"] = False
        invalidate_cache()

    def _on_after_rollback(session: Session) -> None:
        session.info["_runtime_cfg_invalidation_hooked"] = False
        invalidate_cache()

    event.listen(db, "after_commit", _on_after_commit, once=True)
    event.listen(db, "after_rollback", _on_after_rollback, once=True)


def _default_value(key: str) -> Any:
    return _original_default(key)


def _load_overrides(db: Session) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in db.scalars(select(SystemSetting)).all():
        if row.key not in _DEFAULT_KEY_SET:
            continue
        if row.is_secret and isinstance(row.value_json, str):
            value, ok = _decrypt_secret_strict(row.value_json)
            if not ok:
                logger.warning(
                    "Skipping unreadable secret override for '%s' to avoid wiping environment default",
                    row.key,
                )
                continue
        else:
            value = row.value_json
        out[row.key] = value
    return out


def _get_effective_snapshot(db: Session) -> tuple[dict[str, Any], int]:
    """Return (snapshot_dict, snapshot_id) without copying on cache hit. Callers must not mutate."""
    global _cache, _cache_at, _cache_snapshot_id
    now = time.monotonic()
    with _cache_lock:
        if _cache is not None and now - _cache_at < _CACHE_TTL_SECONDS:
            return _cache, _cache_snapshot_id
        gen = _cache_generation
        previous = _cache
    merged: dict[str, Any] = {key: _default_value(key) for key in DEFAULT_KEYS}
    try:
        overrides = _load_overrides(db)
    except Exception:
        logger.exception("Could not load runtime settings overrides; refusing to cache fallback defaults")
        # Preserve the last known-good snapshot (if any) without refreshing TTL so next request retries DB.
        return (previous if previous is not None else merged), -1
    merged.update(overrides)
    with _cache_lock:
        if _cache_generation == gen:
            _cache = merged
            _cache_at = time.monotonic()
            _cache_snapshot_id += 1
            return _cache, _cache_snapshot_id
    return merged, -1


def get_effective_settings(db: Session) -> dict[str, Any]:
    """Merged runtime configuration: DB overrides with .env fallback, short TTL cache."""
    snapshot, _snapshot_id = _get_effective_snapshot(db)
    return dict(snapshot)


def get_setting(db: Session, key: str, default: Any = None) -> Any:
    value = get_effective_settings(db).get(key)
    if value is None:
        defaults = _default_value(key)
        return defaults if defaults is not None else default
    return value


def set_setting(
    db: Session,
    key: str,
    value: Any,
    *,
    updated_by: str | None = None,
    category: str | None = None,
) -> SystemSetting:
    is_secret = key in SECRET_KEYS
    stored_value = encrypt_secret(str(value)) if is_secret and value is not None else value
    row = db.get(SystemSetting, key)
    if row is None:
        row = SystemSetting(
            key=key,
            value_json=stored_value,
            is_secret=is_secret,
            category=category or SETTING_CATEGORIES.get(key, "general"),
            updated_by=updated_by,
            updated_at=utcnow(),
        )
        db.add(row)
    else:
        row.value_json = stored_value
        row.is_secret = is_secret
        if category:
            row.category = category
        row.updated_by = updated_by
        row.updated_at = utcnow()
    db.flush()
    invalidate_cache()
    _schedule_post_commit_invalidation(db)
    return row


def setting_out(row: SystemSetting) -> dict[str, Any]:
    value = decrypt_secret(row.value_json) if row.is_secret and isinstance(row.value_json, str) else row.value_json
    return {
        "key": row.key,
        "value": mask_secret(value) if row.is_secret else value,
        "masked_value": mask_secret(value) if row.is_secret else None,
        "is_secret": bool(row.is_secret),
        "category": row.category,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


# --------------------------------------------------------------------------- feature flags / announcements


def is_feature_enabled(db: Session, key: str, user: Any = None) -> bool:
    from app.models import FeatureFlag

    flag = db.get(FeatureFlag, key)
    if flag is None or not flag.enabled:
        return False
    roles = flag.allowed_roles or []
    if roles:
        if user is None or (getattr(user, "role", "user") or "user") not in roles:
            return False
    pct = int(flag.rollout_pct if flag.rollout_pct is not None else 100)
    if pct >= 100:
        return True
    if pct <= 0:
        return False
    ident = getattr(user, "id", None) or "anonymous"
    bucket = int(hashlib.sha256(f"{key}:{ident}".encode("utf-8")).hexdigest()[:8], 16) % 100
    return bucket < pct


def active_announcements(db: Session, *, role: str | None = None) -> list[dict[str, Any]]:
    from app.models import Announcement

    def _naive(value: Any) -> Any:
        if value is not None and getattr(value, "tzinfo", None) is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    now = utcnow()
    role_filter = (
        or_(Announcement.target_role.is_(None), Announcement.target_role == "", Announcement.target_role == role)
        if role
        else or_(Announcement.target_role.is_(None), Announcement.target_role == "")
    )
    rows = db.scalars(
        select(Announcement).where(Announcement.is_active.is_(True), role_filter)
    ).all()
    out: list[dict[str, Any]] = []
    for row in rows:
        if row.target_role and row.target_role != role:
            continue
        starts_at = _naive(row.starts_at)
        ends_at = _naive(row.ends_at)
        if starts_at is not None and starts_at > now:
            continue
        if ends_at is not None and ends_at < now:
            continue
        out.append(
            {
                "id": row.id,
                "title": row.title,
                "body": row.body,
                "severity": row.severity,
                "target_role": row.target_role,
            }
        )
    return out


def apply_runtime_overrides(db: Session | None = None) -> bool:
    """Apply DB runtime overrides onto the cached Settings object. Returns True when values changed."""
    global _applied_snapshot_id, _applied_settings_id
    settings = get_settings()
    settings_id = id(settings)
    with _cache_lock:
        if (
            _cache is not None
            and _applied_snapshot_id == _cache_snapshot_id
            and _applied_settings_id == settings_id
            and time.monotonic() - _cache_at < _CACHE_TTL_SECONDS
        ):
            return False
    own = False
    if db is None:
        from app.core.db import SessionLocal

        db = SessionLocal()
        own = True
    try:
        merged, snapshot_id = _get_effective_snapshot(db)
    finally:
        if own:
            db.close()
    updates: dict[str, Any] = {}
    for key, value in merged.items():
        if key not in _DEFAULT_KEY_SET or value is None:
            continue
        if not hasattr(settings, key):
            continue
        current = getattr(settings, key)
        try:
            if isinstance(current, bool):
                if isinstance(value, str):
                    value = value.strip().lower() in {"1", "true", "yes", "on"}
                elif not isinstance(value, bool):
                    value = bool(value)
            elif isinstance(current, int):
                value = int(value)
            elif isinstance(current, float):
                value = float(value)
            elif isinstance(current, str):
                value = str(value)
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid runtime override for %s", key)
            continue
        updates[key] = value
    changed_keys: set[str] = set()
    with _apply_lock:
        for key, value in updates.items():
            current = getattr(settings, key)
            if current != value:
                try:
                    setattr(settings, key, value)
                    changed_keys.add(key)
                except Exception:
                    logger.exception("Could not apply runtime override for %s", key)
    if snapshot_id >= 0:
        with _cache_lock:
            if snapshot_id == _cache_snapshot_id:
                _applied_snapshot_id = snapshot_id
                _applied_settings_id = settings_id
    if changed_keys:
        try:
            if changed_keys & _EMBEDDER_RESET_KEYS:
                from app.services.embeddings import reset_embedder

                reset_embedder()
            if changed_keys & _LLM_RESET_KEYS:
                from app.services.llm import reset_llm

                reset_llm()
        except Exception:
            pass
    return bool(changed_keys)
