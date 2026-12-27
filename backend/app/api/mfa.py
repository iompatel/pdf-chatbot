from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    enforce_rate_limit,
    get_current_user,
    is_mfa_enforced_for,
    reject_impersonation,
)
from app.core.db import get_db
from app.core.security import verify_password
from app.models import User, UserMfa, utcnow
from app.services.audit import record_audit
from app.services.mfa import (
    consume_recovery_code,
    generate_recovery_codes,
    generate_totp_secret,
    hash_recovery_codes,
    provisioning_uri,
    verify_totp_step,
)
from app.services.runtime_config import decrypt_secret, encrypt_secret

router = APIRouter(prefix="/mfa", tags=["mfa"])


class MfaSetupRequest(BaseModel):
    password: str | None = Field(default=None, max_length=128)


class MfaEnableRequest(BaseModel):
    code: str = Field(min_length=6, max_length=12)


class MfaDisableRequest(BaseModel):
    password: str | None = Field(default=None, max_length=128)
    code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=64)


def _verify_and_consume_totp(row: UserMfa, code: str) -> bool:
    """Verify a TOTP code and reject replays of a previously consumed time step."""
    step = verify_totp_step(decrypt_secret(row.secret_encrypted), code)
    if step is None or (row.last_totp_step is not None and step <= row.last_totp_step):
        return False
    row.last_totp_step = step
    row.updated_at = utcnow()
    return True


def _verify_second_factor(row: UserMfa, payload: MfaDisableRequest) -> bool:
    code = (payload.code or "").strip()
    recovery = (payload.recovery_code or "").strip()
    if code:
        return _verify_and_consume_totp(row, code)
    if recovery:
        matched, remaining = consume_recovery_code(row.recovery_codes_hashed or [], recovery)
        if matched:
            row.recovery_codes_hashed = remaining
            row.updated_at = utcnow()
            return True
    return False


@router.get("/status")
def mfa_status(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    row = db.get(UserMfa, user.id)
    required = is_mfa_enforced_for(db, user)
    return {
        "enabled": bool(row and row.enabled),
        "pending_setup": bool(row and not row.enabled),
        "required": required,
        "remaining_recovery_codes": len(row.recovery_codes_hashed or []) if row else 0,
    }


@router.post("/setup")
def mfa_setup(
    request: Request,
    payload: MfaSetupRequest | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    reject_impersonation(request)
    enforce_rate_limit(request, "mfa:setup", 10, 900, suffix=user.id)
    if user.password_hash:
        pw = payload.password if payload is not None else None
        if not pw or not verify_password(pw, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Confirm your current password to set up two-factor authentication.",
            )
    existing = db.get(UserMfa, user.id, with_for_update=True)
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
    record_audit(
        db,
        actor=user,
        action="mfa.setup",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Two-factor setup is already in progress. Please retry.")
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
    record_audit(
        db,
        actor=user,
        action="mfa.enabled",
        target_type="user",
        target_id=user.id,
        request=request,
    )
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
    if is_mfa_enforced_for(db, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Two-factor authentication is required for your role and cannot be disabled.",
        )
    row = db.get(UserMfa, user.id, with_for_update=True)
    if row is None or not row.enabled:
        return {"enabled": False}
    if user.password_hash:
        if not payload.password or not verify_password(payload.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Confirm your password and a valid authenticator or recovery code to disable two-factor authentication.",
            )
    if not _verify_second_factor(row, payload):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Confirm a valid authenticator code or recovery code to disable two-factor authentication.",
        )
    db.delete(row)
    record_audit(
        db,
        actor=user,
        action="mfa.disabled",
        target_type="user",
        target_id=user.id,
        request=request,
    )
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
    if user.password_hash:
        if not payload.password or not verify_password(payload.password, user.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Confirm your password and a valid authenticator or recovery code.",
            )
    if not _verify_second_factor(row, payload):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Confirm a valid authenticator code or recovery code.",
        )
    codes = generate_recovery_codes()
    row.recovery_codes_hashed = hash_recovery_codes(codes)
    row.updated_at = utcnow()
    record_audit(
        db,
        actor=user,
        action="mfa.recovery_codes_regenerated",
        target_type="user",
        target_id=user.id,
        after={"count": len(codes)},
        request=request,
    )
    db.commit()
    return {"recovery_codes": codes}
