from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models import PasswordResetToken, User
from app.schemas import Preferences
from app.services.mfa import totp_code
from tests.utils import admin_headers, admin_login, headers, login, new_client, register, unique_email


def _seed_user(role: str, password: str = "StrongStaff123!") -> tuple[str, str]:
    email = unique_email(f"iso-{role}")
    with SessionLocal() as db:
        u = User(
            email=email,
            password_hash=hash_password(password),
            full_name=f"{role} User",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=500 * 1024 * 1024,
            role=role,
            status="active",
        )
        db.add(u)
        db.commit()
        return u.id, email


@pytest.mark.parametrize("role", ["moderator", "admin", "super_admin"])
def test_staff_roles_blocked_on_public_login_and_forgot_password(client, role):
    uid, email = _seed_user(role)
    c = new_client()
    res = login(c, email, "StrongStaff123!")
    assert res.status_code == 401
    assert "pdfchat_access" not in c.cookies

    fp = c.post("/api/v1/auth/forgot-password", json={"email": email})
    assert fp.status_code == 200
    assert "reset_token" not in fp.json()
    with SessionLocal() as db:
        assert db.query(PasswordResetToken).filter(PasswordResetToken.user_id == uid).count() == 0


def test_regular_user_cannot_login_or_access_isolated_admin(client):
    user_c = new_client()
    data = register(user_c, "normal")
    # Regular user rejected identically on /admin/auth/login
    denied = admin_login(new_client(), data["email"], data["password"])
    assert denied.status_code == 401
    assert denied.json()["detail"] == "Invalid credentials."
    # User session cookie rejected on /api/v1/admin/*
    assert user_c.get("/api/v1/admin/overview").status_code == 401
    assert user_c.get("/api/v1/admin/auth/me").status_code == 401


def test_admin_cookie_rejected_on_public_me_and_origin_enforced(client, monkeypatch):
    _, email = _seed_user("admin")
    c = new_client()
    assert admin_login(c, email, "StrongStaff123!").status_code == 200
    assert c.get("/api/v1/admin/auth/me").status_code == 200
    assert c.get("/api/v1/me").status_code == 401

    # Disallowed Origin (e.g., public user app origin) rejected on /api/v1/admin/*
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_frontend_url", "https://pdf-chatbot-admin.example")
    monkeypatch.setattr(settings, "admin_cors_origins", "https://pdf-chatbot-admin.example")
    bad = c.get("/api/v1/admin/overview", headers={"Origin": "https://pdf-chatbot-web.example"})
    assert bad.status_code == 403
    ok = c.get("/api/v1/admin/overview", headers={"Origin": "https://pdf-chatbot-admin.example"})
    assert ok.status_code == 200
    assert ok.headers.get("access-control-allow-origin") == "https://pdf-chatbot-admin.example"
    assert ok.headers.get("cache-control") == "no-store"
    assert "noindex" in (ok.headers.get("x-robots-tag") or "")


def test_admin_csrf_required_and_impersonation_disabled(client):
    _, email = _seed_user("super_admin")
    user_c = new_client()
    target = register(user_c, "victim")

    c = new_client()
    assert admin_login(c, email, "StrongStaff123!").status_code == 200
    assert c.post("/api/v1/admin/auth/logout").status_code == 403
    # Impersonation disabled by default on isolated origin
    imp = c.post(
        f"/api/v1/admin/users/{target['user']['id']}/impersonate",
        headers=admin_headers(c),
    )
    assert imp.status_code == 403


def test_moderator_cannot_escalate_to_admin_routes(client):
    _, mod_email = _seed_user("moderator")
    c = new_client()
    assert admin_login(c, mod_email, "StrongStaff123!").status_code == 200
    assert c.get("/api/v1/admin/overview").status_code == 200
    assert c.get("/api/v1/admin/settings").status_code == 403
    assert c.get("/api/v1/admin/analytics/timeseries?metric=messages&range=7d").status_code == 403
    assert c.post("/api/v1/admin/users", json={"email": unique_email("x"), "full_name": "X"}, headers=admin_headers(c)).status_code == 403


def test_mandatory_mfa_enrollment_and_totp_verification(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_require_mfa", True)
    _, email = _seed_user("admin")
    c = new_client()

    first = admin_login(c, email, "StrongStaff123!")
    assert first.status_code == 403
    assert first.json()["detail"] == "mfa_setup_required"
    setup_token = first.json()["setup_token"]

    setup = c.post("/api/v1/admin/auth/mfa/setup", json={"setup_token": setup_token})
    assert setup.status_code == 200
    secret = setup.json()["secret"]
    recovery_codes = setup.json()["recovery_codes"]
    assert len(recovery_codes) >= 8

    code = totp_code(secret)
    enabled = c.post(
        "/api/v1/admin/auth/mfa/enable",
        json={"setup_token": setup_token, "code": code},
    )
    assert enabled.status_code == 200, enabled.text
    assert c.get("/api/v1/admin/auth/me").status_code == 200

    # Logout and re-login requires TOTP code (and rejects wrong code).
    assert c.post("/api/v1/admin/auth/logout", headers=admin_headers(c)).status_code == 200
    assert c.get("/api/v1/admin/auth/me").status_code == 401

    c2 = new_client()
    need_mfa = admin_login(c2, email, "StrongStaff123!")
    assert need_mfa.status_code == 401
    assert need_mfa.json()["detail"] == "mfa_required"

    bad = admin_login(c2, email, "StrongStaff123!", mfa_code="000000")
    assert bad.status_code == 401

    good = admin_login(c2, email, "StrongStaff123!", recovery_code=recovery_codes[0])
    assert good.status_code == 200, good.text
    assert c2.get("/api/v1/admin/auth/me").status_code == 200


def test_admin_ip_allowlist_and_kill_switch(client, monkeypatch):
    settings = get_settings()
    _, email = _seed_user("admin")
    c = new_client()
    ping = c.get("/api/v1/admin/auth/ping")
    assert ping.status_code == 200 and ping.json() == {"ok": True}
    assert ping.headers.get("cache-control") == "no-store"
    monkeypatch.setattr(settings, "admin_ip_allowlist", "203.0.113.0/24")
    assert admin_login(c, email, "StrongStaff123!").status_code == 403
    monkeypatch.setattr(settings, "admin_ip_allowlist", "")
    monkeypatch.setattr(settings, "admin_login_enabled", False)
    assert admin_login(c, email, "StrongStaff123!").status_code == 503
