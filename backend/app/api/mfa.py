from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import enforce_rate_limit, get_current_user, reject_impersonation
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import verify_password
from app.models import User, UserMfa, utcnow
from app.services.mfa import (
    consume_recovery_code,
    generate_recovery_codes,
    generate_totp_secret,
    hash_recovery_codes,
    provisioning_uri,
    verify_totp_step,
)
from app.services.runtime_config import decrypt_secret, encrypt_secret, get_setting

router = APIRouter(prefix="/mfa", tags=["mfa"])


class MfaEnableRequest(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class MfaDisableRequest(BaseModel):
    password: str | None = Field(default=None, max_length=128)
    code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=64)


def enforced_mfa_roles() -> set[str]:
    settings = get_settings()
    raw = str(settings.enforce_mfa_roles or "")
    return {role.strip() for role in raw.split(",") if role.strip()}


def _verify_and_consume_totp(row: UserMfa, code: str) -> bool:
    """Verify a TOTP code and reject replays of a previously consumed time step."""
    step = verify_totp_step(decrypt_secret(row.secret_encrypted), code)
    if step is None or (row.last_totp_step is not None and step <= row.last_totp_step):
        return False
    row.last_totp_step = step
    row.updated_at = utcnow()
    return True


def mfa_required_for(user: User) -> bool:
    roles = enforced_mfa_roles()
    if not roles:
        return False
    return (user.role or "user") in roles or "*" in roles


@router.get("/status")
def mfa_status(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    row = db.get(UserMfa, user.id)
    required = mfa_required_for(user)
    # Pull the runtime setting directly in case it was changed while the request was active.
    runtime_roles = {
        r.strip()
        for r in str(get_setting(db, "enforce_mfa_roles", get_settings().enforce_mfa_roles) or "").split(",")
        if r.strip()
    }
    if runtime_roles:
        required = (user.role or "user") in runtime_roles or "*" in runtime_roles
    return {
        "enabled": bool(row and row.enabled),
        "pending_setup": bool(row and not row.enabled),
        "required": required,
        "remaining_recovery_codes": len(row.recovery_codes_hashed or []) if row else 0,
    }


@router.post("/setup")
def mfa_setup(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    enforce_rate_limit(request, "mfa:setup", 10, 900, suffix=user.id)
    existing = db.get(UserMfa, user.id)
    if existing is not None and existing.enabled:
        raise HTTPException(status_code=409, detail="Two-factor authentication is already enabled.")
    secret = generate_totp_secret()
    recovery_codes = generate_recovery_codes()
    now = utcnow()
    if existing is None:
        existing = UserMfa(
            user_id=user.id,
            secret_encrypted=encrypt_secret(secret),
            recovery_codes_hashed=hash_recovery_codes(recovery_codes),
            enabled=False,
            created_at=now,
            updated_at=now,
        )
        db.add(existing)
    else:
        existing.secret_encrypted = encrypt_secret(secret)
        existing.recovery_codes_hashed = hash_recovery_codes(recovery_codes)
        existing.enabled = False
        existing.last_totp_step = None
        existing.updated_at = now
    db.commit()
    return {
        "secret": secret,
        "otpauth_url": provisioning_uri(secret, user.email),
        "recovery_codes": recovery_codes,
    }


@router.post("/enable")
def mfa_enable(
    payload: MfaEnableRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    enforce_rate_limit(request, "mfa:enable", 10, 900, suffix=user.id)
    row = db.get(UserMfa, user.id, with_for_update=True)
    if row is None:
        raise HTTPException(status_code=400, detail="Start two-factor setup first.")
    if row.enabled:
        raise HTTPException(status_code=409, detail="Two-factor authentication is already enabled.")
    if not _verify_and_consume_totp(row, payload.code):
        raise HTTPException(status_code=400, detail="That authenticator code isn't valid. Try the next one.")
    row.enabled = True
    row.updated_at = utcnow()
    db.commit()
    return {"enabled": True}


@router.post("/disable")
def mfa_disable(
    payload: MfaDisableRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    enforce_rate_limit(request, "mfa:disable", 10, 900, suffix=user.id)
    row = db.get(UserMfa, user.id, with_for_update=True)
    if row is None or not row.enabled:
        return {"enabled": False}
    verified = False
    if payload.password:
        verified = verify_password(payload.password, user.password_hash)
    if not verified and payload.code:
        verified = _verify_and_consume_totp(row, payload.code)
    if not verified and payload.recovery_code:
        matched, _remaining = consume_recovery_code(row.recovery_codes_hashed or [], payload.recovery_code)
        verified = matched
    if not verified:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Confirm your password or a valid authenticator code to disable two-factor authentication.",
        )
    db.delete(row)
    db.commit()
    return {"enabled": False}


@router.post("/recovery-codes")
def regenerate_recovery_codes(
    payload: MfaDisableRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    enforce_rate_limit(request, "mfa:recovery", 10, 900, suffix=user.id)
    row = db.get(UserMfa, user.id, with_for_update=True)
    if row is None or not row.enabled:
        raise HTTPException(status_code=400, detail="Two-factor authentication is not enabled.")
    verified = bool(payload.password and verify_password(payload.password, user.password_hash))
    if not verified and payload.code:
        verified = _verify_and_consume_totp(row, payload.code)
    if not verified:
        raise HTTPException(status_code=401, detail="Confirm your password or a valid authenticator code.")
    codes = generate_recovery_codes()
    row.recovery_codes_hashed = hash_recovery_codes(codes)
    row.updated_at = utcnow()
    db.commit()
    return {"recovery_codes": codes}
