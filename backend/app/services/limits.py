from __future__ import annotations

import functools
import math
import threading
from datetime import date, datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select, update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Plan, UsageDaily, User, utcnow

# SQLite ignores SELECT ... FOR UPDATE. Serialize uploads in SQLite mode so quota checks and
# inserts do not race; PostgreSQL keeps using row locks without process-local serialization.
_sqlite_upload_lock = threading.Lock()


def serialize_sqlite_uploads(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        db = kwargs.get("db")
        if db is None:
            for arg in args:
                if isinstance(arg, Session):
                    db = arg
                    break
        if db is not None and db.get_bind().dialect.name == "sqlite":
            with _sqlite_upload_lock:
                return fn(*args, **kwargs)
        return fn(*args, **kwargs)

    return wrapper

DEFAULT_PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "name": "Free",
        "storage_quota_bytes": 500 * 1024 * 1024,
        "max_file_mb": 50,
        "max_pages": 500,
        "daily_chat_limit": 100,
        "daily_quiz_limit": 20,
        "features_json": {"compare": False, "flashcards": True},
        "sort_order": 0,
    },
    "pro": {
        "name": "Pro",
        "storage_quota_bytes": 5 * 1024 * 1024 * 1024,
        "max_file_mb": 200,
        "max_pages": 2000,
        "daily_chat_limit": 1000,
        "daily_quiz_limit": 200,
        "features_json": {"compare": True, "flashcards": True},
        "sort_order": 1,
    },
    "enterprise": {
        "name": "Enterprise",
        "storage_quota_bytes": 50 * 1024 * 1024 * 1024,
        "max_file_mb": 500,
        "max_pages": 10000,
        "daily_chat_limit": 10000,
        "daily_quiz_limit": 2000,
        "features_json": {"compare": True, "flashcards": True},
        "sort_order": 2,
    },
}


def ensure_default_plans(db: Session) -> None:
    """Seed default plan rows lazily if the plans table is empty."""
    existing = {row.slug for row in db.scalars(select(Plan)).all()}
    if len(existing) >= len(DEFAULT_PLANS):
        return
    now = utcnow()
    try:
        with db.begin_nested():
            for slug, spec in DEFAULT_PLANS.items():
                if slug in existing:
                    continue
                db.add(
                    Plan(
                        slug=slug,
                        name=spec["name"],
                        storage_quota_bytes=spec["storage_quota_bytes"],
                        max_file_mb=spec["max_file_mb"],
                        max_pages=spec["max_pages"],
                        daily_chat_limit=spec["daily_chat_limit"],
                        daily_quiz_limit=spec["daily_quiz_limit"],
                        features_json=dict(spec["features_json"]),
                        is_active=True,
                        sort_order=spec["sort_order"],
                        created_at=now,
                        updated_at=now,
                    )
                )
            db.flush()
    except IntegrityError:
        # Another request seeded the plans concurrently; begin_nested() already rolled back
        # the savepoint without discarding the caller's outer transaction.
        pass


def get_plan(db: Session, tier: str | None) -> dict[str, Any]:
    slug = (tier or "free").lower()
    row = db.scalar(select(Plan).where(Plan.slug == slug, Plan.is_active.is_(True)))
    if row is not None:
        return {
            "slug": row.slug,
            "name": row.name,
            "storage_quota_bytes": int(row.storage_quota_bytes),
            "max_file_mb": int(row.max_file_mb),
            "max_pages": int(row.max_pages),
            "daily_chat_limit": int(row.daily_chat_limit),
            "daily_quiz_limit": int(row.daily_quiz_limit),
            "features_json": dict(row.features_json or {}),
        }
    spec = DEFAULT_PLANS.get(slug, DEFAULT_PLANS["free"])
    return {"slug": slug, **spec}


def resolve_user_limits(db: Session, user: User) -> dict[str, Any]:
    """Limit precedence: per-user override > plan tier > global default."""
    from app.core.config import get_settings

    settings = get_settings()
    plan = get_plan(db, getattr(user, "plan_tier", "free"))
    default_quota = settings.default_storage_quota_bytes
    user_quota = int(user.storage_quota_b or 0)
    if user_quota == 0:
        quota = 0
    elif bool(getattr(user, "storage_quota_custom", False)):
        quota = user_quota
    elif user_quota and user_quota != default_quota:
        # Compatibility for rows written before storage_quota_custom existed.
        quota = user_quota
    else:
        quota = int(plan["storage_quota_bytes"])
    return {
        "storage_quota_bytes": quota,
        "max_file_mb": int(user.max_file_mb_override) if user.max_file_mb_override is not None else int(plan["max_file_mb"]),
        "max_pages": int(plan["max_pages"]),
        "daily_chat_limit": (
            int(user.daily_chat_limit) if user.daily_chat_limit is not None else int(plan["daily_chat_limit"])
        ),
        "daily_quiz_limit": (
            int(user.daily_quiz_limit) if user.daily_quiz_limit is not None else int(plan["daily_quiz_limit"])
        ),
        "features": plan.get("features_json", {}),
        "plan": plan,
    }


# --------------------------------------------------------------------------- usage counters


def today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _get_or_create_usage(db: Session, user_id: str, day: date | None = None) -> UsageDaily:
    day = day or today_utc()
    row = db.get(UsageDaily, (day, user_id))
    if row is None:
        try:
            with db.begin_nested():
                row = UsageDaily(
                    date=day,
                    user_id=user_id,
                    messages_count=0,
                    prompt_tokens=0,
                    output_tokens=0,
                    uploads_count=0,
                    ocr_pages=0,
                    quizzes_generated=0,
                    avg_latency_ms=0.0,
                )
                db.add(row)
                db.flush()
        except IntegrityError:
            row = db.get(UsageDaily, (day, user_id))
    if row is None:
        row = db.get(UsageDaily, (day, user_id))
    return row


def increment_usage(
    db: Session,
    user_id: str,
    *,
    messages: int = 0,
    prompt_tokens: int = 0,
    output_tokens: int = 0,
    uploads: int = 0,
    ocr_pages: int = 0,
    quizzes: int = 0,
    latency_ms: int | float | None = None,
) -> UsageDaily:
    day = today_utc()
    row = _get_or_create_usage(db, user_id, day)
    db.flush()
    values: dict[str, Any] = {}
    if messages:
        values["messages_count"] = UsageDaily.messages_count + messages
    if prompt_tokens:
        values["prompt_tokens"] = UsageDaily.prompt_tokens + prompt_tokens
    if output_tokens:
        values["output_tokens"] = UsageDaily.output_tokens + output_tokens
    if uploads:
        values["uploads_count"] = UsageDaily.uploads_count + uploads
    if ocr_pages:
        values["ocr_pages"] = UsageDaily.ocr_pages + ocr_pages
    if quizzes:
        values["quizzes_generated"] = UsageDaily.quizzes_generated + quizzes
    if latency_ms is not None:
        sample = float(latency_ms)
        if not math.isfinite(sample) or sample < 0.0:
            sample = 0.0
        # Chat quota reservation already incremented messages_count, so a call with
        # messages=0 records latency for the latest message; messages>0 records new ones.
        # Note: UsageDaily has no separate latency_samples column; schema is unchanged here.
        if messages:
            values["avg_latency_ms"] = (
                UsageDaily.avg_latency_ms * UsageDaily.messages_count + sample * messages
            ) / (UsageDaily.messages_count + messages)
        else:
            from sqlalchemy import case

            prev_count = case((UsageDaily.messages_count > 0, UsageDaily.messages_count - 1), else_=0)
            denom = case((UsageDaily.messages_count > 0, UsageDaily.messages_count), else_=1)
            values["avg_latency_ms"] = (
                UsageDaily.avg_latency_ms * prev_count + sample
            ) / denom
    if values:
        db.execute(
            sa_update(UsageDaily)
            .where(UsageDaily.date == day, UsageDaily.user_id == user_id)
            .values(values)
        )
        db.flush()
        db.refresh(row)
    return row


def enforce_daily_limit(db: Session, user: User, kind: str) -> None:
    """Atomically reserve one chat or quiz allowance; raise 429 when exhausted."""
    if kind not in {"chat", "quiz"}:
        return
    limits = resolve_user_limits(db, user)
    limit = limits["daily_chat_limit"] if kind == "chat" else limits["daily_quiz_limit"]
    day = today_utc()
    _get_or_create_usage(db, user.id, day)
    db.flush()
    column = UsageDaily.messages_count if kind == "chat" else UsageDaily.quizzes_generated
    result = db.execute(
        sa_update(UsageDaily)
        .where(UsageDaily.date == day, UsageDaily.user_id == user.id, column < limit)
        .values({column.key: column + 1})
    )
    if result.rowcount != 1:
        db.rollback()
        if kind == "chat":
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"You've reached today's chat limit ({limit} messages). Try again tomorrow.",
            )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"You've reached today's quiz limit ({limit} quizzes). Try again tomorrow.",
        )
    db.commit()


def refund_daily_limit(db: Session, user_id: str, kind: str, *, day: date | None = None) -> None:
    """Return a previously reserved allowance when a request fails preflight validation."""
    if kind not in {"chat", "quiz"}:
        return
    target_day = day or today_utc()
    column = UsageDaily.messages_count if kind == "chat" else UsageDaily.quizzes_generated
    db.execute(
        sa_update(UsageDaily)
        .where(UsageDaily.date == target_day, UsageDaily.user_id == user_id, column > 0)
        .values({column.key: column - 1})
    )
    db.commit()
