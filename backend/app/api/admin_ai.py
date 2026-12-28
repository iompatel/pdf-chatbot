from __future__ import annotations

import logging
import math
import time
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    enforce_rate_limit,
    ensure_can_manage_user,
    manageable_owner_clause,
    require_admin,
)

logger = logging.getLogger(__name__)
from app.core.config import get_settings
from app.core.db import get_db
from app.core.storage import LocalStorage, get_storage
from app.models import (
    AdminPromptTemplate,
    Announcement,
    AuditLog,
    Document,
    DocumentChunk,
    FeatureFlag,
    FeedbackReview,
    IngestionJob,
    Message,
    QuizAttempt,
    SystemSetting,
    UsageDaily,
    User,
    UserSession,
    utcnow,
)
from app.serializers import iso
from app.services.audit import record_audit
from app.services.embeddings import (
    EmbeddingProviderError,
    ProviderEmbedder,
    get_embedder,
    redact_secrets,
    reset_embedder,
    stored_vector_dimension,
)
from app.services.ingestion import PROCESSING_STATUSES, ingestion_manager
from app.services.limits import today_utc
from app.services.llm import get_llm, reset_llm
from app.services.pdf_parser import ocr_available
from app.services.retrieval import retrieve_diagnostics
from app.services.runtime_config import (
    DEFAULT_KEYS,
    SECRET_KEYS,
    SETTING_CATEGORIES,
    apply_runtime_overrides,
    get_effective_settings,
    set_setting,
    setting_out,
)

router = APIRouter(prefix="/admin", tags=["admin-ai"])

# Provider endpoints and credentials can redirect document content or email; only super admins
# may change them.
SUPER_ADMIN_ONLY_SETTINGS = {
    "llm_base_url",
    "llm_api_key",
    "llm_model",
    "embedding_base_url",
    "embedding_api_key",
    "embedding_model",
    "embedding_backend",
    "local_embedding_model",
    "embedding_input_type",
    "embedding_truncate",
    "reranker_enabled",
    "reranker_backend",
    "reranker_base_url",
    "reranker_api_key",
    "reranker_model",
    "reranker_timeout_s",
    "ocr_model",
    "ocr_base_url",
    "ocr_api_key",
    "smtp_host",
    "smtp_port",
    "smtp_user",
    "smtp_password",
    "smtp_from",
    "smtp_tls",
    "enforce_mfa_roles",
    "rate_limit_enabled",
}


class SettingsUpdateRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class ConnectionTestRequest(BaseModel):
    kind: Literal["llm", "embedding", "ocr"] = "llm"


class RagPlaygroundRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    document_ids: list[str] = Field(default_factory=list, max_length=50)
    user_id: str | None = None
    top_n: int | None = Field(default=None, ge=1, le=30)


class FeedbackUpdateRequest(BaseModel):
    status: Literal["open", "reviewed", "resolved"]
    admin_note: str | None = Field(default=None, max_length=4000)


class PromptTemplateCreate(BaseModel):
    slug: str = Field(min_length=2, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    title: str = Field(min_length=2, max_length=160)
    category: str = Field(default="general", max_length=40)
    body: str = Field(min_length=2, max_length=8000)
    is_global: bool = True
    is_active: bool = True


class PromptTemplateUpdate(BaseModel):
    slug: str | None = Field(default=None, min_length=2, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    title: str | None = Field(default=None, min_length=2, max_length=160)
    category: str | None = Field(default=None, max_length=40)
    body: str | None = Field(default=None, min_length=2, max_length=8000)
    is_global: bool | None = None
    is_active: bool | None = None


_SETTING_BOUNDS: dict[str, tuple[float, float]] = {
    "dense_top_k": (1, 200),
    "keyword_top_k": (1, 200),
    "rrf_k": (1, 500),
    "rerank_top_n": (1, 50),
    "max_chunks_per_doc": (1, 50),
    "min_evidence_score": (0.0, 1.0),
    "min_keyword_coverage": (0.0, 1.0),
    "min_evidence_matches": (0, 20),
    "rag_context_token_budget": (256, 200_000),
    "rag_multi_query_count": (1, 10),
    "retrieval_mmr_lambda": (0.0, 1.0),
    "table_boost": (0.5, 5.0),
    "max_file_mb": (1, 10_000),
    "max_pages": (1, 100_000),
    "max_files_per_batch": (1, 100),
    "chunk_target_tokens": (50, 8_000),
    "chunk_overlap_tokens": (0, 4_000),
    "default_storage_quota_mb": (0, 10_000_000),
    "embedding_batch_size": (1, 512),
    "reranker_timeout_s": (1.0, 120.0),
    "smtp_port": (1, 65_535),
}
_URL_SETTINGS = {"llm_base_url", "embedding_base_url", "reranker_base_url", "ocr_base_url"}
_ENUM_SETTINGS: dict[str, set[str]] = {
    "embedding_backend": {"hash", "local_model"},
    "reranker_backend": {"local", "provider"},
}


def _scrub_error(message: str, settings: Any) -> str:
    cleaned = redact_secrets(" ".join(str(message).split()))
    for secret_key in ("llm_api_key", "embedding_api_key", "reranker_api_key", "ocr_api_key", "smtp_password"):
        secret_val = str(getattr(settings, secret_key, "") or "")
        if len(secret_val) >= 6:
            cleaned = cleaned.replace(secret_val, "[REDACTED]")
    return cleaned[:240]


def _coerce_setting(key: str, value: Any) -> Any:
    defaults = get_settings()
    current = getattr(defaults, key, None)
    if isinstance(current, bool):
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    if isinstance(current, int) and not isinstance(current, bool):
        if isinstance(value, bool):
            raise ValueError("Boolean not allowed for integer setting.")
        parsed = int(value)
        if key in _SETTING_BOUNDS:
            lo, hi = _SETTING_BOUNDS[key]
            if parsed < lo or parsed > hi:
                raise ValueError(f"Must be between {int(lo)} and {int(hi)}.")
        return parsed
    if isinstance(current, float):
        if isinstance(value, bool):
            raise ValueError("Boolean not allowed for float setting.")
        parsed_f = float(value)
        if not math.isfinite(parsed_f):
            raise ValueError("Must be a finite number.")
        if key in _SETTING_BOUNDS:
            lo, hi = _SETTING_BOUNDS[key]
            if parsed_f < lo or parsed_f > hi:
                raise ValueError(f"Must be between {lo} and {hi}.")
        return parsed_f
    if value is None:
        return ""
    text = str(value).strip()
    if key in _ENUM_SETTINGS and text not in _ENUM_SETTINGS[key]:
        raise ValueError(f"Must be one of: {', '.join(sorted(_ENUM_SETTINGS[key]))}.")
    if key in _URL_SETTINGS and text:
        parsed_url = urlparse(text)
        if parsed_url.scheme.lower() not in {"http", "https"} or not parsed_url.hostname:
            raise ValueError("Must be a valid http:// or https:// URL.")
    return text


def _settings_items(db: Session, *, actor: User | None = None) -> list[dict[str, Any]]:
    is_super = actor is not None and actor.role == "super_admin"
    rows = {row.key: row for row in db.scalars(select(SystemSetting)).all()}
    items: list[dict[str, Any]] = []
    for key in DEFAULT_KEYS:
        if key in rows:
            item = setting_out(rows[key])
            item["source"] = "database"
        else:
            default = getattr(get_settings(), key, None)
            is_secret = key in SECRET_KEYS
            from app.services.runtime_config import mask_secret

            item = {
                "key": key,
                "value": mask_secret(default) if is_secret and default else ("" if is_secret else default),
                "masked_value": mask_secret(default) if is_secret else None,
                "is_secret": is_secret,
                "category": SETTING_CATEGORIES.get(key, "general"),
                "updated_by": None,
                "updated_at": None,
                "source": "default",
            }
        if not is_super and key in SECRET_KEYS:
            is_set = bool(item.get("value"))
            item["value"] = "[SET]" if is_set else ""
            item["masked_value"] = "[SET]" if is_set else None
        elif not is_super and key in SUPER_ADMIN_ONLY_SETTINGS and key in _URL_SETTINGS:
            item["value"] = "[CONFIGURED]" if item.get("value") else ""
        items.append(item)
    for key, row in rows.items():
        if key not in DEFAULT_KEYS:
            item = setting_out(row) | {"source": "database"}
            if not is_super and item.get("is_secret"):
                is_set = bool(item.get("value"))
                item["value"] = "[SET]" if is_set else ""
                item["masked_value"] = "[SET]" if is_set else None
            items.append(item)
    return items


@router.get("/settings")
def get_admin_settings(
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    return {"items": _settings_items(db, actor=actor)}


@router.patch("/settings")
def update_admin_settings(
    payload: SettingsUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    from app.services.runtime_config import mask_secret

    before = get_effective_settings(db)
    coerced: dict[str, Any] = {}
    for key, raw_value in payload.values.items():
        if key not in DEFAULT_KEYS:
            raise HTTPException(status_code=422, detail=f"Unknown setting: {key}.")
        if key in SUPER_ADMIN_ONLY_SETTINGS and actor.role != "super_admin":
            raise HTTPException(
                status_code=403,
                detail="Only a super admin can change provider, email, MFA or rate-limit settings.",
            )
        if key in SECRET_KEYS and isinstance(raw_value, str) and raw_value != "":
            if raw_value == mask_secret(before.get(key)) or set(raw_value) <= {"•"}:
                continue
        try:
            coerced[key] = _coerce_setting(key, raw_value)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid value for {key}: {exc}")
        except Exception:
            raise HTTPException(status_code=422, detail=f"Invalid value for {key}.")
    effective_target = int(coerced.get("chunk_target_tokens", before.get("chunk_target_tokens") or 600))
    effective_overlap = int(coerced.get("chunk_overlap_tokens", before.get("chunk_overlap_tokens") or 100))
    if effective_overlap >= effective_target:
        raise HTTPException(
            status_code=422,
            detail="chunk_overlap_tokens must be smaller than chunk_target_tokens.",
        )
    changed: dict[str, Any] = {}
    for key, value in coerced.items():
        set_setting(db, key, value, updated_by=actor.id)
        changed[key] = value if key not in SECRET_KEYS else "[REDACTED]"
    record_audit(
        db,
        actor=actor,
        action="settings.update",
        target_type="settings",
        target_id="system",
        before={key: ("[REDACTED]" if key in SECRET_KEYS else before.get(key)) for key in changed},
        after=changed,
        request=request,
    )
    db.commit()
    apply_runtime_overrides(db)
    reset_embedder()
    reset_llm()
    return {"items": _settings_items(db, actor=actor), "updated": list(changed.keys())}


@router.post("/settings/test-connection")
def test_connection(
    payload: ConnectionTestRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    enforce_rate_limit(request, "admin:settings:test", 20, 900, suffix=actor.id)
    apply_runtime_overrides(db)
    settings = get_settings()
    kind = payload.kind
    if kind == "llm":
        if not (settings.llm_base_url and settings.llm_api_key and settings.llm_model):
            return {
                "ok": False,
                "kind": kind,
                "model": settings.llm_model or None,
                "message": "Set base URL, API key, and model to enable the LLM provider.",
            }
        started = time.perf_counter()
        try:
            from openai import OpenAI

            probe = OpenAI(
                api_key=settings.llm_api_key,
                base_url=settings.llm_base_url,
                timeout=15.0,
                max_retries=0,
            )
            response = probe.chat.completions.create(
                model=settings.llm_model,
                messages=[{"role": "user", "content": "Reply with OK."}],
                temperature=0.0,
                max_tokens=2,
            )
            preview = ""
            if getattr(response, "choices", None):
                preview = (getattr(response.choices[0].message, "content", None) or "").strip()[:40]
        except Exception as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            return {
                "ok": False,
                "kind": kind,
                "model": settings.llm_model,
                "latency_ms": latency_ms,
                "message": f"LLM provider call failed: {_scrub_error(str(exc), settings)}",
            }
        latency_ms = int((time.perf_counter() - started) * 1000)
        return {
            "ok": True,
            "kind": kind,
            "model": settings.llm_model,
            "latency_ms": latency_ms,
            "message": f"LLM provider responded in {latency_ms} ms." + (f" Preview: {preview}" if preview else ""),
        }
    if kind == "embedding":
        # Pair base URL and API key per provider so one provider's key is never sent to another host.
        if settings.embedding_base_url:
            base = settings.embedding_base_url
            key = settings.embedding_api_key
        else:
            base = settings.llm_base_url
            key = settings.embedding_api_key or settings.llm_api_key
        if not (base and key and settings.embedding_model):
            if getattr(settings, "embedding_backend", "hash") == "local_model" and getattr(
                settings, "local_embedding_model", ""
            ):
                return {
                    "ok": True,
                    "kind": kind,
                    "model": settings.local_embedding_model,
                    "message": "Local sentence-transformers embedding model is configured.",
                }
            return {
                "ok": False,
                "kind": kind,
                "model": settings.embedding_model or "local-hash-v1",
                "message": "Set embedding credentials/model, or keep the local hash embedder.",
            }
        started = time.perf_counter()
        try:
            probe = ProviderEmbedder(timeout=10.0, max_retries=0)
            probe.embed_query("connection test")
            probe.embed_documents(["connection test"])
        except EmbeddingProviderError as exc:
            return {
                "ok": False,
                "kind": kind,
                "model": settings.embedding_model,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "message": _scrub_error(str(exc), settings),
            }
        except Exception as exc:  # network/TLS/client construction failures
            return {
                "ok": False,
                "kind": kind,
                "model": settings.embedding_model,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "message": f"Embedding provider call failed: {_scrub_error(str(exc), settings)}",
            }
        latency_ms = int((time.perf_counter() - started) * 1000)
        warnings: list[str] = []
        if probe.native_dim and probe.native_dim < settings.embedding_dim:
            warnings.append(
                f"Model returns {probe.native_dim} dims; vectors are zero-padded to EMBEDDING_DIM={settings.embedding_dim}. "
                f"Set EMBEDDING_DIM={probe.native_dim} on a new database to save storage."
            )
        stored_dim = stored_vector_dimension(db) if settings.is_postgres else None
        if stored_dim is not None and stored_dim != settings.embedding_dim:
            warnings.append(
                f"Database column is vector({stored_dim}) but EMBEDDING_DIM={settings.embedding_dim}; "
                f"run scripts/reembed_with_new_dimension.py --dimension {settings.embedding_dim}."
            )
        message = "Embedding provider responded." + (" " + " ".join(warnings) if warnings else "")
        return {
            "ok": True,
            "kind": kind,
            "model": settings.embedding_model,
            "model_id": probe.model_id,
            "native_dimension": probe.native_dim,
            "configured_dimension": settings.embedding_dim,
            "stored_dimension": stored_dim,
            "dimensions_param_accepted": probe.dimensions_supported,
            "input_type_sent": probe.input_type_enabled,
            "truncate": probe.truncate or None,
            "latency_ms": latency_ms,
            "message": message,
        }
    ocr_ok = ocr_available()
    return {
        "ok": ocr_ok,
        "kind": kind,
        "model": settings.ocr_model or ("tesseract" if ocr_ok else None),
        "message": "OCR is available." if ocr_ok else "Install Tesseract (and pytesseract) or configure an OCR vision model.",
    }


@router.post("/embeddings/reindex-stale")
def reindex_stale_embeddings(
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    """Queue re-indexing for every ready document whose vectors use another embedding spec."""
    enforce_rate_limit(request, "admin:embeddings:reindex", 10, 3600, suffix=actor.id)
    active_model = get_embedder().model_id
    has_stale_chunk = exists().where(
        DocumentChunk.document_id == Document.id,
        or_(DocumentChunk.embedding_model.is_(None), DocumentChunk.embedding_model != active_model),
    )
    stale_filter = or_(
        Document.embedding_model.is_(None),
        Document.embedding_model != active_model,
        has_stale_chunk,
    )
    visibility = manageable_owner_clause(actor, Document.user_id)
    stmt = select(Document.id, Document.status, Document.requires_password).where(
        Document.status == "ready",
        stale_filter,
    )
    if visibility is not None:
        stmt = stmt.where(visibility)
    docs = db.execute(stmt.order_by(Document.created_at.asc())).all()
    to_enqueue: list[str] = []
    skipped = 0
    for doc_id, doc_status, requires_password in docs:
        if doc_status in PROCESSING_STATUSES or requires_password:
            skipped += 1
            continue
        to_enqueue.append(doc_id)
    record_audit(
        db,
        actor=actor,
        action="embeddings.reindex_stale",
        target_type="embeddings",
        target_id="all",
        request=request,
        after={"queued": len(to_enqueue), "skipped": skipped, "active_model": active_model},
    )
    db.commit()
    queued: list[str] = []
    for doc_id in to_enqueue:
        if ingestion_manager.enqueue(doc_id):
            queued.append(doc_id)
        else:
            skipped += 1
    return {
        "queued": len(queued),
        "skipped": skipped,
        "active_model": active_model,
        "queued_document_ids": queued[:200],
    }


@router.post("/rag/playground")
def rag_playground(
    payload: RagPlaygroundRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    enforce_rate_limit(request, "admin:rag:playground", 60, 900, suffix=actor.id)
    doc_ids = list(dict.fromkeys(payload.document_ids))
    target_user_id = payload.user_id
    if doc_ids:
        docs = list(db.scalars(select(Document).where(Document.id.in_(doc_ids))).all())
        if len(docs) != len(doc_ids):
            raise HTTPException(status_code=404, detail="One or more documents were not found.")
        owners = {doc.user_id for doc in docs}
        if len(owners) != 1:
            raise HTTPException(status_code=422, detail="Select documents belonging to a single user.")
        owner_id = next(iter(owners))
        if target_user_id and target_user_id != owner_id:
            raise HTTPException(status_code=422, detail="Selected documents don't belong to that user.")
        target_user_id = owner_id
    else:
        target_user_id = target_user_id or actor.id
        doc_ids = list(
            db.scalars(
                select(Document.id).where(Document.user_id == target_user_id, Document.status == "ready")
            ).all()
        )
    target_owner = db.get(User, target_user_id)
    if target_owner is None:
        raise HTTPException(status_code=404, detail="Target user not found.")
    ensure_can_manage_user(actor, target_owner)
    diagnostics = retrieve_diagnostics(
        db,
        user_id=target_user_id,
        query=payload.query,
        document_ids=doc_ids,
        top_n=payload.top_n,
    )
    diagnostics["refusal_decision"] = "refuse" if diagnostics["refusal"] else "answer"
    diagnostics["document_ids"] = doc_ids
    diagnostics["user_id"] = target_user_id
    return diagnostics


@router.get("/feedback")
def list_feedback(
    kind: Literal["all", "thumbs_down", "thumbs_up", "low_confidence"] = Query(default="all"),
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    filters = []
    visibility = manageable_owner_clause(actor, Message.user_id)
    if visibility is not None:
        filters.append(visibility)
    if kind == "thumbs_down":
        filters.append(Message.feedback == -1)
    elif kind == "thumbs_up":
        filters.append(Message.feedback == 1)
    elif kind == "low_confidence":
        filters.append(Message.low_confidence.is_(True))
    else:
        filters.append(or_(Message.feedback.is_not(None), Message.low_confidence.is_(True)))
    need_review_join = bool(status_filter and status_filter not in {"all", ""})
    if need_review_join:
        if status_filter == "open":
            filters.append(or_(FeedbackReview.status.is_(None), FeedbackReview.status == "open"))
        else:
            filters.append(FeedbackReview.status == status_filter)
    count_stmt = select(func.count(Message.id)).join(User, User.id == Message.user_id)
    if need_review_join:
        count_stmt = count_stmt.outerjoin(FeedbackReview, FeedbackReview.message_id == Message.id)
    total = int(db.scalar(count_stmt.where(*filters)) or 0)
    rows = db.execute(
        select(
            Message.id,
            Message.conversation_id,
            func.substr(Message.content, 1, 600),
            Message.feedback,
            Message.low_confidence,
            Message.created_at,
            Message.grounding_json,
            User.id,
            User.email,
            User.full_name,
            FeedbackReview.status,
            FeedbackReview.admin_note,
            FeedbackReview.updated_at,
        )
        .join(User, User.id == Message.user_id)
        .outerjoin(FeedbackReview, FeedbackReview.message_id == Message.id)
        .where(*filters)
        .order_by(Message.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        {
            "message_id": msg_id,
            "conversation_id": conv_id,
            "user": {"id": owner_id, "email": owner_email, "full_name": owner_name},
            "content": content_preview,
            "feedback": feedback,
            "low_confidence": low_confidence,
            "created_at": iso(created_at),
            "grounding": grounding,
            "review_status": (review_status if review_status else "open"),
            "admin_note": admin_note,
            "review_updated_at": iso(review_updated_at),
        }
        for (
            msg_id,
            conv_id,
            content_preview,
            feedback,
            low_confidence,
            created_at,
            grounding,
            owner_id,
            owner_email,
            owner_name,
            review_status,
            admin_note,
            review_updated_at,
        ) in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.patch("/feedback/{message_id}")
def update_feedback(
    message_id: str,
    payload: FeedbackUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    message = db.get(Message, message_id)
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found.")
    owner = db.get(User, message.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    elif actor.role != "super_admin":
        raise HTTPException(status_code=403, detail="Only a super admin can modify orphaned message feedback.")
    review = db.scalar(select(FeedbackReview).where(FeedbackReview.message_id == message_id))
    now = utcnow()
    if review is None:
        review = FeedbackReview(message_id=message_id, status=payload.status, admin_note=payload.admin_note, created_at=now, updated_at=now)
        db.add(review)
    else:
        review.status = payload.status
        if payload.admin_note is not None:
            review.admin_note = payload.admin_note
        review.updated_at = now
    review.resolved_by = actor.id if payload.status == "resolved" else None
    record_audit(
        db,
        actor=actor,
        action="feedback.update",
        target_type="message",
        target_id=message_id,
        after={"status": review.status, "admin_note": review.admin_note},
        request=request,
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Feedback review was updated concurrently. Please retry.")
    db.refresh(review)
    return {
        "message_id": message_id,
        "status": review.status,
        "admin_note": review.admin_note,
        "updated_at": iso(review.updated_at),
    }


# --------------------------------------------------------------------------- prompt templates


def _template_out(t: AdminPromptTemplate) -> dict[str, Any]:
    return {
        "id": t.id,
        "slug": t.slug,
        "title": t.title,
        "category": t.category,
        "body": t.body,
        "is_global": t.is_global,
        "is_active": t.is_active,
        "updated_by": t.updated_by,
        "created_at": iso(t.created_at),
        "updated_at": iso(t.updated_at),
    }


@router.get("/prompt-templates")
def list_prompt_templates(
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    rows = db.scalars(select(AdminPromptTemplate).order_by(AdminPromptTemplate.category, AdminPromptTemplate.slug)).all()
    return {"items": [_template_out(t) for t in rows]}


@router.post("/prompt-templates", status_code=status.HTTP_201_CREATED)
def create_prompt_template(
    payload: PromptTemplateCreate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    if db.scalar(select(AdminPromptTemplate.id).where(AdminPromptTemplate.slug == payload.slug)):
        raise HTTPException(status_code=409, detail="A template with this slug already exists.")
    now = utcnow()
    template = AdminPromptTemplate(
        slug=payload.slug,
        title=payload.title,
        category=payload.category,
        body=payload.body,
        is_global=payload.is_global,
        is_active=payload.is_active,
        updated_by=actor.id,
        created_at=now,
        updated_at=now,
    )
    db.add(template)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A template with this slug already exists.")
    record_audit(db, actor=actor, action="prompt_template.create", target_type="prompt_template", target_id=template.id, after={"slug": template.slug, "title": template.title}, request=request)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A template with this slug already exists.")
    db.refresh(template)
    return {"template": _template_out(template)}


@router.patch("/prompt-templates/{template_id}")
def update_prompt_template(
    template_id: str,
    payload: PromptTemplateUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    template = db.get(AdminPromptTemplate, template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="Template not found.")
    fields = payload.model_fields_set
    if "slug" in fields and payload.slug and payload.slug != template.slug:
        if db.scalar(select(AdminPromptTemplate.id).where(AdminPromptTemplate.slug == payload.slug)):
            raise HTTPException(status_code=409, detail="A template with this slug already exists.")
        template.slug = payload.slug
    for field in ("title", "category", "body", "is_global", "is_active"):
        if field in fields and getattr(payload, field) is not None:
            setattr(template, field, getattr(payload, field))
    template.updated_by = actor.id
    template.updated_at = utcnow()
    record_audit(db, actor=actor, action="prompt_template.update", target_type="prompt_template", target_id=template.id, after={"slug": template.slug, "title": template.title}, request=request)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A template with this slug already exists.")
    db.refresh(template)
    return {"template": _template_out(template)}


@router.delete("/prompt-templates/{template_id}")
def delete_prompt_template(
    template_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    template = db.get(AdminPromptTemplate, template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="Template not found.")
    record_audit(db, actor=actor, action="prompt_template.delete", target_type="prompt_template", target_id=template.id, before={"slug": template.slug}, request=request)
    db.delete(template)
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- analytics / health


_METRIC_COLUMNS = {
    "messages": UsageDaily.messages_count,
    "messages_count": UsageDaily.messages_count,
    "prompt_tokens": UsageDaily.prompt_tokens,
    "output_tokens": UsageDaily.output_tokens,
    "uploads": UsageDaily.uploads_count,
    "uploads_count": UsageDaily.uploads_count,
    "ocr_pages": UsageDaily.ocr_pages,
    "quizzes_generated": UsageDaily.quizzes_generated,
    "avg_latency_ms": UsageDaily.avg_latency_ms,
}


def _range_days(range_value: str) -> int:
    return {"7d": 7, "30d": 30, "90d": 90}.get(range_value, 7)


@router.get("/analytics/timeseries")
def analytics_timeseries(
    metric: str = Query(default="messages"),
    range_value: str = Query(default="7d", alias="range", pattern="^(7d|30d|90d)$"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    key = metric if metric in _METRIC_COLUMNS else "messages_count"
    column = _METRIC_COLUMNS[key]
    days = _range_days(range_value)
    start = today_utc() - timedelta(days=days - 1)
    agg = (
        func.sum(UsageDaily.avg_latency_ms * UsageDaily.messages_count)
        / func.nullif(func.sum(UsageDaily.messages_count), 0)
        if key == "avg_latency_ms"
        else func.sum(column)
    )
    rows = db.execute(
        select(UsageDaily.date, agg).where(UsageDaily.date >= start).group_by(UsageDaily.date).order_by(UsageDaily.date.asc())
    ).all()
    by_date = {row[0]: float(row[1] or 0) for row in rows}
    points = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        value = by_date.get(day, 0.0)
        points.append({"date": day.isoformat(), "value": round(value, 2) if key == "avg_latency_ms" else int(value)})
    return {"metric": key, "range": range_value, "points": points}


@router.get("/analytics/top-users")
def analytics_top_users(
    metric: str = Query(default="messages"),
    range_value: str = Query(default="30d", alias="range", pattern="^(7d|30d|90d)$"),
    limit: int = Query(default=10, ge=1, le=100),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    key = metric if metric in _METRIC_COLUMNS else "messages_count"
    column = _METRIC_COLUMNS[key]
    days = _range_days(range_value)
    start = today_utc() - timedelta(days=days - 1)
    agg = (
        func.sum(UsageDaily.avg_latency_ms * UsageDaily.messages_count)
        / func.nullif(func.sum(UsageDaily.messages_count), 0)
        if key == "avg_latency_ms"
        else func.sum(column)
    )
    value_expr = agg.label("value")
    rows = db.execute(
        select(User.id, User.email, User.full_name, User.role, value_expr)
        .join(UsageDaily, UsageDaily.user_id == User.id)
        .where(UsageDaily.date >= start)
        .group_by(User.id, User.email, User.full_name, User.role)
        .order_by(value_expr.desc())
        .limit(limit)
    ).all()
    return {
        "metric": key,
        "range": range_value,
        "items": [
            {
                "user": {"id": uid, "email": email, "full_name": full_name, "role": role},
                "value": round(float(value or 0), 2) if key == "avg_latency_ms" else int(value or 0),
            }
            for uid, email, full_name, role, value in rows
        ],
    }


@router.get("/system/health-detail")
def system_health_detail(
    download: bool = Query(default=False),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> Response:
    settings = get_settings()
    storage = get_storage()
    try:
        storage_ok, storage_info = storage.health()
    except Exception as exc:
        logger.warning("Storage health check failed", exc_info=True)
        storage_ok, storage_info = False, str(exc) if actor.role == "super_admin" else "error"
    is_super = actor.role == "super_admin"
    safe_storage_info = str(storage_info) if is_super else ("ok" if storage_ok else "error")
    db_size = 0
    if is_super and not settings.is_postgres:
        from pathlib import Path
        from app.core.db import settings as db_settings

        raw = db_settings.database_url.split("sqlite:///", 1)[-1].split("?", 1)[0]
        if raw and raw != ":memory:":
            path = Path(raw).expanduser()
            if path.exists():
                db_size = path.stat().st_size
    active_model = get_embedder().model_id
    now = utcnow()
    stale_chunk_cond = or_(
        DocumentChunk.embedding_model.is_(None), DocumentChunk.embedding_model != active_model
    )
    chunk_row = db.execute(
        select(
            func.count(DocumentChunk.id),
            func.coalesce(func.sum(case((stale_chunk_cond, 1), else_=0)), 0),
        )
    ).one()
    chunks_count = int(chunk_row[0] or 0)
    stale_chunks = int(chunk_row[1] or 0)

    stale_doc_cond = (Document.status == "ready") & or_(
        Document.embedding_model.is_(None), Document.embedding_model != active_model
    )
    doc_row = db.execute(
        select(
            func.count(Document.id),
            func.coalesce(func.sum(case((stale_doc_cond, 1), else_=0)), 0),
            func.coalesce(func.sum(Document.size_bytes), 0),
        )
    ).one()
    documents_count = int(doc_row[0] or 0)
    stale_docs = int(doc_row[1] or 0)
    used_bytes = int(doc_row[2] or 0)

    user_row = db.execute(
        select(func.count(User.id), func.coalesce(func.sum(User.storage_quota_b), 0))
    ).one()
    users_count = int(user_row[0] or 0)
    quota_bytes = int(user_row[1] or 0)

    msg_row = db.execute(
        select(
            func.count(func.distinct(Message.conversation_id)),
            func.count(Message.id),
        )
    ).one()
    conversations_count = int(msg_row[0] or 0)
    messages_count = int(msg_row[1] or 0)

    other_row = db.execute(
        select(
            select(func.count(QuizAttempt.id)).scalar_subquery(),
            select(func.count(IngestionJob.id))
            .where(IngestionJob.status == "failed")
            .scalar_subquery(),
            select(func.count(AuditLog.id)).scalar_subquery(),
            select(func.count(UserSession.id))
            .where(UserSession.revoked_at.is_(None), UserSession.expires_at > now)
            .scalar_subquery(),
        )
    ).one()

    file_count = 0
    if is_super and isinstance(storage, LocalStorage) and storage.base_dir.exists():
        # Cap directory walk so diagnostics stay responsive on very large local volumes.
        for idx, p in enumerate(storage.base_dir.rglob("*")):
            if idx >= 50_000:
                break
            if p.is_file():
                file_count += 1
    counts = {
        "users": users_count,
        "documents": documents_count,
        "chunks": chunks_count,
        "conversations": conversations_count,
        "messages": messages_count,
        "quizzes": int(other_row[0] or 0),
        "failed_jobs": int(other_row[1] or 0),
        "audit_logs": int(other_row[2] or 0),
        "active_sessions": int(other_row[3] or 0),
    }
    effective = get_effective_settings(db)
    safe_settings: dict[str, Any] = {}
    from app.services.runtime_config import mask_secret

    for key in DEFAULT_KEYS:
        value = effective.get(key)
        if key in SECRET_KEYS:
            if is_super:
                safe_settings[key] = mask_secret(value) if value else None
            else:
                safe_settings[key] = "[SET]" if value else None
        elif not is_super and key in SUPER_ADMIN_ONLY_SETTINGS and key in _URL_SETTINGS:
            safe_settings[key] = "[CONFIGURED]" if value else None
        else:
            safe_settings[key] = value
    diagnostics = {
        "generated_at": iso(utcnow()),
        "version": settings.version,
        "environment": settings.environment,
        "database": "postgresql" if settings.is_postgres else "sqlite",
        "db_size_bytes": db_size,
        "storage": {
            "backend": settings.storage_backend,
            "healthy": storage_ok,
            "info": safe_storage_info,
            "used_bytes": used_bytes,
            "quota_bytes": quota_bytes,
            "file_count": file_count,
        },
        "embeddings": {
            "active_model": active_model,
            "mode": settings.embedding_mode,
            "stale_chunks": stale_chunks,
            "stale_documents": stale_docs,
            "configured_dimension": settings.embedding_dim,
            "stored_dimension": stored_vector_dimension(db) if settings.is_postgres else None,
            "input_type_enabled": bool(getattr(settings, "embedding_input_type", False)),
            "truncate": settings.embedding_truncate or None,
        },
        "reranker": {
            "enabled": bool(settings.reranker_enabled),
            "backend": settings.reranker_backend if settings.reranker_enabled else "none",
            "model": (
                settings.reranker_model
                or ("nvidia/llama-3.2-nv-rerankqa-1b-v2" if settings.reranker_backend == "provider" else "cross-encoder/ms-marco-MiniLM-L-6-v2")
            )
            if settings.reranker_enabled
            else None,
        },
        "counts": counts,
        "settings": safe_settings,
    }
    payload = {
        "db": {"engine": "postgresql" if settings.is_postgres else "sqlite", "size_bytes": db_size, "counts": counts},
        "embeddings": {
            "active_model": active_model,
            "mode": settings.embedding_mode,
            "stale_chunks": stale_chunks,
            "stale_documents": stale_docs,
            "needs_reindex": stale_chunks > 0 or stale_docs > 0,
            "configured_dimension": settings.embedding_dim,
            "stored_dimension": stored_vector_dimension(db) if settings.is_postgres else None,
            "input_type_enabled": bool(getattr(settings, "embedding_input_type", False)),
            "truncate": settings.embedding_truncate or None,
        },
        "reranker": {
            "enabled": bool(settings.reranker_enabled),
            "backend": settings.reranker_backend if settings.reranker_enabled else "none",
            "model": (
                settings.reranker_model
                or ("nvidia/llama-3.2-nv-rerankqa-1b-v2" if settings.reranker_backend == "provider" else "cross-encoder/ms-marco-MiniLM-L-6-v2")
            )
            if settings.reranker_enabled
            else None,
        },
        "storage": {
            "backend": settings.storage_backend,
            "healthy": storage_ok,
            "info": safe_storage_info,
            "used_bytes": used_bytes,
            "quota_bytes": quota_bytes,
            "file_count": file_count,
        },
        "system": {
            "version": settings.version,
            "environment": settings.environment,
            "llm_enabled": settings.llm_enabled,
            "embedding_mode": settings.embedding_mode,
            "ocr_enabled": ocr_available(),
        },
        "diagnostics": diagnostics,
    }
    if download:
        return JSONResponse(
            content=payload,
            headers={
                "Content-Disposition": 'attachment; filename="pdfchat-diagnostics.json"',
                "Cache-Control": "no-store",
            },
        )
    return JSONResponse(content=payload, headers={"Cache-Control": "no-store"})
