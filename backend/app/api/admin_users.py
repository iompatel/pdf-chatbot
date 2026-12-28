from __future__ import annotations

import csv
import io
import logging
import secrets
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import case, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    SESSION_EXPIRED_DETAIL,
    client_ip,
    confirm_admin_credentials,
    device_label,
    enforce_last_super_admin,
    enforce_not_self_lockout,
    enforce_rate_limit,
    ensure_can_manage_user,
    ensure_super_admin_for_role_change,
    get_current_user,
    has_enabled_mfa,
    is_mfa_enforced_for,
    manageable_owner_clause,
    require_admin,
    require_moderator,
    require_super_admin,
)
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import (
    create_access_token,
    generate_token,
    hash_password,
    hash_token,
    set_auth_cookies,
)
from app.core.storage import get_storage
from app.models import (
    ADMIN_ROLES,
    ApiKey,
    AuditLog,
    Collection,
    Conversation,
    Document,
    Message,
    PasswordResetToken,
    QuizAttempt,
    SavedNote,
    User,
    UserSession,
    utcnow,
)
from app.schemas import (
    AdminBulkActionRequest,
    AdminDeleteUserRequest,
    AdminResetPasswordRequest,
    AdminSuspendRequest,
    AdminUserCreate,
    AdminUserUpdate,
    Preferences,
)
from app.serializers import admin_user_out, iso, storage_used_bytes, user_out
from app.services.audit import audit_out, record_audit
from app.services.email import send_password_reset_email
from app.services.export import sanitize_csv_cell
from app.services.limits import get_plan
from app.services.runtime_config import get_setting
from app.core.sql_utils import like_pattern

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["admin"])

_RESET_TOKEN_TTL_MINUTES = 30
_IMPERSONATION_MINUTES = 15


# --------------------------------------------------------------------------- helpers


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _temp_password() -> str:
    return secrets.token_urlsafe(9) + "A1"


def _user_snapshot(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "status": user.status,
        "plan_tier": user.plan_tier,
        "storage_quota_bytes": user.storage_quota_b,
        "daily_chat_limit": user.daily_chat_limit,
        "daily_quiz_limit": user.daily_quiz_limit,
        "max_file_mb_override": user.max_file_mb_override,
        "email_verified": user.email_verified,
        "force_password_reset": user.force_password_reset,
        "suspended_reason": user.suspended_reason,
        "suspended_at": user.suspended_at,
        "deleted_at": user.deleted_at,
    }


def _revoke_user_sessions(
    db: Session,
    user_id: str,
    now: datetime,
    *,
    session_id: str | None = None,
    exclude_session_id: str | None = None,
) -> int:
    stmt = update(UserSession).where(
        UserSession.user_id == user_id,
        UserSession.revoked_at.is_(None),
    )
    if session_id is not None:
        stmt = stmt.where(UserSession.id == session_id)
    if exclude_session_id is not None:
        stmt = stmt.where(UserSession.id != exclude_session_id)
    result = db.execute(stmt.values(revoked_at=now))
    return int(result.rowcount or 0)


def _revoke_user_api_keys(db: Session, user_id: str, now: datetime) -> int:
    result = db.execute(
        update(ApiKey)
        .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    return int(result.rowcount or 0)


def _usage_subquery():
    return (
        select(
            Document.user_id.label("uid"),
            func.coalesce(func.sum(Document.size_bytes), 0).label("used_bytes"),
            func.count(Document.id).label("docs_count"),
        )
        .group_by(Document.user_id)
        .subquery()
    )


def _users_stmt(
    *,
    search: str | None = None,
    role: str | None = None,
    status_value: str | None = None,
    plan_tier: str | None = None,
    email_verified: bool | None = None,
    created_from: date | None = None,
    created_to: date | None = None,
    storage_min_pct: float | None = None,
    storage_max_pct: float | None = None,
):
    usage = _usage_subquery()
    used_expr = func.coalesce(usage.c.used_bytes, 0)
    docs_expr = func.coalesce(usage.c.docs_count, 0)
    stmt = select(
        User,
        used_expr.label("used_bytes"),
        docs_expr.label("documents_count"),
    ).outerjoin(usage, usage.c.uid == User.id)

    if search and search.strip():
        needle = like_pattern(search.strip())
        stmt = stmt.where(
            or_(
                User.full_name.ilike(needle, escape="\\"),
                User.email.ilike(needle, escape="\\"),
                User.id.ilike(needle, escape="\\"),
            )
        )
    if role and role not in {"all", ""}:
        stmt = stmt.where(User.role == role)
    if status_value and status_value not in {"all", ""}:
        stmt = stmt.where(User.status == status_value)
    if plan_tier and plan_tier not in {"all", ""}:
        stmt = stmt.where(User.plan_tier == plan_tier)
    if email_verified is not None:
        stmt = stmt.where(User.email_verified.is_(email_verified))
    if created_from is not None:
        stmt = stmt.where(User.created_at >= datetime.combine(created_from, time.min))
    if created_to is not None:
        end = datetime.combine(created_to, time.min) + timedelta(days=1)
        stmt = stmt.where(User.created_at < end)
    if storage_min_pct is not None or storage_max_pct is not None:
        pct_expr = case(
            (User.storage_quota_b > 0, used_expr * 100.0 / User.storage_quota_b),
            else_=0.0,
        )
        if storage_min_pct is not None:
            stmt = stmt.where(pct_expr >= storage_min_pct)
        if storage_max_pct is not None:
            stmt = stmt.where(pct_expr <= storage_max_pct)
    return stmt, used_expr


def _order_for_users(sort: str, used_expr):
    if sort == "created_asc":
        return (User.created_at.asc(), User.id.asc())
    if sort == "name":
        return (func.lower(User.full_name).asc(), User.id.asc())
    if sort == "email":
        return (func.lower(User.email).asc(), User.id.asc())
    if sort == "last_login":
        return (User.last_login_at.is_(None).asc(), User.last_login_at.desc(), User.id.asc())
    if sort == "storage":
        return (used_expr.desc(), User.id.asc())
    return (User.created_at.desc(), User.id.desc())


def _get_user_or_404(db: Session, user_id: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    return user


def _user_row(user: User, used_bytes: Any, documents_count: Any) -> dict[str, Any]:
    row = admin_user_out(user, used_bytes=int(used_bytes or 0))
    row["documents_count"] = int(documents_count or 0)
    return row


# --------------------------------------------------------------------------- list / export


@router.get("/users")
def list_admin_users(
    search: str | None = Query(default=None, max_length=200),
    role: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    plan_tier: str | None = Query(default=None),
    email_verified: bool | None = Query(default=None),
    created_from: date | None = Query(default=None),
    created_to: date | None = Query(default=None),
    storage_min_pct: float | None = Query(default=None, ge=0, le=100),
    storage_max_pct: float | None = Query(default=None, ge=0, le=100),
    sort: str = Query(
        default="created_desc",
        pattern="^(created_desc|created_asc|name|email|last_login|storage)$",
    ),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    needs_usage_join = (
        storage_min_pct is not None or storage_max_pct is not None or sort == "storage"
    )
    visibility = manageable_owner_clause(actor, User.id)
    if needs_usage_join:
        stmt, used_expr = _users_stmt(
            search=search,
            role=role,
            status_value=status_filter,
            plan_tier=plan_tier,
            email_verified=email_verified,
            created_from=created_from,
            created_to=created_to,
            storage_min_pct=storage_min_pct,
            storage_max_pct=storage_max_pct,
        )
        if visibility is not None:
            stmt = stmt.where(visibility)
        total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        rows = db.execute(
            stmt.order_by(*_order_for_users(sort, used_expr)).limit(limit).offset(offset)
        ).all()
        items = [_user_row(user, used, docs) for user, used, docs in rows]
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    filters = []
    if search and search.strip():
        needle = like_pattern(search.strip())
        filters.append(
            or_(
                User.full_name.ilike(needle, escape="\\"),
                User.email.ilike(needle, escape="\\"),
                User.id.ilike(needle, escape="\\"),
            )
        )
    if role and role not in {"all", ""}:
        filters.append(User.role == role)
    if status_filter and status_filter not in {"all", ""}:
        filters.append(User.status == status_filter)
    if plan_tier and plan_tier not in {"all", ""}:
        filters.append(User.plan_tier == plan_tier)
    if email_verified is not None:
        filters.append(User.email_verified.is_(email_verified))
    if created_from is not None:
        filters.append(User.created_at >= datetime.combine(created_from, time.min))
    if created_to is not None:
        end = datetime.combine(created_to, time.min) + timedelta(days=1)
        filters.append(User.created_at < end)
    if visibility is not None:
        filters.append(visibility)

    total = int(db.scalar(select(func.count(User.id)).where(*filters)) or 0)
    users = list(
        db.scalars(
            select(User)
            .where(*filters)
            .order_by(*_order_for_users(sort, None))
            .limit(limit)
            .offset(offset)
        ).all()
    )
    usage_by_user: dict[str, tuple[int, int]] = {}
    if users:
        page_ids = [u.id for u in users]
        usage_rows = db.execute(
            select(
                Document.user_id,
                func.coalesce(func.sum(Document.size_bytes), 0),
                func.count(Document.id),
            )
            .where(Document.user_id.in_(page_ids))
            .group_by(Document.user_id)
        ).all()
        usage_by_user = {uid: (int(used or 0), int(cnt or 0)) for uid, used, cnt in usage_rows}
    items = [
        _user_row(user, *usage_by_user.get(user.id, (0, 0)))
        for user in users
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/users/export")
def export_admin_users(
    request: Request,
    format: Literal["csv", "json"] = Query(default="csv"),
    search: str | None = Query(default=None, max_length=200),
    role: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    plan_tier: str | None = Query(default=None),
    email_verified: bool | None = Query(default=None),
    created_from: date | None = Query(default=None),
    created_to: date | None = Query(default=None),
    storage_min_pct: float | None = Query(default=None, ge=0, le=100),
    storage_max_pct: float | None = Query(default=None, ge=0, le=100),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> Response:
    enforce_rate_limit(request, "admin:users:export", 20, 3600, suffix=actor.id)
    stmt, used_expr = _users_stmt(
        search=search,
        role=role,
        status_value=status_filter,
        plan_tier=plan_tier,
        email_verified=email_verified,
        created_from=created_from,
        created_to=created_to,
        storage_min_pct=storage_min_pct,
        storage_max_pct=storage_max_pct,
    )
    visibility = manageable_owner_clause(actor, User.id)
    if visibility is not None:
        stmt = stmt.where(visibility)
    rows = db.execute(stmt.order_by(*_order_for_users("created_desc", used_expr)).limit(10000)).all()
    items: list[dict[str, Any]] = []
    for user, used, docs in rows:
        items.append(
            {
                "id": user.id,
                "email": user.email,
                "full_name": user.full_name,
                "role": user.role,
                "status": user.status,
                "plan_tier": user.plan_tier,
                "email_verified": user.email_verified,
                "storage_quota_bytes": user.storage_quota_b,
                "storage_used_bytes": int(used or 0),
                "documents_count": int(docs or 0),
                "force_password_reset": user.force_password_reset,
                "suspended_reason": user.suspended_reason,
                "created_at": iso(user.created_at),
                "last_login_at": iso(user.last_login_at),
                "last_active_at": iso(user.last_active_at),
            }
        )
    if format == "json":
        return JSONResponse(
            content={"exported_at": iso(utcnow()), "items": items},
            headers={
                "Content-Disposition": 'attachment; filename="pdfchat-users.json"',
                "Cache-Control": "no-store",
            },
        )
    buffer = io.StringIO()
    fieldnames = list(items[0].keys()) if items else [
        "id",
        "email",
        "full_name",
        "role",
        "status",
        "plan_tier",
        "email_verified",
        "storage_quota_bytes",
        "storage_used_bytes",
        "documents_count",
        "force_password_reset",
        "suspended_reason",
        "created_at",
        "last_login_at",
        "last_active_at",
    ]
    writer = csv.DictWriter(buffer, fieldnames=fieldnames)
    writer.writeheader()
    for item in items:
        writer.writerow(
            {
                key: sanitize_csv_cell("" if item.get(key) is None else item.get(key))
                for key in fieldnames
            }
        )
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="pdfchat-users.csv"',
            "Cache-Control": "no-store",
        },
    )


# --------------------------------------------------------------------------- create / detail


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_admin_user(
    payload: AdminUserCreate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    ensure_super_admin_for_role_change(actor, new_role=payload.role)
    enforce_rate_limit(request, "admin:users:create", 60, 3600, suffix=actor.id)
    settings = get_settings()
    email = _normalize_email(payload.email)
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )
    temp_password: str | None = None
    password = payload.password
    force_reset = payload.force_password_reset
    if password is None:
        temp_password = _temp_password()
        password = temp_password
        force_reset = True
    now = utcnow()
    user = User(
        email=email,
        password_hash=hash_password(password),
        full_name=payload.full_name,
        email_verified=payload.email_verified,
        preferences=Preferences().model_dump(),
        storage_quota_b=(
            payload.storage_quota_bytes
            if payload.storage_quota_bytes is not None
            else settings.default_storage_quota_bytes
        ),
        storage_quota_custom=payload.storage_quota_bytes is not None,
        role=payload.role,
        status="active",
        plan_tier=payload.plan_tier,
        daily_chat_limit=payload.daily_chat_limit,
        daily_quiz_limit=payload.daily_quiz_limit,
        max_file_mb_override=payload.max_file_mb_override,
        force_password_reset=force_reset,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )
    record_audit(
        db,
        actor=actor,
        action="user.create",
        target_type="user",
        target_id=user.id,
        after={
            **_user_snapshot(user),
            "temporary_login_issued": temp_password is not None,
        },
        request=request,
    )
    db.commit()
    db.refresh(user)
    return {
        "user": admin_user_out(user, used_bytes=0) | {"documents_count": 0},
        "temporary_password": temp_password,
    }


@router.get("/users/{user_id}")
def get_admin_user(
    user_id: str,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    user = _get_user_or_404(db, user_id)
    ensure_can_manage_user(actor, user)
    now = utcnow()
    doc_row = db.execute(
        select(
            func.count(Document.id),
            func.coalesce(func.sum(Document.page_count), 0),
            func.coalesce(func.sum(Document.chunk_count), 0),
            func.coalesce(func.sum(Document.size_bytes), 0),
        ).where(Document.user_id == user_id)
    ).one()
    documents_count = int(doc_row[0] or 0)
    pages_count = int(doc_row[1] or 0)
    chunks_count = int(doc_row[2] or 0)
    used_bytes = int(doc_row[3] or 0)

    counts_row = db.execute(
        select(
            select(func.count(Collection.id)).where(Collection.user_id == user_id).scalar_subquery(),
            select(func.count(Conversation.id)).where(Conversation.user_id == user_id).scalar_subquery(),
            select(func.count(Message.id)).where(Message.user_id == user_id).scalar_subquery(),
            select(func.count(SavedNote.id)).where(SavedNote.user_id == user_id).scalar_subquery(),
            select(func.count(UserSession.id))
            .where(
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
            .scalar_subquery(),
        )
    ).one()
    collections_count = int(counts_row[0] or 0)
    conversations_count = int(counts_row[1] or 0)
    messages_count = int(counts_row[2] or 0)
    saved_notes_count = int(counts_row[3] or 0)
    active_sessions = int(counts_row[4] or 0)

    quiz_row = db.execute(
        select(
            func.count(QuizAttempt.id),
            func.coalesce(func.sum(case((QuizAttempt.status == "completed", 1), else_=0)), 0),
            func.coalesce(
                func.avg(case((QuizAttempt.status == "completed", QuizAttempt.percentage), else_=None)),
                0.0,
            ),
        ).where(QuizAttempt.user_id == user_id)
    ).one()
    quizzes_total = int(quiz_row[0] or 0)
    quizzes_completed = int(quiz_row[1] or 0)
    avg_quiz_score = round(float(quiz_row[2] or 0.0), 1)
    recent_logs = db.scalars(
        select(AuditLog)
        .where(
            or_(
                (AuditLog.target_type == "user") & (AuditLog.target_id == user_id),
                AuditLog.actor_user_id == user_id,
            )
        )
        .order_by(AuditLog.created_at.desc())
        .limit(10)
    ).all()
    quota = user.storage_quota_b or 0
    profile = admin_user_out(user, used_bytes=used_bytes) | {"documents_count": documents_count}
    return {
        "user": profile,
        "usage": {
            "documents": documents_count,
            "pages": pages_count,
            "chunks": chunks_count,
            "storage_used_bytes": used_bytes,
            "storage_quota_bytes": quota,
            "storage_usage_pct": round((used_bytes / quota) * 100, 1) if quota > 0 else 0.0,
            "collections": collections_count,
            "conversations": conversations_count,
            "messages": messages_count,
            "saved_notes": saved_notes_count,
            "quizzes_total": quizzes_total,
            "quizzes_completed": quizzes_completed,
            "avg_quiz_score": avg_quiz_score,
            "active_sessions": active_sessions,
        },
        "recent_audit_logs": [audit_out(entry) for entry in recent_logs],
    }


# --------------------------------------------------------------------------- update


@router.patch("/users/{user_id}")
def update_admin_user(
    user_id: str,
    payload: AdminUserUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    target = _get_user_or_404(db, user_id)
    ensure_can_manage_user(actor, target)
    fields = payload.model_fields_set
    before = _user_snapshot(target)
    now = utcnow()
    email_changed = False
    role_changed = False
    mfa_enrollment_required = False

    if "full_name" in fields and payload.full_name is not None:
        target.full_name = payload.full_name
    if "email" in fields and payload.email is not None:
        email = _normalize_email(payload.email)
        if email != target.email:
            collision = db.scalar(
                select(User.id).where(User.email == email, User.id != target.id)
            )
            if collision is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An account with this email already exists.",
                )
            target.email = email
            email_changed = True
            if "email_verified" not in fields:
                target.email_verified = False
    if "role" in fields and payload.role is not None and payload.role != target.role:
        ensure_super_admin_for_role_change(actor, old_role=target.role, new_role=payload.role)
        if actor.id == target.id:
            enforce_not_self_lockout(actor, target.id, action="demote")
        enforce_last_super_admin(db, target, new_role=payload.role)
        target.role = payload.role
        role_changed = True
        mfa_enrollment_required = is_mfa_enforced_for(db, target) and not has_enabled_mfa(db, target.id)
    if "plan_tier" in fields and payload.plan_tier is not None:
        target.plan_tier = payload.plan_tier
        if "storage_quota_bytes" not in fields and not target.storage_quota_custom:
            target.storage_quota_b = int(get_plan(db, payload.plan_tier)["storage_quota_bytes"])
    if "storage_quota_bytes" in fields and payload.storage_quota_bytes is not None:
        target.storage_quota_b = payload.storage_quota_bytes
        target.storage_quota_custom = True
    if "daily_chat_limit" in fields:
        target.daily_chat_limit = payload.daily_chat_limit
    if "daily_quiz_limit" in fields:
        target.daily_quiz_limit = payload.daily_quiz_limit
    if "max_file_mb_override" in fields:
        target.max_file_mb_override = payload.max_file_mb_override
    if "email_verified" in fields and payload.email_verified is not None:
        target.email_verified = payload.email_verified
    if "force_password_reset" in fields and payload.force_password_reset is not None:
        target.force_password_reset = payload.force_password_reset

    target.updated_at = now
    if target.suspended_reason is not None and target.status == "active":
        target.suspended_reason = None
        target.suspended_at = None

    sessions_revoked = 0
    api_keys_revoked = 0
    if email_changed or role_changed:
        exclude_sid = getattr(request.state, "session_id", None) if actor.id == target.id else None
        sessions_revoked = _revoke_user_sessions(db, target.id, now, exclude_session_id=exclude_sid)
        api_keys_revoked = _revoke_user_api_keys(db, target.id, now)

    after = _user_snapshot(target)
    if sessions_revoked or api_keys_revoked:
        after["sessions_revoked"] = sessions_revoked
        after["api_keys_revoked"] = api_keys_revoked
    if mfa_enrollment_required:
        after["mfa_enrollment_required"] = True
    record_audit(
        db,
        actor=actor,
        action="user.update",
        target_type="user",
        target_id=target.id,
        before=before,
        after=after,
        request=request,
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )
    db.refresh(target)
    used = storage_used_bytes(db, target.id)
    docs_count = int(
        db.scalar(select(func.count(Document.id)).where(Document.user_id == target.id)) or 0
    )
    return {"user": admin_user_out(target, used_bytes=used) | {"documents_count": docs_count}}


# --------------------------------------------------------------------------- lifecycle actions


@router.post("/users/{user_id}/suspend")
def suspend_user(
    user_id: str,
    payload: AdminSuspendRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    target = _get_user_or_404(db, user_id)
    ensure_can_manage_user(actor, target)
    enforce_not_self_lockout(actor, target.id, action="suspend")
    if target.status == "deleted":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Deleted accounts can't be suspended.",
        )
    enforce_last_super_admin(db, target, new_status="suspended")
    now = utcnow()
    before = _user_snapshot(target)
    target.status = "suspended"
    target.suspended_reason = payload.reason
    target.suspended_at = now
    target.updated_at = now
    revoked = _revoke_user_sessions(db, target.id, now)
    api_keys_revoked = _revoke_user_api_keys(db, target.id, now)
    record_audit(
        db,
        actor=actor,
        action="user.suspend",
        target_type="user",
        target_id=target.id,
        before=before,
        after={**_user_snapshot(target), "sessions_revoked": revoked, "api_keys_revoked": api_keys_revoked},
        request=request,
    )
    db.commit()
    db.refresh(target)
    return {
        "user": admin_user_out(target, used_bytes=storage_used_bytes(db, target.id)),
        "sessions_revoked": revoked,
        "api_keys_revoked": api_keys_revoked,
    }


@router.post("/users/{user_id}/activate")
def activate_user(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    target = _get_user_or_404(db, user_id)
    ensure_can_manage_user(actor, target)
    if target.status == "deleted":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Deleted accounts can't be reactivated.",
        )
    before = _user_snapshot(target)
    if target.status != "active":
        target.status = "active"
        target.suspended_reason = None
        target.suspended_at = None
        target.updated_at = utcnow()
        record_audit(
            db,
            actor=actor,
            action="user.activate",
            target_type="user",
            target_id=target.id,
            before=before,
            after=_user_snapshot(target),
            request=request,
        )
        db.commit()
        db.refresh(target)
    return {"user": admin_user_out(target, used_bytes=storage_used_bytes(db, target.id))}


@router.post("/users/{user_id}/reset-password")
def admin_reset_password(
    user_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    payload: AdminResetPasswordRequest | None = None,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    enforce_rate_limit(request, "admin:users:reset", 60, 3600, suffix=actor.id)
    target = _get_user_or_404(db, user_id)
    ensure_can_manage_user(actor, target)
    if target.status == "deleted":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Deleted accounts can't have their password reset.",
        )
    settings = get_settings()
    smtp_configured = bool(get_setting(db, "smtp_host", settings.smtp_host))
    if not smtp_configured and settings.is_production:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Email delivery (SMTP) is not configured; cannot issue password reset links in production.",
        )
    now = utcnow()
    force_reset = bool(payload.force_reset) if payload is not None else False
    db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == target.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    raw_token = generate_token(32)
    db.add(
        PasswordResetToken(
            user_id=target.id,
            token_hash=hash_token(raw_token),
            expires_at=now + timedelta(minutes=_RESET_TOKEN_TTL_MINUTES),
        )
    )
    revoked = 0
    api_keys_revoked = 0
    if force_reset:
        target.force_password_reset = True
        target.updated_at = now
        revoked = _revoke_user_sessions(db, target.id, now)
        api_keys_revoked = _revoke_user_api_keys(db, target.id, now)
    record_audit(
        db,
        actor=actor,
        action="user.reset_password",
        target_type="user",
        target_id=target.id,
        after={
            "force_reset": force_reset,
            "sessions_revoked": revoked,
            "api_keys_revoked": api_keys_revoked,
            "email_sent": smtp_configured,
            "expires_in_minutes": _RESET_TOKEN_TTL_MINUTES,
        },
        request=request,
    )
    db.commit()
    reset_url = f"{settings.frontend_url}/reset-password?token={quote(raw_token)}"
    if smtp_configured:
        background_tasks.add_task(send_password_reset_email, target.email, reset_url)
        return {
            "message": f"Password reset email sent to {target.email}.",
            "email_sent": True,
            "expires_in_minutes": _RESET_TOKEN_TTL_MINUTES,
            "force_reset": force_reset,
            "sessions_revoked": revoked,
            "api_keys_revoked": api_keys_revoked,
        }
    # Development/test local-first mode only (never reached in production).
    return {
        "reset_token": raw_token,
        "reset_url": reset_url,
        "email_sent": False,
        "expires_in_minutes": _RESET_TOKEN_TTL_MINUTES,
        "force_reset": force_reset,
        "sessions_revoked": revoked,
        "api_keys_revoked": api_keys_revoked,
    }


@router.post("/users/{user_id}/revoke-sessions")
def admin_revoke_sessions(
    user_id: str,
    request: Request,
    session_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    target = _get_user_or_404(db, user_id)
    ensure_can_manage_user(actor, target)
    now = utcnow()
    if session_id:
        session = db.get(UserSession, session_id)
        if session is None or session.user_id != target.id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
        revoked = 1 if _revoke_user_sessions(db, target.id, now, session_id=session.id) else 0
    else:
        revoked = _revoke_user_sessions(db, target.id, now)
    record_audit(
        db,
        actor=actor,
        action="user.revoke_sessions",
        target_type="user",
        target_id=target.id,
        after={"session_id": session_id, "revoked": revoked},
        request=request,
    )
    db.commit()
    return {"ok": True, "revoked": revoked}


# --------------------------------------------------------------------------- impersonation


@router.post("/users/{user_id}/impersonate")
def impersonate_user(
    user_id: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    actor: User = Depends(require_super_admin),
) -> dict[str, Any]:
    if not get_settings().admin_impersonation_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User impersonation is disabled when the Admin Console runs on an isolated origin.",
        )
    enforce_rate_limit(request, "admin:users:impersonate", 20, 3600, suffix=actor.id)
    target = _get_user_or_404(db, user_id)
    if actor.id == target.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You can't impersonate your own account.",
        )
    if target.role in ADMIN_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin accounts can't be impersonated.",
        )
    if (target.status or "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only active accounts can be impersonated.",
        )
    settings = get_settings()
    now = utcnow()
    expires_at = now + timedelta(minutes=_IMPERSONATION_MINUTES)
    raw_refresh = generate_token(48)
    session = UserSession(
        user_id=target.id,
        refresh_token_hash=hash_token(raw_refresh),
        device_label=f"Impersonation by {actor.email}"[:160],
        user_agent=request.headers.get("user-agent", ""),
        ip_address=client_ip(request),
        expires_at=expires_at,
        impersonator_id=actor.id,
        last_used_at=now,
        created_at=now,
    )
    db.add(session)
    db.flush()
    access_token = create_access_token(
        target.id,
        session.id,
        settings,
        impersonator_id=actor.id,
        expires_minutes=_IMPERSONATION_MINUTES,
    )
    record_audit(
        db,
        actor=actor,
        action="user.impersonate.start",
        target_type="user",
        target_id=target.id,
        after={
            "impersonated_email": target.email,
            "session_id": session.id,
            "expires_at": expires_at,
        },
        request=request,
    )
    db.commit()
    csrf = set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=raw_refresh,
        refresh_expires_at=expires_at,
        settings=settings,
    )
    return {
        "impersonating": admin_user_out(target, used_bytes=storage_used_bytes(db, target.id)),
        "expires_at": iso(expires_at),
        "csrf_token": csrf,
    }


@router.post("/impersonation/stop")
def stop_impersonation(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    impersonator_id = getattr(request.state, "impersonator_id", None)
    current_sid = getattr(request.state, "session_id", None)
    if not impersonator_id or not current_sid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You aren't impersonating anyone.",
        )
    current_session = db.get(UserSession, current_sid)
    if (
        current_session is None
        or current_session.user_id != user.id
        or current_session.impersonator_id != impersonator_id
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not an active impersonation session.")
    actor = db.get(User, impersonator_id)
    if actor is None or (actor.status or "active") != "active" or actor.role != "super_admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=SESSION_EXPIRED_DETAIL)
    settings = get_settings()
    now = utcnow()
    # Atomic conditional revoke ensures concurrent /stop calls cannot mint multiple super_admin sessions.
    revoked = db.execute(
        update(UserSession)
        .where(
            UserSession.id == current_sid,
            UserSession.user_id == user.id,
            UserSession.impersonator_id == impersonator_id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
        .values(revoked_at=now, last_used_at=now)
    )
    if revoked.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SESSION_EXPIRED_DETAIL)
    raw_refresh = generate_token(48)
    expires_at = now + timedelta(days=settings.refresh_token_expire_days)
    ua = request.headers.get("user-agent", "")
    new_session = UserSession(
        user_id=actor.id,
        refresh_token_hash=hash_token(raw_refresh),
        device_label=device_label(ua),
        user_agent=ua,
        ip_address=client_ip(request),
        expires_at=expires_at,
        last_used_at=now,
        created_at=now,
    )
    db.add(new_session)
    db.flush()
    access_token = create_access_token(actor.id, new_session.id, settings)
    record_audit(
        db,
        actor=actor,
        action="user.impersonate.stop",
        target_type="user",
        target_id=user.id,
        after={"stopped_session_id": current_sid},
        request=request,
    )
    db.commit()
    csrf = set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=raw_refresh,
        refresh_expires_at=expires_at,
        settings=settings,
    )
    db.refresh(actor)
    return {
        "stopped": True,
        "user": user_out(actor, used_bytes=storage_used_bytes(db, actor.id)),
        "csrf_token": csrf,
    }


# --------------------------------------------------------------------------- delete / bulk


@router.delete("/users/{user_id}")
def delete_admin_user(
    user_id: str,
    payload: AdminDeleteUserRequest,
    request: Request,
    mode: Literal["soft", "hard"] = Query(default="soft"),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    enforce_rate_limit(request, "admin:users:delete", 30, 3600, suffix=actor.id)
    target = _get_user_or_404(db, user_id)
    ensure_can_manage_user(actor, target)
    enforce_not_self_lockout(actor, target.id, action="delete")
    enforce_last_super_admin(db, target, new_status="deleted")
    confirm_admin_credentials(actor, payload.password)
    now = utcnow()
    before = _user_snapshot(target)

    if mode == "soft":
        target.status = "deleted"
        target.deleted_at = now
        target.updated_at = now
        revoked = _revoke_user_sessions(db, target.id, now)
        api_keys_revoked = _revoke_user_api_keys(db, target.id, now)
        record_audit(
            db,
            actor=actor,
            action="user.delete",
            target_type="user",
            target_id=target.id,
            before=before,
            after={
                **_user_snapshot(target),
                "mode": "soft",
                "sessions_revoked": revoked,
                "api_keys_revoked": api_keys_revoked,
            },
            request=request,
        )
        db.commit()
        return {"ok": True, "mode": "soft", "sessions_revoked": revoked, "api_keys_revoked": api_keys_revoked}

    storage_keys = list(
        db.scalars(select(Document.storage_key).where(Document.user_id == target.id)).all()
    )
    target_email = target.email
    record_audit(
        db,
        actor=actor,
        action="user.delete",
        target_type="user",
        target_id=target.id,
        before=before,
        after={
            "mode": "hard",
            "email": target_email,
            "deleted_files": len(storage_keys),
        },
        request=request,
    )
    db.delete(target)
    db.commit()
    storage = get_storage()
    deleted_files = 0
    for key in storage_keys:
        try:
            storage.delete(key)
            deleted_files += 1
        except Exception:
            logger.warning("Failed to delete storage object %s during hard user delete", key, exc_info=True)
    return {"ok": True, "mode": "hard", "deleted_files": deleted_files}


@router.post("/users/bulk")
def bulk_admin_users(
    payload: AdminBulkActionRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    enforce_rate_limit(request, "admin:users:bulk", 60, 3600, suffix=actor.id)
    if payload.action == "change_plan" and payload.plan_tier is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="plan_tier is required for change_plan.",
        )
    if payload.action == "adjust_quota" and payload.storage_quota_bytes is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="storage_quota_bytes is required for adjust_quota.",
        )
    if payload.action == "soft_delete":
        confirm_admin_credentials(actor, payload.password)
    now = utcnow()
    updated: list[str] = []
    skipped: list[dict[str, str]] = []
    unique_ids = list(dict.fromkeys(payload.user_ids))
    users_by_id = {
        row.id: row for row in db.scalars(select(User).where(User.id.in_(unique_ids))).all()
    }
    plan_quota = (
        int(get_plan(db, payload.plan_tier)["storage_quota_bytes"])
        if payload.action == "change_plan" and payload.plan_tier is not None
        else None
    )
    for user_id in unique_ids:
        target = users_by_id.get(user_id)
        if target is None:
            skipped.append({"id": user_id, "reason": "not_found"})
            continue
        before = _user_snapshot(target)
        try:
            if actor.id == target.id and payload.action in {"suspend", "soft_delete"}:
                enforce_not_self_lockout(
                    actor,
                    target.id,
                    action="suspend" if payload.action == "suspend" else "delete",
                )
            ensure_can_manage_user(actor, target)
            if payload.action == "suspend":
                if target.status == "deleted":
                    raise HTTPException(status_code=409, detail="Deleted accounts can't be suspended.")
                enforce_last_super_admin(db, target, new_status="suspended")
                target.status = "suspended"
                target.suspended_reason = payload.reason or "Suspended by an administrator."
                target.suspended_at = now
                target.updated_at = now
                _revoke_user_sessions(db, target.id, now)
                _revoke_user_api_keys(db, target.id, now)
                action_name = "user.suspend"
            elif payload.action == "activate":
                if target.status == "deleted":
                    raise HTTPException(status_code=409, detail="Deleted accounts can't be reactivated.")
                target.status = "active"
                target.suspended_reason = None
                target.suspended_at = None
                target.updated_at = now
                action_name = "user.activate"
            elif payload.action == "change_plan":
                assert payload.plan_tier is not None and plan_quota is not None
                target.plan_tier = payload.plan_tier
                if not target.storage_quota_custom:
                    target.storage_quota_b = plan_quota
                target.updated_at = now
                action_name = "user.update_plan"
            elif payload.action == "adjust_quota":
                assert payload.storage_quota_bytes is not None
                target.storage_quota_b = payload.storage_quota_bytes
                target.storage_quota_custom = True
                target.updated_at = now
                action_name = "user.update_quota"
            else:  # soft_delete
                enforce_last_super_admin(db, target, new_status="deleted")
                target.status = "deleted"
                target.deleted_at = now
                target.updated_at = now
                _revoke_user_sessions(db, target.id, now)
                _revoke_user_api_keys(db, target.id, now)
                action_name = "user.delete"
        except HTTPException as exc:
            skipped.append({"id": user_id, "reason": str(exc.detail)})
            continue
        record_audit(
            db,
            actor=actor,
            action=action_name,
            target_type="user",
            target_id=target.id,
            before=before,
            after={**_user_snapshot(target), "bulk": True},
            request=request,
        )
        updated.append(target.id)
    db.commit()
    return {"updated": updated, "skipped": skipped}
