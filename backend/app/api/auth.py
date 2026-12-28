from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    SESSION_EXPIRED_DETAIL,
    account_status_detail,
    client_ip,
    device_label,
    enforce_rate_limit,
    find_active_refresh_session,
    get_current_user,
    has_enabled_mfa,
    is_mfa_enforced_for,
    validate_avatar_url,
)
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import (
    ACCESS_COOKIE,
    OAUTH_STATE_COOKIE,
    OAUTH_STATE_TTL_SECONDS,
    REFRESH_COOKIE,
    clear_auth_cookies,
    create_access_token,
    create_oauth_state_token,
    create_token,
    decode_access_token,
    decode_oauth_state_token,
    decode_token,
    generate_token,
    hash_password,
    hash_token,
    password_needs_rehash,
    set_auth_cookies,
    verify_password,
)
from app.models import (
    ApiKey,
    EmailVerificationToken,
    PasswordResetToken,
    STAFF_ROLES,
    User,
    UserMfa,
    UserSession,
    Workspace,
    WorkspaceInvite,
    WorkspaceMember,
    utcnow,
)
from app.schemas import (
    ForgotPasswordRequest,
    FirebaseAuthRequest,
    LoginRequest,
    MfaChallengeRequest,
    OAuthRequest,
    Preferences,
    RegisterRequest,
    ResendVerificationRequest,
    ResetPasswordRequest,
    VerifyEmailRequest,
)
from app.serializers import storage_used_bytes, user_out
from app.services.audit import record_audit
from app.services.email import (
    is_email_configured,
    send_password_changed_email,
    send_password_reset_email,
    send_verification_email,
)
from app.services.mfa import consume_recovery_code, verify_totp_step
from app.services.runtime_config import decrypt_secret, get_setting

router = APIRouter(prefix="/auth", tags=["auth"])

# Google OAuth 2.0 endpoints
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

RESET_TOKEN_TTL_MINUTES = 30
_RESET_INVALID_DETAIL = "This password reset link is invalid or has expired. Please request a new one."
_GOOGLE_NOT_CONFIGURED_DETAIL = (
    "Google sign-in isn't configured on this deployment. Use email and password instead."
)


# --------------------------------------------------------------------------- session helpers


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _validate_and_load_invite(db: Session, token: str, email: str) -> WorkspaceInvite:
    invite = db.scalar(
        select(WorkspaceInvite).where(WorkspaceInvite.token_hash == hash_token(token))
    )
    now = utcnow()
    if (
        invite is None
        or invite.accepted_at is not None
        or (invite.expires_at is not None and invite.expires_at <= now)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This invite link is invalid or has expired.",
        )
    if invite.email.lower() != email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This invite was sent to a different email address.",
        )
    ws = db.get(Workspace, invite.workspace_id)
    if ws is None or ws.is_suspended:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This workspace is unavailable or suspended.",
        )
    return invite


def _consume_invite_atomically(db: Session, invite: WorkspaceInvite, user_id: str) -> None:
    now = utcnow()
    ws = db.get(Workspace, invite.workspace_id)
    if ws is None or ws.is_suspended:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This workspace is unavailable or suspended.",
        )
    consumed = db.execute(
        update(WorkspaceInvite)
        .where(
            WorkspaceInvite.id == invite.id,
            WorkspaceInvite.accepted_at.is_(None),
            or_(WorkspaceInvite.expires_at.is_(None), WorkspaceInvite.expires_at > now),
        )
        .values(accepted_at=now)
    )
    if consumed.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This invite link is invalid or has expired.",
        )
    exists = db.get(WorkspaceMember, {"workspace_id": invite.workspace_id, "user_id": user_id})
    if exists is None:
        db.add(WorkspaceMember(workspace_id=invite.workspace_id, user_id=user_id, role=invite.role))


def _clear_oauth_state_cookie(response: Response, settings: Any) -> None:
    response.delete_cookie(
        OAUTH_STATE_COOKIE, path="/", samesite="lax", secure=settings.cookie_secure
    )


def _oauth_error_response(exc: HTTPException, settings: Any) -> JSONResponse:
    err_resp = JSONResponse(
        content={"detail": exc.detail},
        status_code=exc.status_code,
        headers=dict(exc.headers or {}),
    )
    _clear_oauth_state_cookie(err_resp, settings)
    return err_resp


def _open_session(
    db: Session,
    user: User,
    request: Request,
    *,
    remember: bool = True,
    label: str | None = None,
) -> tuple[str, str, Any]:
    """Create a UserSession row and return (access_token, raw_refresh_token, expires_at)."""
    settings = get_settings()
    raw_refresh = generate_token(48)
    days = settings.refresh_token_expire_days if remember else 1
    expires_at = utcnow() + timedelta(days=days)
    ua = request.headers.get("user-agent", "") if request is not None else ""
    session = UserSession(
        user_id=user.id,
        refresh_token_hash=hash_token(raw_refresh),
        device_label=label or device_label(ua),
        user_agent=ua,
        ip_address=client_ip(request) if request is not None else None,
        expires_at=expires_at,
    )
    db.add(session)
    db.flush()  # assign session.id before minting the access token
    access_token = create_access_token(user.id, session.id, settings)
    return access_token, raw_refresh, expires_at


def _verify_mfa_code(mfa: UserMfa, mfa_code: str | None, recovery_code: str | None) -> bool:
    """Verify and consume a TOTP or recovery code against an enabled UserMfa record."""
    code = (mfa_code or "").strip()
    recovery = (recovery_code or "").strip()
    if code:
        step = verify_totp_step(decrypt_secret(mfa.secret_encrypted), code)
        if step is not None and (mfa.last_totp_step is None or step > mfa.last_totp_step):
            mfa.last_totp_step = step
            mfa.updated_at = utcnow()
            return True
        return False
    if recovery:
        verified, remaining = consume_recovery_code(mfa.recovery_codes_hashed or [], recovery)
        if verified:
            mfa.recovery_codes_hashed = remaining
            mfa.updated_at = utcnow()
            return True
    return False


def _mfa_challenge_response(
    user: User,
    *,
    remember: bool,
    label: str,
    settings: Any,
) -> dict[str, Any]:
    token = create_token(
        {
            "typ": "mfa_challenge",
            "sub": user.id,
            "remember": bool(remember),
            "label": label,
        },
        expires_seconds=300,
        settings=settings,
    )
    return {
        "mfa_required": True,
        "mfa_token": token,
        "detail": "mfa_required",
    }


def _auth_response(
    db: Session,
    user: User,
    request: Request,
    response: Response,
    *,
    remember: bool = True,
    label: str | None = None,
    status_code: int = 200,
) -> dict[str, Any]:
    settings = get_settings()
    access_token, raw_refresh, expires_at = _open_session(
        db, user, request, remember=remember, label=label
    )
    db.commit()
    db.refresh(user)
    csrf = set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=raw_refresh,
        refresh_expires_at=expires_at,
        settings=settings,
    )
    response.status_code = status_code
    response.headers["Cache-Control"] = "no-store"
    return {
        "user": user_out(user, used_bytes=storage_used_bytes(db, user.id)),
        "csrf_token": csrf,
    }


# --------------------------------------------------------------------------- email / password auth


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    enforce_rate_limit(request, "auth:register", 10, 900)
    settings = get_settings()
    response.headers["Cache-Control"] = "no-store"
    email = _normalize_email(payload.email)
    if not bool(get_setting(db, "signup_open", settings.signup_open)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Registration is currently closed. Please try again later.",
        )
    invite_only = bool(get_setting(db, "invite_only", settings.invite_only))
    invite: WorkspaceInvite | None = None
    if invite_only or payload.invite_token:
        if not payload.invite_token:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Registration is invite-only. Ask an administrator for an invite link.",
            )
        invite = _validate_and_load_invite(db, payload.invite_token, email)
    existing = db.scalar(select(User.id).where(User.email == email))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists. Try signing in instead.",
        )
    smtp_configured = is_email_configured(db)
    user = User(
        email=email,
        password_hash=hash_password(payload.password),
        full_name=payload.full_name,
        preferences=Preferences().model_dump(),
        storage_quota_b=settings.default_storage_quota_bytes,
        email_verified=not smtp_configured,
        status="pending_verification" if smtp_configured else "active",
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists. Try signing in instead.",
        )
    if invite is not None:
        _consume_invite_atomically(db, invite, user.id)
    if smtp_configured:
        verify_token = generate_token(32)
        db.add(
            EmailVerificationToken(
                user_id=user.id,
                token_hash=hash_token(verify_token),
                expires_at=utcnow() + timedelta(hours=24),
            )
        )
        record_audit(
            db,
            actor=user,
            action="auth.register_pending_verification",
            target_type="user",
            target_id=user.id,
            after={"email": email},
            request=request,
        )
        db.commit()
        db.refresh(user)
        clear_auth_cookies(response)
        response.status_code = status.HTTP_201_CREATED
        verify_url = f"{settings.frontend_url}/verify-email?token={quote(verify_token)}"
        background_tasks.add_task(send_verification_email, email, verify_url)
        return {
            "verification_required": True,
            "email": email,
            "message": "Account created! Check your inbox and click the verification link to sign in.",
            "user": user_out(user, used_bytes=0),
        }
    return _auth_response(
        db, user, request, response, remember=payload.remember, status_code=status.HTTP_201_CREATED
    )


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    enforce_rate_limit(request, "auth:login", 40, 900)
    email = _normalize_email(payload.email)
    enforce_rate_limit(request, "auth:login:account", 20, 900, suffix=f"{email}:{client_ip(request)}")
    enforce_rate_limit(request, "auth:login:acct_only", 25, 900, suffix=email)
    response.headers["Cache-Control"] = "no-store"
    user = db.scalar(select(User).where(User.email == email))
    password_ok = verify_password(payload.password, user.password_hash if user is not None else None)
    if user is None or not password_ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password. Please check your details and try again.",
        )
    if (user.role or "user") in STAFF_ROLES:
        # Staff accounts cannot sign in on the public user frontend (generic 401 prevents role leakage).
        record_audit(
            db,
            actor=user,
            action="auth.staff_blocked_public_login",
            target_type="user",
            target_id=user.id,
            after={"channel": "password"},
            request=request,
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password. Please check your details and try again.",
        )
    settings = get_settings()
    smtp_configured = is_email_configured(db)
    user_status = getattr(user, "status", "active") or "active"
    if user_status in {"suspended", "deleted"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=account_status_detail(user_status),
        )
    if smtp_configured and (not user.email_verified or user_status == "pending_verification"):
        record_audit(
            db,
            actor=user,
            action="auth.unverified_login_blocked",
            target_type="user",
            target_id=user.id,
            after={"channel": "password"},
            request=request,
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email address before signing in. Check your inbox or request a new verification link.",
            headers={"X-Email-Verification-Required": "1"},
        )
    if user_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=account_status_detail(user_status),
        )
    mfa = db.get(UserMfa, user.id, with_for_update=True)
    if mfa is not None and mfa.enabled:
        if not (payload.mfa_code or "").strip() and not (payload.recovery_code or "").strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="mfa_required",
                headers={"X-MFA-Required": "1"},
            )
        enforce_rate_limit(request, "auth:mfa:account", 10, 900, suffix=user.id)
        if not _verify_mfa_code(mfa, payload.mfa_code, payload.recovery_code):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="That authenticator code isn't valid. Try again or use a recovery code.",
            )
    else:
        if is_mfa_enforced_for(db, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Two-factor authentication must be enabled for your role before signing in.",
            )
    now = utcnow()
    user.last_login_at = now
    user.last_active_at = now
    if user.password_hash and password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)
        user.updated_at = now
    return _auth_response(db, user, request, response, remember=payload.remember)


@router.post("/refresh")
def refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Rotate the refresh token and issue fresh auth cookies."""
    enforce_rate_limit(request, "auth:refresh", 60, 900)
    raw_refresh = request.cookies.get(REFRESH_COOKIE)
    session = find_active_refresh_session(db, raw_refresh)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_EXPIRED_DETAIL,
            headers={"WWW-Authenticate": "Cookie"},
        )
    user = db.get(User, session.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SESSION_EXPIRED_DETAIL)
    now = utcnow()
    if (getattr(user, "status", "active") or "active") != "active":
        session.revoked_at = now
        session.last_used_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=account_status_detail(user.status),
        )

    impersonator_id = session.impersonator_id
    if impersonator_id:
        actor = db.get(User, impersonator_id)
        if actor is None or (actor.status or "active") != "active" or actor.role != "super_admin":
            session.revoked_at = now
            session.last_used_at = now
            db.commit()
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SESSION_EXPIRED_DETAIL)
    else:
        if (user.role or "user") in STAFF_ROLES:
            session.revoked_at = now
            session.last_used_at = now
            db.commit()
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=SESSION_EXPIRED_DETAIL)
        if is_mfa_enforced_for(db, user) and not has_enabled_mfa(db, user.id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Two-factor authentication must be enabled for your role before continuing.",
            )

    # Rotate atomically: only the request that revokes the old session may issue a new one.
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
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_EXPIRED_DETAIL,
            headers={"WWW-Authenticate": "Cookie"},
        )
    settings = get_settings()
    raw_new = generate_token(48)
    expires_at = session.expires_at
    impersonation_minutes = (
        max(1, min(15, int((expires_at - now).total_seconds() // 60) + 1)) if impersonator_id else None
    )
    new_session = UserSession(
        user_id=user.id,
        refresh_token_hash=hash_token(raw_new),
        device_label=session.device_label,
        user_agent=session.user_agent,
        ip_address=client_ip(request),
        expires_at=expires_at,
        impersonator_id=impersonator_id,
    )
    db.add(new_session)
    db.flush()
    if not impersonator_id:
        user.last_active_at = now
    access_token = create_access_token(
        user.id,
        new_session.id,
        settings,
        impersonator_id=impersonator_id,
        expires_minutes=impersonation_minutes,
    )
    db.commit()
    db.refresh(user)
    csrf = set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=raw_new,
        refresh_expires_at=expires_at,
        settings=settings,
    )
    return {
        "user": user_out(user, used_bytes=storage_used_bytes(db, user.id)),
        "csrf_token": csrf,
    }


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    now = utcnow()
    revoked_any = False

    raw_refresh = request.cookies.get(REFRESH_COOKIE)
    if raw_refresh:
        session = db.scalar(
            select(UserSession).where(UserSession.refresh_token_hash == hash_token(raw_refresh))
        )
        if session is not None and session.revoked_at is None:
            session.revoked_at = now
            revoked_any = True

    # Also revoke the session tied to the access cookie, if present.
    access = request.cookies.get(ACCESS_COOKIE)
    if access:
        payload = decode_access_token(access)
        if payload:
            session = db.get(UserSession, payload.get("sid", ""))
            if session is not None and session.revoked_at is None:
                session.revoked_at = now
                revoked_any = True

    if revoked_any:
        db.commit()
    clear_auth_cookies(response)
    return {"ok": True}


@router.post("/forgot-password")
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    enforce_rate_limit(request, "auth:forgot", 10, 900)
    settings = get_settings()
    email = _normalize_email(payload.email)
    enforce_rate_limit(request, "auth:forgot:email", 5, 900, suffix=email)
    generic = "If an account exists for that email, we've sent a password reset link."
    user = db.scalar(select(User).where(User.email == email))
    if user is None or (user.status or "active") in {"suspended", "deleted"} or (user.role or "user") in STAFF_ROLES:
        return {"message": generic}

    now = utcnow()
    # Invalidate any older unused reset tokens for this account.
    db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )

    token = generate_token(32)
    db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(token),
            expires_at=now + timedelta(minutes=RESET_TOKEN_TTL_MINUTES),
        )
    )
    record_audit(
        db,
        actor=user,
        action="auth.password_reset_requested",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    db.commit()

    data: dict[str, Any] = {"message": generic}
    smtp_configured = is_email_configured(db)
    reset_url = f"{settings.frontend_url}/reset-password?token={quote(token)}"
    if smtp_configured:
        background_tasks.add_task(send_password_reset_email, email, reset_url)
    elif not settings.is_production:
        # Local-first mode has no email delivery configured; surface the link directly.
        data["reset_token"] = token
        data["reset_url"] = reset_url
        data["expires_in_minutes"] = RESET_TOKEN_TTL_MINUTES
    return data


@router.post("/reset-password")
def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    enforce_rate_limit(request, "auth:reset", 10, 900)
    settings = get_settings()
    now = utcnow()
    token_hash = hash_token(payload.token)
    reset = db.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
    )
    if reset is None or reset.used_at is not None or reset.expires_at <= now:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_RESET_INVALID_DETAIL)
    consumed = db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.id == reset.id,
            PasswordResetToken.used_at.is_(None),
            PasswordResetToken.expires_at > now,
        )
        .values(used_at=now)
    )
    if consumed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_RESET_INVALID_DETAIL)
    user = db.get(User, reset.user_id)
    if user is None or (user.status or "active") in {"suspended", "deleted"}:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_RESET_INVALID_DETAIL)

    user.password_hash = hash_password(payload.password)
    user.force_password_reset = False
    user.updated_at = now
    # Invalidate any other unused reset tokens for this account.
    db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    # Sign out every existing session and revoke API keys after a password reset.
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    db.execute(
        update(ApiKey)
        .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    record_audit(
        db,
        actor=user,
        action="auth.password_reset",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    db.commit()
    clear_auth_cookies(response)
    if is_email_configured(db):
        background_tasks.add_task(
            send_password_changed_email,
            user.email,
            f"{settings.frontend_url}/forgot-password",
        )
    return {"message": "Your password has been updated. All previous sessions were signed out—sign in with your new password."}


@router.post("/verify-email/request")
def request_email_verification(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "auth:verify:request", 5, 900, suffix=user.id)
    settings = get_settings()
    if user.email_verified:
        return {"message": "Your email address is already verified.", "email_verified": True}
    now = utcnow()
    db.execute(
        update(EmailVerificationToken)
        .where(
            EmailVerificationToken.user_id == user.id,
            EmailVerificationToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    token = generate_token(32)
    db.add(
        EmailVerificationToken(
            user_id=user.id,
            token_hash=hash_token(token),
            expires_at=now + timedelta(hours=24),
        )
    )
    db.commit()
    verify_url = f"{settings.frontend_url}/verify-email?token={quote(token)}"
    data: dict[str, Any] = {"message": "Verification email sent. Check your inbox.", "email_verified": False}
    smtp_configured = is_email_configured(db)
    if smtp_configured:
        background_tasks.add_task(send_verification_email, user.email, verify_url)
        return data
    if not settings.is_production:
        data["verify_token"] = token
        data["verify_url"] = verify_url
    return data


@router.post("/verify-email/resend")
def resend_email_verification(
    payload: ResendVerificationRequest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Unauthenticated resend with strict rate limiting and anti-enumeration response."""
    enforce_rate_limit(request, "auth:verify:resend", 10, 900)
    email = _normalize_email(payload.email)
    enforce_rate_limit(request, "auth:verify:resend:email", 3, 900, suffix=email)
    response.headers["Cache-Control"] = "no-store"
    generic = "If an unverified account exists for that email, we've sent a new verification link."
    user = db.scalar(select(User).where(User.email == email))
    if (
        user is None
        or user.email_verified
        or (user.role or "user") in STAFF_ROLES
        or (user.status or "active") in {"suspended", "deleted"}
    ):
        return {"message": generic}
    settings = get_settings()
    smtp_configured = is_email_configured(db)
    if not smtp_configured:
        return {"message": generic}
    now = utcnow()
    db.execute(
        update(EmailVerificationToken)
        .where(
            EmailVerificationToken.user_id == user.id,
            EmailVerificationToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    token = generate_token(32)
    db.add(
        EmailVerificationToken(
            user_id=user.id,
            token_hash=hash_token(token),
            expires_at=now + timedelta(hours=24),
        )
    )
    record_audit(
        db,
        actor=user,
        action="auth.verify_resend_requested",
        target_type="user",
        target_id=user.id,
        request=request,
    )
    db.commit()
    verify_url = f"{settings.frontend_url}/verify-email?token={quote(token)}"
    background_tasks.add_task(send_verification_email, user.email, verify_url)
    return {"message": generic}


@router.post("/verify-email")
def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    enforce_rate_limit(request, "auth:verify", 20, 900)
    response.headers["Cache-Control"] = "no-store"
    now = utcnow()
    row = db.scalar(
        select(EmailVerificationToken).where(
            EmailVerificationToken.token_hash == hash_token(payload.token)
        )
    )
    if row is None or row.used_at is not None or row.expires_at <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This verification link is invalid or has expired. Request a new one.",
        )
    consumed = db.execute(
        update(EmailVerificationToken)
        .where(
            EmailVerificationToken.id == row.id,
            EmailVerificationToken.used_at.is_(None),
            EmailVerificationToken.expires_at > now,
        )
        .values(used_at=now)
    )
    if consumed.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This verification link is invalid or has expired. Request a new one.",
        )
    user = db.get(User, row.user_id)
    if user is None or (user.status or "active") in {"suspended", "deleted"}:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This verification link is invalid or has expired. Request a new one.",
        )
    was_pending = (user.status or "active") == "pending_verification" or not user.email_verified
    user.email_verified = True
    if user.status == "pending_verification":
        user.status = "active"
    user.updated_at = now
    record_audit(
        db,
        actor=user,
        action="auth.email_verified",
        target_type="user",
        target_id=user.id,
        after={"was_pending": was_pending},
        request=request,
    )
    mfa = db.get(UserMfa, user.id)
    can_auto_login = (
        was_pending
        and (user.role or "user") not in STAFF_ROLES
        and not user.force_password_reset
        and not (mfa is not None and mfa.enabled)
        and not is_mfa_enforced_for(db, user)
    )
    if can_auto_login:
        # Revoke any stale sessions before opening a verified session.
        db.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        user.last_login_at = now
        user.last_active_at = now
        auth_data = _auth_response(db, user, request, response, remember=True)
        return {
            **auth_data,
            "message": "Your email address has been verified! Signing you in…",
            "email_verified": True,
            "auto_signed_in": True,
        }
    db.commit()
    return {
        "message": "Your email address has been verified. You can now sign in.",
        "email_verified": True,
        "auto_signed_in": False,
    }


# --------------------------------------------------------------------------- providers / OAuth


def _google_configured(settings: Any) -> bool:
    return bool(settings.oauth_google_client_id and settings.oauth_google_client_secret)


@router.get("/providers")
def providers() -> dict[str, Any]:
    settings = get_settings()
    return {
        "google": _google_configured(settings),
        "firebase": settings.firebase_configured,
        # Apple sign-in is not implemented yet; never advertise it as available.
        "apple": False,
    }


@router.post("/mfa/challenge")
def mfa_challenge(
    payload: MfaChallengeRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Complete a two-factor challenge initiated by an OAuth or Firebase sign-in."""
    enforce_rate_limit(request, "auth:mfa-challenge", 20, 900)
    settings = get_settings()
    decoded = decode_token(payload.mfa_token, expected_typ="mfa_challenge", settings=settings)
    if decoded is None or not decoded.get("sub"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your two-factor verification challenge has expired. Please sign in again.",
        )
    user = db.get(User, str(decoded["sub"]))
    if user is None or (user.role or "user") in STAFF_ROLES:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your two-factor verification challenge is no longer valid. Please sign in again.",
        )
    if (getattr(user, "status", "active") or "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=account_status_detail(user.status),
        )
    mfa = db.get(UserMfa, user.id, with_for_update=True)
    if mfa is None or not mfa.enabled:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Two-factor authentication is not enabled for this account. Please sign in again.",
        )
    if not (payload.mfa_code or "").strip() and not (payload.recovery_code or "").strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Enter an authenticator code or recovery code to continue.",
        )
    enforce_rate_limit(request, "auth:mfa:account", 10, 900, suffix=user.id)
    if not _verify_mfa_code(mfa, payload.mfa_code, payload.recovery_code):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That authenticator code isn't valid. Try again or use a recovery code.",
        )
    now = utcnow()
    user.last_login_at = now
    user.last_active_at = now
    label = str(decoded.get("label") or "").strip() or None
    return _auth_response(
        db,
        user,
        request,
        response,
        remember=bool(decoded.get("remember", True)),
        label=label,
    )


@router.get("/callback/google")
def google_callback(
    request: Request, response: Response, db: Session = Depends(get_db)
) -> Any:
    """Handle the Google OAuth callback after the user authorizes."""
    enforce_rate_limit(request, "auth:oauth:callback", 30, 900)
    settings = get_settings()
    if not _google_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=_GOOGLE_NOT_CONFIGURED_DETAIL,
        )
    code = request.query_params.get("code")
    if not code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing authorization code from Google.",
        )
    state = request.query_params.get("state")
    stored = decode_oauth_state_token(request.cookies.get(OAUTH_STATE_COOKIE), settings)
    if stored is None:
        return _oauth_error_response(
            HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Your Google sign-in session is missing or has expired. Please try again.",
            ),
            settings,
        )
    if not state or not secrets.compare_digest(str(stored.get("state", "")), str(state)):
        # Do not clear the cookie on state mismatch so a forged callback cannot abort a legitimate flow.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google sign-in could not be verified. Please try again.",
        )
    if stored.get("provider") != "google":
        return _oauth_error_response(
            HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Google sign-in could not be verified. Please try again.",
            ),
            settings,
        )
    _clear_oauth_state_cookie(response, settings)
    try:
        return _google_exchange_code(
            db,
            code,
            request,
            response,
            code_verifier=str(stored["code_verifier"]),
        )
    except HTTPException as exc:
        return _oauth_error_response(exc, settings)


@router.get("/callback/apple")
def apple_callback(
    request: Request, response: Response, db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Apple OAuth callback - not implemented."""
    raise HTTPException(
        status_code=status.HTTP_501_NOT_IMPLEMENTED,
        detail="Continue with Apple sign-in isn't configured on this deployment. Use email and password instead.",
    )


@router.post("/oauth/{provider}")
def oauth(provider: str, payload: OAuthRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, Any]:
    enforce_rate_limit(request, "auth:oauth", 30, 900)
    if provider not in {"google", "apple"}:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown sign-in provider.")
    settings = get_settings()
    if provider == "apple":
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Continue with Apple sign-in isn't configured on this deployment. Use email and password instead.",
        )
    if provider == "google":
        return _google_initiate(request, response, db, settings)
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown sign-in provider.")


@router.post("/firebase")
def firebase_login(
    payload: FirebaseAuthRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Sign in or register using a Firebase Authentication ID token."""
    enforce_rate_limit(request, "auth:firebase", 30, 900)
    from app.services.firebase_auth import (
        FirebaseNotConfigured,
        FirebaseTokenError,
        verify_firebase_id_token,
    )

    settings = get_settings()
    try:
        claims = verify_firebase_id_token(payload.id_token)
    except FirebaseNotConfigured as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
    except FirebaseTokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    email = _normalize_email(str(claims.get("email") or ""))
    if not email:
        raise HTTPException(status_code=400, detail="Firebase did not return an email address.")
    if claims.get("email_verified") is not True:
        raise HTTPException(status_code=400, detail="Firebase did not confirm this email address.")

    firebase_uid = str(claims.get("sub") or claims.get("uid") or "").strip() or None
    safe_picture = validate_avatar_url(claims.get("picture"))
    user = db.scalar(select(User).where(User.email == email))
    invite: WorkspaceInvite | None = None
    if user is None:
        invite_only = bool(get_setting(db, "invite_only", settings.invite_only))
        if invite_only or payload.invite_token:
            if not payload.invite_token:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Registration is invite-only. Ask an administrator for an invite link.",
                )
            invite = _validate_and_load_invite(db, payload.invite_token, email)
        if not bool(get_setting(db, "signup_open", settings.signup_open)):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Sign up is currently closed. Ask an administrator for an invite.",
            )
        if bool(get_setting(db, "maintenance_mode", settings.maintenance_mode)):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The service is temporarily under maintenance. Please try again shortly.",
            )
        full_name = str(claims.get("name") or email).strip()[:160] or email
        prefs = {**Preferences().model_dump(), "oauth_provider": "firebase"}
        if firebase_uid:
            prefs["firebase_uid"] = firebase_uid
        user = User(
            email=email,
            password_hash=None,
            full_name=full_name,
            avatar_url=safe_picture,
            email_verified=True,
            preferences=prefs,
            storage_quota_b=settings.default_storage_quota_bytes,
        )
        db.add(user)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists. Please try signing in again.",
            )
        if invite is not None:
            _consume_invite_atomically(db, invite, user.id)
    else:
        user_status = getattr(user, "status", "active") or "active"
        if user_status in {"suspended", "deleted"}:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=account_status_detail(user_status),
            )
        if (user.role or "user") in STAFF_ROLES:
            record_audit(
                db,
                actor=user,
                action="auth.staff_blocked_public_login",
                target_type="user",
                target_id=user.id,
                after={"channel": "firebase"},
                request=request,
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unable to sign in with this account here.",
            )
        prefs = dict(user.preferences or {})
        existing_uid = prefs.get("firebase_uid")
        if existing_uid and firebase_uid and existing_uid != firebase_uid:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This email is already linked to a different sign-in identity.",
            )
        if user_status == "pending_verification" and not user.email_verified and not existing_uid:
            # Cryptographically verified Firebase ownership reclaims a never-verified signup safely:
            # wipe the unverified password hash and revoke any prior sessions/tokens/keys to block
            # pre-account takeover attacks.
            claim_now = utcnow()
            user.password_hash = None
            user.email_verified = True
            user.status = "active"
            user.force_password_reset = False
            user.updated_at = claim_now
            db.execute(
                update(UserSession)
                .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
                .values(revoked_at=claim_now)
            )
            db.execute(
                update(ApiKey)
                .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
                .values(revoked_at=claim_now)
            )
            db.execute(
                update(EmailVerificationToken)
                .where(
                    EmailVerificationToken.user_id == user.id,
                    EmailVerificationToken.used_at.is_(None),
                )
                .values(used_at=claim_now)
            )
            db.execute(
                update(PasswordResetToken)
                .where(
                    PasswordResetToken.user_id == user.id,
                    PasswordResetToken.used_at.is_(None),
                )
                .values(used_at=claim_now)
            )
            if firebase_uid:
                prefs["firebase_uid"] = firebase_uid
            prefs["oauth_provider"] = "firebase"
            user.preferences = prefs
            record_audit(
                db,
                actor=user,
                action="auth.pending_account_claimed_by_firebase",
                target_type="user",
                target_id=user.id,
                after={"channel": "firebase"},
                request=request,
            )
        elif user_status != "active":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=account_status_detail(user_status),
            )
        elif not user.email_verified:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists. Verify your email or sign in with your password.",
            )
        mfa = db.get(UserMfa, user.id, with_for_update=True)
        if mfa is not None and mfa.enabled:
            if not (payload.mfa_code or "").strip() and not (payload.recovery_code or "").strip():
                return _mfa_challenge_response(
                    user,
                    remember=payload.remember,
                    label="Firebase",
                    settings=settings,
                )
            enforce_rate_limit(request, "auth:mfa:account", 10, 900, suffix=user.id)
            if not _verify_mfa_code(mfa, payload.mfa_code, payload.recovery_code):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="That authenticator code isn't valid. Try again or use a recovery code.",
                )
        else:
            if is_mfa_enforced_for(db, user):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Two-factor authentication must be enabled for your role before signing in.",
                )
        if claims.get("name") and not user.full_name:
            user.full_name = str(claims.get("name"))[:160]
        if safe_picture:
            user.avatar_url = safe_picture
        if firebase_uid:
            prefs["firebase_uid"] = firebase_uid
        prefs.setdefault("oauth_provider", "firebase")
        user.preferences = prefs
        user.updated_at = utcnow()

    now = utcnow()
    user.last_login_at = now
    user.last_active_at = now
    return _auth_response(
        db,
        user,
        request,
        response,
        remember=payload.remember,
        label="Firebase",
    )


def _google_initiate(request: Request, response: Response, db: Session, settings: Any) -> dict[str, Any]:
    """Initiate Google OAuth 2.0 authorization code flow with PKCE.

    Returns an OAuth URL that the frontend should redirect the browser to. The PKCE
    verifier and the anti-CSRF state are bound together in a short-lived signed
    httpOnly cookie so the callback can validate both without server-side state.
    """
    if not _google_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=_GOOGLE_NOT_CONFIGURED_DETAIL,
        )

    # Generate PKCE code verifier and challenge.
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)

    response.set_cookie(
        OAUTH_STATE_COOKIE,
        create_oauth_state_token(state, verifier, provider="google", settings=settings),
        httponly=True,
        max_age=OAUTH_STATE_TTL_SECONDS,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )

    redirect_uri = f"{settings.frontend_url}/auth/callback/google"

    # Build query string manually.
    qs_parts = [
        f"client_id={quote(settings.oauth_google_client_id, safe='')}",
        f"redirect_uri={quote(redirect_uri, safe='')}",
        "response_type=code",
        "scope=openid profile email",
        f"state={quote(state, safe='')}",
        f"code_challenge={challenge}",
        "code_challenge_method=S256",
    ]
    auth_url = f"{GOOGLE_AUTH_URL}?" + "&".join(qs_parts)
    return {"oauth_url": auth_url}


def _google_exchange_code(
    db: Session,
    code: str,
    request: Request,
    response: Response,
    *,
    code_verifier: str,
) -> dict[str, Any]:
    """Exchange the Google authorization code (with PKCE) for tokens and user info."""
    settings = get_settings()
    if not _google_configured(settings):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=_GOOGLE_NOT_CONFIGURED_DETAIL,
        )

    try:
        with httpx.Client(timeout=30.0) as client:
            token_resp = client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": settings.oauth_google_client_id,
                    "client_secret": settings.oauth_google_client_secret,
                    "redirect_uri": f"{settings.frontend_url}/auth/callback/google",
                    "grant_type": "authorization_code",
                    "code_verifier": code_verifier,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if token_resp.status_code != 200:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Google token exchange failed. Please try again.",
                )
            tokens = token_resp.json()
            if not tokens.get("access_token"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Google token exchange failed. Please try again.",
                )

            userinfo_resp = client.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {tokens['access_token']}"},
            )
            if userinfo_resp.status_code != 200:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Google userinfo request failed.",
                )
            userinfo = userinfo_resp.json()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Could not reach Google to complete sign-in. Please try again.",
        )

    email = _normalize_email(userinfo.get("email", ""))
    given_name = userinfo.get("given_name", "")
    family_name = userinfo.get("family_name", "")
    if not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Google did not return an email address."
        )
    if userinfo.get("email_verified") is not True:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Google did not confirm this email address. Verify it with Google and try again.",
        )

    google_sub = str(userinfo.get("sub") or "").strip() or None
    safe_picture = validate_avatar_url(userinfo.get("picture"))
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        if not bool(get_setting(db, "signup_open", settings.signup_open)) or bool(
            get_setting(db, "invite_only", settings.invite_only)
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Sign up is currently closed. Ask an administrator for an invite.",
            )
        if get_setting(db, "maintenance_mode", settings.maintenance_mode):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The service is temporarily under maintenance. Please try again shortly.",
            )
        prefs = {**Preferences().model_dump(), "oauth_provider": "google"}
        if google_sub:
            prefs["google_sub"] = google_sub
        user = User(
            email=email,
            password_hash=None,  # OAuth-only account; use forgot-password to set one
            full_name=(f"{given_name} {family_name}".strip() or email)[:160],
            avatar_url=safe_picture,
            email_verified=True,
            preferences=prefs,
            storage_quota_b=settings.default_storage_quota_bytes,
        )
        db.add(user)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists. Please try signing in again.",
            )
    else:
        if (getattr(user, "status", "active") or "active") != "active":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=account_status_detail(user.status),
            )
        if (user.role or "user") in STAFF_ROLES:
            record_audit(
                db,
                actor=user,
                action="auth.staff_blocked_public_login",
                target_type="user",
                target_id=user.id,
                after={"channel": "google_oauth"},
                request=request,
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unable to sign in with this account here.",
            )
        if not user.email_verified:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email already exists. Verify your email or sign in with your password.",
            )
        prefs = dict(user.preferences or {})
        existing_sub = prefs.get("google_sub")
        if existing_sub and google_sub and existing_sub != google_sub:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This email is already linked to a different Google account.",
            )
        mfa = db.get(UserMfa, user.id)
        if mfa is not None and mfa.enabled:
            return _mfa_challenge_response(
                user,
                remember=True,
                label="Google OAuth",
                settings=settings,
            )
        if is_mfa_enforced_for(db, user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Two-factor authentication must be enabled for your role before signing in.",
            )
        if (given_name or family_name) and not user.full_name:
            user.full_name = (f"{given_name} {family_name}".strip() or user.full_name)[:160]
        if safe_picture:
            user.avatar_url = safe_picture
        if google_sub:
            prefs["google_sub"] = google_sub
        prefs.setdefault("oauth_provider", "google")
        user.preferences = prefs
        user.updated_at = utcnow()

    now = utcnow()
    user.last_login_at = now
    user.last_active_at = now
    access_token, raw_refresh, expires_at = _open_session(
        db, user, request, label="Google OAuth"
    )
    db.commit()
    db.refresh(user)
    csrf = set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=raw_refresh,
        refresh_expires_at=expires_at,
        settings=settings,
    )
    return {
        "user": user_out(user, used_bytes=storage_used_bytes(db, user.id)),
        "csrf_token": csrf,
    }
