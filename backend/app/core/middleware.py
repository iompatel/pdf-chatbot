from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from urllib.parse import unquote

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.security import ACCESS_COOKIE, CSRF_COOKIE, REFRESH_COOKIE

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

        if method in UNSAFE_METHODS:
            prefix = settings.api_prefix
            exempt_exact = {path_item.replace("/api/v1", prefix) for path_item in EXEMPT_EXACT}
            exempt_prefixes = tuple(path_item.replace("/api/v1", prefix) for path_item in EXEMPT_PREFIXES)
            exempt = path in exempt_exact or path.startswith(exempt_prefixes)
            if path.startswith(prefix + "/") and not exempt:
                cookies = parse_cookie_header(headers.get("cookie", ""))
                if cookies.get(ACCESS_COOKIE) or cookies.get(REFRESH_COOKIE):
                    cookie_token = cookies.get(CSRF_COOKIE, "")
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
                existing = {k.lower() for k, _ in message.get("headers", [])}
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
                        message.setdefault("headers", []).append((key, value))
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
        if scope["type"] == "http":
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
