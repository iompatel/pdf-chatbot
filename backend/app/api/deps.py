from __future__ import annotations

import hmac
import math
from typing import Any

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.rate_limit import limiter
from app.core.security import (
    ACCESS_COOKIE,
    REFRESH_COOKIE,
    decode_access_token,
    hash_token,
    verify_password,
)
from app.models import ADMIN_ROLES, User, UserSession, utcnow

SESSION_EXPIRED_DETAIL = "Your session has expired. Please sign in again."


def client_ip(request: Request) -> str:
    candidate = ""
    if get_settings().trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            candidate = forwarded.split(",")[0].strip()
        if not candidate:
            candidate = request.headers.get("x-real-ip", "").strip()
    if not candidate:
        candidate = request.client.host if request.client else "unknown"
    return candidate[:64] or "unknown"


def device_label(user_agent: str | None) -> str:
    ua = (user_agent or "").strip()
    if not ua:
        return "Unknown device"
    browser = "Browser"
    if "Edg/" in ua or "EdgiOS" in ua:
        browser = "Edge"
    elif "OPR/" in ua or "Opera" in ua:
        browser = "Opera"
    elif "Chrome/" in ua or "CriOS" in ua:
        browser = "Chrome"
    elif "Firefox/" in ua or "FxiOS" in ua:
        browser = "Firefox"
    elif "Safari/" in ua:
        browser = "Safari"
    os_name = ""
    if "iPhone" in ua:
        os_name = "iPhone"
    elif "iPad" in ua:
        os_name = "iPad"
    elif "Android" in ua:
        os_name = "Android"
    elif "Windows" in ua:
        os_name = "Windows"
    elif "Mac OS X" in ua or "Macintosh" in ua:
        os_name = "macOS"
    elif "Linux" in ua:
        os_name = "Linux"
    return f"{browser} on {os_name}" if os_name else browser


def enforce_rate_limit(
    request: Request,
    bucket: str,
    limit: int,
    window_seconds: int,
    *,
    suffix: str = "",
) -> None:
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    ident = suffix or client_ip(request)
    key = f"{bucket}:{ident}"
    retry = limiter.check(key, limit, window_seconds)
    if retry is not None:
        if retry >= 120:
            wait = f"about {math.ceil(retry / 60)} minutes"
        elif retry >= 60:
            wait = "about a minute"
        else:
            wait = f"{retry} seconds"
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many requests. Please try again in {wait}.",
            headers={"Retry-After": str(retry)},
        )


def account_status_detail(status_value: str | None) -> str:
    if status_value == "suspended":
        return "Your account has been suspended. Contact support if you believe this is a mistake."
    if status_value == "deleted":
        return "This account has been deleted."
    if status_value == "pending_verification":
        return "Please verify your email address before continuing."
    return "Your account is not active. Contact support for help."


def _password_reset_gate(request: Request, user: User) -> None:
    if not user.force_password_reset:
        return
    prefix = get_settings().api_prefix
    path = request.url.path
    allowed = (
        path
        in {
            f"{prefix}/me/change-password",
            f"{prefix}/auth/logout",
            f"{prefix}/auth/refresh",
            f"{prefix}/me/sessions",
            f"{prefix}/config/public",
        }
        or (request.method.upper() == "GET" and path in {f"{prefix}/me", f"{prefix}/auth/providers"})
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your administrator requires you to set a new password before continuing.",
        )


def _email_verification_gate(request: Request, db: Session, user: User) -> None:
    if user.email_verified:
        return
    from app.core.config import get_settings
    from app.services.runtime_config import get_setting

    settings = get_settings()
    if not bool(get_setting(db, "smtp_host", settings.smtp_host)):
        return
    prefix = settings.api_prefix
    path = request.url.path
    method = request.method.upper()
    allowed = (
        (method, path)
        in {
            ("GET", f"{prefix}/me"),
            ("GET", f"{prefix}/me/sessions"),
            ("GET", f"{prefix}/mfa/status"),
            ("GET", f"{prefix}/auth/providers"),
            ("GET", f"{prefix}/config/public"),
            ("POST", f"{prefix}/auth/verify-email/request"),
            ("POST", f"{prefix}/me/change-password"),
            ("POST", f"{prefix}/auth/logout"),
            ("POST", f"{prefix}/auth/refresh"),
        }
        or (path.startswith(f"{prefix}/me/sessions") and method in {"GET", "DELETE"})
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email address before continuing. Check your inbox or request a new verification email.",
        )


def _maintenance_blocked(db: Session, user: User) -> bool:
    from app.services.runtime_config import get_setting

    settings = get_settings()
    if user.role in ADMIN_ROLES:
        return False
    return bool(get_setting(db, "maintenance_mode", settings.maintenance_mode))


_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_API_SCOPE_DOMAINS: dict[str, tuple[str, ...]] = {
    "documents": ("/documents", "/collections", "/search", "/compare", "/saved"),
    "chat": ("/conversations",),
    "quiz": ("/quiz", "/flashcards"),
}


def _check_api_key_scopes(request: Request, scopes: list[str]) -> None:
    allowed = {str(scope).strip().lower() for scope in scopes or [] if str(scope).strip()}
    path = request.url.path
    prefix = get_settings().api_prefix
    if path.startswith(prefix):
        path = path[len(prefix):] or "/"
    if (
        path.startswith(("/mfa", "/auth", "/admin", "/developer"))
        or (path.startswith("/me") and request.method.upper() not in _SAFE_METHODS)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action requires a signed-in browser session, not an API key.",
        )
    domain = next(
        (scope for scope, prefixes in _API_SCOPE_DOMAINS.items() if any(path.startswith(p) for p in prefixes)),
        None,
    )
    if request.method.upper() in _SAFE_METHODS:
        ok = "read" in allowed or "write" in allowed or (domain in allowed)
    else:
        ok = "write" in allowed or (domain in allowed)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This API key does not have permission for this request.",
        )


def _api_key_user(request: Request) -> User:
    from app.models import ApiKey

    # Account-security and key-management routes stay cookie-session only.

    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Please sign in to continue.",
            headers={"WWW-Authenticate": "Cookie"},
        )
    raw = header[7:].strip()
    if not raw.startswith("pfc_"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = raw.split("_")
    prefix = "_".join(parts[:2]) if len(parts) >= 3 else raw
    now = utcnow()
    db = SessionLocal()
    try:
        key = db.scalar(select(ApiKey).where(ApiKey.prefix == prefix))
        if key is None or key.revoked_at is not None or (key.expires_at is not None and key.expires_at <= now):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or revoked API key.")
        if not hmac.compare_digest(key.key_hash, hash_token(raw)):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key.")
        user = db.get(User, key.user_id)
        if user is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key.")
        if (user.status or "active") != "active":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=account_status_detail(user.status),
            )
        if _maintenance_blocked(db, user):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The service is temporarily under maintenance. Please try again shortly.",
            )
        scopes = list(key.scopes or [])
        _check_api_key_scopes(request, scopes)
        if key.last_used_at is None or (now - key.last_used_at).total_seconds() >= 60:
            key.last_used_at = now
            user.last_active_at = now
            db.commit()
        _password_reset_gate(request, user)
        _email_verification_gate(request, db, user)
        request.state.api_key_id = key.id
        request.state.api_key_scopes = scopes
        request.state.user_id = user.id
        request.state.impersonator_id = None
        db.expunge(user)
        return user
    finally:
        db.close()


def get_current_user(request: Request) -> User:
    """Resolve the authenticated user from the httpOnly access cookie or an API key.

    Uses its own short-lived DB session so long-lived streaming responses never pin a request
    session open for the duration of the stream.
    """
    token = request.cookies.get(ACCESS_COOKIE)
    if not token:
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            return _api_key_user(request)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Please sign in to continue.",
            headers={"WWW-Authenticate": "Cookie"},
        )
    payload = decode_access_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_EXPIRED_DETAIL,
            headers={"WWW-Authenticate": "Cookie"},
        )
    now = utcnow()
    db = SessionLocal()
    try:
        session = db.get(UserSession, payload["sid"])
        if session is None or session.user_id != payload["sub"]:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=SESSION_EXPIRED_DETAIL,
                headers={"WWW-Authenticate": "Cookie"},
            )
        user = db.get(User, payload["sub"])
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=SESSION_EXPIRED_DETAIL,
                headers={"WWW-Authenticate": "Cookie"},
            )
        # Account-status checks come before session validity so suspended/deleted accounts
        # always receive a clear 403 (even after their sessions were revoked).
        if (user.status or "active") != "active":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=account_status_detail(user.status),
            )
        if _maintenance_blocked(db, user):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The service is temporarily under maintenance. Please try again shortly.",
            )
        if session.revoked_at is not None or session.expires_at <= now:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=SESSION_EXPIRED_DETAIL,
                headers={"WWW-Authenticate": "Cookie"},
            )
        # Track activity without writing on every single request.
        if user.last_active_at is None or (now - user.last_active_at).total_seconds() >= 60:
            user.last_active_at = now
            db.commit()
        _password_reset_gate(request, user)
        _email_verification_gate(request, db, user)
        request.state.session_id = session.id
        request.state.user_id = user.id
        claimed_impersonator = payload.get("impersonator_id")
        request.state.impersonator_id = (
            claimed_impersonator
            if claimed_impersonator and session.impersonator_id == claimed_impersonator
            else None
        )
        # Detach so attribute access keeps working after the session closes.
        db.expunge(user)
        return user
    finally:
        db.close()


# --------------------------------------------------------------------------- RBAC / admin guards


def require_role(*allowed_roles: str):
    """Dependency factory restricting a route to the listed roles."""
    allowed = frozenset(allowed_roles)

    def _dependency(user: User = Depends(get_current_user)) -> User:
        if (user.role or "user") not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to access this resource.",
            )
        return user

    return _dependency


require_moderator = require_role("moderator", "admin", "super_admin")
require_admin = require_role("admin", "super_admin")
require_super_admin = require_role("super_admin")


def manageable_owner_clause(actor: User, owner_column):
    """SQL predicate limiting rows to owners the actor is allowed to manage."""
    if (actor.role or "user") == "super_admin":
        return None
    if (actor.role or "user") == "admin":
        return owner_column.not_in(select(User.id).where(User.role.in_(ADMIN_ROLES)))
    return owner_column.in_(select(User.id).where(User.role == "user"))


def reject_impersonation(request: Request) -> None:
    if getattr(request.state, "impersonator_id", None):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action can't be performed while impersonating another account.",
        )


def enforce_not_self_lockout(actor: User, target_id: str, *, action: str = "modify") -> None:
    if actor.id != target_id:
        return
    messages = {
        "suspend": "You can't suspend your own account.",
        "activate": "You can't change the status of your own account here.",
        "delete": "You can't delete your own account.",
        "demote": "You can't change your own role.",
    }
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=messages.get(action, "You can't perform this action on your own account."),
    )


def enforce_last_super_admin(
    db: Session,
    target: User,
    *,
    new_role: str | None = None,
    new_status: str | None = None,
) -> None:
    """Refuse to demote/suspend/delete the final active super admin."""
    if target.role != "super_admin" or (target.status or "active") != "active":
        return
    losing_super = (new_role is not None and new_role != "super_admin") or (
        new_status is not None and new_status != "active"
    )
    if not losing_super:
        return
    # Lock the active super-admin rows so two concurrent demotions can't both pass the check.
    others = [
        row
        for row in db.scalars(
            select(User.id)
            .where(
                User.role == "super_admin",
                User.status == "active",
                User.id != target.id,
            )
            .with_for_update()
        ).all()
    ]
    if not others:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="At least one active super admin must remain.",
        )


def ensure_super_admin_for_role_change(
    actor: User,
    *,
    old_role: str | None = None,
    new_role: str | None = None,
) -> None:
    """Only a super admin may grant, revoke, or create admin / super_admin roles."""
    if actor.role == "super_admin":
        return
    if (old_role in ADMIN_ROLES) or (new_role in ADMIN_ROLES):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a super admin can promote, demote, or create admin accounts.",
        )


def confirm_admin_credentials(actor: User, password: str | None) -> None:
    """Step-up confirmation for destructive admin actions.

    Password accounts must re-enter their password. Passwordless (OAuth/Firebase)
    accounts have no password to check, so they must type their account email.
    """
    if actor.password_hash:
        if not password or not verify_password(password, actor.password_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Password confirmation failed.",
            )
        return
    if not password or password.strip().lower() != (actor.email or "").strip().lower():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Type your account email to confirm this action.",
        )


def ensure_can_manage_user(actor: User, target: User) -> None:
    """Admins can't manage super admins; moderators can't manage privileged accounts."""
    if actor.role == "super_admin" or actor.id == target.id:
        return
    if actor.role == "admin":
        if target.role in ADMIN_ROLES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only a super admin can manage admin accounts.",
            )
        return
    if actor.role == "moderator":
        if target.role != "user":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Moderators can only moderate standard user accounts.",
            )
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not allowed.")


def find_active_refresh_session(db: Session, raw_token: str | None) -> UserSession | None:
    if not raw_token:
        return None
    session = db.scalar(select_session_by_hash(db, hash_token(raw_token)))
    if session is None or session.revoked_at is not None or session.expires_at <= utcnow():
        return None
    return session


def select_session_by_hash(db: Session, token_hash: str) -> Any:
    return select(UserSession).where(UserSession.refresh_token_hash == token_hash)
