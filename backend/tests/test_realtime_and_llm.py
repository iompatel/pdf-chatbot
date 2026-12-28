from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

from app.core.config import get_settings
from app.core.middleware import BackpressureMiddleware
from app.services.events import EventBus
from app.services.llm import LLMAdapter
from app.services.retrieval import RetrievalResult, RetrievedChunk, invalidate_retrieval_cache, retrieve


def test_event_bus_user_isolation_and_bounds():
    bus = EventBus(max_per_user=1, max_global=2, queue_size=2)
    q1 = bus.subscribe("user-a")
    q2 = bus.subscribe("user-b")
    assert q1 is not None and q2 is not None
    # Per-user cap reached
    assert bus.subscribe("user-a") is None
    # Global cap reached
    assert bus.subscribe("user-c") is None

    bus.publish("user-a", "document.updated", {"status": "ready"})
    assert q1.qsize() == 1
    assert q2.qsize() == 0

    # Queue overflow drops oldest rather than blocking
    bus.publish("user-a", "document.updated", {"n": 2})
    bus.publish("user-a", "document.updated", {"n": 3})
    assert q1.qsize() == 2
    items = [q1.get_nowait(), q1.get_nowait()]
    assert items[0].data["n"] == 2 and items[1].data["n"] == 3

    bus.unsubscribe("user-a", q1)
    assert bus.active_connections == 1
    assert bus.subscribe("user-c") is not None


def test_events_stream_requires_auth():
    from fastapi.testclient import TestClient

    from app.main import app

    unauth_client = TestClient(app)
    res = unauth_client.get("/api/v1/events/stream")
    assert res.status_code == 401


def test_backpressure_middleware_returns_503_and_skips_livez():
    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()
        responses: list[tuple[int, dict[bytes, bytes]]] = []

        async def slow_app(scope, receive, send):
            if scope["path"] == "/livez":
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b"ok"})
                return
            entered.set()
            await release.wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"done"})

        mw = BackpressureMiddleware(slow_app, max_concurrent=20)
        mw.max_concurrent = 1

        async def collect(path):
            status_code = 0
            hdrs: dict[bytes, bytes] = {}

            async def send(msg):
                nonlocal status_code, hdrs
                if msg["type"] == "http.response.start":
                    status_code = msg["status"]
                    hdrs = dict(msg.get("headers", []))

            await mw({"type": "http", "method": "GET", "path": path}, None, send)
            return status_code, hdrs

        task1 = asyncio.create_task(collect("/api/v1/documents"))
        await entered.wait()

        # Liveness bypasses back-pressure
        live_status, _ = await collect("/livez")
        assert live_status == 200

        # Concurrent API call gets 503 + Retry-After
        busy_status, busy_hdrs = await collect("/api/v1/documents")
        assert busy_status == 503
        assert busy_hdrs.get(b"retry-after") == b"2"

        release.set()
        done_status, _ = await task1
        assert done_status == 200
        responses.append((done_status, {}))

    asyncio.run(run())


def test_backpressure_bypasses_chat_streams_and_honors_custom_prefix():
    async def noop_app(scope, receive, send):
        return None

    mw = BackpressureMiddleware(noop_app, max_concurrent=20, api_prefix="/custom/api")
    assert mw._bypasses("OPTIONS", "/custom/api/documents")
    assert mw._bypasses("GET", "/livez")
    assert mw._bypasses("GET", "/custom/api/events/stream")
    assert mw._bypasses("GET", "/custom/api/documents/events")
    assert mw._bypasses("POST", "/custom/api/conversations/abc/messages")
    assert mw._bypasses("POST", "/custom/api/conversations/abc/regenerate")
    assert mw._bypasses("GET", "/custom/api/admin/auth/ping")
    assert not mw._bypasses("GET", "/custom/api/documents")
    assert not mw._bypasses("POST", "/custom/api/documents")


def test_event_bridge_delivers_remote_events_and_ignores_own_echo():
    import json

    from app.services.events import _handle_redis_payload, event_bus

    q = event_bus.subscribe("redis-user")
    assert q is not None
    try:
        own = json.dumps(
            {
                "origin": event_bus.instance_id,
                "id": "evt-own",
                "event": "document.updated",
                "user_id": "redis-user",
                "data": {"n": 1},
                "ts": 1.0,
            }
        )
        _handle_redis_payload(own)
        assert q.empty()

        remote = json.dumps(
            {
                "origin": "other-replica",
                "id": "evt-remote",
                "event": "document.updated",
                "user_id": "redis-user",
                "data": {"n": 2},
                "ts": 2.0,
            }
        )
        _handle_redis_payload(remote)
        item = q.get_nowait()
        assert item.id == "evt-remote"
        assert item.event == "document.updated"
        assert item.data == {"n": 2}
    finally:
        event_bus.unsubscribe("redis-user", q)


def test_retrieval_cache_rechecks_access_after_membership_removed(client, monkeypatch):
    from sqlalchemy import delete as sa_delete

    from app.core.db import SessionLocal
    from app.models import WorkspaceMember
    from app.services import retrieval as rmod
    from tests.utils import headers, make_pdf, new_client, register, upload_one

    invalidate_retrieval_cache()
    settings = get_settings()
    monkeypatch.setattr(settings, "retrieval_cache_ttl_s", 60.0)

    owner = new_client()
    owner_data = register(owner, "cache-owner")
    member = new_client()
    member_data = register(member, "cache-member")
    member_id = member_data["user"]["id"]
    pdf = make_pdf(
        [
            (
                "Maintenance",
                "Zephyr turbine maintenance requires quarterly blade inspection and gearbox oil replacement.",
            )
        ]
    )
    doc = upload_one(owner, "zephyr.pdf", pdf)
    ws = owner.post(
        "/api/v1/workspaces", json={"name": "Cache Workspace"}, headers=headers(owner)
    ).json()["workspace"]
    with SessionLocal() as db:
        db.add(WorkspaceMember(workspace_id=ws["id"], user_id=member_id, role="viewer"))
        db.commit()
    attached = owner.post(
        f"/api/v1/workspaces/{ws['id']}/documents/{doc['id']}", headers=headers(owner)
    )
    assert attached.status_code == 200, attached.text

    with SessionLocal() as db:
        first = retrieve(
            db, user_id=member_id, query="Zephyr turbine maintenance", document_ids=[doc["id"]]
        )
    assert first.chunks
    with SessionLocal() as db:
        second = retrieve(
            db, user_id=member_id, query="Zephyr turbine maintenance", document_ids=[doc["id"]]
        )
    assert second.chunks
    assert any(key[0] == member_id for key in rmod._retrieval_cache)

    # Even if invalidation were missed, a cache hit must re-verify ACL access.
    with SessionLocal() as db:
        db.execute(
            sa_delete(WorkspaceMember).where(
                WorkspaceMember.workspace_id == ws["id"], WorkspaceMember.user_id == member_id
            )
        )
        db.commit()
    with SessionLocal() as db:
        revoked = retrieve(
            db, user_id=member_id, query="Zephyr turbine maintenance", document_ids=[doc["id"]]
        )
    assert not revoked.chunks

    # Re-add the member, warm cache again, then remove via API: route invalidates cache.
    with SessionLocal() as db:
        db.add(WorkspaceMember(workspace_id=ws["id"], user_id=member_id, role="viewer"))
        db.commit()
    with SessionLocal() as db:
        warm = retrieve(
            db, user_id=member_id, query="Zephyr turbine maintenance", document_ids=[doc["id"]]
        )
    assert warm.chunks
    assert any(key[0] == member_id for key in rmod._retrieval_cache)
    removed = owner.delete(
        f"/api/v1/workspaces/{ws['id']}/members/{member_id}", headers=headers(owner)
    )
    assert removed.status_code == 200, removed.text
    assert not any(key[0] == member_id for key in rmod._retrieval_cache)


def test_llm_adapter_failover_and_deterministic_cache(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", "https://example.com/v1")
    monkeypatch.setattr(settings, "llm_api_key", "nvapi-test")
    monkeypatch.setattr(settings, "llm_model", "primary-model")
    monkeypatch.setattr(settings, "llm_fallback_models", "backup-model")
    monkeypatch.setattr(settings, "llm_cache_ttl_s", 60.0)

    adapter = LLMAdapter()
    try:
        calls: list[str] = []

        def fake_create(**kwargs):
            model = kwargs["model"]
            calls.append(model)
            if model == "primary-model":
                raise RuntimeError("429 rate limited")
            resp = MagicMock()
            resp.choices = [MagicMock(message=MagicMock(content="fast answer"))]
            return resp

        adapter.client.chat.completions.create = fake_create  # type: ignore[method-assign]
        msgs = [{"role": "user", "content": "hello"}]
        assert adapter.complete(msgs, temperature=0.0, max_tokens=100) == "fast answer"
        # Second identical deterministic call hits cache with zero provider requests
        assert adapter.complete(msgs, temperature=0.0, max_tokens=100) == "fast answer"
        assert calls == ["primary-model", "backup-model"]
    finally:
        adapter.close()


def test_retrieval_cache_clones_and_invalidates(monkeypatch):
    invalidate_retrieval_cache()
    settings = get_settings()
    monkeypatch.setattr(settings, "retrieval_cache_ttl_s", 60.0)

    calls = 0

    def fake_execute(stmt):
        nonlocal calls
        calls += 1
        res = MagicMock()
        res.all.return_value = []
        return res

    db = MagicMock()
    db.execute = fake_execute

    # Empty result isn't cached; verify direct cache entry clone & invalidation path cleanly
    sample = RetrievalResult(
        chunks=[
            RetrievedChunk(
                chunk_id="c1",
                document_id="d1",
                document_name="doc.pdf",
                document_title="Doc",
                page_number=1,
                section_title="Intro",
                content="Sample text",
            )
        ],
        sufficient_evidence=True,
    )
    from app.services import retrieval as rmod

    rmod._retrieval_cache[("u1", 0, "q", ("d1",), 6, "m", "local", False, 1.0, 1.15, 0.16)] = (
        9e12,
        sample,
    )
    invalidate_retrieval_cache("u1")
    assert len(rmod._retrieval_cache) == 0
    assert retrieve(db, user_id="u1", query="hello", document_ids=[]) == RetrievalResult(terms=["hello"])


def test_publish_event_is_non_blocking_when_redis_is_slow(monkeypatch):
    import threading
    import time

    from app.services import events as emod

    settings = get_settings()
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:6399/0")
    started = threading.Event()
    release = threading.Event()

    def slow_publish(url, event):
        started.set()
        release.wait(timeout=2.0)

    monkeypatch.setattr(emod, "_redis_publish", slow_publish)
    q = emod.event_bus.subscribe("nonblock-user")
    assert q is not None
    try:
        t0 = time.monotonic()
        delivered = emod.publish_event("nonblock-user", "document.updated", {"status": "ready"})
        elapsed = time.monotonic() - t0
        assert delivered == 1
        assert elapsed < 0.25
        assert q.get_nowait().data == {"status": "ready"}
        assert started.wait(timeout=1.0)
    finally:
        release.set()
        emod.stop_event_bridge()
        emod.event_bus.unsubscribe("nonblock-user", q)


def test_redis_publish_circuit_breaker_skips_during_cooldown(monkeypatch):
    import sys
    import types

    from app.services import events as emod

    emod.stop_event_bridge()
    calls = 0

    class _FakeClient:
        def publish(self, channel, payload):
            nonlocal calls
            calls += 1
            raise RuntimeError("redis down")

        def close(self):
            pass

    fake_redis_mod = types.SimpleNamespace(
        Redis=types.SimpleNamespace(from_url=lambda *a, **kw: _FakeClient())
    )
    monkeypatch.setitem(sys.modules, "redis", fake_redis_mod)

    evt = emod.event_bus.build_event("cb-user", "document.updated", {"ok": False})
    assert evt is not None
    try:
        try:
            emod._redis_publish("redis://127.0.0.1:6399/0", evt)
            raise AssertionError("Expected RuntimeError")
        except RuntimeError:
            pass
        assert calls == 1
        # Cooldown active: subsequent publish returns immediately without hitting Redis.
        emod._redis_publish("redis://127.0.0.1:6399/0", evt)
        assert calls == 1
    finally:
        emod.stop_event_bridge()
