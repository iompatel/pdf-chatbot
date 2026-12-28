from __future__ import annotations

import asyncio
import gzip
import json
import logging
import secrets
import time
from urllib.parse import unquote

from starlette.types import ASGIApp, Message, Receive, Scope, Send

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
    "/api/v1/auth/verify-email/resend",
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


_BASELINE_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=(), payment=(), usb=()"),
)
_HSTS_HEADER: tuple[bytes, bytes] = (b"strict-transport-security", b"max-age=31536000; includeSubDomains")
_ADMIN_STRIP_HEADERS = frozenset(
    {
        b"access-control-allow-origin",
        b"access-control-allow-credentials",
        b"cache-control",
        b"pragma",
    }
)
_ADMIN_NO_INDEX_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"cache-control", b"no-store"),
    (b"pragma", b"no-cache"),
    (b"x-robots-tag", b"noindex, nofollow"),
)

_COMPRESSIBLE_MEDIA_TYPES = frozenset(
    {
        "application/json",
        "text/plain",
        "text/csv",
        "text/markdown",
        "text/xml",
        "application/xml",
    }
)
_NO_GZIP_SUFFIXES = ("/messages", "/regenerate", "/events", "/file", "/bulk-zip")


def _accepts_gzip(header_value: str) -> bool:
    """Return True if Accept-Encoding permits gzip (respecting explicit gzip;q=0)."""
    if not header_value:
        return False
    lowered = header_value.lower()
    if "gzip" not in lowered:
        return False
    wildcard_q: float | None = None
    gzip_q: float | None = None
    for part in lowered.split(","):
        item = part.strip()
        if not item:
            continue
        encoding, _, params = item.partition(";")
        encoding = encoding.strip()
        q = 1.0
        if params:
            for param in params.split(";"):
                k, _, v = param.strip().partition("=")
                if k.strip() == "q":
                    try:
                        q = float(v.strip())
                    except ValueError:
                        q = 0.0
                    break
        if encoding == "gzip":
            gzip_q = q
        elif encoding == "*":
            wildcard_q = q
    if gzip_q is not None:
        return gzip_q > 0
    if wildcard_q is not None:
        return wildcard_q > 0
    return False


def _is_compressible_content_type(raw_ct: str) -> bool:
    if not raw_ct:
        return False
    media_type = raw_ct.split(";", 1)[0].strip().lower()
    if media_type == "text/event-stream":
        return False
    return media_type in _COMPRESSIBLE_MEDIA_TYPES or media_type.endswith("+json")


def _merge_vary_headers(headers: list[tuple[bytes, bytes]], extra_token: str) -> list[tuple[bytes, bytes]]:
    tokens: list[str] = []
    seen: set[str] = set()
    new_headers: list[tuple[bytes, bytes]] = []
    for k, v in headers:
        if k.lower() == b"vary":
            for part in v.decode("latin-1").split(","):
                tok = part.strip()
                if tok and tok.lower() not in seen:
                    seen.add(tok.lower())
                    tokens.append(tok)
        else:
            new_headers.append((k, v))
    if extra_token.lower() not in seen:
        tokens.append(extra_token)
    new_headers.append((b"vary", ", ".join(tokens).encode("latin-1")))
    return new_headers


class SecurityMiddleware:
    """Pure-ASGI CSRF protection (double-submit cookie) + baseline security headers.

    Implemented as raw ASGI (not BaseHTTPMiddleware) so SSE streams pass through untouched.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._cached_prefix: str | None = None
        self._exempt_exact: frozenset[str] = frozenset()
        self._exempt_prefixes: tuple[str, ...] = ()

    def _exempt_rules(self, prefix: str) -> tuple[frozenset[str], tuple[str, ...]]:
        if self._cached_prefix != prefix:
            self._exempt_exact = frozenset(p.replace("/api/v1", prefix) for p in EXEMPT_EXACT)
            self._exempt_prefixes = tuple(p.replace("/api/v1", prefix) for p in EXEMPT_PREFIXES)
            self._cached_prefix = prefix
        return self._exempt_exact, self._exempt_prefixes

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
        allowed_admin_origins = settings.admin_cors_origin_list if is_admin_path else ()

        if is_admin_path:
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
            exempt_exact, exempt_prefixes = self._exempt_rules(prefix)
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
                        if k.lower() not in _ADMIN_STRIP_HEADERS
                    ]
                    if origin and origin in allowed_admin_origins:
                        raw_headers.append((b"access-control-allow-origin", origin.encode("utf-8")))
                        raw_headers.append((b"access-control-allow-credentials", b"true"))
                        raw_headers.append((b"vary", b"Origin"))
                    raw_headers.extend(_ADMIN_NO_INDEX_HEADERS)
                elif path.startswith(f"{prefix}/auth/") or path == f"{prefix}/auth":
                    raw_headers = [
                        (k, v)
                        for k, v in raw_headers
                        if k.lower() not in {b"cache-control", b"pragma"}
                    ]
                    raw_headers.extend(((b"cache-control", b"no-store"), (b"pragma", b"no-cache")))
                existing = {k.lower() for k, _ in raw_headers}
                for key, value in _BASELINE_HEADERS:
                    if key not in existing:
                        raw_headers.append((key, value))
                if is_https and _HSTS_HEADER[0] not in existing:
                    raw_headers.append(_HSTS_HEADER)
                message["headers"] = raw_headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


class SafeGZipMiddleware:
    """Pure-ASGI gzip compression for single-frame JSON/text responses only.

    Never buffers or compresses SSE (`text/event-stream`), `no-transform` responses,
    streaming multi-chunk responses, small payloads, auth/MFA/developer routes, or
    responses carrying `Set-Cookie` (avoiding BREACH side channels and stream stalls).
    """

    def __init__(self, app: ASGIApp, minimum_size: int = 1024, compresslevel: int = 5) -> None:
        self.app = app
        self.minimum_size = max(256, int(minimum_size))
        self.compresslevel = min(9, max(1, int(compresslevel)))
        self._cached_prefix: str | None = None
        self._skip_exact: frozenset[str] = frozenset()
        self._skip_prefixes: tuple[str, ...] = ()

    def _skip_rules(self, prefix: str) -> tuple[frozenset[str], tuple[str, ...]]:
        if self._cached_prefix != prefix:
            norm = prefix.rstrip("/")
            self._skip_exact = frozenset(
                {"/livez", "/metrics", f"{norm}/metrics", f"{norm}/admin/auth/ping", f"{norm}/auth/providers"}
            )
            self._skip_prefixes = (
                f"{norm}/auth/",
                f"{norm}/admin/auth/",
                f"{norm}/mfa/",
                f"{norm}/developer/",
            )
            self._cached_prefix = prefix
        return self._skip_exact, self._skip_prefixes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = scope.get("method", "GET").upper()
        if method in {"HEAD", "OPTIONS"}:
            await self.app(scope, receive, send)
            return

        accept_encoding = ""
        for raw_key, raw_value in scope.get("headers", []):
            if raw_key.lower() == b"accept-encoding":
                accept_encoding = raw_value.decode("latin-1")
                break
        if not _accepts_gzip(accept_encoding):
            await self.app(scope, receive, send)
            return

        from app.core.config import get_settings

        prefix = get_settings().api_prefix
        path = (scope.get("path", "") or "/").rstrip("/") or "/"
        skip_exact, skip_prefixes = self._skip_rules(prefix)
        if (
            path in skip_exact
            or path.startswith(skip_prefixes)
            or path.endswith(_NO_GZIP_SUFFIXES)
            or "/stream" in path
        ):
            await self.app(scope, receive, send)
            return

        start_message: Message | None = None
        passthrough = False

        async def send_wrapper(message: Message) -> None:
            nonlocal start_message, passthrough
            if passthrough:
                await send(message)
                return

            msg_type = message["type"]
            if msg_type == "http.response.start":
                status = int(message.get("status", 200))
                raw_headers = list(message.get("headers", []))
                if status < 200 or status in {204, 304}:
                    passthrough = True
                    await send(message)
                    return

                content_type = ""
                cache_control = ""
                has_encoding = False
                has_set_cookie = False
                content_length: int | None = None
                for k, v in raw_headers:
                    lk = k.lower()
                    if lk == b"content-type":
                        content_type = v.decode("latin-1")
                    elif lk == b"content-encoding":
                        has_encoding = True
                    elif lk == b"cache-control":
                        cache_control = v.decode("latin-1").lower()
                    elif lk == b"set-cookie":
                        has_set_cookie = True
                    elif lk == b"content-length":
                        try:
                            content_length = int(v.decode("latin-1"))
                        except ValueError:
                            content_length = None

                if (
                    has_encoding
                    or has_set_cookie
                    or "no-transform" in cache_control
                    or not _is_compressible_content_type(content_type)
                    or (content_length is not None and content_length < self.minimum_size)
                ):
                    passthrough = True
                    await send(message)
                    return

                start_message = message
                return

            if msg_type == "http.response.body":
                if start_message is None:
                    passthrough = True
                    await send(message)
                    return

                body = message.get("body", b"") or b""
                more_body = bool(message.get("more_body", False))
                pending_start = start_message
                start_message = None

                if more_body or len(body) < self.minimum_size:
                    passthrough = True
                    await send(pending_start)
                    await send(message)
                    return

                compressed = gzip.compress(body, compresslevel=self.compresslevel)
                if len(compressed) >= len(body):
                    passthrough = True
                    await send(pending_start)
                    await send(message)
                    return

                new_headers = [
                    (k, v)
                    for k, v in pending_start.get("headers", [])
                    if k.lower() not in {b"content-length", b"content-encoding"}
                ]
                new_headers = _merge_vary_headers(new_headers, "Accept-Encoding")
                new_headers.append((b"content-encoding", b"gzip"))
                new_headers.append((b"content-length", str(len(compressed)).encode("ascii")))
                pending_start = {**pending_start, "headers": new_headers}
                passthrough = True
                await send(pending_start)
                await send({"type": "http.response.body", "body": compressed, "more_body": False})
                return

            await send(message)

        await self.app(scope, receive, send_wrapper)


class RuntimeConfigMiddleware:
    """Refresh DB-backed runtime settings periodically so every API process sees admin changes."""

    def __init__(self, app: ASGIApp, interval: float = 5.0) -> None:
        self.app = app
        self.interval = interval
        self._next_check = 0.0
        self._lock = asyncio.Lock()
        self._cached_prefix: str | None = None
        self._skip_paths: frozenset[str] = frozenset({"/livez"})

    def _should_skip(self, scope: Scope) -> bool:
        if scope.get("method", "GET").upper() == "OPTIONS":
            return True
        from app.core.config import get_settings

        prefix = get_settings().api_prefix.rstrip("/")
        if self._cached_prefix != prefix:
            self._skip_paths = frozenset(
                {
                    "/livez",
                    f"{prefix}/admin/auth/ping",
                    f"{prefix}/auth/providers",
                }
            )
            self._cached_prefix = prefix
        raw_path = scope.get("path", "") or "/"
        path = raw_path.rstrip("/") or "/"
        return path in self._skip_paths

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
        if scope["type"] == "http" and not self._should_skip(scope):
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


class BackpressureMiddleware:
    """Bounded in-flight request guard returning 503 + Retry-After before exhausting RAM/CPU.

    Skips liveness probes, SSE streams (which are bounded by EventBus), and OPTIONS preflights.
    """

    def __init__(self, app: ASGIApp, max_concurrent: int = 200, api_prefix: str = "/api/v1") -> None:
        self.app = app
        self.max_concurrent = max(20, int(max_concurrent or 200))
        prefix = "/" + str(api_prefix or "/api/v1").strip("/")
        self._skip_exact = {
            "/livez",
            f"{prefix}/admin/auth/ping",
            f"{prefix}/events/stream",
        }
        self._lock = asyncio.Lock()
        self._in_flight = 0

    def _bypasses(self, method: str, path: str) -> bool:
        if method == "OPTIONS" or path in self._skip_exact or path.endswith("/events/stream"):
            return True
        if path.endswith("/events"):
            return True
        # Streaming chat responses are controlled by their own per-user/stream limits.
        parts = path.split("/")
        return len(parts) >= 2 and parts[-1] in {"messages", "regenerate"} and "conversations" in parts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "GET")).upper()
        path = (scope.get("path", "") or "/").rstrip("/") or "/"
        if self._bypasses(method, path):
            await self.app(scope, receive, send)
            return
        async with self._lock:
            if self._in_flight >= self.max_concurrent:
                body = json.dumps({"detail": "Server is busy. Please retry in a moment."}).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 503,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode()),
                            (b"retry-after", b"2"),
                            (b"cache-control", b"no-store"),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
            self._in_flight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            async with self._lock:
                self._in_flight = max(0, self._in_flight - 1)
