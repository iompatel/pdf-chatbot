from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Response

from app.core.config import Settings, get_settings

ACCESS_COOKIE = "pdfchat_access"
REFRESH_COOKIE = "pdfchat_refresh"
CSRF_COOKIE = "pdfchat_csrf"
ADMIN_ACCESS_COOKIE = "pdfchat_admin_access"
ADMIN_REFRESH_COOKIE = "pdfchat_admin_refresh"
ADMIN_CSRF_COOKIE = "pdfchat_admin_csrf"
ADMIN_REFRESH_PREFIX = "adm:"
ADMIN_MFA_SETUP_TTL_SECONDS = 600
OAUTH_STATE_COOKIE = "pdfchat_oauth_state"
OAUTH_STATE_TTL_SECONDS = 600
MFA_CHALLENGE_TTL_SECONDS = 300

_hasher = PasswordHasher()  # Argon2id defaults (RFC 9106 low-memory profile)
_DUMMY_HASH = _hasher.hash("not-a-real-password")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        # Perform a dummy verification so response timing does not reveal missing accounts.
        try:
            _hasher.verify(_DUMMY_HASH, password)
        except (VerificationError, VerifyMismatchError, InvalidHashError):
            pass
        return False
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, VerifyMismatchError, InvalidHashError):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_admin_refresh_token(token: str) -> str:
    return hash_token(f"{ADMIN_REFRESH_PREFIX}{token}")


def generate_token(nbytes: int = 48) -> str:
    return secrets.token_urlsafe(nbytes)


def create_access_token(
    user_id: str,
    session_id: str,
    settings: Settings | None = None,
    *,
    impersonator_id: str | None = None,
    expires_minutes: int | None = None,
) -> str:
    settings = settings or get_settings()
    now = datetime.now(timezone.utc)
    ttl = expires_minutes if expires_minutes is not None else settings.access_token_expire_minutes
    payload: dict[str, Any] = {
        "sub": user_id,
        "sid": session_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
        "type": "access",
    }
    if impersonator_id:
        payload["impersonator_id"] = impersonator_id
    return jwt.encode(payload, settings.secret_key, algorithm="HS256")


def decode_access_token(token: str, settings: Settings | None = None) -> dict[str, Any] | None:
    settings = settings or get_settings()
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "access" or not payload.get("sub") or not payload.get("sid"):
        return None
    return payload


def create_oauth_state_token(
    state: str,
    code_verifier: str,
    *,
    provider: str = "google",
    settings: Settings | None = None,
    ttl_seconds: int = OAUTH_STATE_TTL_SECONDS,
) -> str:
    """Short-lived signed token binding an OAuth state to its PKCE code verifier."""
    settings = settings or get_settings()
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "state": state,
        "code_verifier": code_verifier,
        "provider": provider,
        "type": "oauth_state",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return jwt.encode(payload, settings.secret_key, algorithm="HS256")


def decode_oauth_state_token(token: str | None, settings: Settings | None = None) -> dict[str, Any] | None:
    if not token:
        return None
    settings = settings or get_settings()
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    if (
        payload.get("type") != "oauth_state"
        or not payload.get("state")
        or not payload.get("code_verifier")
    ):
        return None
    return payload


def create_token(
    payload: dict[str, Any],
    *,
    expires_seconds: int = MFA_CHALLENGE_TTL_SECONDS,
    settings: Settings | None = None,
) -> str:
    """Create a short-lived signed JWT carrying arbitrary typed claims."""
    settings = settings or get_settings()
    now = datetime.now(timezone.utc)
    claims: dict[str, Any] = {
        **payload,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=expires_seconds)).timestamp()),
    }
    return jwt.encode(claims, settings.secret_key, algorithm="HS256")


def decode_token(
    token: str | None,
    *,
    expected_typ: str | None = None,
    settings: Settings | None = None,
) -> dict[str, Any] | None:
    """Decode and validate a signed JWT created by create_token."""
    if not token:
        return None
    settings = settings or get_settings()
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    if expected_typ is not None and payload.get("typ") != expected_typ:
        return None
    return payload


def set_auth_cookies(
    response: Response,
    *,
    access_token: str,
    refresh_token: str,
    refresh_expires_at: datetime,
    settings: Settings | None = None,
) -> str:
    settings = settings or get_settings()
    csrf = secrets.token_urlsafe(32)
    access_max_age = settings.access_token_expire_minutes * 60
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    expires_naive = (
        refresh_expires_at.astimezone(timezone.utc).replace(tzinfo=None)
        if refresh_expires_at.tzinfo is not None
        else refresh_expires_at
    )
    refresh_max_age = max(0, int((expires_naive - now_naive).total_seconds()))
    common = {
        "secure": settings.cookie_secure,
        "samesite": "lax",
        "path": "/",
    }
    response.set_cookie(
        ACCESS_COOKIE, access_token, httponly=True, max_age=access_max_age, **common
    )
    response.set_cookie(
        REFRESH_COOKIE, refresh_token, httponly=True, max_age=refresh_max_age, **common
    )
    # Readable by the SPA to echo back in X-CSRF-Token (double-submit cookie pattern).
    response.set_cookie(CSRF_COOKIE, csrf, httponly=False, max_age=refresh_max_age, **common)
    return csrf


def clear_auth_cookies(response: Response, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    common = {"secure": settings.cookie_secure, "samesite": "lax", "path": "/"}
    for name in (ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE):
        response.delete_cookie(name, **common)


def create_admin_access_token(
    user_id: str,
    session_id: str,
    settings: Settings | None = None,
) -> str:
    settings = settings or get_settings()
    now = datetime.now(timezone.utc)
    ttl = max(1, int(settings.admin_access_token_expire_minutes))
    payload: dict[str, Any] = {
        "sub": user_id,
        "sid": session_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
        "type": "admin_access",
        "aud": "admin",
    }
    return jwt.encode(payload, settings.resolved_admin_secret_key, algorithm="HS256")


def decode_admin_access_token(token: str, settings: Settings | None = None) -> dict[str, Any] | None:
    settings = settings or get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.resolved_admin_secret_key,
            algorithms=["HS256"],
            audience="admin",
        )
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "admin_access" or not payload.get("sub") or not payload.get("sid"):
        return None
    return payload


def create_admin_mfa_setup_token(user_id: str, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": user_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ADMIN_MFA_SETUP_TTL_SECONDS)).timestamp()),
        "type": "admin_mfa_setup",
        "aud": "admin_mfa_setup",
    }
    return jwt.encode(payload, settings.resolved_admin_secret_key, algorithm="HS256")


def decode_admin_mfa_setup_token(token: str | None, settings: Settings | None = None) -> dict[str, Any] | None:
    if not token:
        return None
    settings = settings or get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.resolved_admin_secret_key,
            algorithms=["HS256"],
            audience="admin_mfa_setup",
        )
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "admin_mfa_setup" or not payload.get("sub"):
        return None
    return payload


def set_admin_auth_cookies(
    response: Response,
    *,
    access_token: str,
    refresh_token: str,
    refresh_expires_at: datetime,
    settings: Settings | None = None,
) -> str:
    settings = settings or get_settings()
    csrf = secrets.token_urlsafe(32)
    access_max_age = max(60, int(settings.admin_access_token_expire_minutes) * 60)
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    expires_naive = (
        refresh_expires_at.astimezone(timezone.utc).replace(tzinfo=None)
        if refresh_expires_at.tzinfo is not None
        else refresh_expires_at
    )
    refresh_max_age = max(0, int((expires_naive - now_naive).total_seconds()))
    admin_cookie_path = f"{settings.api_prefix}/admin"
    response.set_cookie(
        ADMIN_ACCESS_COOKIE,
        access_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path=admin_cookie_path,
        max_age=access_max_age,
    )
    response.set_cookie(
        ADMIN_REFRESH_COOKIE,
        refresh_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path=admin_cookie_path,
        max_age=refresh_max_age,
    )
    # Readable by the isolated admin SPA origin to echo in X-CSRF-Token.
    response.set_cookie(
        ADMIN_CSRF_COOKIE,
        csrf,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
        max_age=refresh_max_age,
    )
    return csrf


def clear_admin_auth_cookies(response: Response, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    admin_cookie_path = f"{settings.api_prefix}/admin"
    for name in (ADMIN_ACCESS_COOKIE, ADMIN_REFRESH_COOKIE):
        response.delete_cookie(
            name,
            secure=settings.cookie_secure,
            samesite="strict",
            path=admin_cookie_path,
        )
    response.delete_cookie(
        ADMIN_CSRF_COOKIE,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/",
    )
