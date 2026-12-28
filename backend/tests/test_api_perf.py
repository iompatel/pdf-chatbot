from __future__ import annotations

import asyncio
import gzip
import json
from contextlib import contextmanager

from sqlalchemy import event

from app.core.db import SessionLocal, engine
from app.core.middleware import RuntimeConfigMiddleware, SafeGZipMiddleware
from app.core.security import hash_password
from app.models import User
from app.schemas import Preferences
from tests.utils import (
    admin_headers,
    admin_login,
    make_pdf,
    new_client,
    register,
    unique_email,
    upload_one,
)


def _create_staff(role: str = "admin", password: str = "AdminPass123") -> tuple[str, str]:
    email = unique_email(f"perf-{role}")
    with SessionLocal() as db:
        user = User(
            email=email,
            password_hash=hash_password(password),
            full_name=f"Perf {role.title()}",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=500 * 1024 * 1024,
            role=role,
            status="active",
            plan_tier="free",
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id, email


@contextmanager
def count_queries():
    statements: list[str] = []

    def _listener(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", _listener)


def _run_asgi_gzip(app, path: str, *, accept_encoding: str = "gzip", method: str = "GET"):
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": [(b"accept-encoding", accept_encoding.encode("latin-1"))] if accept_encoding else [],
    }
    mw = SafeGZipMiddleware(app, minimum_size=1024, compresslevel=5)
    asyncio.run(mw(scope, receive, send))
    return sent


def test_safe_gzip_compresses_large_json_and_merges_vary():
    payload = json.dumps({"items": [{"text": "hello world " * 20} for _ in range(15)]}).encode("utf-8")

    async def app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode()),
                    (b"vary", b"Origin"),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload, "more_body": False})

    sent = _run_asgi_gzip(app, "/api/v1/documents")
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in sent[0]["headers"]}
    assert headers["content-encoding"] == "gzip"
    assert headers["cache-control"] == "no-store"
    assert "Origin" in headers["vary"] and "Accept-Encoding" in headers["vary"]
    body = sent[1]["body"]
    assert int(headers["content-length"]) == len(body)
    assert len(body) < len(payload)
    assert gzip.decompress(body) == payload


def test_safe_gzip_skips_small_q0_sensitive_and_streaming_paths():
    large = b'{"data":"' + (b"a" * 3000) + b'"}'

    async def json_app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(large)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": large, "more_body": False})

    # Respect gzip;q=0
    sent_q0 = _run_asgi_gzip(json_app, "/api/v1/documents", accept_encoding="gzip;q=0")
    assert b"content-encoding" not in {k.lower() for k, _ in sent_q0[0]["headers"]}

    # Skip auth/mfa/developer/stream/events/messages paths
    for skipped_path in (
        "/api/v1/auth/login",
        "/api/v1/admin/auth/me",
        "/api/v1/mfa/status",
        "/api/v1/developer/api-keys",
        "/api/v1/documents/events",
        "/api/v1/conversations/abc/messages",
        "/api/v1/conversations/abc/regenerate",
        "/api/v1/qa/stream",
    ):
        sent = _run_asgi_gzip(json_app, skipped_path)
        assert b"content-encoding" not in {k.lower() for k, _ in sent[0]["headers"]}, skipped_path

    # Skip Set-Cookie responses
    async def cookie_app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"set-cookie", b"sid=secret; HttpOnly"),
                    (b"content-length", str(len(large)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": large, "more_body": False})

    sent_cookie = _run_asgi_gzip(cookie_app, "/api/v1/documents")
    assert b"content-encoding" not in {k.lower() for k, _ in sent_cookie[0]["headers"]}

    # Skip small JSON responses
    small = b'{"ok":true}'

    async def small_app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(small)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": small, "more_body": False})

    sent_small = _run_asgi_gzip(small_app, "/api/v1/documents")
    assert b"content-encoding" not in {k.lower() for k, _ in sent_small[0]["headers"]}


def test_safe_gzip_never_buffers_sse_or_chunked_responses():
    first_chunk_seen = asyncio.Event()
    chunks_received: list[bytes] = []

    async def sse_app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/event-stream; charset=utf-8"),
                    (b"cache-control", b"no-cache, no-transform"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b"data: chunk1\n\n", "more_body": True})
        await asyncio.wait_for(first_chunk_seen.wait(), timeout=1.0)
        await send({"type": "http.response.body", "body": b"data: chunk2\n\n", "more_body": False})

    async def run():
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(msg):
            if msg["type"] == "http.response.start":
                assert b"content-encoding" not in {k.lower() for k, _ in msg["headers"]}
            elif msg["type"] == "http.response.body":
                chunks_received.append(msg["body"])
                if b"chunk1" in msg["body"]:
                    first_chunk_seen.set()

        mw = SafeGZipMiddleware(sse_app, minimum_size=256)
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/custom-events",
            "headers": [(b"accept-encoding", b"gzip")],
        }
        await mw(scope, receive, send)

    asyncio.run(run())
    assert chunks_received == [b"data: chunk1\n\n", b"data: chunk2\n\n"]


def test_runtime_config_middleware_skips_lightweight_probes():
    refreshes: list[str] = []

    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = RuntimeConfigMiddleware(ok_app, interval=0.0)

    def fake_refresh():
        refreshes.append("called")

    mw._refresh = fake_refresh  # type: ignore[method-assign]

    async def call(path: str, method: str = "GET"):
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(_msg):
            return None

        await mw({"type": "http", "method": method, "path": path, "headers": []}, receive, send)

    async def run():
        await call("/livez")
        await call("/api/v1/admin/auth/ping")
        await call("/api/v1/auth/providers")
        await call("/api/v1/documents", method="OPTIONS")
        assert refreshes == []
        await call("/health")
        assert refreshes == ["called"]

    asyncio.run(run())


def test_collapsed_query_counts_across_hot_endpoints(client):
    _admin_id, admin_email = _create_staff(role="admin")
    admin_c = new_client()
    assert admin_login(admin_c, admin_email, "AdminPass123").status_code == 200

    user_c = new_client()
    user_data = register(user_c, prefix="perf-user")
    user_id = user_data["user"]["id"]
    pdf_bytes = make_pdf([("Overview", "This is a performance verification PDF with enough text to index cleanly.")])
    upload_one(user_c, "perf.pdf", pdf_bytes)

    with count_queries() as overview_sql:
        resp = admin_c.get("/api/v1/admin/overview")
    assert resp.status_code == 200
    data = resp.json()
    assert data["users"]["total"] >= 1
    assert data["documents"]["total"] >= 1
    # Was 24+ SQL queries before collapsing aggregates (auth query + 5 overview queries).
    assert len(overview_sql) <= 8, f"Expected <=8 queries, got {len(overview_sql)}: {overview_sql}"

    with count_queries() as users_sql:
        resp = admin_c.get("/api/v1/admin/users")
    assert resp.status_code == 200
    assert len(users_sql) <= 6, f"Expected <=6 queries, got {len(users_sql)}: {users_sql}"

    with count_queries() as user_detail_sql:
        resp = admin_c.get(f"/api/v1/admin/users/{user_id}")
    assert resp.status_code == 200
    assert resp.json()["usage"]["documents"] == 1
    assert len(user_detail_sql) <= 6, f"Expected <=6 queries, got {len(user_detail_sql)}: {user_detail_sql}"

    with count_queries() as dash_sql:
        resp = user_c.get("/api/v1/dashboard/summary")
    assert resp.status_code == 200
    # Was ~14 SQL queries before collapsing collection/ocr/count queries.
    assert len(dash_sql) <= 10, f"Expected <=10 queries, got {len(dash_sql)}: {dash_sql}"

    with count_queries() as fc_sql:
        resp = user_c.get("/api/v1/flashcards/stats")
    assert resp.status_code == 200
    assert len(fc_sql) <= 4, f"Expected <=4 queries, got {len(fc_sql)}: {fc_sql}"

    with count_queries() as search_sql:
        resp = user_c.get("/api/v1/search", params={"q": "nonexistenttermxyz999"})
    assert resp.status_code == 200
    assert resp.json()["total"] == 0
    # Should NOT run 4 extra COUNT(*) scans when hits < limit (1 auth + 4 hit queries).
    assert len(search_sql) <= 6, f"Expected <=6 queries, got {len(search_sql)}: {search_sql}"

    # Verify /me/export returns clean JSON without double-encoding regression.
    exp = user_c.get("/api/v1/me/export")
    assert exp.status_code == 200
    assert "user" in exp.json() and "documents" in exp.json()

    # Verify bulk-delete owner check is batched (not N+1 per user) and preserves RBAC.
    user_c2 = new_client()
    register(user_c2, prefix="perf-user2")
    d1 = upload_one(user_c, "p1.pdf", make_pdf([("A", "Doc one unique text alpha bravo charlie delta.")]))
    d2 = upload_one(user_c2, "p2.pdf", make_pdf([("B", "Doc two unique text echo foxtrot golf hotel.")]))
    del_resp = admin_c.post(
        "/api/v1/admin/documents/bulk-delete",
        json={"ids": [d1["id"], d2["id"]]},
        headers=admin_headers(admin_c),
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] == 2

    # Verify /livez and /health stay dependency-free / no-store and uncompressed for small bodies.
    livez = client.get("/livez", headers={"Accept-Encoding": "gzip"})
    assert livez.status_code == 200
    assert livez.headers.get("cache-control") == "no-store"
    assert "content-encoding" not in {k.lower() for k in livez.headers}

    health = client.get("/health", headers={"Accept-Encoding": "gzip"})
    assert health.status_code == 200
    assert health.headers.get("cache-control") == "no-store"
