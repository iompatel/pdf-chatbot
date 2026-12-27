from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from urllib.parse import unquote

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.security import (
    ACCESS_COOKIE,
    ADMIN_ACCESS_COOKIE,
    ADMIN_CSRF_COOKIE,
    ADMIN_REFRESH_COOKIE,
    CSRF_COOKIE,
    REFRESH_COOKIE,
)

logger = logging.getLogger(__name__)

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
EXEMPT_EXACT = {
    "/api/v1/auth/login",
    "/api/v1/auth/register",
    "/api/v1/auth/firebase",
    "/api/v1/auth/mfa/challenge",
    "/api/v1/auth/forgot-password",
    "/api/v1/auth/reset-password",
    "/api/v1/auth/verify-email",
    "/api/v1/admin/auth/login",
    "/api/v1/admin/auth/mfa/setup",
    "/api/v1/admin/auth/mfa/enable",
}
EXEMPT_PREFIXES = ("/api/v1/auth/oauth/",)


def parse_cookie_header(header: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in (header or "").split(";"):
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        key = key.strip()
        if key:
            cookies[key] = unquote(value.strip())
    return cookies


class SecurityMiddleware:
    """Pure-ASGI CSRF protection (double-submit cookie) + baseline security headers.

    Implemented as raw ASGI (not BaseHTTPMiddleware) so SSE streams pass through untouched.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        method: str = scope.get("method", "GET").upper()
        headers: dict[str, str] = {}
        cookie_parts: list[str] = []
        for raw_key, raw_value in scope.get("headers", []):
            key = raw_key.decode("latin-1").lower()
            value = raw_value.decode("latin-1")
            if key == "cookie":
                cookie_parts.append(value)
            else:
                headers[key] = value
        if cookie_parts:
            headers["cookie"] = "; ".join(cookie_parts)

        from app.core.config import get_settings

        settings = get_settings()
        forwarded_proto = (
            headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
            if settings.trust_proxy_headers
            else ""
        )
        is_https = (
            str(scope.get("scheme", "")).lower() == "https"
            or forwarded_proto == "https"
            or bool(settings.cookie_secure)
        )

        prefix = settings.api_prefix
        admin_prefix = f"{prefix}/admin"
        is_admin_path = path == admin_prefix or path.startswith(admin_prefix + "/")
        origin = headers.get("origin", "").strip().rstrip("/")

        if is_admin_path:
            allowed_admin_origins = settings.admin_cors_origin_list
            if origin and origin not in allowed_admin_origins:
                body = json.dumps({"detail": "Origin not allowed."}).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                            (b"cache-control", b"no-store"),
                            (b"x-robots-tag", b"noindex, nofollow"),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
            if method == "OPTIONS" and origin in allowed_admin_origins:
                cors_headers = [
                    (b"access-control-allow-origin", origin.encode("utf-8")),
                    (b"access-control-allow-credentials", b"true"),
                    (b"access-control-allow-methods", b"GET, POST, PUT, PATCH, DELETE, OPTIONS, HEAD"),
                    (b"access-control-allow-headers", b"Content-Type, X-CSRF-Token, X-Request-ID, Accept"),
                    (b"access-control-expose-headers", b"X-MFA-Required, X-MFA-Setup-Required, X-Request-ID"),
                    (b"vary", b"Origin"),
                    (b"cache-control", b"no-store"),
                    (b"x-robots-tag", b"noindex, nofollow"),
                ]
                await send({"type": "http.response.start", "status": 204, "headers": cors_headers})
                await send({"type": "http.response.body", "body": b""})
                return

        if method in UNSAFE_METHODS:
            exempt_exact = {path_item.replace("/api/v1", prefix) for path_item in EXEMPT_EXACT}
            exempt_prefixes = tuple(path_item.replace("/api/v1", prefix) for path_item in EXEMPT_PREFIXES)
            exempt = path in exempt_exact or path.startswith(exempt_prefixes)
            if path.startswith(prefix + "/") and not exempt:
                cookies = parse_cookie_header(headers.get("cookie", ""))
                is_impersonation_stop = path == f"{admin_prefix}/impersonation/stop"
                if is_admin_path and not is_impersonation_stop:
                    has_session_cookie = bool(
                        cookies.get(ADMIN_ACCESS_COOKIE) or cookies.get(ADMIN_REFRESH_COOKIE)
                    )
                    cookie_token = cookies.get(ADMIN_CSRF_COOKIE, "")
                else:
                    has_session_cookie = bool(
                        cookies.get(ACCESS_COOKIE) or cookies.get(REFRESH_COOKIE)
                    )
                    cookie_token = cookies.get(CSRF_COOKIE, "")
                if has_session_cookie:
                    header_token = headers.get("x-csrf-token", "")
                    if (
                        not cookie_token
                        or not header_token
                        or not secrets.compare_digest(
                            cookie_token.encode("utf-8"),
                            header_token.encode("utf-8"),
                        )
                    ):
                        body = json.dumps(
                            {
                                "detail": "Security check failed (CSRF token missing or invalid). Refresh the page and try again."
                            }
                        ).encode("utf-8")
                        await send(
                            {
                                "type": "http.response.start",
                                "status": 403,
                                "headers": [
                                    (b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode()),
                                    (b"cache-control", b"no-store"),
                                ],
                            }
                        )
                        await send({"type": "http.response.body", "body": body})
                        return

        async def send_with_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers", []))
                if is_admin_path:
                    # Strip any CORS headers emitted by CORSMiddleware for non-admin origins.
                    raw_headers = [
                        (k, v)
                        for k, v in raw_headers
                        if k.lower()
                        not in {
                            b"access-control-allow-origin",
                            b"access-control-allow-credentials",
                            b"cache-control",
                            b"pragma",
                        }
                    ]
                    if origin and origin in settings.admin_cors_origin_list:
                        raw_headers.append((b"access-control-allow-origin", origin.encode("utf-8")))
                        raw_headers.append((b"access-control-allow-credentials", b"true"))
                        raw_headers.append((b"vary", b"Origin"))
                    raw_headers.extend(
                        [
                            (b"cache-control", b"no-store"),
                            (b"pragma", b"no-cache"),
                            (b"x-robots-tag", b"noindex, nofollow"),
                        ]
                    )
                existing = {k.lower() for k, _ in raw_headers}
                extra = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
                ]
                if is_https:
                    extra.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                for key, value in extra:
                    if key not in existing:
                        raw_headers.append((key, value))
                message["headers"] = raw_headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RuntimeConfigMiddleware:
    """Refresh DB-backed runtime settings periodically so every API process sees admin changes."""

    def __init__(self, app: ASGIApp, interval: float = 5.0) -> None:
        self.app = app
        self.interval = interval
        self._next_check = 0.0
        self._lock = asyncio.Lock()

    @staticmethod
    def _refresh() -> None:
        from app.core.config import get_settings
        from app.core.db import SessionLocal
        from app.services.runtime_config import apply_runtime_overrides

        if get_settings().environment.lower() == "test":
            return
        db = SessionLocal()
        try:
            apply_runtime_overrides(db)
        except Exception:
            logger.warning("Failed to refresh runtime configuration overrides", exc_info=True)
        finally:
            db.close()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("path") != "/livez":
            should_refresh = False
            now = time.monotonic()
            if now >= self._next_check:
                async with self._lock:
                    now = time.monotonic()
                    if now >= self._next_check:
                        self._next_check = now + self.interval
                        should_refresh = True
            if should_refresh:
                await asyncio.to_thread(self._refresh)
        await self.app(scope, receive, send)
