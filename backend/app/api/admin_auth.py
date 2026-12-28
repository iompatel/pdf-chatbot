from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    SESSION_EXPIRED_DETAIL,
    check_admin_ip_allowlist,
    check_admin_origin,
    client_ip,
    device_label,
    enforce_rate_limit,
    get_current_admin_user,
)
from app.core.config import Settings, get_settings
from app.core.db import get_db
from app.core.security import (
    ADMIN_ACCESS_COOKIE,
    ADMIN_CSRF_COOKIE,
    ADMIN_REFRESH_COOKIE,
    clear_admin_auth_cookies,
    create_admin_access_token,
    create_admin_mfa_setup_token,
    decode_admin_access_token,
    decode_admin_mfa_setup_token,
    generate_token,
    hash_admin_refresh_token,
    hash_password,
    password_needs_rehash,
    set_admin_auth_cookies,
    verify_password,
)
from app.models import STAFF_ROLES, ApiKey, User, UserMfa, UserSession, utcnow
from app.schemas import _validate_password
from app.serializers import storage_used_bytes, user_out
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

router = APIRouter(prefix="/admin/auth", tags=["admin-auth"])

_GENERIC_DENIED = "Invalid credentials."


class AdminLoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    mfa_code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=64)


class AdminMfaSetupRequest(BaseModel):
    setup_token: str = Field(min_length=20, max_length=2048)


class AdminMfaEnableRequest(BaseModel):
    setup_token: str = Field(min_length=20, max_length=2048)
    code: str = Field(min_length=6, max_length=12)


class AdminPasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
    mfa_code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=64)

    _validate_pw = field_validator("new_password")(_validate_password)


class AdminRecoveryCodesRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    mfa_code: str = Field(min_length=6, max_length=12)


def _require_admin_auth_ready(request: Request) -> Settings:
    settings = get_settings()
    if not settings.admin_login_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin sign-in is temporarily disabled.",
        )
    check_admin_ip_allowlist(request, settings)
    check_admin_origin(request, settings)
    if settings.is_production and not settings.admin_secret_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin authentication is not configured (set a strong ADMIN_SECRET_KEY).",
        )
    return settings


def _verify_and_consume_mfa(
    mfa: UserMfa, mfa_code: str | None, recovery_code: str | None
) -> bool:
    code = (mfa_code or "").strip()
    recovery = (recovery_code or "").strip()
    if code:
        step = verify_totp_step(decrypt_secret(mfa.secret_encrypted), code)
        if step is None or (mfa.last_totp_step is not None and step <= mfa.last_totp_step):
            return False
        mfa.last_totp_step = step
        mfa.updated_at = utcnow()
        return True
    if recovery:
        matched, remaining = consume_recovery_code(mfa.recovery_codes_hashed or [], recovery)
        if matched:
            mfa.recovery_codes_hashed = remaining
            mfa.updated_at = utcnow()
            return True
    return False


def _issue_admin_session(
    db: Session,
    user: User,
    request: Request,
    response: Response,
    settings: Settings,
    *,
    absolute_expires_at: Any | None = None,
) -> dict[str, Any]:
    now = utcnow()
    expires_at = absolute_expires_at or (now + timedelta(hours=max(1, int(settings.admin_session_expire_hours))))
    raw_refresh = generate_token(48)
    ua = request.headers.get("user-agent", "")
    session = UserSession(
        user_id=user.id,
        refresh_token_hash=hash_admin_refresh_token(raw_refresh),
        device_label=f"Admin · {device_label(ua)}"[:160],
        user_agent=ua,
        ip_address=client_ip(request),
        expires_at=expires_at,
        last_used_at=now,
        created_at=now,
    )
    db.add(session)
    db.flush()
    access_token = create_admin_access_token(user.id, session.id, settings)
    csrf = set_admin_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=raw_refresh,
        refresh_expires_at=expires_at,
        settings=settings,
    )
    return {
        "user": user_out(user, used_bytes=storage_used_bytes(db, user.id)),
        "csrf_token": csrf,
        "session_expires_at": expires_at.isoformat() + ("Z" if expires_at.tzinfo is None else ""),
    }


def _load_setup_user(db: Session, setup_token: str, settings: Settings) -> User:
    decoded = decode_admin_mfa_setup_token(setup_token, settings)
    if decoded is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your 2FA setup session has expired. Sign in again to continue.",
        )
    user = db.get(User, str(decoded["sub"]))
    if (
        user is None
        or (user.status or "active") != "active"
        or (user.role or "user") not in STAFF_ROLES
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_GENERIC_DENIED)
    return user


@router.get("/ping")
def admin_ping() -> dict[str, bool]:
    """Lightweight wake-up probe (no DB/auth) fired non-blockingly from the admin login screen."""
    return {"ok": True}


@router.post("/login")
def admin_login(
    payload: AdminLoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Isolated login strictly for moderator, admin, and super_admin accounts."""
    settings = _require_admin_auth_ready(request)
    email = (str(payload.email) or "").strip().lower()
    enforce_rate_limit(request, "admin:auth:login:ip", 20, 900)
    enforce_rate_limit(request, "admin:auth:login:acct", 5, 900, suffix=f"{email}:{client_ip(request)}")
    enforce_rate_limit(request, "admin:auth:login:email", 10, 900, suffix=email)

    user = db.scalar(select(User).where(User.email == email))
    pw_ok = verify_password(payload.password, user.password_hash if user else None)
    if (
        user is None
        or not pw_ok
        or (user.role or "user") not in STAFF_ROLES
        or (user.status or "active") != "active"
    ):
        if user is not None:
            record_audit(
                db,
                actor=user,
                action="admin.auth.login_denied",
                target_type="user",
                target_id=user.id,
                after={
                    "reason": (
                        "bad_password"
                        if not pw_ok
                        else "non_staff"
                        if (user.role or "user") not in STAFF_ROLES
                        else "inactive_status"
                    )
                },
                request=request,
            )
            db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_GENERIC_DENIED)

    mfa = db.get(UserMfa, user.id, with_for_update=True)
    if mfa is not None and mfa.enabled:
        if not (payload.mfa_code or "").strip() and not (payload.recovery_code or "").strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="mfa_required",
                headers={"X-MFA-Required": "1"},
            )
        enforce_rate_limit(request, "admin:auth:mfa:acct", 5, 900, suffix=user.id)
        if not _verify_and_consume_mfa(mfa, payload.mfa_code, payload.recovery_code):
            record_audit(
                db,
                actor=user,
                action="admin.auth.mfa_failed",
                target_type="user",
                target_id=user.id,
                request=request,
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="That authenticator code isn't valid. Try again or use a recovery code.",
            )
    elif settings.admin_require_mfa:
        record_audit(
            db,
            actor=user,
            action="admin.auth.mfa_setup_required",
            target_type="user",
            target_id=user.id,
            request=request,
        )
        db.commit()
        return Response(
            content=__import__("json").dumps(
                {
                    "detail": "mfa_setup_required",
                    "setup_token": create_admin_mfa_setup_token(user.id, settings),
                }
            ),
            status_code=status.HTTP_403_FORBIDDEN,
            media_type="application/json",
            headers={"X-MFA-Setup-Required": "1", "Cache-Control": "no-store"},
        )

    now = utcnow()
    user.last_login_at = now
    user.last_active_at = now
    if user.password_hash and password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)
        user.updated_at = now

    body = _issue_admin_session(db, user, request, response, settings)
    body["mfa_enabled"] = bool(mfa and mfa.enabled)
    record_audit(
        db,
        actor=user,
        action="admin.auth.login_success",
        target_type="user",
        target_id=user.id,
        after={"role": user.role, "mfa_enabled": body["mfa_enabled"]},
        request=request,
    )
    db.commit()
    return body


@router.post("/mfa/setup")
def admin_mfa_setup(
    payload: AdminMfaSetupRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Enroll TOTP 2FA during first isolated admin login before any session is granted."""
    settings = _require_admin_auth_ready(request)
    user = _load_setup_user(db, payload.setup_token, settings)
    enforce_rate_limit(request, "admin:auth:mfa:setup", 5, 900, suffix=user.id)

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
        action="admin.auth.mfa_setup_started",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Two-factor setup is already in progress. Retry.")
    return {
        "secret": secret,
        "otpauth_url": provisioning_uri(secret, user.email),
        "recovery_codes": recovery_codes,
    }


@router.post("/mfa/enable")
def admin_mfa_enable(
    payload: AdminMfaEnableRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Verify the first TOTP code, activate MFA, and open the isolated admin session."""
    settings = _require_admin_auth_ready(request)
    user = _load_setup_user(db, payload.setup_token, settings)
    enforce_rate_limit(request, "admin:auth:mfa:enable", 5, 900, suffix=user.id)

    row = db.get(UserMfa, user.id, with_for_update=True)
    if row is None:
        raise HTTPException(status_code=400, detail="Start two-factor setup first.")
    if row.enabled:
        raise HTTPException(status_code=409, detail="Two-factor authentication is already enabled.")
    if not _verify_and_consume_mfa(row, payload.code, None):
        raise HTTPException(status_code=400, detail="That authenticator code isn't valid. Try the next one.")

    now = utcnow()
    row.enabled = True
    row.updated_at = now
    user.last_login_at = now
    user.last_active_at = now
    body = _issue_admin_session(db, user, request, response, settings)
    body["mfa_enabled"] = True
    record_audit(
        db,
        actor=user,
        action="admin.auth.mfa_enrolled",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    db.commit()
    return body


@router.post("/refresh")
def admin_refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Rotate the isolated admin refresh token without extending the 8h absolute cap."""
    settings = _require_admin_auth_ready(request)
    enforce_rate_limit(request, "admin:auth:refresh", 40, 900)
    raw_refresh = request.cookies.get(ADMIN_REFRESH_COOKIE)
    if not raw_refresh:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SESSION_EXPIRED_DETAIL)
    now = utcnow()
    session = db.scalar(
        select(UserSession).where(
            UserSession.refresh_token_hash == hash_admin_refresh_token(raw_refresh)
        )
    )
    if (
        session is None
        or session.revoked_at is not None
        or session.expires_at <= now
        or session.impersonator_id is not None
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SESSION_EXPIRED_DETAIL)

    user = db.get(User, session.user_id)
    if (
        user is None
        or (user.status or "active") != "active"
        or (user.role or "user") not in STAFF_ROLES
    ):
        session.revoked_at = now
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SESSION_EXPIRED_DETAIL)

    if settings.admin_require_mfa:
        mfa = db.get(UserMfa, user.id)
        if mfa is None or not mfa.enabled:
            session.revoked_at = now
            db.commit()
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SESSION_EXPIRED_DETAIL)

    rotated = db.execute(
        update(UserSession)
        .where(
            UserSession.id == session.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
        .values(revoked_at=now, last_used_at=now)
    )
    if rotated.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SESSION_EXPIRED_DETAIL)

    # Preserve absolute session expiry (no indefinite sliding refresh).
    body = _issue_admin_session(
        db,
        user,
        request,
        response,
        settings,
        absolute_expires_at=session.expires_at,
    )
    db.commit()
    return body


@router.post("/logout")
def admin_logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Revoke the active isolated admin session and clear admin cookies."""
    settings = get_settings()
    now = utcnow()
    actor: User | None = None
    sid: str | None = None
    raw_refresh = request.cookies.get(ADMIN_REFRESH_COOKIE)
    if raw_refresh:
        s = db.scalar(
            select(UserSession).where(
                UserSession.refresh_token_hash == hash_admin_refresh_token(raw_refresh)
            )
        )
        if s is not None:
            sid = s.id
            if s.revoked_at is None:
                s.revoked_at = now
                s.last_used_at = now
            actor = db.get(User, s.user_id)
    if sid is None:
        raw_access = request.cookies.get(ADMIN_ACCESS_COOKIE)
        payload = decode_admin_access_token(raw_access, settings) if raw_access else None
        if payload and payload.get("sid"):
            s = db.get(UserSession, str(payload["sid"]))
            if s is not None and s.revoked_at is None:
                s.revoked_at = now
                s.last_used_at = now
                actor = db.get(User, s.user_id)
    if actor is not None:
        record_audit(
            db,
            actor=actor,
            action="admin.auth.logout",
            target_type="user",
            target_id=actor.id,
            request=request,
        )
    db.commit()
    clear_admin_auth_cookies(response, settings)
    return {"ok": True}


@router.get("/me")
def admin_me(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    mfa = db.get(UserMfa, user.id)
    csrf = request.cookies.get(ADMIN_CSRF_COOKIE, "")
    return {
        "user": user_out(user, used_bytes=storage_used_bytes(db, user.id)),
        "mfa_enabled": bool(mfa and mfa.enabled),
        "remaining_recovery_codes": len(mfa.recovery_codes_hashed or []) if mfa else 0,
        "csrf_token": csrf,
    }


@router.get("/mfa/status")
def admin_mfa_status(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    settings = get_settings()
    row = db.get(UserMfa, user.id)
    return {
        "enabled": bool(row and row.enabled),
        "required": settings.admin_require_mfa,
        "remaining_recovery_codes": len(row.recovery_codes_hashed or []) if row else 0,
    }


@router.post("/mfa/recovery-codes")
def admin_regenerate_recovery_codes(
    payload: AdminRecoveryCodesRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "admin:auth:recovery", 5, 900, suffix=user.id)
    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_GENERIC_DENIED)
    row = db.get(UserMfa, user.id, with_for_update=True)
    if row is None or not row.enabled:
        raise HTTPException(status_code=400, detail="Two-factor authentication is not enabled.")
    if not _verify_and_consume_mfa(row, payload.mfa_code, None):
        raise HTTPException(status_code=401, detail="That authenticator code isn't valid.")
    codes = generate_recovery_codes()
    row.recovery_codes_hashed = hash_recovery_codes(codes)
    row.updated_at = utcnow()
    record_audit(
        db,
        actor=user,
        action="admin.auth.recovery_codes_regenerated",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    db.commit()
    return {"recovery_codes": codes}


@router.post("/password")
def admin_change_password(
    payload: AdminPasswordChangeRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_admin_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "admin:auth:password", 5, 900, suffix=user.id)
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=_GENERIC_DENIED)
    row = db.get(UserMfa, user.id, with_for_update=True)
    if row is not None and row.enabled:
        if not _verify_and_consume_mfa(row, payload.mfa_code, payload.recovery_code):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Enter a valid authenticator or recovery code.",
            )
    now = utcnow()
    db_user = db.get(User, user.id)
    if db_user is None:
        raise HTTPException(status_code=401, detail=SESSION_EXPIRED_DETAIL)
    db_user.password_hash = hash_password(payload.new_password)
    db_user.force_password_reset = False
    db_user.updated_at = now
    current_sid = getattr(request.state, "admin_session_id", None)
    stmt = (
        update(UserSession)
        .where(UserSession.user_id == db_user.id, UserSession.revoked_at.is_(None))
    )
    if current_sid:
        stmt = stmt.where(UserSession.id != current_sid)
    db.execute(stmt.values(revoked_at=now))
    db.execute(
        update(ApiKey)
        .where(ApiKey.user_id == db_user.id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    record_audit(
        db,
        actor=db_user,
        action="admin.auth.password_changed",
        target_type="user",
        target_id=db_user.id,
        request=request,
    )
    db.commit()
    return {"ok": True}
