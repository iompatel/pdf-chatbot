from __future__ import annotations

import hmac
import ipaddress
import math
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.rate_limit import limiter
from app.core.security import (
    ACCESS_COOKIE,
    ADMIN_ACCESS_COOKIE,
    REFRESH_COOKIE,
    decode_access_token,
    decode_admin_access_token,
    hash_token,
    verify_password,
)
from app.models import ADMIN_ROLES, STAFF_ROLES, User, UserMfa, UserSession, utcnow

SESSION_EXPIRED_DETAIL = "Your session has expired. Please sign in again."


def _parse_ip(raw: str | None) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


def _trusted_proxy_networks(settings: Any) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    raw = str(getattr(settings, "trusted_proxy_cidrs", "") or "").strip()
    if not raw:
        return []
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return nets


def client_ip(request: Request) -> str:
    settings = get_settings()
    peer_raw = request.client.host if request.client else ""
    peer_ip = _parse_ip(peer_raw)
    if settings.trust_proxy_headers:
        trusted_nets = _trusted_proxy_networks(settings)
        # Fail closed: without configured trusted proxy networks, ignore forwarding headers.
        if trusted_nets and peer_ip is not None:
            peer_obj = ipaddress.ip_address(peer_ip)
            if any(peer_obj in net for net in trusted_nets):
                forwarded = request.headers.get("x-forwarded-for", "")
                if forwarded:
                    valid_hops = [
                        parsed
                        for part in forwarded.split(",")
                        if (parsed := _parse_ip(part)) is not None
                    ]
                    if valid_hops:
                        try:
                            max_trusted_hops = max(1, int(getattr(settings, "trusted_proxy_hops", 1) or 1))
                        except (TypeError, ValueError):
                            max_trusted_hops = 1
                        skipped_trusted = 0
                        for hop in reversed(valid_hops):
                            hop_obj = ipaddress.ip_address(hop)
                            if any(hop_obj in net for net in trusted_nets):
                                if skipped_trusted < max_trusted_hops:
                                    skipped_trusted += 1
                                    continue
                                return hop[:64]
                            return hop[:64]
                        return valid_hops[0][:64]
                real_ip = _parse_ip(request.headers.get("x-real-ip"))
                if real_ip is not None:
                    return real_ip[:64]
    if peer_ip is not None:
        return peer_ip[:64]
    return (peer_raw.strip()[:64] if peer_raw else "") or "unknown"


def validate_avatar_url(raw: str | None) -> str | None:
    """Validate an avatar URL to safe http(s) syntax without CSS/HTML breakout chars."""
    text = (raw or "").strip()
    if not text:
        return None
    if len(text) > 500:
        return None
    if any(ch in text for ch in (" ", "\t", "\r", "\n", '"', "'", "\\", "<", ">", "(", ")")):
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    return text


def _normalized_path(path: str) -> str:
    cleaned = "/" + "/".join(part for part in (path or "/").split("/") if part)
    return cleaned


def is_mfa_enforced_for(db: Session, user: User) -> bool:
    from app.services.runtime_config import get_setting

    raw = str(get_setting(db, "enforce_mfa_roles", get_settings().enforce_mfa_roles) or "")
    roles = {r.strip() for r in raw.split(",") if r.strip()}
    if not roles:
        return False
    return (user.role or "user") in roles or "*" in roles


def has_enabled_mfa(db: Session, user_id: str) -> bool:
    row = db.get(UserMfa, user_id)
    return bool(row is not None and row.enabled)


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
    prefix = _normalized_path(get_settings().api_prefix)
    path = _normalized_path(request.url.path)
    method = request.method.upper()
    allowed = (
        (method, path)
        in {
            ("POST", f"{prefix}/me/change-password"),
            ("POST", f"{prefix}/me/change-password/request-link"),
            ("POST", f"{prefix}/auth/logout"),
            ("POST", f"{prefix}/auth/refresh"),
            ("POST", f"{prefix}/admin/impersonation/stop"),
            ("GET", f"{prefix}/me"),
            ("GET", f"{prefix}/me/sessions"),
            ("GET", f"{prefix}/mfa/status"),
            ("GET", f"{prefix}/auth/providers"),
            ("GET", f"{prefix}/config/public"),
        }
        or (path.startswith(f"{prefix}/me/sessions/") and method == "DELETE")
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your administrator requires you to set a new password before continuing.",
        )


def _email_verification_gate(request: Request, db: Session, user: User) -> None:
    if user.email_verified:
        return
    from app.services.runtime_config import get_setting

    settings = get_settings()
    if not bool(get_setting(db, "smtp_host", settings.smtp_host)):
        return
    prefix = _normalized_path(settings.api_prefix)
    path = _normalized_path(request.url.path)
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
            ("POST", f"{prefix}/me/change-password/request-link"),
            ("POST", f"{prefix}/auth/logout"),
            ("POST", f"{prefix}/auth/refresh"),
            ("POST", f"{prefix}/admin/impersonation/stop"),
        }
        or (path.startswith(f"{prefix}/me/sessions/") and method == "DELETE")
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email address before continuing. Check your inbox or request a new verification email.",
        )


def _mfa_policy_gate(request: Request, db: Session, user: User, *, is_api_key: bool = False) -> None:
    if not is_mfa_enforced_for(db, user):
        return
    if has_enabled_mfa(db, user.id):
        return
    if not is_api_key:
        prefix = _normalized_path(get_settings().api_prefix)
        path = _normalized_path(request.url.path)
        method = request.method.upper()
        allowed = (method, path) in {
            ("GET", f"{prefix}/me"),
            ("GET", f"{prefix}/mfa/status"),
            ("POST", f"{prefix}/mfa/setup"),
            ("POST", f"{prefix}/mfa/enable"),
            ("POST", f"{prefix}/auth/logout"),
            ("GET", f"{prefix}/auth/providers"),
            ("GET", f"{prefix}/config/public"),
            ("POST", f"{prefix}/admin/impersonation/stop"),
        }
        if allowed:
            return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Two-factor authentication must be enabled for your role before continuing.",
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
    path = _normalized_path(request.url.path)
    prefix = _normalized_path(get_settings().api_prefix)
    if path.startswith(prefix):
        path = _normalized_path(path[len(prefix):] or "/")
    path_lower = path.lower()
    if (
        path_lower.startswith(("/mfa", "/auth", "/admin", "/developer", "/me/export", "/me/sessions"))
        or (path_lower.startswith("/me") and request.method.upper() not in _SAFE_METHODS)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action requires a signed-in browser session, not an API key.",
        )
    domain = next(
        (scope for scope, prefixes in _API_SCOPE_DOMAINS.items() if any(path_lower.startswith(p) for p in prefixes)),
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
        api_row = db.execute(
            select(ApiKey, User)
            .join(User, User.id == ApiKey.user_id)
            .where(ApiKey.prefix == prefix)
        ).one_or_none()
        if api_row is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or revoked API key.")
        key, user = api_row
        if key.revoked_at is not None or (key.expires_at is not None and key.expires_at <= now):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or revoked API key.")
        if not hmac.compare_digest(key.key_hash, hash_token(raw)):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key.")
        if (user.role or "user") in STAFF_ROLES:
            # Staff accounts must use the isolated Admin Console; API keys cannot bypass it.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=SESSION_EXPIRED_DETAIL,
                headers={"WWW-Authenticate": "Bearer"},
            )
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
        _mfa_policy_gate(request, db, user, is_api_key=True)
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
        row = db.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(UserSession.id == payload["sid"], UserSession.user_id == payload["sub"])
        ).one_or_none()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=SESSION_EXPIRED_DETAIL,
                headers={"WWW-Authenticate": "Cookie"},
            )
        session, user = row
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
        if (user.role or "user") in STAFF_ROLES and not session.impersonator_id:
            # Staff accounts (moderator, admin, super_admin) must use the isolated Admin Console.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=SESSION_EXPIRED_DETAIL,
                headers={"WWW-Authenticate": "Cookie"},
            )
        claimed_impersonator = payload.get("impersonator_id")
        if session.impersonator_id:
            if claimed_impersonator != session.impersonator_id:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=SESSION_EXPIRED_DETAIL,
                    headers={"WWW-Authenticate": "Cookie"},
                )
            impersonator = db.get(User, session.impersonator_id)
            if (
                impersonator is None
                or (impersonator.status or "active") != "active"
                or impersonator.role != "super_admin"
            ):
                session.revoked_at = now
                db.commit()
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=SESSION_EXPIRED_DETAIL,
                    headers={"WWW-Authenticate": "Cookie"},
                )
            effective_impersonator: str | None = session.impersonator_id
        else:
            effective_impersonator = None
        # Track activity without writing on every single request (skip for impersonated sessions).
        if not effective_impersonator and (
            user.last_active_at is None or (now - user.last_active_at).total_seconds() >= 60
        ):
            user.last_active_at = now
            db.commit()
        _password_reset_gate(request, user)
        _email_verification_gate(request, db, user)
        _mfa_policy_gate(request, db, user, is_api_key=False)
        request.state.session_id = session.id
        request.state.user_id = user.id
        request.state.impersonator_id = effective_impersonator
        # Detach so attribute access keeps working after the session closes.
        db.expunge(user)
        return user
    finally:
        db.close()


# --------------------------------------------------------------------------- isolated admin auth & RBAC


def check_admin_ip_allowlist(request: Request, settings: Any = None) -> None:
    """Enforce optional ADMIN_IP_ALLOWLIST (comma-separated IPs or CIDRs)."""
    settings = settings or get_settings()
    entries = settings.admin_ip_allowlist_entries
    if not entries:
        return
    ip_str = client_ip(request)
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
    for raw in entries:
        try:
            net = ipaddress.ip_network(raw, strict=False)
            if addr in net:
                return
        except ValueError:
            continue
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")


def check_admin_origin(request: Request, settings: Any = None) -> None:
    """Allow only configured Admin Console origins when an Origin header is supplied."""
    settings = settings or get_settings()
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        return
    if origin not in settings.admin_cors_origin_list:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Origin not allowed.")


def get_current_admin_user(request: Request) -> User:
    """Authenticate strictly via isolated admin cookies signed with ADMIN_SECRET_KEY."""
    settings = get_settings()
    if not settings.admin_login_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin access is temporarily disabled.",
        )
    check_admin_ip_allowlist(request, settings)
    check_admin_origin(request, settings)
    if settings.is_production and not settings.admin_secret_configured:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin authentication is not configured.",
        )
    token = request.cookies.get(ADMIN_ACCESS_COOKIE)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_EXPIRED_DETAIL,
            headers={"WWW-Authenticate": "Cookie"},
        )
    payload = decode_admin_access_token(token, settings)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=SESSION_EXPIRED_DETAIL,
            headers={"WWW-Authenticate": "Cookie"},
        )
    now = utcnow()
    db = SessionLocal()
    try:
        if settings.admin_require_mfa:
            admin_row = db.execute(
                select(UserSession, User, UserMfa.enabled)
                .join(User, User.id == UserSession.user_id)
                .outerjoin(UserMfa, UserMfa.user_id == User.id)
                .where(UserSession.id == payload["sid"], UserSession.user_id == payload["sub"])
            ).one_or_none()
        else:
            pair = db.execute(
                select(UserSession, User)
                .join(User, User.id == UserSession.user_id)
                .where(UserSession.id == payload["sid"], UserSession.user_id == payload["sub"])
            ).one_or_none()
            admin_row = (pair[0], pair[1], None) if pair is not None else None
        if admin_row is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=SESSION_EXPIRED_DETAIL,
                headers={"WWW-Authenticate": "Cookie"},
            )
        session, user, mfa_enabled = admin_row
        if (
            session.revoked_at is not None
            or session.expires_at <= now
            or session.impersonator_id is not None
            or (user.status or "active") != "active"
            or (user.role or "user") not in STAFF_ROLES
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=SESSION_EXPIRED_DETAIL,
                headers={"WWW-Authenticate": "Cookie"},
            )
        if settings.admin_require_mfa and not bool(mfa_enabled):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Two-factor authentication must be enabled to access the Admin Console.",
            )
        if user.last_active_at is None or (now - user.last_active_at).total_seconds() >= 60:
            user.last_active_at = now
            db.commit()
        request.state.admin_session_id = session.id
        request.state.admin_user_id = user.id
        request.state.session_id = session.id
        request.state.user_id = user.id
        request.state.impersonator_id = None
        db.expunge(user)
        return user
    finally:
        db.close()


def require_role(*allowed_roles: str):
    """Dependency factory restricting an admin route to the listed staff roles."""
    allowed = frozenset(allowed_roles)

    def _dependency(user: User = Depends(get_current_admin_user)) -> User:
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
            .order_by(User.id.asc())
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
