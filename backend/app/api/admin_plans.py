from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.db import get_db
from app.models import Announcement, FeatureFlag, Plan, User, utcnow
from app.serializers import iso
from app.services.audit import record_audit
from app.services.limits import DEFAULT_PLANS, ensure_default_plans

router = APIRouter(prefix="/admin", tags=["admin-plans"])


class PlanCreate(BaseModel):
    slug: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    name: str = Field(min_length=2, max_length=120)
    storage_quota_bytes: int = Field(default=524_288_000, ge=0)
    max_file_mb: int = Field(default=50, ge=1, le=10000)
    max_pages: int = Field(default=500, ge=1, le=100000)
    daily_chat_limit: int = Field(default=100, ge=0)
    daily_quiz_limit: int = Field(default=20, ge=0)
    features_json: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True
    sort_order: int = 0


class PlanUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    storage_quota_bytes: int | None = Field(default=None, ge=0)
    max_file_mb: int | None = Field(default=None, ge=1, le=10000)
    max_pages: int | None = Field(default=None, ge=1, le=100000)
    daily_chat_limit: int | None = Field(default=None, ge=0)
    daily_quiz_limit: int | None = Field(default=None, ge=0)
    features_json: dict[str, Any] | None = None
    is_active: bool | None = None
    sort_order: int | None = None


class FeatureFlagCreate(BaseModel):
    key: str = Field(min_length=2, max_length=80, pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    name: str = Field(min_length=2, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    enabled: bool = False
    rollout_pct: int = Field(default=100, ge=0, le=100)
    allowed_roles: list[str] = Field(default_factory=list, max_length=10)


class FeatureFlagUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    enabled: bool | None = None
    rollout_pct: int | None = Field(default=None, ge=0, le=100)
    allowed_roles: list[str] | None = Field(default=None, max_length=10)


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


class AnnouncementCreate(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    body: str = Field(min_length=2, max_length=8000)
    severity: Literal["info", "warning", "critical"] = "info"
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    target_role: str | None = Field(default=None, max_length=24)
    is_active: bool = True

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _normalize_times(cls, value: datetime | None) -> datetime | None:
        return _naive_utc(value)


class AnnouncementUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    body: str | None = Field(default=None, min_length=2, max_length=8000)
    severity: Literal["info", "warning", "critical"] | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    target_role: str | None = Field(default=None, max_length=24)
    is_active: bool | None = None

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _normalize_times(cls, value: datetime | None) -> datetime | None:
        return _naive_utc(value)


def _plan_out(plan: Plan) -> dict[str, Any]:
    return {
        "id": plan.id,
        "slug": plan.slug,
        "name": plan.name,
        "storage_quota_bytes": int(plan.storage_quota_bytes),
        "max_file_mb": int(plan.max_file_mb),
        "max_pages": int(plan.max_pages),
        "daily_chat_limit": int(plan.daily_chat_limit),
        "daily_quiz_limit": int(plan.daily_quiz_limit),
        "features_json": dict(plan.features_json or {}),
        "is_active": plan.is_active,
        "sort_order": plan.sort_order,
        "created_at": iso(plan.created_at),
        "updated_at": iso(plan.updated_at),
    }


def _flag_out(flag: FeatureFlag) -> dict[str, Any]:
    return {
        "key": flag.key,
        "name": flag.name,
        "description": flag.description,
        "enabled": flag.enabled,
        "rollout_pct": flag.rollout_pct,
        "allowed_roles": list(flag.allowed_roles or []),
        "updated_by": flag.updated_by,
        "updated_at": iso(flag.updated_at),
    }


def _announcement_out(a: Announcement) -> dict[str, Any]:
    return {
        "id": a.id,
        "title": a.title,
        "body": a.body,
        "severity": a.severity,
        "starts_at": iso(a.starts_at),
        "ends_at": iso(a.ends_at),
        "target_role": a.target_role,
        "is_active": a.is_active,
        "created_by": a.created_by,
        "created_at": iso(a.created_at),
    }


# --------------------------------------------------------------------------- plans


@router.get("/plans")
def list_plans(
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    ensure_default_plans(db)
    db.commit()
    rows = db.scalars(select(Plan).order_by(Plan.sort_order.asc(), Plan.created_at.asc())).all()
    return {"items": [_plan_out(p) for p in rows]}


@router.post("/plans", status_code=status.HTTP_201_CREATED)
def create_plan(
    payload: PlanCreate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    if db.scalar(select(Plan.id).where(Plan.slug == payload.slug)):
        raise HTTPException(status_code=409, detail="A plan with this slug already exists.")
    now = utcnow()
    plan = Plan(**payload.model_dump(), created_at=now, updated_at=now)
    db.add(plan)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A plan with this slug already exists.")
    record_audit(db, actor=actor, action="plan.create", target_type="plan", target_id=plan.id, after={"slug": plan.slug, "name": plan.name}, request=request)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A plan with this slug already exists.")
    db.refresh(plan)
    return {"plan": _plan_out(plan)}


@router.patch("/plans/{plan_id}")
def update_plan(
    plan_id: str,
    payload: PlanUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    plan = db.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found.")
    before = _plan_out(plan)
    old_quota = int(plan.storage_quota_bytes)
    fields = payload.model_fields_set
    for field in ("name", "storage_quota_bytes", "max_file_mb", "max_pages", "daily_chat_limit", "daily_quiz_limit", "features_json", "is_active", "sort_order"):
        if field in fields and getattr(payload, field) is not None:
            setattr(plan, field, getattr(payload, field))
    plan.updated_at = utcnow()
    propagated_users = 0
    if int(plan.storage_quota_bytes) != old_quota:
        res = db.execute(
            update(User)
            .where(User.plan_tier == plan.slug, User.storage_quota_custom.is_(False))
            .values(storage_quota_b=int(plan.storage_quota_bytes))
        )
        propagated_users = int(res.rowcount or 0)
    record_audit(
        db,
        actor=actor,
        action="plan.update",
        target_type="plan",
        target_id=plan.id,
        before=before,
        after={**_plan_out(plan), "propagated_users": propagated_users},
        request=request,
    )
    db.commit()
    db.refresh(plan)
    return {"plan": _plan_out(plan), "propagated_users": propagated_users}


@router.delete("/plans/{plan_id}")
def delete_plan(
    plan_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    plan = db.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found.")
    if plan.slug in DEFAULT_PLANS:
        raise HTTPException(
            status_code=409,
            detail="Built-in plans cannot be deleted; edit or deactivate them instead.",
        )
    if db.scalar(select(User.id).where(User.plan_tier == plan.slug, User.status != "deleted").limit(1)):
        raise HTTPException(
            status_code=409,
            detail="Reassign users on this plan before deleting it.",
        )
    record_audit(db, actor=actor, action="plan.delete", target_type="plan", target_id=plan.id, before={"slug": plan.slug, "name": plan.name}, request=request)
    db.delete(plan)
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- feature flags


@router.get("/feature-flags")
def list_feature_flags(
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    rows = db.scalars(select(FeatureFlag).order_by(FeatureFlag.key.asc())).all()
    return {"items": [_flag_out(f) for f in rows]}


@router.post("/feature-flags", status_code=status.HTTP_201_CREATED)
def create_feature_flag(
    payload: FeatureFlagCreate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    if db.get(FeatureFlag, payload.key):
        raise HTTPException(status_code=409, detail="A feature flag with this key already exists.")
    flag = FeatureFlag(
        key=payload.key,
        name=payload.name,
        description=payload.description,
        enabled=payload.enabled,
        rollout_pct=payload.rollout_pct,
        allowed_roles=payload.allowed_roles,
        updated_by=actor.id,
        updated_at=utcnow(),
    )
    db.add(flag)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A feature flag with this key already exists.")
    record_audit(db, actor=actor, action="feature_flag.create", target_type="feature_flag", target_id=flag.key, after=_flag_out(flag), request=request)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A feature flag with this key already exists.")
    db.refresh(flag)
    return {"flag": _flag_out(flag)}


@router.patch("/feature-flags/{key}")
def update_feature_flag(
    key: str,
    payload: FeatureFlagUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    flag = db.get(FeatureFlag, key)
    if flag is None:
        raise HTTPException(status_code=404, detail="Feature flag not found.")
    before = _flag_out(flag)
    fields = payload.model_fields_set
    for field in ("name", "description", "enabled", "rollout_pct", "allowed_roles"):
        if field in fields and getattr(payload, field) is not None:
            setattr(flag, field, getattr(payload, field))
    flag.updated_by = actor.id
    flag.updated_at = utcnow()
    record_audit(db, actor=actor, action="feature_flag.update", target_type="feature_flag", target_id=flag.key, before=before, after=_flag_out(flag), request=request)
    db.commit()
    db.refresh(flag)
    return {"flag": _flag_out(flag)}


@router.delete("/feature-flags/{key}")
def delete_feature_flag(
    key: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    flag = db.get(FeatureFlag, key)
    if flag is None:
        raise HTTPException(status_code=404, detail="Feature flag not found.")
    record_audit(db, actor=actor, action="feature_flag.delete", target_type="feature_flag", target_id=flag.key, before=_flag_out(flag), request=request)
    db.delete(flag)
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------------------- announcements


@router.get("/announcements")
def list_announcements(
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    rows = db.scalars(select(Announcement).order_by(Announcement.created_at.desc())).all()
    return {"items": [_announcement_out(a) for a in rows]}


@router.post("/announcements", status_code=status.HTTP_201_CREATED)
def create_announcement(
    payload: AnnouncementCreate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    if payload.starts_at is not None and payload.ends_at is not None and payload.ends_at < payload.starts_at:
        raise HTTPException(status_code=422, detail="ends_at must be on or after starts_at.")
    announcement = Announcement(
        **payload.model_dump(),
        created_by=actor.id,
        created_at=utcnow(),
    )
    db.add(announcement)
    db.flush()
    record_audit(db, actor=actor, action="announcement.create", target_type="announcement", target_id=announcement.id, after={"title": announcement.title, "severity": announcement.severity}, request=request)
    db.commit()
    db.refresh(announcement)
    return {"announcement": _announcement_out(announcement)}


@router.patch("/announcements/{announcement_id}")
def update_announcement(
    announcement_id: str,
    payload: AnnouncementUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    announcement = db.get(Announcement, announcement_id)
    if announcement is None:
        raise HTTPException(status_code=404, detail="Announcement not found.")
    before = _announcement_out(announcement)
    fields = payload.model_fields_set
    for field in ("title", "body", "severity", "starts_at", "ends_at", "target_role", "is_active"):
        if field in fields:
            value = getattr(payload, field)
            if field in {"starts_at", "ends_at", "target_role"}:
                setattr(announcement, field, value)
            elif value is not None:
                setattr(announcement, field, value)
    if (
        announcement.starts_at is not None
        and announcement.ends_at is not None
        and announcement.ends_at < announcement.starts_at
    ):
        db.rollback()
        raise HTTPException(status_code=422, detail="ends_at must be on or after starts_at.")
    record_audit(db, actor=actor, action="announcement.update", target_type="announcement", target_id=announcement.id, before=before, after=_announcement_out(announcement), request=request)
    db.commit()
    db.refresh(announcement)
    return {"announcement": _announcement_out(announcement)}


@router.delete("/announcements/{announcement_id}")
def delete_announcement(
    announcement_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    announcement = db.get(Announcement, announcement_id)
    if announcement is None:
        raise HTTPException(status_code=404, detail="Announcement not found.")
    record_audit(db, actor=actor, action="announcement.delete", target_type="announcement", target_id=announcement.id, before=_announcement_out(announcement), request=request)
    db.delete(announcement)
    db.commit()
    return {"ok": True}
