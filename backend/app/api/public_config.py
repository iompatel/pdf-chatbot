from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import ACCESS_COOKIE, decode_access_token
from app.models import AdminPromptTemplate, FeatureFlag, User, UserSession, utcnow
from app.services.runtime_config import active_announcements, get_effective_settings

router = APIRouter(tags=["config"])

BUILTIN_PROMPTS: list[dict[str, Any]] = [
    {"slug": "summarize", "title": "Summarize", "category": "summary", "body": "Summarize the key points across these documents with page citations.", "builtin": True},
    {"slug": "compare", "title": "Compare", "category": "analysis", "body": "Compare these documents and highlight the key similarities and differences with citations.", "builtin": True},
    {"slug": "risks", "title": "Risks & obligations", "category": "analysis", "body": "List the key risks, obligations, and deadlines mentioned in these documents with page citations.", "builtin": True},
    {"slug": "extract-table", "title": "Extract table", "category": "extraction", "body": "Extract the key figures, metrics, and dates into a Markdown table with page citations.", "builtin": True},
    {"slug": "cite-quotes", "title": "Cite quotes", "category": "evidence", "body": "Find exact quotes that answer the key themes in these documents with citations.", "builtin": True},
    {"slug": "make-quiz", "title": "Make a quiz", "category": "study", "body": "Generate a practice quiz from these documents.", "builtin": True},
]


def _viewer_role(db: Session, request: Request) -> str | None:
    token = request.cookies.get(ACCESS_COOKIE)
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload:
        return None
    row = db.execute(
        select(User.role)
        .join(UserSession, UserSession.user_id == User.id)
        .where(
            UserSession.id == payload.get("sid"),
            UserSession.user_id == payload.get("sub"),
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > utcnow(),
            User.status == "active",
        )
    ).one_or_none()
    if row is None:
        return None
    return row[0] or "user"


@router.get("/config/public")
def public_config(request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Public runtime flags; signed-in viewers also receive role-targeted announcements."""
    settings = get_settings()
    effective = get_effective_settings(db)
    flags = db.scalars(select(FeatureFlag).where(FeatureFlag.enabled.is_(True))).all()
    flag_map = {
        flag.key: True
        for flag in flags
        if not (flag.allowed_roles or [])
        and int(flag.rollout_pct if flag.rollout_pct is not None else 100) >= 100
    }
    invite_only = bool(effective.get("invite_only", getattr(settings, "invite_only", False)))
    signup_open = bool(effective.get("signup_open", getattr(settings, "signup_open", True))) and not invite_only
    return {
        "maintenance_mode": bool(effective.get("maintenance_mode", getattr(settings, "maintenance_mode", False))),
        "signup_open": signup_open,
        "invite_only": invite_only,
        "announcements": active_announcements(db, role=_viewer_role(db, request)),
        "feature_flags": flag_map,
    }


@router.get("/prompts")
def list_user_prompts(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    rows = db.scalars(
        select(AdminPromptTemplate)
        .where(
            AdminPromptTemplate.is_active.is_(True),
            AdminPromptTemplate.is_global.is_(True),
        )
        .order_by(AdminPromptTemplate.category, AdminPromptTemplate.title)
    ).all()
    custom = [
        {
            "id": row.id,
            "slug": row.slug,
            "title": row.title,
            "category": row.category,
            "body": row.body,
            "builtin": False,
        }
        for row in rows
    ]
    return {"items": [*BUILTIN_PROMPTS, *custom]}
