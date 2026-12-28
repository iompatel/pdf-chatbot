from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import Request

from app.api.deps import client_ip
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.rate_limit import limiter
from app.core.security import ACCESS_COOKIE, OAUTH_STATE_COOKIE, REFRESH_COOKIE, hash_password, hash_token
from app.main import app
from app.models import (
    ApiKey,
    AuditLog,
    Collection,
    Conversation,
    Document,
    IngestionJob,
    Message,
    Plan,
    User,
    UserMfa,
    UserSession,
    Workspace,
    WorkspaceInvite,
    utcnow,
)
from app.schemas import Preferences
from app.services.audit import record_audit
from app.services.mfa import totp_code
from app.services.runtime_config import apply_runtime_overrides, invalidate_cache, set_setting
from tests.utils import admin_login, headers, login, make_pdf, new_client, register, unique_email, upload_one


def _set_runtime(key: str, value) -> None:
    with SessionLocal() as db:
        set_setting(db, key, value)
        db.commit()
        invalidate_cache()
        apply_runtime_overrides(db)


def _staff(role: str, password: str = "StaffPass123"):
    email = unique_email(role)
    with SessionLocal() as db:
        user = User(
            email=email,
            password_hash=hash_password(password),
            full_name=f"{role.title()} Tester",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=500 * 1024 * 1024,
            role=role,
            status="active",
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        uid = user.id
    c = new_client()
    res = admin_login(c, email, password)
    assert res.status_code == 200, res.text
    return c, uid, email, password


def _make_request(peer: str, xff: str = "", x_real_ip: str = "") -> Request:
    raw_headers = []
    if xff:
        raw_headers.append((b"x-forwarded-for", xff.encode("latin-1")))
    if x_real_ip:
        raw_headers.append((b"x-real-ip", x_real_ip.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": raw_headers,
        "client": (peer, 12345),
    }
    return Request(scope)


def test_c1_admin_reset_password_emails_and_hides_token(client, monkeypatch):
    import app.api.admin_users as admin_users_mod

    super_c, _, _, _ = _staff("super_admin")
    target_c = new_client()
    target = register(target_c, "c1target")
    uid = target["user"]["id"]
    key_res = target_c.post(
        "/api/v1/developer/api-keys",
        json={"name": "k1", "scopes": ["read"]},
        headers=headers(target_c),
    )
    assert key_res.status_code == 201
    api_key = key_res.json()["key"]

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        admin_users_mod,
        "send_password_reset_email",
        lambda to, url: sent.append((to, url)) or True,
    )
    _set_runtime("smtp_host", "smtp.example.test")
    try:
        res = super_c.post(
            f"/api/v1/admin/users/{uid}/reset-password",
            json={"force_reset": True},
            headers=headers(super_c),
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert "reset_token" not in body
        assert "reset_url" not in body
        assert body["email_sent"] is True
        assert body["api_keys_revoked"] >= 1
        assert len(sent) == 1 and sent[0][0] == target["email"]
        assert "/reset-password?token=" in sent[0][1]
        # Both sessions and API keys were revoked by forced reset.
        assert target_c.get("/api/v1/me").status_code == 401
        assert new_client().get("/api/v1/me", headers={"Authorization": f"Bearer {api_key}"}).status_code == 401
    finally:
        _set_runtime("smtp_host", "")

    # In production without SMTP, refuse instead of returning a plaintext token.
    settings = get_settings()
    fresh_c = new_client()
    fresh = register(fresh_c, "c1prod")
    monkeypatch.setattr(settings, "environment", "production")
    res_prod = super_c.post(
        f"/api/v1/admin/users/{fresh['user']['id']}/reset-password",
        json={"force_reset": True},
        headers=headers(super_c),
    )
    assert res_prod.status_code == 503
    assert "reset_token" not in res_prod.text
    assert fresh_c.get("/api/v1/me").status_code == 200
    monkeypatch.setattr(settings, "environment", "test")

    # Deleted account cannot have its password reset.
    with SessionLocal() as db:
        u = db.get(User, fresh["user"]["id"])
        u.status = "deleted"
        db.commit()
    assert (
        super_c.post(
            f"/api/v1/admin/users/{fresh['user']['id']}/reset-password",
            json={},
            headers=headers(super_c),
        ).status_code
        == 409
    )


def test_h1_admin_storage_cleanup_imports_credentials_and_blocks_traversal(client):
    from app.core.storage import get_storage

    super_c, _, _, super_pw = _staff("super_admin")
    user_c = new_client()
    register(user_c, "storage-owner")
    doc = upload_one(user_c, "keep.pdf", make_pdf([("Keep", "Do not delete this referenced PDF.")]))
    with SessionLocal() as db:
        referenced_key = db.get(Document, doc["id"]).storage_key

    storage = get_storage()
    orphan_key = "orphans/audit-orphan.bin"
    storage.save(orphan_key, b"orphan-data")
    assert storage.exists(orphan_key)

    bad_pw = super_c.post(
        "/api/v1/admin/storage/cleanup",
        json={"keys": [orphan_key], "password": "WrongPassword1"},
        headers=headers(super_c),
    )
    assert bad_pw.status_code == 400
    assert storage.exists(orphan_key)

    ok = super_c.post(
        "/api/v1/admin/storage/cleanup",
        json={"keys": [orphan_key, referenced_key, "../escape.pdf"], "password": super_pw},
        headers=headers(super_c),
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert orphan_key in body["deleted"]
    assert referenced_key in body["skipped"]
    assert "../escape.pdf" in body["skipped"]
    assert not storage.exists(orphan_key)
    assert storage.exists(referenced_key)


def test_h2_cross_role_rbac_scoping_users_sessions_audit_logs(client):
    super_c, super_id, _, _ = _staff("super_admin")
    admin_c, admin_id, _, _ = _staff("admin")
    mod_c, mod_id, _, _ = _staff("moderator")
    user_c = new_client()
    user = register(user_c, "h2user")
    user_id = user["user"]["id"]

    with SessionLocal() as db:
        record_audit(db, actor=db.get(User, super_id), action="super.secret.audit", target_type="system", target_id="1")
        record_audit(db, actor=db.get(User, admin_id), action="admin.visible.audit", target_type="system", target_id="2")
        db.commit()

    # Moderator: scoped to role == "user" only; blocked from audit logs.
    mod_users = mod_c.get("/api/v1/admin/users").json()["items"]
    assert all(u["role"] == "user" for u in mod_users)
    assert any(u["id"] == user_id for u in mod_users)
    mod_export = mod_c.get("/api/v1/admin/users/export", params={"format": "json"})
    assert mod_export.status_code == 200
    assert mod_export.headers.get("cache-control") == "no-store"
    assert all(u["role"] == "user" for u in mod_export.json()["items"])
    assert mod_c.get(f"/api/v1/admin/users/{admin_id}").status_code == 403
    mod_sessions = mod_c.get("/api/v1/admin/sessions").json()["items"]
    assert all(s["user_role"] == "user" for s in mod_sessions)
    assert mod_c.get("/api/v1/admin/audit-logs").status_code == 403
    assert mod_c.get("/api/v1/admin/audit-logs/export").status_code == 403

    # Admin: hides admin/super_admin from users/sessions and hides super_admin audit rows.
    admin_users = admin_c.get("/api/v1/admin/users").json()["items"]
    assert all(u["role"] not in {"admin", "super_admin"} for u in admin_users)
    assert admin_c.get(f"/api/v1/admin/users/{super_id}").status_code == 403
    admin_sessions = admin_c.get("/api/v1/admin/sessions").json()["items"]
    assert all(s["user_role"] not in {"admin", "super_admin"} for s in admin_sessions)
    admin_logs = admin_c.get("/api/v1/admin/audit-logs", params={"limit": 200}).json()["items"]
    actions = {item["action"] for item in admin_logs}
    assert "admin.visible.audit" in actions
    assert "super.secret.audit" not in actions
    audit_export = admin_c.get("/api/v1/admin/audit-logs/export", params={"format": "json"})
    assert audit_export.status_code == 200
    assert audit_export.headers.get("cache-control") == "no-store"
    assert all(item["action"] != "super.secret.audit" for item in audit_export.json()["items"])


def test_h3_admin_feedback_patch_enforces_manage_user(client):
    super_c, super_id, _, _ = _staff("super_admin")
    admin_c, _, _, _ = _staff("admin")
    user_c = new_client()
    user = register(user_c, "h3user")
    user_id = user["user"]["id"]

    with SessionLocal() as db:
        sc = Conversation(user_id=super_id, title="Super conv", scope_mode="all")
        uc = Conversation(user_id=user_id, title="User conv", scope_mode="all")
        db.add_all([sc, uc])
        db.flush()
        sm = Message(conversation_id=sc.id, user_id=super_id, role="assistant", content="Super msg", feedback=-1)
        um = Message(conversation_id=uc.id, user_id=user_id, role="assistant", content="User msg", feedback=-1)
        db.add_all([sm, um])
        db.commit()
        sm_id, um_id = sm.id, um.id

    assert (
        admin_c.patch(
            f"/api/v1/admin/feedback/{sm_id}",
            json={"status": "resolved", "admin_note": "nope"},
            headers=headers(admin_c),
        ).status_code
        == 403
    )
    assert (
        super_c.patch(
            f"/api/v1/admin/feedback/{sm_id}",
            json={"status": "resolved", "admin_note": "ok"},
            headers=headers(super_c),
        ).status_code
        == 200
    )
    assert (
        admin_c.patch(
            f"/api/v1/admin/feedback/{um_id}",
            json={"status": "reviewed", "admin_note": "checked"},
            headers=headers(admin_c),
        ).status_code
        == 200
    )


def test_h4_mfa_strict_stepup_policy_gate_refresh_and_disable_block(client, monkeypatch):
    import app.services.mfa as mfa_svc

    clock = [1_700_000_000.0]
    monkeypatch.setattr(mfa_svc.time, "time", lambda: clock[0])

    # 1. Password user: setup requires password; recovery/disable require password AND second factor.
    user_c = new_client()
    data = register(user_c, "h4user")
    pw = data["password"]
    assert user_c.post("/api/v1/mfa/setup", headers=headers(user_c)).status_code == 401
    assert user_c.post("/api/v1/mfa/setup", json={"password": "WrongPassword1"}, headers=headers(user_c)).status_code == 401
    setup = user_c.post("/api/v1/mfa/setup", json={"password": pw}, headers=headers(user_c))
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert user_c.post("/api/v1/mfa/enable", json={"code": totp_code(secret, for_time=clock[0])}, headers=headers(user_c)).status_code == 200

    # Password-only or code-only rejected on recovery-codes and disable.
    clock[0] += 30
    assert user_c.post("/api/v1/mfa/recovery-codes", json={"password": pw}, headers=headers(user_c)).status_code == 401
    assert user_c.post("/api/v1/mfa/recovery-codes", json={"code": totp_code(secret, for_time=clock[0])}, headers=headers(user_c)).status_code == 401
    regen = user_c.post(
        "/api/v1/mfa/recovery-codes",
        json={"password": pw, "code": totp_code(secret, for_time=clock[0])},
        headers=headers(user_c),
    )
    assert regen.status_code == 200, regen.text
    new_recovery = regen.json()["recovery_codes"]

    clock[0] += 30
    assert user_c.post("/api/v1/mfa/disable", json={"password": pw}, headers=headers(user_c)).status_code == 401
    assert user_c.post("/api/v1/mfa/disable", json={"code": totp_code(secret, for_time=clock[0])}, headers=headers(user_c)).status_code == 401
    disabled = user_c.post(
        "/api/v1/mfa/disable",
        json={"password": pw, "recovery_code": new_recovery[0]},
        headers=headers(user_c),
    )
    assert disabled.status_code == 200, disabled.text

    with SessionLocal() as db:
        acts = set(db.scalars(select(AuditLog.action).where(AuditLog.actor_user_id == data["user"]["id"])).all())
    assert {"mfa.setup", "mfa.enabled", "mfa.recovery_codes_regenerated", "mfa.disabled"} <= acts

    # 2. Enforced role policy gate for regular user & mandatory MFA on isolated admin auth.
    pol_c = new_client()
    pol_data = register(pol_c, "h4pol")
    pol_pw = pol_data["password"]
    api_key = pol_c.post(
        "/api/v1/developer/api-keys",
        json={"name": "pol-key", "scopes": ["read"]},
        headers=headers(pol_c),
    ).json()["key"]
    _set_runtime("enforce_mfa_roles", "user")
    try:
        assert pol_c.get("/api/v1/documents").status_code == 403
        assert pol_c.post("/api/v1/auth/refresh", headers=headers(pol_c)).status_code == 403
        assert new_client().get("/api/v1/me", headers={"Authorization": f"Bearer {api_key}"}).status_code == 403
        # Allowlisted endpoints still work for enrollment.
        assert pol_c.get("/api/v1/me").status_code == 200
        assert pol_c.get("/api/v1/mfa/status").json()["required"] is True
        m_setup = pol_c.post("/api/v1/mfa/setup", json={"password": pol_pw}, headers=headers(pol_c))
        assert m_setup.status_code == 200
        m_secret = m_setup.json()["secret"]
        assert pol_c.post("/api/v1/mfa/enable", json={"code": totp_code(m_secret, for_time=clock[0])}, headers=headers(pol_c)).status_code == 200
        # Now unlocked; disable is still blocked while role is enforced.
        assert pol_c.get("/api/v1/documents").status_code == 200
        assert pol_c.post("/api/v1/auth/refresh", headers=headers(pol_c)).status_code == 200
        clock[0] += 30
        assert (
            pol_c.post(
                "/api/v1/mfa/disable",
                json={"password": pol_pw, "code": totp_code(m_secret, for_time=clock[0])},
                headers=headers(pol_c),
            ).status_code
            == 403
        )
    finally:
        _set_runtime("enforce_mfa_roles", "")


def test_h5_api_keys_revoked_on_suspend_soft_delete_role_and_email_change(client):
    super_c, _, _, super_pw = _staff("super_admin")
    user_c = new_client()
    user = register(user_c, "h5user")
    uid = user["user"]["id"]

    def make_key(name: str) -> str:
        res = user_c.post("/api/v1/developer/api-keys", json={"name": name, "scopes": ["read"]}, headers=headers(user_c))
        assert res.status_code == 201, res.text
        return res.json()["key"]

    # Suspend revokes API keys and reactivating does NOT resurrect them.
    k1 = make_key("suspend-key")
    assert super_c.post(f"/api/v1/admin/users/{uid}/suspend", json={"reason": "test"}, headers=headers(super_c)).status_code == 200
    assert new_client().get("/api/v1/me", headers={"Authorization": f"Bearer {k1}"}).status_code in {401, 403}
    assert super_c.post(f"/api/v1/admin/users/{uid}/activate", headers=headers(super_c)).status_code == 200
    assert new_client().get("/api/v1/me", headers={"Authorization": f"Bearer {k1}"}).status_code == 401

    assert login(user_c, user["email"], user["password"]).status_code == 200
    k2 = make_key("email-key")
    new_email = unique_email("h5changed")
    assert super_c.patch(f"/api/v1/admin/users/{uid}", json={"email": new_email}, headers=headers(super_c)).status_code == 200
    assert new_client().get("/api/v1/me", headers={"Authorization": f"Bearer {k2}"}).status_code == 401
    assert user_c.get("/api/v1/me").status_code == 401

    assert login(user_c, new_email, user["password"]).status_code == 200
    k3 = make_key("role-key")
    assert super_c.patch(f"/api/v1/admin/users/{uid}", json={"role": "moderator"}, headers=headers(super_c)).status_code == 200
    assert new_client().get("/api/v1/me", headers={"Authorization": f"Bearer {k3}"}).status_code == 401
    # Promoted moderator can no longer sign in via public /auth/login (must use isolated admin auth).
    assert login(new_client(), new_email, user["password"]).status_code == 401
    assert admin_login(new_client(), new_email, user["password"]).status_code == 200

    # Demote back to user to test soft-delete API key revocation on a regular user account.
    assert super_c.patch(f"/api/v1/admin/users/{uid}", json={"role": "user"}, headers=headers(super_c)).status_code == 200
    assert login(user_c, new_email, user["password"]).status_code == 200
    k4 = make_key("delete-key")
    assert (
        super_c.request("DELETE", f"/api/v1/admin/users/{uid}?mode=soft", json={"password": super_pw}, headers=headers(super_c)).status_code
        == 200
    )
    with SessionLocal() as db:
        row = db.scalar(select(ApiKey).where(ApiKey.user_id == uid, ApiKey.name == "delete-key"))
        assert row is not None and row.revoked_at is not None
    assert new_client().get("/api/v1/me", headers={"Authorization": f"Bearer {k4}"}).status_code in {401, 403}


def test_h6_client_ip_trusted_proxy_and_ip_independent_rate_limits(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "trust_proxy_headers", False)
    assert client_ip(_make_request("198.51.100.7", xff="1.2.3.4, 203.0.113.9")) == "198.51.100.7"

    monkeypatch.setattr(settings, "trust_proxy_headers", True)
    assert client_ip(_make_request("10.0.0.1", xff="1.2.3.4, 203.0.113.9")) == "203.0.113.9"
    assert client_ip(_make_request("10.0.0.1", xff="not-an-ip, 203.0.113.9")) == "203.0.113.9"
    assert client_ip(_make_request("10.0.0.1", xff="bad, worse", x_real_ip="192.0.2.5")) == "192.0.2.5"

    # Fail closed when no trusted proxy CIDRs are configured.
    with monkeypatch.context() as mp:
        mp.setattr(settings, "trusted_proxy_cidrs", "")
        assert client_ip(_make_request("10.0.0.1", xff="1.2.3.4, 203.0.113.9")) == "10.0.0.1"
        assert client_ip(_make_request("10.0.0.1", x_real_ip="192.0.2.5")) == "10.0.0.1"
    # Public peers cannot spoof forwarding headers with default private CIDRs.
    assert client_ip(_make_request("198.51.100.7", xff="203.0.113.9", x_real_ip="203.0.113.9")) == "198.51.100.7"

    # With trusted_proxy_cidrs configured, skip trusted hops from right and ignore untrusted peers.
    import app.api.deps as deps_mod

    with monkeypatch.context() as mp:
        mp.setattr(
            deps_mod,
            "get_settings",
            lambda: SimpleNamespace(
                trust_proxy_headers=True,
                trusted_proxy_cidrs="10.0.0.0/8",
                trusted_proxy_hops=1,
            ),
        )
        assert client_ip(_make_request("10.0.0.5", xff="1.2.3.4, 203.0.113.9, 10.0.0.2")) == "203.0.113.9"
        assert client_ip(_make_request("198.51.100.1", xff="1.2.3.4")) == "198.51.100.1"

    # IP-independent per-account login limit fires even with varying X-Forwarded-For values.
    from app.core.rate_limit import SlidingWindowRateLimiter

    user_c = new_client()
    user = register(user_c, "h6acct")
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(deps_mod, "limiter", SlidingWindowRateLimiter())
    statuses = []
    for i in range(27):
        res = new_client().post(
            "/api/v1/auth/login",
            json={"email": user["email"], "password": "WrongPassword1"},
            headers={"X-Forwarded-For": f"198.51.100.{i + 1}"},
        )
        statuses.append(res.status_code)
    assert 429 in statuses


def test_staff_api_key_blocked_admin_me_storage_and_admin_password_change_revokes_keys(client):
    from tests.utils import admin_headers

    super_c, super_id, _email, password = _staff("super_admin")
    raw_key = "pfc_test_secret123"
    with SessionLocal() as db:
        db.add(
            ApiKey(
                user_id=super_id,
                name="legacy-key",
                prefix="pfc_test",
                key_hash=hash_token(raw_key),
                scopes=["read"],
                created_at=utcnow(),
            )
        )
        db.add(
            Document(
                user_id=super_id,
                title="Admin doc",
                original_name="admin.pdf",
                storage_key="admin/doc.pdf",
                sha256_hash="a" * 64,
                size_bytes=1234,
                status="ready",
            )
        )
        db.commit()
    denied = new_client().get("/api/v1/me", headers={"Authorization": f"Bearer {raw_key}"})
    assert denied.status_code == 401
    assert denied.json()["detail"] == "Your session has expired. Please sign in again."

    me = super_c.get("/api/v1/admin/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["storage_used_bytes"] == 1234

    changed = super_c.post(
        "/api/v1/admin/auth/password",
        json={"current_password": password, "new_password": "NewStaffPass123!"},
        headers=admin_headers(super_c),
    )
    assert changed.status_code == 200, changed.text
    with SessionLocal() as db:
        key_row = db.scalar(select(ApiKey).where(ApiKey.user_id == super_id, ApiKey.prefix == "pfc_test"))
        assert key_row is not None and key_row.revoked_at is not None


def test_h7_impersonation_guards_gates_revoked_actor_and_atomic_stop(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_impersonation_enabled", True)
    super_c, super_id, super_email, _ = _staff("super_admin")
    user_c = new_client()
    user = register(user_c, "h7user")
    uid = user["user"]["id"]
    target_sessions = user_c.get("/api/v1/me/sessions").json()["items"]
    assert target_sessions

    started = super_c.post(f"/api/v1/admin/users/{uid}/impersonate", headers=headers(super_c))
    assert started.status_code == 200, started.text
    assert super_c.patch("/api/v1/me", json={"full_name": "Hacked Name"}, headers=headers(super_c)).status_code == 403
    assert super_c.delete(f"/api/v1/me/sessions/{target_sessions[0]['id']}", headers=headers(super_c)).status_code == 403
    assert super_c.delete("/api/v1/me/chats", headers=headers(super_c)).status_code == 403

    export = super_c.get("/api/v1/me/export")
    assert export.status_code == 200
    assert export.headers.get("cache-control") == "no-store"
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(AuditLog.id).where(AuditLog.action == "user.export", AuditLog.target_id == uid)
            )
            is not None
        )

    # Stop remains allowlisted even under force_password_reset, unverified email, and enforce_mfa_roles.
    with SessionLocal() as db:
        u = db.get(User, uid)
        u.force_password_reset = True
        u.email_verified = False
        db.commit()
    _set_runtime("smtp_host", "smtp.example.test")
    _set_runtime("enforce_mfa_roles", "user")
    try:
        # Save impersonation cookies to verify concurrent /stop mints only ONE super_admin session.
        imp_cookies = {
            ACCESS_COOKIE: super_c.cookies.get(ACCESS_COOKIE),
            REFRESH_COOKIE: super_c.cookies.get(REFRESH_COOKIE),
            "pdfchat_csrf": super_c.cookies.get("pdfchat_csrf"),
        }

        def _call_stop():
            c = new_client()
            cookie_header = "; ".join(f"{k}={v}" for k, v in imp_cookies.items())
            return c.post(
                "/api/v1/admin/impersonation/stop",
                headers={"X-CSRF-Token": imp_cookies["pdfchat_csrf"], "Cookie": cookie_header},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda _: _call_stop(), range(2)))
        assert sorted(codes) == [200, 401], codes
    finally:
        _set_runtime("smtp_host", "")
        _set_runtime("enforce_mfa_roles", "")

    # If the impersonator is suspended/demoted, the active impersonation session dies immediately.
    super2_c, super2_id, _, _ = _staff("super_admin")
    u2_c = new_client()
    u2 = register(u2_c, "h7revoked")
    assert super2_c.post(f"/api/v1/admin/users/{u2['user']['id']}/impersonate", headers=headers(super2_c)).status_code == 200
    with SessionLocal() as db:
        s2 = db.get(User, super2_id)
        s2.role = "admin"
        db.commit()
    assert super2_c.get("/api/v1/me").status_code == 401


def test_api_keys_blocked_on_me_export_and_sessions_and_me_hardening(client):
    user_c = new_client()
    data = register(user_c, "mehard")
    read_key = user_c.post(
        "/api/v1/developer/api-keys",
        json={"name": "rk", "scopes": ["read"]},
        headers=headers(user_c),
    ).json()["key"]
    write_key = user_c.post(
        "/api/v1/developer/api-keys",
        json={"name": "wk", "scopes": ["write"]},
        headers=headers(user_c),
    ).json()["key"]
    for key in (read_key, write_key):
        auth = {"Authorization": f"Bearer {key}"}
        assert new_client().get("/api/v1/me/export", headers=auth).status_code == 403
        assert new_client().get("/api/v1/me/sessions", headers=auth).status_code == 403

    # Avatar URL validation rejects dangerous schemes and CSS breakout characters.
    for bad in ("javascript:alert(1)", "data:text/html,<script>", 'https://example.com/a.png")}'):
        assert user_c.patch("/api/v1/me", json={"avatar_url": bad}, headers=headers(user_c)).status_code == 422
    assert user_c.patch("/api/v1/me", json={"avatar_url": "https://example.com/ok.png"}, headers=headers(user_c)).status_code == 200

    # Password change rotates the session ID and CSRF token.
    old_sid = next(s["id"] for s in user_c.get("/api/v1/me/sessions").json()["items"] if s["is_current"])
    old_csrf = user_c.cookies.get("pdfchat_csrf")
    changed = user_c.post(
        "/api/v1/me/change-password",
        json={"current_password": data["password"], "new_password": "RotatedPass99"},
        headers=headers(user_c),
    )
    assert changed.status_code == 200
    assert changed.json()["csrf_token"] != old_csrf
    new_sid = next(s["id"] for s in user_c.get("/api/v1/me/sessions").json()["items"] if s["is_current"])
    assert new_sid != old_sid


def test_oauth_firebase_hardening_passwordless_delete_and_suspended_invite(client, monkeypatch):
    import app.api.auth as auth_mod
    import app.services.firebase_auth as firebase_auth

    email = unique_email("fbhard")
    claims = {
        "sub": "uid-1",
        "email": email,
        "email_verified": True,
        "name": "FB Hard",
        "picture": "javascript:alert(1)",
    }
    monkeypatch.setattr(firebase_auth, "verify_firebase_id_token", lambda token: claims)
    fb_c = new_client()
    created = fb_c.post("/api/v1/auth/firebase", json={"id_token": "x" * 30})
    assert created.status_code == 200, created.text
    assert created.json()["user"]["avatar_url"] is None

    # Mismatched provider UID for same email is rejected.
    claims["sub"] = "uid-2"
    assert new_client().post("/api/v1/auth/firebase", json={"id_token": "x" * 30}).status_code == 409

    # Unverified passwordless account (status=active) cannot be linked via Firebase.
    claims["sub"] = "uid-1"
    with SessionLocal() as db:
        u = db.get(User, created.json()["user"]["id"])
        u.email_verified = False
        db.commit()
    assert new_client().post("/api/v1/auth/firebase", json={"id_token": "x" * 30}).status_code == 409

    # Never-verified pending_verification signup CAN be reclaimed safely by a verified Firebase
    # token (wiping the unverified password hash so an attacker cannot pre-hijack the account).
    pending_email = unique_email("fbpending")
    pending_reg = new_client()
    assert register(pending_reg, "fbpending-tmp")["user"] is not None
    with SessionLocal() as db:
        from app.core.security import hash_password

        p_user = User(
            email=pending_email,
            password_hash=hash_password("AttackerPass123"),
            full_name="Victim",
            email_verified=False,
            status="pending_verification",
            preferences={},
        )
        db.add(p_user)
        db.commit()
        p_user_id = p_user.id
    claims = {
        "sub": "uid-victim-verified",
        "email": pending_email,
        "email_verified": True,
        "name": "Real Victim",
    }
    monkeypatch.setattr(firebase_auth, "verify_firebase_id_token", lambda token: claims)
    victim = new_client()
    reclaimed = victim.post("/api/v1/auth/firebase", json={"id_token": "v" * 30})
    assert reclaimed.status_code == 200, reclaimed.text
    assert reclaimed.json()["user"]["email_verified"] is True
    assert reclaimed.json()["user"]["status"] == "active"
    assert reclaimed.json()["user"]["has_password"] is False
    # Pre-registered password must never work after verified Firebase reclaim.
    assert login(new_client(), pending_email, "AttackerPass123").status_code == 401
    with SessionLocal() as db:
        r_user = db.get(User, p_user_id)
        assert r_user is not None and r_user.password_hash is None
        assert r_user.preferences.get("firebase_uid") == "uid-victim-verified"

    # Passwordless DELETE /me requires typing account email.
    assert fb_c.request("DELETE", "/api/v1/me", json={}, headers=headers(fb_c)).status_code == 400
    assert fb_c.request("DELETE", "/api/v1/me", json={"password": "wrong@example.com"}, headers=headers(fb_c)).status_code == 400
    assert fb_c.request("DELETE", "/api/v1/me", json={"password": email}, headers=headers(fb_c)).status_code == 200

    # Google callback keeps cookie on state mismatch, and clears it on exchange error after state match.
    settings = get_settings()
    monkeypatch.setattr(settings, "oauth_google_client_id", "gid")
    monkeypatch.setattr(settings, "oauth_google_client_secret", "gsecret")
    g_c = new_client()
    init = g_c.post("/api/v1/auth/oauth/google", json={"provider": "google"})
    assert init.status_code == 200
    assert g_c.cookies.get(OAUTH_STATE_COOKIE)
    state = parse_qs(urlparse(init.json()["oauth_url"]).query)["state"][0]
    bad_cb = g_c.get("/api/v1/auth/callback/google", params={"code": "abc", "state": "wrong"})
    assert bad_cb.status_code == 400
    assert g_c.cookies.get(OAUTH_STATE_COOKIE)

    class FailingHttpxClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, *args, **kwargs):
            return SimpleNamespace(status_code=400, json=lambda: {})

    monkeypatch.setattr(auth_mod.httpx, "Client", FailingHttpxClient)
    fail_cb = g_c.get("/api/v1/auth/callback/google", params={"code": "abc", "state": state})
    assert fail_cb.status_code == 400
    assert any(OAUTH_STATE_COOKIE in sc and "Max-Age=0" in sc for sc in fail_cb.headers.get_list("set-cookie"))

    # Suspended workspace invite is rejected at registration.
    owner_c = new_client()
    owner = register(owner_c, "wsinvite")
    invitee_email = unique_email("invitee")
    raw_invite = "inv_suspended_token_1234567890"
    with SessionLocal() as db:
        ws = Workspace(
            name="Suspended WS",
            slug=f"susp-{utcnow().timestamp():.0f}",
            owner_id=owner["user"]["id"],
            is_suspended=True,
        )
        db.add(ws)
        db.flush()
        db.add(
            WorkspaceInvite(
                workspace_id=ws.id,
                email=invitee_email,
                role="viewer",
                token_hash=hash_token(raw_invite),
                expires_at=utcnow() + timedelta(days=1),
            )
        )
        db.commit()
    reg = new_client().post(
        "/api/v1/auth/register",
        json={
            "full_name": "Invitee Test",
            "email": invitee_email,
            "password": "StrongPass1",
            "invite_token": raw_invite,
        },
    )
    assert reg.status_code == 403


def test_admin_ai_content_plans_and_jobs_audit_fixes(client):
    super_c, super_id, _, _ = _staff("super_admin")
    admin_c, admin_id, _, _ = _staff("admin")
    mod_c, _, _, _ = _staff("moderator")
    user_c = new_client()
    user = register(user_c, "miscaudit")
    user_id = user["user"]["id"]

    # admin_ai bounds validation & non-super-admin redaction.
    assert super_c.patch("/api/v1/admin/settings", json={"values": {"dense_top_k": 999}}, headers=headers(super_c)).status_code == 422
    assert super_c.patch("/api/v1/admin/settings", json={"values": {"llm_base_url": "ftp://evil.example"}}, headers=headers(super_c)).status_code == 422
    assert super_c.patch("/api/v1/admin/settings", json={"values": {"embedding_backend": "bogus"}}, headers=headers(super_c)).status_code == 422
    assert super_c.patch("/api/v1/admin/settings", json={"values": {"chunk_target_tokens": 200, "chunk_overlap_tokens": 250}}, headers=headers(super_c)).status_code == 422

    _set_runtime("llm_api_key", "sk-real-secret-value-5678")
    _set_runtime("llm_base_url", "https://api.example.com/v1")
    try:
        admin_items = {i["key"]: i for i in admin_c.get("/api/v1/admin/settings").json()["items"]}
        assert admin_items["llm_api_key"]["value"] == "[SET]"
        assert admin_items["llm_base_url"]["value"] == "[CONFIGURED]"
        hd = admin_c.get("/api/v1/admin/system/health-detail")
        assert hd.status_code == 200
        assert hd.headers.get("cache-control") == "no-store"
        assert hd.json()["diagnostics"]["settings"]["llm_api_key"] == "[SET]"
    finally:
        _set_runtime("llm_api_key", "")
        _set_runtime("llm_base_url", "")

    # admin_content: typed PATCH rejects non-string collection_id with 422 (not 500).
    doc = upload_one(user_c, "typed.pdf", make_pdf([("Typed", "Typed document update test.")]))
    assert mod_c.patch(f"/api/v1/admin/documents/{doc['id']}", json={"collection_id": 123}, headers=headers(mod_c)).status_code == 422

    # admin_content: reindex-bulk with failed=True scopes to manageable docs (no 403 for moderator).
    with SessionLocal() as db:
        admin_doc = Document(
            user_id=admin_id,
            title="Admin Failed",
            original_name="af.pdf",
            storage_key="missing/af.pdf",
            sha256_hash="a" * 64,
            size_bytes=10,
            status="failed",
        )
        db.add(admin_doc)
        db.commit()
    bulk = mod_c.post("/api/v1/admin/documents/reindex-bulk", json={"failed": True}, headers=headers(mod_c))
    assert bulk.status_code == 200, bulk.text

    # admin_content: deleting a collection does NOT widen scope_mode to "all".
    with SessionLocal() as db:
        col = Collection(user_id=user_id, name="Scoped Col")
        db.add(col)
        db.flush()
        conv = Conversation(user_id=user_id, title="Scoped Chat", scope_mode="collection", collection_id=col.id)
        db.add(conv)
        db.commit()
        col_id, conv_id = col.id, conv.id
    assert mod_c.delete(f"/api/v1/admin/collections/{col_id}", headers=headers(mod_c)).status_code == 200
    with SessionLocal() as db:
        refreshed = db.get(Conversation, conv_id)
        assert refreshed.collection_id is None
        assert refreshed.scope_mode == "collection"

    # admin_plans: protect built-in plans, propagate quota, block deleting active plans, validate announcement dates.
    plans = {p["slug"]: p for p in super_c.get("/api/v1/admin/plans").json()["items"]}
    assert super_c.delete(f"/api/v1/admin/plans/{plans['free']['id']}", headers=headers(super_c)).status_code == 409
    custom_slug = f"team_{int(utcnow().timestamp())}"
    custom = super_c.post(
        "/api/v1/admin/plans",
        json={"slug": custom_slug, "name": "Team Plan", "storage_quota_bytes": 1000},
        headers=headers(super_c),
    )
    assert custom.status_code == 201, custom.text
    custom_id = custom.json()["plan"]["id"]
    with SessionLocal() as db:
        auto_u = User(
            email=unique_email("autoq"),
            password_hash=hash_password("Pass12345"),
            full_name="Auto Quota",
            preferences={},
            storage_quota_b=1000,
            storage_quota_custom=False,
            plan_tier=custom_slug,
        )
        cust_u = User(
            email=unique_email("custq"),
            password_hash=hash_password("Pass12345"),
            full_name="Custom Quota",
            preferences={},
            storage_quota_b=7777,
            storage_quota_custom=True,
            plan_tier=custom_slug,
        )
        db.add_all([auto_u, cust_u])
        db.commit()
        auto_id, cust_id = auto_u.id, cust_u.id
    upd = super_c.patch(
        f"/api/v1/admin/plans/{custom_id}",
        json={"storage_quota_bytes": 5555},
        headers=headers(super_c),
    )
    assert upd.status_code == 200 and upd.json()["propagated_users"] == 1
    with SessionLocal() as db:
        assert db.get(User, auto_id).storage_quota_b == 5555
        assert db.get(User, cust_id).storage_quota_b == 7777
    assert super_c.delete(f"/api/v1/admin/plans/{custom_id}", headers=headers(super_c)).status_code == 409
    assert (
        super_c.post(
            "/api/v1/admin/announcements",
            json={
                "title": "Bad window",
                "body": "Ends before start",
                "starts_at": "2030-01-10T00:00:00Z",
                "ends_at": "2030-01-01T00:00:00Z",
            },
            headers=headers(super_c),
        ).status_code
        == 422
    )

    # admin_jobs: cleanup uses finished_at (not created_at) when finished_at is present.
    now = utcnow()
    with SessionLocal() as db:
        recent_finish = IngestionJob(
            document_id=doc["id"],
            user_id=user_id,
            stage="done",
            status="succeeded",
            created_at=now - timedelta(days=45),
            finished_at=now - timedelta(days=1),
        )
        old_finish = IngestionJob(
            document_id=doc["id"],
            user_id=user_id,
            stage="done",
            status="succeeded",
            created_at=now - timedelta(days=45),
            finished_at=now - timedelta(days=40),
        )
        db.add_all([recent_finish, old_finish])
        db.commit()
        recent_id, old_id = recent_finish.id, old_finish.id
    cleanup = super_c.delete("/api/v1/admin/jobs/cleanup", params={"older_than_days": 30}, headers=headers(super_c))
    assert cleanup.status_code == 200
    with SessionLocal() as db:
        assert db.get(IngestionJob, recent_id) is not None
        assert db.get(IngestionJob, old_id) is None
