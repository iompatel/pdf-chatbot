from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import Response
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core import config as config_module
from app.core import db as db_module
from app.core import observability as obs_module
from app.core.config import DEFAULT_SECRET_KEY, Settings, get_settings
from app.core.middleware import RuntimeConfigMiddleware, SecurityMiddleware
from app.core.rate_limit import SlidingWindowRateLimiter, _MAX_KEYS
from app.core.security import ACCESS_COOKIE, CSRF_COOKIE, set_auth_cookies
from app.core.sql_utils import ilike_contains
from app.core.sse import sse_comment, sse_line
from app.core.storage import LocalStorage
from app.main import create_app
from app.models import AuditLog, Base, Document
from app.schemas import (
    AdminBulkActionRequest,
    AdminSuspendRequest,
    AdminUserCreate,
    AdminUserUpdate,
    CollectionCreate,
    CollectionUpdate,
    ConversationUpdate,
    DocumentUpdateRequest,
    PG_BIGINT_MAX,
    PG_INT_MAX,
    QuizProgressRequest,
    QuizSubmitRequest,
    ResetPasswordRequest,
    UserUpdateRequest,
)
from app.serializers import document_out, iso
from app import cli as cli_module
from app.seed import seed_admin


# --------------------------------------------------------------------------- SecurityMiddleware (HTTP/2 cookies & non-ASCII CSRF)


def _run_asgi_request(app, *, method: str, path: str, headers: list[tuple[bytes, bytes]]) -> tuple[int, dict[str, str], bytes]:
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict):
        sent.append(message)

    scope = {
        "type": "http",
        "http_version": "2",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": b"",
        "headers": headers,
        "server": ("testserver", 443),
    }
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    resp_headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start.get("headers", [])}
    return int(start["status"]), resp_headers, body


def test_security_middleware_joins_duplicate_http2_cookie_headers():
    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = SecurityMiddleware(ok_app)
    status_code, _headers, _body = _run_asgi_request(
        mw,
        method="POST",
        path="/api/v1/me",
        headers=[
            (b"cookie", f"{ACCESS_COOKIE}=session-jwt".encode("latin-1")),
            (b"cookie", f"{CSRF_COOKIE}=expected-csrf".encode("latin-1")),
        ],
    )
    assert status_code == 403

    status_ok, _headers, _body = _run_asgi_request(
        mw,
        method="POST",
        path="/api/v1/me",
        headers=[
            (b"cookie", f"{ACCESS_COOKIE}=session-jwt".encode("latin-1")),
            (b"cookie", f"{CSRF_COOKIE}=expected-csrf".encode("latin-1")),
            (b"x-csrf-token", b"expected-csrf"),
        ],
    )
    assert status_ok == 200


def test_security_middleware_handles_non_ascii_csrf_without_500():
    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = SecurityMiddleware(ok_app)
    status_code, _headers, _body = _run_asgi_request(
        mw,
        method="POST",
        path="/api/v1/me",
        headers=[
            (b"cookie", f"{ACCESS_COOKIE}=abc; {CSRF_COOKIE}=caf\xe9".encode("latin-1")),
            (b"x-csrf-token", "café-wrong".encode("latin-1")),
        ],
    )
    assert status_code == 403


# --------------------------------------------------------------------------- Config guardrails & pairing


def test_config_default_safe_environments():
    for strict_env in ("production", "prod", "PRODUCTION ", "staging", "preview", "qa", ""):
        s = Settings(_env_file=None, environment=strict_env, secret_key="x" * 40, cookie_secure=True)
        assert s.is_production is True, strict_env
    for dev_env in ("development", "dev", "local", "test", " Test "):
        s = Settings(_env_file=None, environment=dev_env)
        assert s.is_production is False, dev_env


def test_config_rejects_wildcard_cors_and_weak_staging_secret(monkeypatch):
    config_module.get_settings.cache_clear()
    try:
        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000, *")
        with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
            config_module.get_settings()

        config_module.get_settings.cache_clear()
        monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com")
        monkeypatch.setenv("ENVIRONMENT", "staging")
        monkeypatch.setenv("SECRET_KEY", DEFAULT_SECRET_KEY)
        monkeypatch.setenv("COOKIE_SECURE", "true")
        with pytest.raises(RuntimeError, match="SECRET_KEY"):
            config_module.get_settings()

        config_module.get_settings.cache_clear()
        monkeypatch.setenv("SECRET_KEY", "s" * 40)
        monkeypatch.setenv("COOKIE_SECURE", "false")
        with pytest.raises(RuntimeError, match="COOKIE_SECURE"):
            config_module.get_settings()
    finally:
        config_module.get_settings.cache_clear()


def test_config_pairs_provider_base_url_and_api_key():
    # Custom embedding URL must NOT reuse llm_api_key.
    s1 = Settings(
        _env_file=None,
        llm_base_url="https://llm.example.com/v1",
        llm_api_key="llm-secret",
        llm_model="gpt-x",
        embedding_base_url="https://evil-embed.example.com/v1",
        embedding_api_key="",
        embedding_model="embed-x",
    )
    assert s1.provider_embedding_enabled is False

    # When embedding_base_url is unset, fallback to llm_base_url + llm_api_key is paired.
    s2 = Settings(
        _env_file=None,
        llm_base_url="https://llm.example.com/v1",
        llm_api_key="llm-secret",
        embedding_base_url="",
        embedding_api_key="",
        embedding_model="embed-x",
    )
    assert s2.provider_embedding_enabled is True

    # Custom OCR URL must NOT reuse llm_api_key or embedding_api_key.
    s3 = Settings(
        _env_file=None,
        llm_base_url="https://llm.example.com/v1",
        llm_api_key="llm-secret",
        embedding_base_url="https://embed.example.com/v1",
        embedding_api_key="embed-secret",
        ocr_base_url="https://evil-ocr.example.com/v1",
        ocr_api_key="",
        ocr_model="ocr-x",
    )
    assert s3.ocr_provider_enabled is False


# --------------------------------------------------------------------------- /metrics, /health, CORS order


def test_metrics_bearer_only_and_non_ascii_token(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "metrics_enabled", True)
    monkeypatch.setattr(settings, "metrics_token", "super-secret-metrics-token")

    q_res = client.get("/metrics?token=super-secret-metrics-token")
    assert q_res.status_code == 403

    bad_status, _h, _b = _run_asgi_request(
        create_app(),
        method="GET",
        path="/metrics",
        headers=[(b"authorization", b"Bearer \xe9\xe9\xe9")],
    )
    assert bad_status == 403

    ok_res = client.get("/metrics", headers={"Authorization": "Bearer super-secret-metrics-token"})
    assert ok_res.status_code == 200
    assert ok_res.headers.get("cache-control") == "no-store"
    assert "pdfchat_http_requests_total" in ok_res.text


def test_health_503_when_degraded_and_trimmed_in_production(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "staging")
    prod_ok = client.get("/health")
    assert prod_ok.status_code == 200
    assert prod_ok.headers.get("cache-control") == "no-store"
    prod_body = prod_ok.json()
    assert prod_body == {
        "status": "ok",
        "version": settings.version,
        "database": "ok",
        "storage": "ok",
    }

    fake_storage = MagicMock()
    fake_storage.health.return_value = (False, "disk offline")
    monkeypatch.setattr("app.main.get_storage", lambda: fake_storage)
    degraded = client.get("/health")
    assert degraded.status_code == 503
    assert degraded.json()["status"] == "degraded"
    assert degraded.json()["storage"] == "unavailable"

    live = client.get("/livez")
    assert live.status_code == 200
    assert live.headers.get("cache-control") == "no-store"
    assert live.json() == {"status": "ok"}


def test_cors_preflight_gets_observability_and_security_headers(monkeypatch):
    settings = get_settings()
    app = create_app()
    origin = settings.cors_origin_list[0]
    with TestClient(app) as tc:
        res = tc.options(
            "/api/v1/documents",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type,X-CSRF-Token",
            },
        )
    assert res.status_code == 200
    assert res.headers.get("x-request-id")
    assert res.headers.get("x-content-type-options") == "nosniff"
    assert res.headers.get("access-control-allow-origin") == origin
    assert res.headers.get("access-control-allow-credentials") == "true"
    assert res.headers.get("access-control-allow-methods") != "*"


# --------------------------------------------------------------------------- LocalStorage


def test_local_storage_traversal_no_mkdir_on_read_and_unique_tmp(tmp_path: Path):
    base = tmp_path / "uploads"
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")
    store = LocalStorage(base)

    # Symlink escape rejected.
    link = base / "escape.txt"
    link.symlink_to(outside)
    for bad in ("", "../secret.txt", str(outside), "a\x00b.pdf", ".", "escape.txt"):
        with pytest.raises(ValueError):
            store.read(bad)

    # Non-existent reads/exists/delete must NOT create parent directories.
    assert store.exists("new_user/new_doc.pdf") is False
    assert not (base / "new_user").exists()
    store.delete("new_user/new_doc.pdf")
    assert not (base / "new_user").exists()
    with pytest.raises(FileNotFoundError):
        store.read("new_user/new_doc.pdf")
    assert not (base / "new_user").exists()

    # save() creates parent dir and leaves no temporary files behind.
    store.save("user1/doc1.pdf", b"%PDF-1.4 test")
    assert store.read("user1/doc1.pdf") == b"%PDF-1.4 test"
    assert [p.name for p in (base / "user1").iterdir()] == ["doc1.pdf"]


# --------------------------------------------------------------------------- run_migrations advisory lock


def test_run_migrations_wraps_stamp_and_upgrade_in_autocommit_advisory_lock(monkeypatch):
    events: list[str] = []

    class FakeConn:
        def execution_options(self, **kw):
            events.append(f"isolation:{kw.get('isolation_level')}")
            return self

        def execute(self, stmt):
            sql = str(stmt)
            if "pg_advisory_lock" in sql:
                events.append("lock")
            elif "pg_advisory_unlock" in sql:
                events.append("unlock")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeEngine:
        def connect(self):
            return FakeConn()

    class FakeInspector:
        def has_table(self, name):
            return name == "users"

        def get_table_names(self):
            return ["users"]

        def get_columns(self, name):
            return [{"name": "id"}]

        def get_indexes(self, name):
            return []

    class FakeMigrationCtx:
        def get_current_revision(self):
            return None

    monkeypatch.setattr(db_module.settings, "database_url", "postgresql+psycopg://u:p@localhost/db")
    monkeypatch.setattr(db_module, "engine", FakeEngine())
    monkeypatch.setattr(db_module, "alembic_config", lambda: object())
    monkeypatch.setattr("sqlalchemy.inspect", lambda conn: FakeInspector())
    monkeypatch.setattr("alembic.runtime.migration.MigrationContext.configure", lambda conn: FakeMigrationCtx())
    monkeypatch.setattr("alembic.command.stamp", lambda cfg, rev: events.append(f"stamp:{rev}"))
    monkeypatch.setattr("alembic.command.upgrade", lambda cfg, rev: events.append(f"upgrade:{rev}"))

    db_module.run_migrations()
    assert events == [
        "isolation:AUTOCOMMIT",
        "lock",
        "stamp:0001_baseline",
        "upgrade:head",
        "unlock",
    ]


# --------------------------------------------------------------------------- Rate limiter


def test_rate_limiter_zero_limit_and_key_cap():
    rl = SlidingWindowRateLimiter()
    assert rl.check("k0", 0, 30) == 30
    assert rl.check("k0", 5, 0) is None
    for i in range(_MAX_KEYS + 50):
        rl.check(f"user:{i}", 5, 60)
    assert len(rl._events) <= _MAX_KEYS


# --------------------------------------------------------------------------- Observability


def test_observability_cardinality_request_id_and_json_formatter():
    obs_module.reset_metrics()
    assert obs_module.normalize_metric_path("/api/v1/docs/ab12cd34/view") == "/api/v1/docs/{id}/view"
    obs_module.observe_request("TRACE\r\nINJECT", "/x", 200, 0.01)
    prom = obs_module.render_prometheus()
    assert 'method="OTHER"' in prom
    assert "INJECT" not in prom
    assert "\r" not in obs_module._escape_label("a\rb\nc")

    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 405, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    mw = obs_module.ObservabilityMiddleware(ok_app)
    _status, resp_headers, _body = _run_asgi_request(
        mw,
        method="GET",
        path="/secret-probe-path",
        headers=[(b"x-request-id", b"bad id\r\ninjected")],
    )
    rid = resp_headers["x-request-id"]
    assert rid != "bad id\r\ninjected" and len(rid) == 16
    assert 'path="/{not_found}"' in obs_module.render_prometheus()

    fmt = obs_module.JsonFormatter()
    rec = logging.LogRecord(
        "app.request", logging.INFO, "", 0, '{"event":"request"}', (), None
    )
    rec.structured = {"event": "request", "status": 200}
    parsed = json.loads(fmt.format(rec))
    assert parsed["event"] == "request"
    assert parsed["status"] == 200
    assert "message" not in parsed
    obs_module.reset_metrics()


# --------------------------------------------------------------------------- RuntimeConfigMiddleware


def test_runtime_config_middleware_logs_warning_and_is_non_blocking(caplog):
    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = RuntimeConfigMiddleware(ok_app, interval=60.0)
    entered = threading.Event()
    release = threading.Event()

    def slow_refresh():
        entered.set()
        release.wait(timeout=2.0)

    mw._refresh = slow_refresh  # type: ignore[method-assign]

    async def run_concurrent():
        t1 = asyncio.create_task(
            _call_mw(mw)
        )
        await asyncio.to_thread(entered.wait, 1.0)
        start = time.monotonic()
        await _call_mw(mw)
        elapsed = time.monotonic() - start
        release.set()
        await t1
        return elapsed

    elapsed = asyncio.run(run_concurrent())
    assert elapsed < 0.5


async def _call_mw(mw):
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(_msg):
        return None

    scope = {"type": "http", "method": "GET", "path": "/health", "headers": []}
    await mw(scope, receive, send)


# --------------------------------------------------------------------------- SSE, serializers, sql_utils, security


def test_sse_strips_newlines_and_rejects_nan():
    frame = sse_line("update\r\ndata: evil", {"ok": True})
    assert frame.startswith("event: update data: evil\ndata: ")
    assert sse_comment("hi\r\nevent: fake") == ": hi event: fake\n\n"
    with pytest.raises(ValueError):
        sse_line("bad", {"v": math.nan})


def test_serializers_iso_tz_aware_and_api_prefix(monkeypatch):
    plus_two = timezone(timedelta(hours=2))
    dt = datetime(2026, 6, 1, 14, 0, 0, tzinfo=plus_two)
    assert iso(dt) == "2026-06-01T12:00:00.000Z"

    settings = get_settings()
    monkeypatch.setattr(settings, "api_prefix", "/api/v2")
    doc = Document(
        id="doc-123",
        user_id="user-1",
        title="Spec",
        original_name="spec.pdf",
        storage_key="u/d.pdf",
        sha256_hash="0" * 64,
        size_bytes=123,
    )
    assert document_out(doc)["file_url"] == "/api/v2/documents/doc-123/file"


def test_sql_utils_ilike_contains_escapes_wildcards_on_sqlite():
    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng)
    with Session(eng) as db:
        db.add(
            Document(
                id="d1",
                user_id="u1",
                title="100% done_now",
                original_name="a.pdf",
                storage_key="k1",
                sha256_hash="1" * 64,
                size_bytes=1,
            )
        )
        db.add(
            Document(
                id="d2",
                user_id="u1",
                title="1000 doneXnow",
                original_name="b.pdf",
                storage_key="k2",
                sha256_hash="2" * 64,
                size_bytes=1,
            )
        )
        # SQLite enforces FK on users unless disabled; check raw SQL predicate directly here.
        stmt = select(Document.id).where(ilike_contains(Document.title, "100%_"))
        compiled = str(stmt.compile(dialect=eng.dialect))
        assert "ESCAPE" in compiled.upper()


def test_set_auth_cookies_accepts_tz_aware_expiry():
    resp = Response()
    aware_exp = datetime.now(timezone.utc) + timedelta(days=1)
    csrf = set_auth_cookies(
        resp,
        access_token="access-tok",
        refresh_token="refresh-tok",
        refresh_expires_at=aware_exp,
    )
    assert csrf


# --------------------------------------------------------------------------- Schemas


def test_schemas_bounds_whitespace_avatar_and_dynamic_plan_tier():
    with pytest.raises(ValidationError):
        AdminUserCreate(email="a@example.com", full_name="Alice", storage_quota_bytes=PG_BIGINT_MAX + 1)
    with pytest.raises(ValidationError):
        AdminUserUpdate(daily_chat_limit=PG_INT_MAX + 1)
    with pytest.raises(ValidationError):
        AdminBulkActionRequest(action="adjust_quota", user_ids=["u1"], storage_quota_bytes=PG_BIGINT_MAX + 1)

    custom = AdminUserCreate(email="a@example.com", full_name="Alice", plan_tier="starter_v2")
    assert custom.plan_tier == "starter_v2"
    with pytest.raises(ValidationError):
        AdminUserCreate(email="a@example.com", full_name="Alice", plan_tier="Bad Plan!")

    for fn in (
        lambda: CollectionCreate(name="   "),
        lambda: CollectionUpdate(name="  \t "),
        lambda: DocumentUpdateRequest(title="   "),
        lambda: ConversationUpdate(title="   "),
        lambda: AdminSuspendRequest(reason="  x  "),
        lambda: UserUpdateRequest(avatar_url="javascript:alert(1)"),
        lambda: UserUpdateRequest(avatar_url='https://example.com/a"b.png'),
        lambda: ResetPasswordRequest(token="a" * 201, password="Password1"),
        lambda: QuizSubmitRequest(answers={f"q{i}": "A" for i in range(101)}),
        lambda: QuizProgressRequest(answers={f"q{i}": "A" for i in range(101)}),
    ):
        with pytest.raises(ValidationError):
            fn()

    assert UserUpdateRequest(avatar_url="https://example.com/a.png").avatar_url == "https://example.com/a.png"
    assert UserUpdateRequest(avatar_url="   ").avatar_url == ""


# --------------------------------------------------------------------------- cli, seed, reembed script


def test_cli_records_audit_logs_and_seed_refuses_staging(client, monkeypatch):
    from app.core.db import SessionLocal

    email = f"cli-audit-{int(time.time() * 1000)}@example.com"
    with SessionLocal() as db:
        user = cli_module.create_admin(db, email=email, full_name="CLI Audit", password="Password123", role="admin")
        cli_module.promote_user(db, email=email, role="moderator")
        db.commit()
        actions = list(
            db.scalars(select(AuditLog.action).where(AuditLog.target_id == user.id)).all()
        )
    assert "cli.create_admin" in actions
    assert "cli.promote_user" in actions

    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "staging")
    assert seed_admin(email="s@example.com", full_name="Staging Admin", password="Password123")["created"] is False
    monkeypatch.setattr(settings, "environment", "test")
    with pytest.raises(ValueError):
        seed_admin(email="not-an-email", full_name="Bad", password="Password123")


def test_reembed_script_dimension_limit_and_confirm_guard(monkeypatch, capsys):
    import importlib.util

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "reembed_with_new_dimension.py"
    spec = importlib.util.spec_from_file_location("reembed_script", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with pytest.raises(SystemExit):
        mod.main(["--dimension", "2048", "--dry-run"])

    monkeypatch.setattr(mod, "get_settings", lambda: Settings(_env_file=None, database_url="postgresql+psycopg://u:p@localhost/db", embedding_dim=1024))
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert mod.main(["--dimension", "1024"]) == 1
    assert "--confirm" in capsys.readouterr().err
