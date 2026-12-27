from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import enforce_rate_limit, get_current_user, reject_impersonation
from app.core.db import get_db
from app.core.security import generate_token, hash_token
from app.models import ApiKey, User, Webhook, WebhookDelivery, utcnow
from app.serializers import iso
from app.services.runtime_config import encrypt_secret
from app.services.url_safety import validate_public_url
from app.services.webhooks import deliver_webhook

router = APIRouter(prefix="/developer", tags=["developer"])

API_KEY_PREFIX = "pfc"
MAX_API_KEYS_PER_USER = 25
MAX_WEBHOOKS_PER_USER = 10
ALLOWED_SCOPES = {"read", "write", "documents", "chat", "quiz"}
WEBHOOK_EVENTS = {
    "document.ingested",
    "document.failed",
    "quiz.completed",
    "message.created",
    "share.created",
}


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    scopes: list[str] = Field(default_factory=lambda: ["read"], max_length=10)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)


class WebhookCreate(BaseModel):
    url: str = Field(min_length=8, max_length=1000)
    events: list[str] = Field(default_factory=list, max_length=20)
    is_active: bool = True


class WebhookUpdate(BaseModel):
    url: str | None = Field(default=None, min_length=8, max_length=1000)
    events: list[str] | None = Field(default=None, max_length=20)
    is_active: bool | None = None


def _api_key_out(key: ApiKey) -> dict[str, Any]:
    now = utcnow()
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "scopes": list(key.scopes or []),
        "expires_at": iso(key.expires_at),
        "last_used_at": iso(key.last_used_at),
        "revoked_at": iso(key.revoked_at),
        "created_at": iso(key.created_at),
        "active": key.revoked_at is None and (key.expires_at is None or key.expires_at > now),
    }


@router.get("/api-keys")
def list_api_keys(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    keys = db.scalars(
        select(ApiKey).where(ApiKey.user_id == user.id).order_by(ApiKey.created_at.desc())
    ).all()
    return {"items": [_api_key_out(k) for k in keys]}


@router.post("/api-keys", status_code=status.HTTP_201_CREATED)
def create_api_key(
    payload: ApiKeyCreate,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    enforce_rate_limit(request, "developer:api-keys", 30, 3600, suffix=user.id)
    name = payload.name.strip()[:120]
    if not name:
        raise HTTPException(status_code=422, detail="API key name cannot be empty.")
    active_count = int(
        db.scalar(
            select(func.count(ApiKey.id)).where(
                ApiKey.user_id == user.id,
                ApiKey.revoked_at.is_(None),
            )
        )
        or 0
    )
    if active_count >= MAX_API_KEYS_PER_USER:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You can have up to {MAX_API_KEYS_PER_USER} active API keys. Revoke one before creating another.",
        )
    scopes = list(dict.fromkeys(s.strip().lower() for s in payload.scopes if s and s.strip()))
    invalid = [s for s in scopes if s not in ALLOWED_SCOPES]
    if invalid:
        raise HTTPException(status_code=422, detail="Unknown scopes: " + ", ".join(invalid))
    if not scopes:
        scopes = ["read"]
    prefix = f"{API_KEY_PREFIX}_{uuid.uuid4().hex[:8]}"
    secret = generate_token(24)
    full_key = f"{prefix}_{secret}"
    key = ApiKey(
        user_id=user.id,
        name=name,
        prefix=prefix,
        key_hash=hash_token(full_key),
        scopes=scopes,
        expires_at=utcnow() + timedelta(days=payload.expires_in_days) if payload.expires_in_days else None,
    )
    db.add(key)
    db.commit()
    db.refresh(key)
    response.headers["Cache-Control"] = "no-store"
    return {"api_key": _api_key_out(key), "key": full_key, "secret": secret}


@router.delete("/api-keys/{key_id}")
def revoke_api_key(
    key_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    key = db.get(ApiKey, key_id)
    if key is None or key.user_id != user.id:
        raise HTTPException(status_code=404, detail="API key not found.")
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        db.commit()
    return {"ok": True}


def _webhook_out(hook: Webhook) -> dict[str, Any]:
    return {
        "id": hook.id,
        "url": hook.url,
        "events": list(hook.events or []),
        "is_active": hook.is_active,
        "created_at": iso(hook.created_at),
        "updated_at": iso(hook.updated_at),
    }


def _clean_events(events: list[str] | None) -> list[str]:
    if not events:
        raise HTTPException(status_code=422, detail="Select at least one webhook event.")
    cleaned = list(dict.fromkeys(str(e).strip() for e in events if str(e).strip()))
    if not cleaned:
        raise HTTPException(status_code=422, detail="Select at least one webhook event.")
    invalid = [e for e in cleaned if e not in WEBHOOK_EVENTS]
    if invalid:
        raise HTTPException(status_code=422, detail="Unsupported webhook events: " + ", ".join(invalid))
    return cleaned


def _validated_url(url: str) -> str:
    parsed = urlparse((url or "").strip())
    if parsed.scheme.lower() != "https":
        raise HTTPException(status_code=422, detail="Webhook URLs must use https://.")
    try:
        return validate_public_url(url, allow_http=False)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _get_hook(db: Session, user_id: str, hook_id: str) -> Webhook:
    hook = db.get(Webhook, hook_id)
    if hook is None or hook.user_id != user_id:
        raise HTTPException(status_code=404, detail="Webhook not found.")
    return hook


@router.get("/webhooks")
def list_webhooks(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    hooks = db.scalars(
        select(Webhook).where(Webhook.user_id == user.id).order_by(Webhook.created_at.desc())
    ).all()
    return {"items": [_webhook_out(h) for h in hooks], "available_events": sorted(WEBHOOK_EVENTS)}


@router.post("/webhooks", status_code=status.HTTP_201_CREATED)
def create_webhook(
    payload: WebhookCreate,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    enforce_rate_limit(request, "developer:webhooks", 20, 3600, suffix=user.id)
    hook_count = int(
        db.scalar(select(func.count(Webhook.id)).where(Webhook.user_id == user.id)) or 0
    )
    if hook_count >= MAX_WEBHOOKS_PER_USER:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You can create up to {MAX_WEBHOOKS_PER_USER} webhooks. Delete one before adding another.",
        )
    url = _validated_url(payload.url)
    events = _clean_events(payload.events)
    secret = "whsec_" + generate_token(24)
    hook = Webhook(
        user_id=user.id,
        url=url,
        secret_encrypted=encrypt_secret(secret),
        events=events,
        is_active=payload.is_active,
    )
    db.add(hook)
    db.commit()
    db.refresh(hook)
    response.headers["Cache-Control"] = "no-store"
    return {"webhook": _webhook_out(hook), "secret": secret}


@router.patch("/webhooks/{hook_id}")
def update_webhook(
    hook_id: str,
    payload: WebhookUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    hook = _get_hook(db, user.id, hook_id)
    fields = payload.model_fields_set
    if "url" in fields and payload.url is not None:
        hook.url = _validated_url(payload.url)
    if "events" in fields and payload.events is not None:
        hook.events = _clean_events(payload.events)
    if "is_active" in fields and payload.is_active is not None:
        hook.is_active = payload.is_active
    hook.updated_at = utcnow()
    db.commit()
    db.refresh(hook)
    return {"webhook": _webhook_out(hook)}


@router.delete("/webhooks/{hook_id}")
def delete_webhook(
    hook_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    hook = _get_hook(db, user.id, hook_id)
    db.delete(hook)
    db.commit()
    return {"ok": True}


@router.get("/webhooks/{hook_id}/deliveries")
def list_deliveries(
    hook_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    hook = _get_hook(db, user.id, hook_id)
    deliveries = db.scalars(
        select(WebhookDelivery)
        .where(WebhookDelivery.webhook_id == hook.id)
        .order_by(WebhookDelivery.created_at.desc())
        .limit(limit)
    ).all()
    return {
        "items": [
            {
                "id": d.id,
                "event": d.event,
                "status_code": d.status_code,
                "response_excerpt": d.response_excerpt,
                "attempts": d.attempts,
                "success": d.success,
                "payload": d.payload_json,
                "created_at": iso(d.created_at),
            }
            for d in deliveries
        ]
    }


@router.post("/webhooks/{hook_id}/test")
def test_webhook(
    hook_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    enforce_rate_limit(request, "developer:webhook-test", 10, 300, suffix=user.id)
    hook = _get_hook(db, user.id, hook_id)
    try:
        validate_public_url(hook.url, allow_http=False)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    delivery = deliver_webhook(
        db,
        hook,
        event="webhook.test",
        payload={"message": "Test delivery from PDF Chatbot", "webhook_id": hook.id},
        max_attempts=1,
    )
    db.commit()
    return {
        "delivery": {
            "id": delivery.id,
            "event": delivery.event,
            "status_code": delivery.status_code,
            "success": delivery.success,
            "attempts": delivery.attempts,
            "response_excerpt": delivery.response_excerpt,
        }
    }
