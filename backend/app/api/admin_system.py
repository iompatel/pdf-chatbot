from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import (
    enforce_rate_limit,
    ensure_can_manage_user,
    manageable_owner_clause,
    require_admin,
    require_moderator,
)
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import clear_auth_cookies
from app.core.storage import get_storage
from app.models import (
    AuditLog,
    Collection,
    Conversation,
    Document,
    Message,
    QuizAttempt,
    SavedNote,
    User,
    UserSession,
    utcnow,
)
from app.serializers import iso
from app.services.audit import audit_out, record_audit
from app.services.export import sanitize_csv_cell
from app.core.sql_utils import like_pattern

router = APIRouter(prefix="/admin", tags=["admin"])


# --------------------------------------------------------------------------- overview


@router.get("/overview")
def admin_overview(
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    now = utcnow()
    d7 = now - timedelta(days=7)
    d30 = now - timedelta(days=30)

    user_row = db.execute(
        select(
            func.count(User.id),
            func.coalesce(func.sum(case((User.status == "active", 1), else_=0)), 0),
            func.coalesce(func.sum(case((User.status == "suspended", 1), else_=0)), 0),
            func.coalesce(func.sum(case((User.status == "deleted", 1), else_=0)), 0),
            func.coalesce(func.sum(case((User.created_at >= d7, 1), else_=0)), 0),
            func.coalesce(func.sum(case((User.created_at >= d30, 1), else_=0)), 0),
            func.coalesce(func.sum(case((User.status != "deleted", User.storage_quota_b), else_=0)), 0),
        )
    ).one()
    total_users = int(user_row[0] or 0)
    active_users = int(user_row[1] or 0)
    suspended_users = int(user_row[2] or 0)
    deleted_users = int(user_row[3] or 0)
    new_users_7d = int(user_row[4] or 0)
    new_users_30d = int(user_row[5] or 0)
    storage_quota = int(user_row[6] or 0)

    doc_rows = db.execute(
        select(
            Document.status,
            func.count(Document.id),
            func.coalesce(func.sum(case((Document.is_scanned.is_(True), 1), else_=0)), 0),
            func.coalesce(func.sum(Document.ocr_pages), 0),
            func.coalesce(func.sum(Document.page_count), 0),
            func.coalesce(func.sum(Document.chunk_count), 0),
            func.coalesce(func.sum(Document.size_bytes), 0),
        ).group_by(Document.status)
    ).all()
    docs_by_status: dict[str, int] = {}
    scanned_docs = 0
    ocr_pages = 0
    pages_total = 0
    chunks_total = 0
    storage_used = 0
    for st, cnt, scanned, ocr_p, pages, chunks, size_b in doc_rows:
        st_key = str(st)
        docs_by_status[st_key] = int(cnt or 0)
        scanned_docs += int(scanned or 0)
        ocr_pages += int(ocr_p or 0)
        storage_used += int(size_b or 0)
        if st_key == "ready":
            pages_total = int(pages or 0)
            chunks_total = int(chunks or 0)
    documents_total = sum(docs_by_status.values())
    ready_docs = docs_by_status.get("ready", 0)

    counts_row = db.execute(
        select(
            select(func.count(Conversation.id)).scalar_subquery(),
            select(func.count(SavedNote.id)).scalar_subquery(),
            select(func.count(Collection.id)).scalar_subquery(),
            select(func.count(UserSession.id))
            .where(UserSession.revoked_at.is_(None), UserSession.expires_at > now)
            .scalar_subquery(),
        )
    ).one()
    conversations_total = int(counts_row[0] or 0)
    saved_notes_total = int(counts_row[1] or 0)
    collections_total = int(counts_row[2] or 0)
    active_sessions = int(counts_row[3] or 0)

    msg_row = db.execute(
        select(
            func.avg(Message.latency_ms),
            func.coalesce(func.sum(Message.prompt_tokens), 0),
            func.coalesce(func.sum(Message.output_tokens), 0),
            func.coalesce(func.sum(case((Message.feedback == 1, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Message.feedback == -1, 1), else_=0)), 0),
            func.count(Message.id),
        )
    ).one()
    avg_latency = msg_row[0]
    prompt_tokens = int(msg_row[1] or 0)
    output_tokens = int(msg_row[2] or 0)
    thumbs_up = int(msg_row[3] or 0)
    thumbs_down = int(msg_row[4] or 0)
    messages_total = int(msg_row[5] or 0)
    feedback_total = thumbs_up + thumbs_down

    quiz_row = db.execute(
        select(
            func.count(QuizAttempt.id),
            func.coalesce(func.sum(case((QuizAttempt.status == "completed", 1), else_=0)), 0),
            func.coalesce(
                func.avg(case((QuizAttempt.status == "completed", QuizAttempt.percentage), else_=None)),
                0.0,
            ),
        )
    ).one()
    quizzes_total = int(quiz_row[0] or 0)
    quizzes_completed = int(quiz_row[1] or 0)
    avg_quiz_score = round(float(quiz_row[2] or 0.0), 1)

    settings = get_settings()
    try:
        storage_ok, storage_info = get_storage().health()
    except Exception:
        storage_ok, storage_info = False, "error"
    embedding_model = (
        settings.embedding_model
        if settings.provider_embedding_enabled
        else f"local-hash-v1 ({settings.embedding_dim}d)"
    )
    system = {
        "status": "ok" if storage_ok else "degraded",
        "database": "postgresql" if settings.is_postgres else "sqlite",
        "storage": "ok" if storage_ok else ("error" if actor.role != "super_admin" else str(storage_info)),
        "ai_mode": settings.ai_mode,
        "embedding_mode": settings.embedding_mode,
        "llm_model": settings.llm_model if settings.llm_enabled else None,
        "embedding_model": embedding_model,
    }

    return {
        "users": {
            "total": total_users,
            "active": active_users,
            "suspended": suspended_users,
            "deleted": deleted_users,
            "new_7d": new_users_7d,
            "new_30d": new_users_30d,
        },
        "documents": {
            "total": documents_total,
            "ready": ready_docs,
            "by_status": docs_by_status,
            "scanned": scanned_docs,
            "ocr_pages": ocr_pages,
            "pages": pages_total,
            "chunks": chunks_total,
        },
        "storage": {
            "used_bytes": storage_used,
            "quota_bytes": storage_quota,
            "usage_pct": round((storage_used / storage_quota) * 100, 1) if storage_quota > 0 else 0.0,
        },
        "content": {
            "conversations": conversations_total,
            "messages": messages_total,
            "saved_notes": saved_notes_total,
            "collections": collections_total,
        },
        "ai": {
            "avg_latency_ms": round(float(avg_latency), 1) if avg_latency is not None else None,
            "prompt_tokens": prompt_tokens,
            "output_tokens": output_tokens,
            "tokens_total": prompt_tokens + output_tokens,
            "thumbs_up": thumbs_up,
            "thumbs_down": thumbs_down,
            "thumbs_up_ratio": round(thumbs_up / feedback_total, 3) if feedback_total else None,
            "quizzes_total": quizzes_total,
            "quizzes_completed": quizzes_completed,
            "avg_quiz_score": avg_quiz_score,
        },
        "sessions": {"active": active_sessions},
        "system": system,
    }


# --------------------------------------------------------------------------- audit logs


def _audit_filters(
    stmt: Any,
    *,
    actor_user_id: str | None,
    action: str | None,
    target_type: str | None,
    target_id: str | None,
    search: str | None,
    date_from: date | None,
    date_to: date | None,
):
    if actor_user_id:
        stmt = stmt.where(AuditLog.actor_user_id == actor_user_id)
    if action and action not in {"all", ""}:
        stmt = stmt.where(AuditLog.action == action)
    if target_type and target_type not in {"all", ""}:
        stmt = stmt.where(AuditLog.target_type == target_type)
    if target_id:
        stmt = stmt.where(AuditLog.target_id == target_id)
    if search and search.strip():
        needle = like_pattern(search.strip())
        stmt = stmt.where(
            or_(
                AuditLog.action.ilike(needle, escape="\\"),
                AuditLog.actor_email.ilike(needle, escape="\\"),
                AuditLog.target_id.ilike(needle, escape="\\"),
            )
        )
    if date_from is not None:
        stmt = stmt.where(AuditLog.created_at >= datetime.combine(date_from, time.min))
    if date_to is not None:
        end = datetime.combine(date_to, time.min) + timedelta(days=1)
        stmt = stmt.where(AuditLog.created_at < end)
    return stmt


def _audit_visibility_clause(actor: User):
    if (actor.role or "user") == "super_admin":
        return None
    super_admin_ids = select(User.id).where(User.role == "super_admin")
    return or_(
        AuditLog.actor_user_id.is_(None),
        AuditLog.actor_user_id.not_in(super_admin_ids),
    )


@router.get("/audit-logs")
def list_audit_logs(
    actor_user_id: str | None = Query(default=None),
    action: str | None = Query(default=None, max_length=100),
    target_type: str | None = Query(default=None, max_length=64),
    target_id: str | None = Query(default=None, max_length=64),
    search: str | None = Query(default=None, max_length=200),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    base = _audit_filters(
        select(AuditLog),
        actor_user_id=actor_user_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        search=search,
        date_from=date_from,
        date_to=date_to,
    )
    visibility = _audit_visibility_clause(actor)
    if visibility is not None:
        base = base.where(visibility)
    total = int(db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    rows = db.scalars(
        base.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit).offset(offset)
    ).all()
    return {
        "items": [audit_out(entry) for entry in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/audit-logs/export")
def export_audit_logs(
    request: Request,
    format: Literal["csv", "json"] = Query(default="csv"),
    actor_user_id: str | None = Query(default=None),
    action: str | None = Query(default=None, max_length=100),
    target_type: str | None = Query(default=None, max_length=64),
    target_id: str | None = Query(default=None, max_length=64),
    search: str | None = Query(default=None, max_length=200),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> Response:
    enforce_rate_limit(request, "admin:audit:export", 20, 3600, suffix=actor.id)
    stmt = _audit_filters(
        select(AuditLog),
        actor_user_id=actor_user_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        search=search,
        date_from=date_from,
        date_to=date_to,
    )
    visibility = _audit_visibility_clause(actor)
    if visibility is not None:
        stmt = stmt.where(visibility)
    rows = db.scalars(stmt.order_by(AuditLog.created_at.desc()).limit(10000)).all()
    items = [audit_out(entry) for entry in rows]
    if format == "json":
        return JSONResponse(
            content={"exported_at": iso(utcnow()), "items": items},
            headers={
                "Content-Disposition": 'attachment; filename="pdfchat-audit-logs.json"',
                "Cache-Control": "no-store",
            },
        )
    buffer = io.StringIO()
    fieldnames = [
        "id",
        "created_at",
        "actor_user_id",
        "actor_email",
        "action",
        "target_type",
        "target_id",
        "ip_address",
        "user_agent",
        "before_json",
        "after_json",
    ]
    writer = csv.DictWriter(buffer, fieldnames=fieldnames)
    writer.writeheader()
    for item in items:
        writer.writerow(
            {
                key: sanitize_csv_cell(
                    json.dumps(item.get(key), ensure_ascii=False)
                    if key in {"before_json", "after_json"} and item.get(key) is not None
                    else ("" if item.get(key) is None else item.get(key))
                )
                for key in fieldnames
            }
        )
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="pdfchat-audit-logs.csv"',
            "Cache-Control": "no-store",
        },
    )


# --------------------------------------------------------------------------- sessions


@router.get("/sessions")
def list_admin_sessions(
    search: str | None = Query(default=None, max_length=200),
    user_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    now = utcnow()
    filters = [UserSession.revoked_at.is_(None), UserSession.expires_at > now]
    visibility = manageable_owner_clause(actor, UserSession.user_id)
    if visibility is not None:
        filters.append(visibility)
    if user_id:
        filters.append(UserSession.user_id == user_id)
    has_search = bool(search and search.strip())
    if has_search:
        needle = like_pattern(search.strip())
        filters.append(
            or_(
                User.email.ilike(needle, escape="\\"),
                User.full_name.ilike(needle, escape="\\"),
                UserSession.ip_address.ilike(needle, escape="\\"),
                UserSession.device_label.ilike(needle, escape="\\"),
            )
        )
    count_stmt = select(func.count(UserSession.id)).join(User, User.id == UserSession.user_id).where(*filters)
    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(
        select(
            UserSession.id,
            UserSession.user_id,
            UserSession.device_label,
            UserSession.user_agent,
            UserSession.ip_address,
            UserSession.created_at,
            UserSession.last_used_at,
            UserSession.expires_at,
            User.email,
            User.full_name,
            User.role,
        )
        .join(User, User.id == UserSession.user_id)
        .where(*filters)
        .order_by(UserSession.last_used_at.desc(), UserSession.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        {
            "id": sid,
            "user_id": uid,
            "user_email": email,
            "user_full_name": full_name,
            "user_role": role,
            "device_label": dlabel or "Unknown device",
            "user_agent": ua,
            "ip_address": ip,
            "created_at": iso(created_at),
            "last_used_at": iso(last_used_at),
            "expires_at": iso(expires_at),
        }
        for sid, uid, dlabel, ua, ip, created_at, last_used_at, expires_at, email, full_name, role in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.delete("/sessions/{session_id}")
def revoke_admin_session(
    session_id: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    session = db.get(UserSession, session_id)
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    owner = db.get(User, session.user_id)
    if owner is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session owner not found.")
    ensure_can_manage_user(actor, owner)
    now = utcnow()
    revoked = False
    if session.revoked_at is None:
        session.revoked_at = now
        revoked = True
    record_audit(
        db,
        actor=actor,
        action="session.revoke",
        target_type="session",
        target_id=session.id,
        after={
            "user_id": session.user_id,
            "revoked": revoked,
            "revoked_at": session.revoked_at,
        },
        request=request,
    )
    db.commit()
    signed_out = session_id == getattr(request.state, "session_id", None)
    if signed_out:
        clear_auth_cookies(response)
    return {"ok": True, "revoked": revoked, "signed_out": signed_out}
