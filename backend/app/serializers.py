from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings

from app.models import (
    Collection,
    Conversation,
    Document,
    Message,
    MessageCitation,
    SavedNote,
    User,
    UserSession,
)
from app.schemas import Preferences

PROCESSING_STATUSES = ("queued", "parsing", "ocr", "indexing")


def iso(dt: datetime | None) -> str | None:
    """Serialize datetimes as unambiguous UTC ISO-8601 with a Z suffix."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.isoformat(timespec="milliseconds") + "Z"


def merged_preferences(user: User | None) -> dict[str, Any]:
    prefs: dict[str, Any] = Preferences().model_dump()
    if user and isinstance(user.preferences, dict):
        for key, value in user.preferences.items():
            if key in prefs:
                prefs[key] = value
        if user.preferences.get("oauth_provider") in {"google", "firebase"}:
            prefs["oauth_provider"] = user.preferences["oauth_provider"]
    return prefs


def storage_used_bytes(db: Session, user_id: str) -> int:
    total = db.scalar(select(func.coalesce(func.sum(Document.size_bytes), 0)).where(Document.user_id == user_id))
    return int(total or 0)


def user_out(user: User, *, used_bytes: int | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "avatar_url": user.avatar_url,
        "email_verified": user.email_verified,
        "preferences": merged_preferences(user),
        "has_password": bool(user.password_hash),
        "storage_quota_bytes": user.storage_quota_b,
        "role": user.role or "user",
        "status": user.status or "active",
        "plan_tier": user.plan_tier or "free",
        "daily_chat_limit": user.daily_chat_limit,
        "daily_quiz_limit": user.daily_quiz_limit,
        "max_file_mb_override": user.max_file_mb_override,
        "force_password_reset": bool(user.force_password_reset),
        "last_login_at": iso(user.last_login_at),
        "last_active_at": iso(user.last_active_at),
        "created_at": iso(user.created_at),
    }
    if used_bytes is not None:
        data["storage_used_bytes"] = used_bytes
    return data


def admin_user_out(user: User, *, used_bytes: int | None = None) -> dict[str, Any]:
    data = user_out(user, used_bytes=used_bytes)
    quota = user.storage_quota_b or 0
    used = used_bytes if used_bytes is not None else 0
    data.update(
        {
            "suspended_reason": user.suspended_reason,
            "suspended_at": iso(user.suspended_at),
            "deleted_at": iso(user.deleted_at),
            "storage_usage_pct": round((used / quota) * 100, 1) if quota > 0 else 0.0,
        }
    )
    return data


def session_out(session: UserSession, *, current_session_id: str | None = None) -> dict[str, Any]:
    return {
        "id": session.id,
        "device_label": session.device_label or "Unknown device",
        "user_agent": session.user_agent,
        "ip_address": session.ip_address,
        "created_at": iso(session.created_at),
        "last_used_at": iso(session.last_used_at),
        "expires_at": iso(session.expires_at),
        "is_current": session.id == current_session_id,
    }


def collection_out(
    collection: Collection,
    *,
    document_count: int = 0,
    ready_count: int = 0,
    page_count: int = 0,
) -> dict[str, Any]:
    return {
        "id": collection.id,
        "name": collection.name,
        "color": collection.color,
        "icon": collection.icon,
        "parent_id": collection.parent_id,
        "is_smart": bool(collection.is_smart),
        "smart_rules_json": collection.smart_rules_json or {},
        "workspace_id": collection.workspace_id,
        "document_count": int(document_count or 0),
        "ready_count": int(ready_count or 0),
        "page_count": int(page_count or 0),
        "created_at": iso(collection.created_at),
    }


def document_out(
    document: Document,
    *,
    collection_name: str | None = None,
    api_prefix: str | None = None,
) -> dict[str, Any]:
    prefix = api_prefix.rstrip("/") if api_prefix is not None else get_settings().api_prefix.rstrip("/")
    return {
        "id": document.id,
        "title": document.title,
        "original_name": document.original_name,
        "collection_id": document.collection_id,
        "collection_name": collection_name,
        "size_bytes": document.size_bytes,
        "page_count": document.page_count,
        "is_scanned": document.is_scanned,
        "ocr_pages": document.ocr_pages,
        "requires_password": document.requires_password,
        "status": document.status,
        "progress_pct": document.progress_pct,
        "stage_message": document.stage_message,
        "error_message": document.error_message,
        "tags": list(document.tags or []),
        "chunk_count": document.chunk_count,
        "embedding_model": document.embedding_model,
        "version": int(document.version or 1),
        "parent_document_id": document.parent_document_id,
        "is_latest": bool(document.is_latest if document.is_latest is not None else True),
        "summary_text": document.summary_text,
        "insights_json": document.insights_json or {},
        "starter_questions": list(document.starter_questions or []),
        "workspace_id": document.workspace_id,
        "file_url": f"{prefix}/documents/{document.id}/file",
        "created_at": iso(document.created_at),
        "updated_at": iso(document.updated_at),
    }


def citation_out(citation: MessageCitation, *, available_doc_ids: set[str] | None = None) -> dict[str, Any]:
    available = True
    if available_doc_ids is not None and citation.document_id is not None:
        available = citation.document_id in available_doc_ids
    elif citation.document_id is None:
        available = False
    return {
        "id": citation.id,
        "num": citation.citation_num,
        "citation_num": citation.citation_num,
        "chunk_id": citation.chunk_id,
        "document_id": citation.document_id,
        "document_name": citation.document_name,
        "page": citation.page_number,
        "page_number": citation.page_number,
        "section": citation.section_title,
        "snippet": citation.snippet,
        "score": citation.score,
        "bbox_json": citation.bbox_json,
        "source_available": available,
    }


def message_out(
    message: Message,
    *,
    citations: list[MessageCitation] | None = None,
    available_doc_ids: set[str] | None = None,
    saved_note_id: str | None = None,
) -> dict[str, Any]:
    cits = citations if citations is not None else list(message.citations)
    return {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "role": message.role,
        "content": message.content,
        "model_name": message.model_name,
        "prompt_tokens": message.prompt_tokens,
        "output_tokens": message.output_tokens,
        "latency_ms": message.latency_ms,
        "feedback": message.feedback,
        "low_confidence": message.low_confidence,
        "suggested_followups": list(message.suggested_followups or []),
        "grounding": message.grounding_json,
        "created_at": iso(message.created_at),
        "citations": [citation_out(c, available_doc_ids=available_doc_ids) for c in cits],
        "saved_note_id": saved_note_id,
    }


def saved_out(note: SavedNote, *, available_doc_ids: set[str] | None = None) -> dict[str, Any]:
    citations: list[dict[str, Any]] = []
    for raw in note.citations_json or []:
        item = dict(raw)
        doc_id = item.get("document_id")
        item.setdefault("section", item.get("section_title"))
        item.setdefault("page", item.get("page_number"))
        if available_doc_ids is not None:
            item["source_available"] = bool(doc_id and doc_id in available_doc_ids)
        citations.append(item)
    return {
        "id": note.id,
        "message_id": note.message_id,
        "conversation_id": note.conversation_id,
        "title": note.title or "Saved answer",
        "content": note.content,
        "citations": citations,
        "tags": list(note.tags or []),
        "folder": note.folder,
        "created_at": iso(note.created_at),
        "updated_at": iso(note.updated_at),
    }


def conversation_out(
    conversation: Conversation,
    *,
    message_count: int = 0,
    doc_count: int = 0,
    collection_name: str | None = None,
    last_message: str | None = None,
    documents: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": conversation.id,
        "title": conversation.title,
        "scope_mode": conversation.scope_mode,
        "collection_id": conversation.collection_id,
        "collection_name": collection_name,
        "is_pinned": conversation.is_pinned,
        "is_archived": conversation.is_archived,
        "workspace_id": conversation.workspace_id,
        "last_msg_at": iso(conversation.last_msg_at),
        "created_at": iso(conversation.created_at),
        "updated_at": iso(conversation.updated_at),
        "message_count": int(message_count or 0),
        "doc_count": int(doc_count or 0),
        "last_message_preview": last_message,
    }
    if documents is not None:
        data["documents"] = documents
    return data
