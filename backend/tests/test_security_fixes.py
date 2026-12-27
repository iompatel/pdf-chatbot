from __future__ import annotations

from tests.utils import headers, new_client, register, unique_email


def test_api_key_scopes_are_enforced_and_security_routes_stay_cookie_only(client):
    user = new_client()
    register(user, "scope")
    created = user.post(
        "/api/v1/developer/api-keys",
        json={"name": "Read only", "scopes": ["read"]},
        headers=headers(user),
    )
    assert created.status_code == 201, created.text
    api_key = created.json()["key"]
    auth = {"Authorization": f"Bearer {api_key}"}
    api_client = new_client()

    assert api_client.get("/api/v1/me", headers=auth).status_code == 200
    blocked_write = api_client.post(
        "/api/v1/saved",
        json={"title": "nope", "content": "should be blocked"},
        headers=auth,
    )
    assert blocked_write.status_code == 403
    blocked_account = api_client.delete("/api/v1/me/chats", headers=auth)
    assert blocked_account.status_code == 403

    writer = user.post(
        "/api/v1/developer/api-keys",
        json={"name": "Writer", "scopes": ["write"]},
        headers=headers(user),
    )
    assert writer.status_code == 201
    write_auth = {"Authorization": f"Bearer {writer.json()['key']}"}
    writer_client = new_client()
    allowed_write = writer_client.post(
        "/api/v1/saved",
        json={"title": "Allowed", "content": "write key can create notes"},
        headers=write_auth,
    )
    assert allowed_write.status_code == 201, allowed_write.text
    assert writer_client.post("/api/v1/mfa/setup", headers=write_auth).status_code == 403


def test_webhooks_require_https_and_shares_reject_query_passwords(client):
    user = new_client()
    register(user, "hardening")
    insecure_hook = user.post(
        "/api/v1/developer/webhooks",
        json={"url": "http://example.com/hook", "events": ["document.ingested"]},
        headers=headers(user),
    )
    assert insecure_hook.status_code == 422

    note = user.post(
        "/api/v1/saved",
        json={"title": "Note", "content": "Body", "tags": []},
        headers=headers(user),
    )
    assert note.status_code == 201
    created = user.post(
        "/api/v1/shares",
        json={"resource_type": "saved_note", "resource_id": note.json()["note"]["id"], "password": "secret12"},
        headers=headers(user),
    )
    assert created.status_code == 201
    token = created.json()["share"]["token"]
    anon = new_client()
    assert anon.get(f"/api/v1/share/{token}", params={"password": "secret12"}).status_code == 401
    assert anon.post(f"/api/v1/share/{token}", json={"password": "secret12"}).status_code == 200


def test_mfa_totp_replay_is_rejected(client):
    import time

    from app.services.mfa import totp_code

    user = new_client()
    data = register(user, "mfareplay")
    setup = user.post("/api/v1/mfa/setup", json={"password": data["password"]}, headers=headers(user))
    assert setup.status_code == 200
    secret = setup.json()["secret"]
    code = totp_code(secret)
    assert user.post("/api/v1/mfa/enable", json={"code": code}, headers=headers(user)).status_code == 200
    next_code = totp_code(secret, for_time=time.time() + 30)
    first = new_client().post(
        "/api/v1/auth/login",
        json={"email": data["email"], "password": data["password"], "mfa_code": next_code},
    )
    assert first.status_code == 200, first.text
    replay = new_client().post(
        "/api/v1/auth/login",
        json={"email": data["email"], "password": data["password"], "mfa_code": next_code},
    )
    assert replay.status_code == 401


def test_firebase_login_creates_and_links_account(client, monkeypatch):
    import app.services.firebase_auth as firebase_auth

    claims = {
        "sub": "firebase-uid-1",
        "email": unique_email("firebaseuser"),
        "email_verified": True,
        "name": "Firebase User",
        "picture": "https://example.com/avatar.png",
    }
    monkeypatch.setattr(firebase_auth, "verify_firebase_id_token", lambda token: claims)
    browser = new_client()
    res = browser.post("/api/v1/auth/firebase", json={"id_token": "valid-token-with-at-least-twenty-chars"})
    assert res.status_code == 200, res.text

    # Session cookies were set by the Firebase exchange, so /me works immediately.
    me = browser.get("/api/v1/me")
    assert me.status_code == 200
    assert me.json()["user"]["email"] == claims["email"]
    assert me.json()["user"]["full_name"] == "Firebase User"

    # Signing in again links to the same account rather than duplicating it.
    again = browser.post("/api/v1/auth/firebase", json={"id_token": "valid-token-with-at-least-twenty-chars"})
    assert again.status_code == 200, again.text
    assert again.json()["user"]["id"] == me.json()["user"]["id"]


def test_firebase_auth_scaffold_unconfigured_and_activities(client, monkeypatch):
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "firebase_project_id", "")
    monkeypatch.setattr(settings, "firebase_service_account_file", "")
    monkeypatch.setattr(settings, "firebase_service_account_json", "")
    user = new_client()
    register(user, "firebase")
    res = user.post(
        "/api/v1/auth/firebase",
        json={"id_token": "x" * 40},
    )
    assert res.status_code == 501
    assert "Firebase authentication is not configured" in res.json()["detail"]

    note = user.post(
        "/api/v1/saved",
        json={"title": "Activity Note", "content": "Hello", "tags": []},
        headers=headers(user),
    )
    assert note.status_code == 201
    activities = user.get("/api/v1/me/activities", headers=headers(user))
    assert activities.status_code == 200
    assert any(item["kind"] == "note" for item in activities.json()["items"])
