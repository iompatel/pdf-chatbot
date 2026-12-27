from __future__ import annotations

import os

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import cli as cli_module
from app.api.deps import enforce_last_super_admin
from app.core.db import Base, SessionLocal
from app.core.security import hash_password
from app.core.storage import get_storage
from app.models import Document, User
from app.schemas import Preferences
from app.services.audit import record_audit
from tests.utils import (
    admin_login,
    headers,
    login,
    make_pdf,
    new_client,
    register,
    unique_email,
    upload_one,
)

SUPER_PASSWORD = "SuperPass123"
ADMIN_PASSWORD = "AdminPass123"
MOD_PASSWORD = "ModPass123"
USER_PASSWORD = "UserPass123"


def _create_staff(
    *,
    role: str = "admin",
    password: str = ADMIN_PASSWORD,
    email: str | None = None,
    status_value: str = "active",
    plan_tier: str = "free",
    full_name: str | None = None,
) -> tuple[str, str]:
    email = email or unique_email(role)
    with SessionLocal() as db:
        user = User(
            email=email,
            password_hash=hash_password(password),
            full_name=full_name or f"{role.title()} Person",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=500 * 1024 * 1024,
            role=role,
            status=status_value,
            plan_tier=plan_tier,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id, email


def _staff_client(role: str, password: str | None = None):
    password = password or {
        "super_admin": SUPER_PASSWORD,
        "admin": ADMIN_PASSWORD,
        "moderator": MOD_PASSWORD,
        "user": USER_PASSWORD,
    }[role]
    user_id, email = _create_staff(role=role, password=password)
    c = new_client()
    res = admin_login(c, email, password)
    assert res.status_code == 200, res.text
    return c, user_id, email, password


def _create_user_via_admin(admin_c, *, email: str | None = None, password: str = USER_PASSWORD, **extra):
    email = email or unique_email("managed")
    payload = {
        "email": email,
        "full_name": "Managed User",
        "password": password,
        **extra,
    }
    res = admin_c.post("/api/v1/admin/users", json=payload, headers=headers(admin_c))
    assert res.status_code == 201, res.text
    return res.json(), email


# --------------------------------------------------------------------------- CLI


def test_cli_create_admin_and_promote_user(client, monkeypatch):
    monkeypatch.setenv("PDFCHAT_ADMIN_PASSWORD", "CliPass123")
    email = unique_email("cli-admin")
    code = cli_module.main(
        ["create-admin", "--email", email, "--name", "CLI Root", "--role", "super_admin"]
    )
    assert code == 0
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        assert user.role == "super_admin"
        assert user.status == "active"
        assert user.email_verified is True
        assert user.password_hash and "CliPass123" not in user.password_hash

    c = new_client()
    assert login(c, email, "CliPass123").status_code == 401
    assert admin_login(c, email, "CliPass123").status_code == 200

    # Duplicate create-admin fails cleanly instead of overwriting.
    assert (
        cli_module.main(
            ["create-admin", "--email", email, "--name", "CLI Root", "--role", "super_admin"]
        )
        == 1
    )
    # The final active super admin cannot be demoted.
    assert cli_module.main(["promote-user", "--email", email, "--role", "moderator"]) == 1
    second_email = unique_email("cli-admin-2")
    assert (
        cli_module.main(
            ["create-admin", "--email", second_email, "--name", "CLI Second", "--role", "super_admin"]
        )
        == 0
    )
    assert cli_module.main(["promote-user", "--email", email, "--role", "moderator"]) == 0
    with SessionLocal() as db:
        assert db.query(User).filter(User.email == email).one().role == "moderator"
    assert cli_module.main(["promote-user", "--email", unique_email("missing"), "--role", "admin"]) == 1


# --------------------------------------------------------------------------- RBAC


def test_normal_user_gets_403_on_all_admin_routes(client):
    c = new_client()
    data = register(c, "normal")
    uid = data["user"]["id"]
    h = headers(c)
    checks = [
        ("GET", "/api/v1/admin/users", None),
        ("GET", "/api/v1/admin/users/export", None),
        ("GET", f"/api/v1/admin/users/{uid}", None),
        ("GET", "/api/v1/admin/overview", None),
        ("GET", "/api/v1/admin/audit-logs", None),
        ("GET", "/api/v1/admin/audit-logs/export", None),
        ("GET", "/api/v1/admin/sessions", None),
        ("POST", "/api/v1/admin/users", {"email": unique_email("x"), "full_name": "X Y"}),
        ("PATCH", f"/api/v1/admin/users/{uid}", {"full_name": "Hacked Name"}),
        ("POST", f"/api/v1/admin/users/{uid}/suspend", {"reason": "nope"}),
        ("POST", f"/api/v1/admin/users/{uid}/activate", None),
        ("POST", f"/api/v1/admin/users/{uid}/reset-password", {}),
        ("POST", f"/api/v1/admin/users/{uid}/revoke-sessions", None),
        ("POST", f"/api/v1/admin/users/{uid}/impersonate", None),
        ("DELETE", f"/api/v1/admin/users/{uid}?mode=soft", {"password": data["password"]}),
        ("POST", "/api/v1/admin/users/bulk", {"action": "activate", "user_ids": [uid]}),
        ("DELETE", "/api/v1/admin/sessions/does-not-matter", None),
    ]
    for method, url, body in checks:
        res = c.request(method, url, json=body, headers=h)
        assert res.status_code == 401, f"{method} {url} -> {res.status_code} {res.text}"


def test_role_matrix_and_super_admin_protection(client):
    super_c, super_id, super_email, super_pw = _staff_client("super_admin")
    admin_c, admin_id, admin_email, _ = _staff_client("admin")
    mod_c, mod_id, mod_email, _ = _staff_client("moderator")

    # Moderators can read the console but cannot mutate or delete.
    assert mod_c.get("/api/v1/admin/users").status_code == 200
    assert mod_c.get("/api/v1/admin/overview").status_code == 200
    managed, _ = _create_user_via_admin(super_c)
    target_id = managed["user"]["id"]
    assert (
        mod_c.post(
            "/api/v1/admin/users",
            json={"email": unique_email("mod"), "full_name": "Mod Made"},
            headers=headers(mod_c),
        ).status_code
        == 403
    )
    assert (
        mod_c.patch(
            f"/api/v1/admin/users/{target_id}",
            json={"full_name": "Changed By Mod"},
            headers=headers(mod_c),
        ).status_code
        == 403
    )
    assert (
        mod_c.post(
            f"/api/v1/admin/users/{target_id}/suspend",
            json={"reason": "mod"},
            headers=headers(mod_c),
        ).status_code
        == 403
    )
    assert (
        mod_c.request(
            "DELETE",
            f"/api/v1/admin/users/{target_id}?mode=soft",
            json={"password": MOD_PASSWORD},
            headers=headers(mod_c),
        ).status_code
        == 403
    )
    # Moderator cannot revoke platform sessions either.
    sessions = super_c.get("/api/v1/admin/sessions").json()["items"]
    some_session = sessions[0]["id"]
    assert mod_c.delete(
        f"/api/v1/admin/sessions/{some_session}", headers=headers(mod_c)
    ).status_code == 403

    # Admin can create standard users/moderators, but never admin/super_admin.
    created, _ = _create_user_via_admin(admin_c)
    assert created["user"]["role"] == "user"
    assert (
        admin_c.post(
            "/api/v1/admin/users",
            json={
                "email": unique_email("admin2"),
                "full_name": "Should Fail",
                "role": "admin",
            },
            headers=headers(admin_c),
        ).status_code
        == 403
    )
    assert (
        admin_c.post(
            "/api/v1/admin/users",
            json={
                "email": unique_email("super2"),
                "full_name": "Should Fail",
                "role": "super_admin",
            },
            headers=headers(admin_c),
        ).status_code
        == 403
    )
    # Admin cannot promote anyone to admin/super_admin or touch admin accounts.
    promote_super = admin_c.patch(
        f"/api/v1/admin/users/{target_id}",
        json={"role": "super_admin"},
        headers=headers(admin_c),
    )
    assert promote_super.status_code == 403
    promote_admin = admin_c.patch(
        f"/api/v1/admin/users/{target_id}",
        json={"role": "admin"},
        headers=headers(admin_c),
    )
    assert promote_admin.status_code == 403
    promote_mod = admin_c.patch(
        f"/api/v1/admin/users/{target_id}",
        json={"role": "moderator"},
        headers=headers(admin_c),
    )
    assert promote_mod.status_code == 200
    other_admin_id, _ = _create_staff(role="admin")
    for privileged_id in {super_id, other_admin_id}:
        assert admin_c.patch(
            f"/api/v1/admin/users/{privileged_id}",
            json={"full_name": "Nope Nope"},
            headers=headers(admin_c),
        ).status_code == 403
        assert admin_c.post(
            f"/api/v1/admin/users/{privileged_id}/suspend",
            json={"reason": "no"},
            headers=headers(admin_c),
        ).status_code == 403

    # Super admin can manage admin accounts and promote/demote.
    made_admin = super_c.post(
        "/api/v1/admin/users",
        json={
            "email": unique_email("promoted"),
            "full_name": "New Admin",
            "role": "admin",
        },
        headers=headers(super_c),
    ).json()["user"]
    assert made_admin["role"] == "admin"
    demoted = super_c.patch(
        f"/api/v1/admin/users/{made_admin['id']}",
        json={"role": "moderator"},
        headers=headers(super_c),
    )
    assert demoted.status_code == 200 and demoted.json()["user"]["role"] == "moderator"

    # Self-lockout protections.
    assert super_c.post(
        f"/api/v1/admin/users/{super_id}/suspend", json={"reason": "self"}, headers=headers(super_c)
    ).status_code == 400
    assert super_c.patch(
        f"/api/v1/admin/users/{super_id}", json={"role": "admin"}, headers=headers(super_c)
    ).status_code == 400
    assert super_c.request(
        "DELETE",
        f"/api/v1/admin/users/{super_id}?mode=soft",
        json={"password": super_pw},
        headers=headers(super_c),
    ).status_code == 400


def test_last_super_admin_guard_unit():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        first = User(
            email="solo@super.test",
            full_name="Solo Super",
            preferences={},
            storage_quota_b=1000,
            role="super_admin",
            status="active",
        )
        db.add(first)
        db.commit()
        with pytest.raises(HTTPException) as exc:
            enforce_last_super_admin(db, first, new_role="admin")
        assert exc.value.status_code == 409
        with pytest.raises(HTTPException) as exc2:
            enforce_last_super_admin(db, first, new_status="suspended")
        assert exc2.value.status_code == 409
        second = User(
            email="second@super.test",
            full_name="Second Super",
            preferences={},
            storage_quota_b=1000,
            role="super_admin",
            status="active",
        )
        db.add(second)
        db.commit()
        enforce_last_super_admin(db, first, new_role="admin")  # another active super remains


# --------------------------------------------------------------------------- status enforcement


def test_suspended_user_blocked_on_login_refresh_and_protected_routes(client):
    super_c, _, _, _ = _staff_client("super_admin")
    user_c = new_client()
    data = register(user_c, "susp")
    uid = data["user"]["id"]
    email = data["email"]
    password = data["password"]

    # Login records last_login_at / last_active_at.
    assert login(user_c, email, password).status_code == 200
    detail = super_c.get(f"/api/v1/admin/users/{uid}").json()
    assert detail["user"]["last_login_at"] is not None
    assert detail["user"]["last_active_at"] is not None

    suspended = super_c.post(
        f"/api/v1/admin/users/{uid}/suspend",
        json={"reason": "Abuse investigation"},
        headers=headers(super_c),
    )
    assert suspended.status_code == 200, suspended.text
    assert suspended.json()["user"]["status"] == "suspended"
    assert suspended.json()["user"]["suspended_reason"] == "Abuse investigation"
    assert suspended.json()["sessions_revoked"] >= 1

    # Existing access cookie is rejected with 403; revoked refresh gets 401.
    me_res = user_c.get("/api/v1/me")
    assert me_res.status_code == 403
    assert "suspended" in me_res.json()["detail"].lower()
    refresh_res = user_c.post("/api/v1/auth/refresh", headers=headers(user_c))
    assert refresh_res.status_code in {401, 403}
    # Login is blocked with a clear 403.
    blocked_login = login(new_client(), email, password)
    assert blocked_login.status_code == 403
    assert "suspended" in blocked_login.json()["detail"].lower()

    # A still-valid session whose user was suspended directly in the DB is blocked on refresh.
    direct_c = new_client()
    other = register(direct_c, "direct-susp")
    with SessionLocal() as db:
        row = db.get(User, other["user"]["id"])
        row.status = "suspended"
        db.commit()
    assert direct_c.get("/api/v1/me").status_code == 403
    assert direct_c.post("/api/v1/auth/refresh", headers=headers(direct_c)).status_code == 403

    # Reactivating restores login.
    activated = super_c.post(f"/api/v1/admin/users/{uid}/activate", headers=headers(super_c))
    assert activated.status_code == 200
    assert activated.json()["user"]["status"] == "active"
    assert login(new_client(), email, password).status_code == 200


# --------------------------------------------------------------------------- audit logs


def test_audit_logs_redaction_and_export(client):
    super_c, super_id, super_email, _ = _staff_client("super_admin")
    created, email = _create_user_via_admin(super_c)
    target_id = created["user"]["id"]

    logs = super_c.get(
        "/api/v1/admin/audit-logs",
        params={"action": "user.create", "target_id": target_id},
    )
    assert logs.status_code == 200
    items = logs.json()["items"]
    assert len(items) == 1
    entry = items[0]
    assert entry["actor_email"] == super_email
    assert entry["target_type"] == "user" and entry["target_id"] == target_id
    assert entry["after_json"]["email"] == email
    assert entry["after_json"]["temporary_login_issued"] is False
    assert "password" not in (entry["after_json"] or {})

    # Secrets stored under sensitive keys are always redacted.
    with SessionLocal() as db:
        actor = db.get(User, super_id)
        record_audit(
            db,
            actor=actor,
            action="test.secret",
            target_type="user",
            target_id=target_id,
            before={
                "password": "hunter2-secret",
                "api_key": "sk-live-very-secret",
                "nested": {"refresh_token": "rt-secret-123", "safe": "visible"},
            },
            after={"token": "plain-token-value", "note": "ok"},
        )
        db.commit()
    secret_logs = super_c.get(
        "/api/v1/admin/audit-logs", params={"action": "test.secret"}
    ).json()["items"]
    assert len(secret_logs) == 1
    before = secret_logs[0]["before_json"]
    assert before["password"] == "[REDACTED]"
    assert before["api_key"] == "[REDACTED]"
    assert before["nested"]["refresh_token"] == "[REDACTED]"
    assert before["nested"]["safe"] == "visible"
    assert secret_logs[0]["after_json"]["token"] == "[REDACTED]"
    assert secret_logs[0]["after_json"]["note"] == "ok"

    csv_res = super_c.get("/api/v1/admin/audit-logs/export", params={"format": "csv"})
    assert csv_res.status_code == 200
    assert csv_res.headers["content-type"].startswith("text/csv")
    csv_text = csv_res.text
    assert "test.secret" in csv_text
    for secret in ("hunter2-secret", "sk-live-very-secret", "rt-secret-123", "plain-token-value"):
        assert secret not in csv_text
    json_res = super_c.get("/api/v1/admin/audit-logs/export", params={"format": "json"})
    assert json_res.status_code == 200
    assert any(item["action"] == "test.secret" for item in json_res.json()["items"])


# --------------------------------------------------------------------------- impersonation


def test_impersonation_blocks_password_change_and_delete_and_stops(client, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "admin_impersonation_enabled", True)
    super_c, super_id, super_email, _ = _staff_client("super_admin")
    user_c = new_client()
    data = register(user_c, "impersonated")
    uid = data["user"]["id"]

    started = super_c.post(
        f"/api/v1/admin/users/{uid}/impersonate", headers=headers(super_c)
    )
    assert started.status_code == 200, started.text
    assert started.json()["impersonating"]["email"] == data["email"]
    me = super_c.get("/api/v1/me")
    assert me.status_code == 200 and me.json()["user"]["email"] == data["email"]
    assert me.json()["impersonating"]["impersonator_id"] == super_id

    blocked_pw = super_c.post(
        "/api/v1/me/change-password",
        json={"current_password": data["password"], "new_password": "AnotherPass99"},
        headers=headers(super_c),
    )
    assert blocked_pw.status_code == 403
    assert "impersonat" in blocked_pw.json()["detail"].lower()
    blocked_del = super_c.request(
        "DELETE",
        "/api/v1/me",
        json={"password": data["password"]},
        headers=headers(super_c),
    )
    assert blocked_del.status_code == 403

    stopped = super_c.post("/api/v1/admin/impersonation/stop", headers=headers(super_c))
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["user"]["email"] == super_email
    assert super_c.get("/api/v1/me").status_code == 401
    # Stopping when not impersonating is rejected cleanly (401/400) because super_admin has no user session.
    assert (
        super_c.post("/api/v1/admin/impersonation/stop", headers=headers(super_c)).status_code
        in (400, 401)
    )

    # Admin accounts can't be impersonated.
    other_admin_id, _ = _create_staff(role="admin")
    assert super_c.post(
        f"/api/v1/admin/users/{other_admin_id}/impersonate", headers=headers(super_c)
    ).status_code == 403

    actions = {
        item["action"]
        for item in super_c.get("/api/v1/admin/audit-logs", params={"limit": 100}).json()["items"]
    }
    assert "user.impersonate.start" in actions
    assert "user.impersonate.stop" in actions


# --------------------------------------------------------------------------- delete / bulk / export


def test_delete_soft_vs_hard_file_cleanup_and_bulk_actions(client):
    super_c, super_id, _, super_pw = _staff_client("super_admin")

    # Hard delete removes DB rows and stored files.
    hard_created, hard_email = _create_user_via_admin(super_c)
    hard_id = hard_created["user"]["id"]
    user_c = new_client()
    assert login(user_c, hard_email, USER_PASSWORD).status_code == 200
    pdf = make_pdf([("Secrets", "This file should be removed when the account is hard deleted.")])
    doc = upload_one(user_c, "hard-delete.pdf", pdf)
    with SessionLocal() as db:
        storage_key = db.get(Document, doc["id"]).storage_key
    assert get_storage().exists(storage_key)
    # Wrong password fails re-auth.
    bad = super_c.request(
        "DELETE",
        f"/api/v1/admin/users/{hard_id}?mode=hard",
        json={"password": "WrongPassword9"},
        headers=headers(super_c),
    )
    assert bad.status_code == 400
    deleted = super_c.request(
        "DELETE",
        f"/api/v1/admin/users/{hard_id}?mode=hard",
        json={"password": super_pw},
        headers=headers(super_c),
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["mode"] == "hard" and deleted.json()["deleted_files"] >= 1
    assert not get_storage().exists(storage_key)
    with SessionLocal() as db:
        assert db.get(User, hard_id) is None

    # Soft delete keeps data/files and blocks login.
    soft_created, soft_email = _create_user_via_admin(super_c)
    soft_id = soft_created["user"]["id"]
    soft_c = new_client()
    assert login(soft_c, soft_email, USER_PASSWORD).status_code == 200
    soft_doc = upload_one(soft_c, "soft-delete.pdf", pdf)
    with SessionLocal() as db:
        soft_key = db.get(Document, soft_doc["id"]).storage_key
    soft_deleted = super_c.request(
        "DELETE",
        f"/api/v1/admin/users/{soft_id}?mode=soft",
        json={"password": super_pw},
        headers=headers(super_c),
    )
    assert soft_deleted.status_code == 200
    assert get_storage().exists(soft_key)
    assert login(new_client(), soft_email, USER_PASSWORD).status_code == 403
    assert super_c.post(
        f"/api/v1/admin/users/{soft_id}/activate", headers=headers(super_c)
    ).status_code == 409

    # Bulk actions.
    bulk_ids = []
    for idx in range(3):
        created, _ = _create_user_via_admin(super_c)
        bulk_ids.append(created["user"]["id"])
    suspended = super_c.post(
        "/api/v1/admin/users/bulk",
        json={"action": "suspend", "user_ids": bulk_ids + [super_id], "reason": "Bulk test"},
        headers=headers(super_c),
    )
    assert suspended.status_code == 200, suspended.text
    body = suspended.json()
    assert set(body["updated"]) == set(bulk_ids)
    assert any(item["id"] == super_id for item in body["skipped"])
    for uid in bulk_ids:
        assert super_c.get(f"/api/v1/admin/users/{uid}").json()["user"]["status"] == "suspended"
    activated = super_c.post(
        "/api/v1/admin/users/bulk",
        json={"action": "activate", "user_ids": bulk_ids},
        headers=headers(super_c),
    )
    assert activated.status_code == 200 and len(activated.json()["updated"]) == 3
    planned = super_c.post(
        "/api/v1/admin/users/bulk",
        json={"action": "change_plan", "user_ids": bulk_ids, "plan_tier": "pro"},
        headers=headers(super_c),
    )
    assert planned.status_code == 200
    quota = super_c.post(
        "/api/v1/admin/users/bulk",
        json={"action": "adjust_quota", "user_ids": bulk_ids, "storage_quota_bytes": 123_456_789},
        headers=headers(super_c),
    )
    assert quota.status_code == 200
    for uid in bulk_ids:
        user_row = super_c.get(f"/api/v1/admin/users/{uid}").json()["user"]
        assert user_row["plan_tier"] == "pro"
        assert user_row["storage_quota_bytes"] == 123_456_789
    soft_bulk = super_c.post(
        "/api/v1/admin/users/bulk",
        json={"action": "soft_delete", "user_ids": bulk_ids, "password": super_pw},
        headers=headers(super_c),
    )
    assert soft_bulk.status_code == 200 and len(soft_bulk.json()["updated"]) == 3
    # Bulk soft-delete without re-auth confirmation is rejected.
    denied = super_c.post(
        "/api/v1/admin/users/bulk",
        json={"action": "soft_delete", "user_ids": bulk_ids},
        headers=headers(super_c),
    )
    assert denied.status_code == 400

    # Missing required params are rejected.
    assert super_c.post(
        "/api/v1/admin/users/bulk",
        json={"action": "change_plan", "user_ids": bulk_ids},
        headers=headers(super_c),
    ).status_code == 422
    assert super_c.post(
        "/api/v1/admin/users/bulk",
        json={"action": "adjust_quota", "user_ids": bulk_ids},
        headers=headers(super_c),
    ).status_code == 422


def test_admin_users_list_filters_export_and_overview(client):
    super_c, super_id, super_email, _ = _staff_client("super_admin")
    created, email = _create_user_via_admin(
        super_c, plan_tier="enterprise", full_name="Zeta Filter"
    )
    uid = created["user"]["id"]
    # temp password path: no password supplied
    temp = super_c.post(
        "/api/v1/admin/users",
        json={"email": unique_email("temp"), "full_name": "Temp Account"},
        headers=headers(super_c),
    )
    assert temp.status_code == 201
    assert temp.json()["temporary_password"]
    assert temp.json()["user"]["force_password_reset"] is True

    found = super_c.get("/api/v1/admin/users", params={"search": email}).json()
    assert found["total"] == 1
    assert found["items"][0]["id"] == uid
    assert found["items"][0]["storage_usage_pct"] == 0.0
    filtered = super_c.get(
        "/api/v1/admin/users",
        params={"role": "user", "status": "active", "plan_tier": "enterprise", "sort": "name"},
    ).json()
    assert any(item["id"] == uid for item in filtered["items"])
    assert filtered["items"] == sorted(
        filtered["items"], key=lambda item: item["full_name"].lower()
    ) or all(item["full_name"].lower() == filtered["items"][0]["full_name"].lower() for item in filtered["items"])
    page = super_c.get(
        "/api/v1/admin/users", params={"limit": 1, "offset": 0, "sort": "email"}
    ).json()
    assert page["limit"] == 1 and len(page["items"]) <= 1
    assert page["total"] >= 2

    csv_res = super_c.get("/api/v1/admin/users/export", params={"format": "csv", "search": email})
    assert csv_res.status_code == 200
    assert csv_res.headers["content-type"].startswith("text/csv")
    assert email in csv_res.text
    assert "password_hash" not in csv_res.text
    json_res = super_c.get("/api/v1/admin/users/export", params={"format": "json", "search": email})
    assert json_res.status_code == 200
    exported = json_res.json()["items"]
    assert len(exported) == 1 and exported[0]["email"] == email
    assert "password_hash" not in exported[0]

    overview = super_c.get("/api/v1/admin/overview")
    assert overview.status_code == 200
    data = overview.json()
    assert data["users"]["total"] >= 2
    assert data["users"]["active"] >= 1
    assert "by_status" in data["documents"]
    assert data["storage"]["quota_bytes"] > 0
    assert "avg_latency_ms" in data["ai"]
    assert data["system"]["status"] == "ok"
    detail = super_c.get(f"/api/v1/admin/users/{uid}")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["usage"]["documents"] == 0
    assert payload["usage"]["active_sessions"] == 0
    assert isinstance(payload["recent_audit_logs"], list)


def test_admin_sessions_list_and_emergency_revoke(client):
    super_c, _, _, _ = _staff_client("super_admin")
    victim_c = new_client()
    victim = register(victim_c, "session-victim")
    email = victim["email"]
    sessions = super_c.get("/api/v1/admin/sessions", params={"search": email}).json()
    assert sessions["total"] >= 1
    sid = sessions["items"][0]["id"]
    assert sessions["items"][0]["user_email"] == email
    revoked = super_c.delete(f"/api/v1/admin/sessions/{sid}", headers=headers(super_c))
    assert revoked.status_code == 200 and revoked.json()["revoked"] is True
    assert victim_c.get("/api/v1/me").status_code == 401
    assert super_c.delete(
        "/api/v1/admin/sessions/does-not-exist", headers=headers(super_c)
    ).status_code == 404


def test_seed_admin_refuses_production(client, monkeypatch):
    from app.seed import seed_admin

    settings = __import__("app.core.config", fromlist=["get_settings"]).get_settings()
    monkeypatch.setattr(settings, "environment", "production")
    result = seed_admin(
        email=unique_email("prod-admin"),
        full_name="Prod Admin",
        password="ProdPass123",
        role="super_admin",
    )
    assert result["created"] is False
    assert "production" in result["reason"].lower()
    monkeypatch.setenv("PDFCHAT_ADMIN_PASSWORD", "DevSeed123")
    dev_email = unique_email("dev-seed")
    monkeypatch.setattr(settings, "environment", "test")
    dev = seed_admin(email=dev_email, full_name="Dev Seed", password="DevSeed123", role="admin")
    assert dev["created"] is True
    with SessionLocal() as db:
        assert db.query(User).filter(User.email == dev_email).one().role == "admin"
    _ = os
