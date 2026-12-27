from __future__ import annotations

from tests.utils import headers, login, make_pdf, new_client, register, unique_email, upload_one


def test_register_me_cookie_flags_and_csrf(client):
    data = register(client)
    assert data["user"]["email"] == data["email"]
    assert data["user"]["preferences"]["theme"] == "system"
    assert data["user"]["storage_used_bytes"] == 0
    assert client.cookies.get("pdfchat_access")
    assert client.cookies.get("pdfchat_refresh")
    assert client.cookies.get("pdfchat_csrf")

    raw = login(client, data["email"], data["password"])
    assert raw.status_code == 200
    cookies = raw.headers.get_list("set-cookie")
    access = next(c for c in cookies if c.startswith("pdfchat_access="))
    refresh = next(c for c in cookies if c.startswith("pdfchat_refresh="))
    csrf = next(c for c in cookies if c.startswith("pdfchat_csrf="))
    assert "HttpOnly" in access and "SameSite=lax" in access
    assert "HttpOnly" in refresh
    assert "HttpOnly" not in csrf

    me = client.get("/api/v1/me")
    assert me.status_code == 200
    assert me.json()["user"]["email"] == data["email"]

    # State-changing request without CSRF header must be rejected.
    blocked = client.patch("/api/v1/me", json={"full_name": "No Token"})
    assert blocked.status_code == 403
    wrong = client.patch("/api/v1/me", json={"full_name": "Bad Token"}, headers={"X-CSRF-Token": "nope"})
    assert wrong.status_code == 403
    ok = client.patch("/api/v1/me", json={"full_name": "Alex Rivera"}, headers=headers(client))
    assert ok.status_code == 200
    assert ok.json()["user"]["full_name"] == "Alex Rivera"


def test_register_validation_duplicate_and_bad_login(client):
    email = unique_email("dupe")
    body = {"full_name": "Jamie Fox", "email": email, "password": "StrongPass1"}
    first = client.post("/api/v1/auth/register", json=body)
    assert first.status_code == 201
    second = client.post("/api/v1/auth/register", json=body)
    assert second.status_code == 409
    weak = client.post("/api/v1/auth/register", json={**body, "email": unique_email("weak"), "password": "short"})
    assert weak.status_code == 422
    bad_email = client.post("/api/v1/auth/register", json={**body, "email": "not-an-email"})
    assert bad_email.status_code == 422

    wrong = login(new_client(), email, "WrongPass123")
    assert wrong.status_code == 401
    assert "Incorrect email or password" in wrong.json()["detail"]
    unknown = login(new_client(), unique_email("ghost"), "WrongPass123")
    assert unknown.status_code == 401


def test_refresh_rotation_logout_and_session_isolation(client):
    data = register(client)
    old_refresh = client.cookies.get("pdfchat_refresh")
    rotated = client.post("/api/v1/auth/refresh", headers=headers(client))
    assert rotated.status_code == 200, rotated.text
    new_refresh = client.cookies.get("pdfchat_refresh")
    assert new_refresh and new_refresh != old_refresh
    assert client.get("/api/v1/me").status_code == 200

    # Replaying the rotated (old) refresh token must fail.
    replay = new_client()
    replay.cookies.set("pdfchat_refresh", old_refresh, domain="testserver", path="/")
    replay.cookies.set("pdfchat_csrf", "abc", domain="testserver", path="/")
    denied = replay.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": "abc"})
    assert denied.status_code == 401

    # Logout revokes the session; the old access cookie stops working everywhere.
    access_token = client.cookies.get("pdfchat_access")
    out = client.post("/api/v1/auth/logout", headers=headers(client))
    assert out.status_code == 200
    replay2 = new_client()
    replay2.cookies.set("pdfchat_access", access_token, domain="testserver", path="/")
    assert replay2.get("/api/v1/me").status_code == 401
    assert client.get("/api/v1/me").status_code == 401


def test_forgot_and_reset_password(client):
    data = register(client)
    old_access = client.cookies.get("pdfchat_access")
    forgot = client.post("/api/v1/auth/forgot-password", json={"email": data["email"]})
    assert forgot.status_code == 200
    body = forgot.json()
    assert "reset_token" in body and body["reset_url"].startswith("http://localhost:3000/reset-password?token=")
    token = body["reset_token"]

    weak = client.post("/api/v1/auth/reset-password", json={"token": token, "password": "short"})
    assert weak.status_code == 422
    mismatch = client.post("/api/v1/auth/reset-password", json={"token": "x" * 40, "password": "NewStrongPass9"})
    assert mismatch.status_code == 400
    ok = client.post("/api/v1/auth/reset-password", json={"token": token, "password": "NewStrongPass9"})
    assert ok.status_code == 200
    reused = client.post("/api/v1/auth/reset-password", json={"token": token, "password": "AnotherPass99"})
    assert reused.status_code == 400

    # Existing sessions are revoked by the reset.
    stale = new_client()
    stale.cookies.set("pdfchat_access", old_access, domain="testserver", path="/")
    assert stale.get("/api/v1/me").status_code == 401
    assert login(new_client(), data["email"], data["password"]).status_code == 401
    assert login(client, data["email"], "NewStrongPass9").status_code == 200


def test_sessions_list_revoke_and_change_password(client):
    data = register(client)
    other = new_client()
    assert login(other, data["email"], data["password"]).status_code == 200

    sessions = client.get("/api/v1/me/sessions").json()["items"]
    assert len(sessions) == 2
    assert sum(1 for s in sessions if s["is_current"]) == 1
    other_session = next(s for s in sessions if not s["is_current"])

    revoked = client.delete(f"/api/v1/me/sessions/{other_session['id']}", headers=headers(client))
    assert revoked.status_code == 200 and revoked.json()["signed_out"] is False
    assert other.get("/api/v1/me").status_code == 401

    wrong = client.post(
        "/api/v1/me/change-password",
        json={"current_password": "WrongPass1", "new_password": "BrandNewPass2"},
        headers=headers(client),
    )
    assert wrong.status_code == 400
    changed = client.post(
        "/api/v1/me/change-password",
        json={"current_password": data["password"], "new_password": "BrandNewPass2"},
        headers=headers(client),
    )
    assert changed.status_code == 200
    assert client.get("/api/v1/me").status_code == 200

    # Revoking your current session signs you out.
    current = next(s for s in client.get("/api/v1/me/sessions").json()["items"] if s["is_current"])
    res = client.delete(f"/api/v1/me/sessions/{current['id']}", headers=headers(client))
    assert res.status_code == 200 and res.json()["signed_out"] is True
    assert client.get("/api/v1/me").status_code == 401


def test_preferences_update_and_validation(client):
    register(client)
    bad = client.patch("/api/v1/me", json={"preferences": {"theme": "neon"}}, headers=headers(client))
    assert bad.status_code == 422
    good = client.patch(
        "/api/v1/me",
        json={"preferences": {"theme": "dark", "accent": "violet", "response_style": "concise", "citation_count": 4}},
        headers=headers(client),
    )
    assert good.status_code == 200
    prefs = good.json()["user"]["preferences"]
    assert prefs["theme"] == "dark" and prefs["accent"] == "violet"
    assert prefs["response_style"] == "concise" and prefs["citation_count"] == 4
    assert prefs["strict_grounding"] is True  # untouched defaults survive partial updates


def test_providers_and_oauth_placeholder(client):
    providers = client.get("/api/v1/auth/providers")
    assert providers.status_code == 200
    body = providers.json()
    assert set(body) >= {"google", "apple"}
    assert "demo" not in body
    assert new_client().post("/api/v1/auth/demo", json={"remember": False}).status_code == 404
    # Without configured Google credentials the backend must fail explicitly.
    res = client.post("/api/v1/auth/oauth/google", json={"provider": "google"})
    assert res.status_code == 501
    callback = client.get("/api/v1/auth/callback/google", params={"code": "abc", "state": "xyz"})
    assert callback.status_code == 501


def test_delete_account_erases_data(client):
    data = register(client)
    pdf = make_pdf([("Intro", "This document exists only to be deleted by the account erasure test.")])
    doc = upload_one(client, "erase-me.pdf", pdf)
    assert doc["status"] == "ready"
    wrong = client.request("DELETE", "/api/v1/me", json={"password": "NotMyPassword1"}, headers=headers(client))
    assert wrong.status_code == 400

    deleted = client.request("DELETE", "/api/v1/me", json={"password": data["password"]}, headers=headers(client))
    assert deleted.status_code == 200
    assert client.get("/api/v1/me").status_code == 401
    assert login(new_client(), data["email"], data["password"]).status_code == 401
    assert client.get(f"/api/v1/documents/{doc['id']}/file").status_code == 401
