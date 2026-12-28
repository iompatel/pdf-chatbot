from __future__ import annotations

import io
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models import (
    FeatureFlag,
    Flashcard,
    FlashcardDeck,
    ShareLink,
    User,
    Workspace,
    utcnow,
)
from app.schemas import Preferences
from app.services.mfa import totp_code
from app.services.runtime_config import apply_runtime_overrides, invalidate_cache, set_setting
from tests.utils import (
    admin_login,
    done_event,
    headers,
    login,
    make_pdf,
    new_client,
    register,
    stream_chat,
    unique_email,
    upload_one,
)

STAFF_PASSWORD = "StaffPass123"


def _staff(role: str = "super_admin") -> tuple[TestClient, dict]:
    email = unique_email(role)
    with SessionLocal() as db:
        user = User(
            email=email,
            password_hash=hash_password(STAFF_PASSWORD),
            full_name="Staff Person",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=500 * 1024 * 1024,
            role=role,
            status="active",
        )
        db.add(user)
        db.commit()
    client = new_client()
    res = admin_login(client, email, STAFF_PASSWORD)
    assert res.status_code == 200, res.text
    return client, {"id": res.json()["user"]["id"], "email": email, "password": STAFF_PASSWORD}


def _set_runtime(key: str, value) -> None:
    with SessionLocal() as db:
        set_setting(db, key, value)
        db.commit()
        apply_runtime_overrides(db)
    invalidate_cache()


DOC_A = make_pdf(
    [
        ("Overview", "The Helios solar project was approved in March 2025 with a budget of $42 million."),
        ("Key figures", "The plant produces 120 megawatts and reduces emissions by 35% each year."),
        ("Risks", "Construction delays and supply chain obligations must be managed by the contractor."),
    ],
    title="Helios Solar",
)
DOC_B = make_pdf(
    [
        ("Overview", "The Nimbus wind farm launched in June 2024 with an investment of $18 million."),
        ("Key figures", "It generates 75 megawatts and cuts emissions by 20% annually."),
        ("Risks", "Grid connection risks and warranty obligations require ongoing monitoring."),
    ],
    title="Nimbus Wind",
)


# --------------------------------------------------------------------------- Phase 6: compare + search


def test_compare_matrix_gate_exports_and_isolation(client):
    user = new_client()
    data = register(user, "compare")
    doc_a = upload_one(user, "helios.pdf", DOC_A)
    doc_b = upload_one(user, "nimbus.pdf", DOC_B)

    disabled = user.post(
        "/api/v1/compare",
        json={"document_ids": [doc_a["id"], doc_b["id"]]},
        headers=headers(user),
    )
    assert disabled.status_code == 403

    admin, _info = _staff()
    flag = admin.post(
        "/api/v1/admin/feature-flags",
        json={"key": "document_compare", "name": "Document Compare", "enabled": True, "rollout_pct": 100},
        headers=headers(admin),
    )
    assert flag.status_code in {201, 409}, flag.text
    if flag.status_code == 409:
        res = admin.patch(
            "/api/v1/admin/feature-flags/document_compare",
            json={"enabled": True, "rollout_pct": 100, "allowed_roles": []},
            headers=headers(admin),
        )
        assert res.status_code == 200, res.text

    # Free plan lacks features.compare; upgrade the user to Pro before calling /compare.
    upgrade = admin.patch(
        f"/api/v1/admin/users/{data['user']['id']}",
        json={"plan_tier": "pro"},
        headers=headers(admin),
    )
    assert upgrade.status_code == 200, upgrade.text

    auto = user.post(
        "/api/v1/compare",
        json={"document_ids": [doc_a["id"], doc_b["id"]]},
        headers=headers(user),
    )
    assert auto.status_code == 200, auto.text
    matrix = auto.json()
    assert len(matrix["documents"]) == 2
    assert len(matrix["rows"]) >= 3
    found_cells = [cell for row in matrix["rows"] for cell in row["cells"] if cell["found"]]
    assert found_cells and all(cell["citation"] for cell in found_cells)

    explicit = user.post(
        "/api/v1/compare",
        json={
            "document_ids": [doc_a["id"], doc_b["id"]],
            "criteria": ["Overview", "Key figures"],
        },
        headers=headers(user),
    )
    assert explicit.status_code == 200
    assert [row["criterion"] for row in explicit.json()["rows"]] == ["Overview", "Key figures"]

    for fmt, content_type in (
        ("md", "text/markdown"),
        ("csv", "text/csv"),
        ("pdf", "application/pdf"),
    ):
        exported = user.post(
            "/api/v1/compare/export",
            json={"document_ids": [doc_a["id"], doc_b["id"]], "criteria": ["Overview"], "format": fmt},
            headers=headers(user),
        )
        assert exported.status_code == 200, exported.text
        assert content_type in exported.headers["content-type"]
        assert len(exported.content) > 20
        if fmt in ("md", "csv"):
            assert b"Helios" in exported.content

    too_few = user.post(
        "/api/v1/compare", json={"document_ids": [doc_a["id"]]}, headers=headers(user)
    )
    assert too_few.status_code == 422

    other = new_client()
    other_data = register(other, "compare-other")
    assert admin.patch(
        f"/api/v1/admin/users/{other_data['user']['id']}",
        json={"plan_tier": "pro"},
        headers=headers(admin),
    ).status_code == 200
    leaked = other.post(
        "/api/v1/compare",
        json={"document_ids": [doc_a["id"], doc_b["id"]]},
        headers=headers(other),
    )
    assert leaked.status_code == 404


def test_global_search_scoped_and_isolated(client):
    user = new_client()
    register(user, "search")
    doc = upload_one(user, "helios-search.pdf", DOC_A)
    user.post(
        "/api/v1/saved",
        json={"title": "Helios note", "content": "Helios produces 120 megawatts of clean power.", "folder": "Energy"},
        headers=headers(user),
    )
    res = user.get("/api/v1/search", params={"q": "Helios"})
    assert res.status_code == 200, res.text
    data = res.json()
    kinds = {item["kind"] for item in data["items"]}
    assert "doc" in kinds and "note" in kinds
    assert data["total"] >= 2
    assert any(item["jump_url"].startswith("/library") for item in data["items"] if item["kind"] == "doc")

    only_notes = user.get("/api/v1/search", params={"q": "megawatts", "scope": "notes"})
    assert only_notes.status_code == 200
    assert all(item["kind"] == "note" for item in only_notes.json()["items"])

    other = new_client()
    register(other, "search-other")
    isolated = other.get("/api/v1/search", params={"q": "Helios"})
    assert isolated.status_code == 200
    assert all(item["kind"] not in {"doc", "note"} for item in isolated.json()["items"])


# --------------------------------------------------------------------------- Phase 7: flashcards + study


def test_flashcards_generate_review_sm2_stats_and_export(client):
    user = new_client()
    register(user, "cards")
    doc = upload_one(user, "helios-cards.pdf", DOC_A)

    deck = user.post(
        "/api/v1/flashcards/decks",
        json={"title": "Helios Deck", "document_id": doc["id"]},
        headers=headers(user),
    )
    assert deck.status_code == 201, deck.text
    deck_id = deck.json()["deck"]["id"]

    generated = user.post(
        f"/api/v1/flashcards/decks/{deck_id}/generate",
        json={"source": "document", "source_id": doc["id"], "limit": 5},
        headers=headers(user),
    )
    assert generated.status_code == 201, generated.text
    assert generated.json()["created"] >= 1
    assert generated.json()["deck"]["card_count"] >= 1

    cards = user.get(f"/api/v1/flashcards/decks/{deck_id}/cards", headers=headers(user)).json()
    assert len(cards["cards"]) >= 1
    card_id = cards["cards"][0]["id"]

    manual = user.post(
        f"/api/v1/flashcards/decks/{deck_id}/cards",
        json={"front": "What is the budget?", "back": "$42 million", "page_number": 1},
        headers=headers(user),
    )
    assert manual.status_code == 201
    manual_id = manual.json()["card"]["id"]

    first = user.post(
        f"/api/v1/flashcards/cards/{manual_id}/review",
        json={"quality": 5},
        headers=headers(user),
    )
    assert first.status_code == 200, first.text
    assert first.json()["card"]["interval_days"] == 1
    assert first.json()["card"]["repetitions"] == 1
    assert first.json()["card"]["due"] is False

    second = user.post(
        f"/api/v1/flashcards/cards/{manual_id}/review",
        json={"quality": 5},
        headers=headers(user),
    )
    assert second.json()["card"]["interval_days"] == 6

    reset = user.post(
        f"/api/v1/flashcards/cards/{manual_id}/review",
        json={"quality": 0},
        headers=headers(user),
    )
    assert reset.status_code == 200
    assert reset.json()["card"]["repetitions"] == 0
    assert reset.json()["card"]["interval_days"] == 1
    assert reset.json()["card"]["due"] is False

    due = user.get("/api/v1/flashcards/due", headers=headers(user)).json()
    assert all(card["id"] != manual_id for card in due["cards"])
    assert any(card["id"] == card_id for card in due["cards"])

    stats = user.get("/api/v1/flashcards/stats", headers=headers(user)).json()
    assert stats["total_cards"] >= 2
    assert stats["due_cards"] >= 1
    assert stats["reviewed_today"] >= 1

    export = user.get(f"/api/v1/flashcards/decks/{deck_id}/export", headers=headers(user))
    assert export.status_code == 200
    assert "text/csv" in export.headers["content-type"]
    assert "What is the budget?" in export.text

    # Auto-generate from a missed quiz answer source is validated through ownership.
    other = new_client()
    register(other, "cards-other")
    assert (
        other.get(f"/api/v1/flashcards/decks/{deck_id}/cards", headers=headers(other)).status_code
        == 404
    )
    assert (
        other.post(f"/api/v1/flashcards/cards/{manual_id}/review", json={"quality": 4}, headers=headers(other)).status_code
        == 404
    )
    assert user.delete(f"/api/v1/flashcards/decks/{deck_id}", headers=headers(user)).status_code == 200


def test_quiz_progress_weak_areas_and_analytics(client):
    user = new_client()
    register(user, "quizprogress")
    doc = upload_one(user, "helios-quiz.pdf", DOC_A)
    gen = user.post(
        "/api/v1/quiz/generate",
        json={"selected_pdf_ids": [doc["id"]], "question_count": 5, "difficulty": "mixed", "question_type": "mixed"},
        headers=headers(user),
    )
    assert gen.status_code == 201, gen.text
    quiz = gen.json()
    quiz_id = quiz["quiz_id"]

    progress = user.patch(
        f"/api/v1/quiz/{quiz_id}/progress",
        json={"answers": {quiz["questions"][0]["id"]: "A"}},
        headers=headers(user),
    )
    assert progress.status_code == 200, progress.text
    assert progress.json()["saved_answers"]

    submitted = user.post(
        f"/api/v1/quiz/{quiz_id}/submit",
        json={"answers": {q["id"]: "A" for q in quiz["questions"]}},
        headers=headers(user),
    )
    assert submitted.status_code == 200, submitted.text

    weak = user.post("/api/v1/quiz/weak-areas", headers=headers(user))
    assert weak.status_code in {201, 404, 422}, weak.text
    analytics = user.get("/api/v1/quiz/study-analytics", headers=headers(user))
    assert analytics.status_code == 200, analytics.text
    assert "trendline" in analytics.json()


# --------------------------------------------------------------------------- Phase 8: shares, workspaces, developer, MFA, admin


def test_share_links_password_expiry_revoke_and_view_count(client):
    user = new_client()
    register(user, "share")
    note = user.post(
        "/api/v1/saved",
        json={"title": "Shared Helios Answer", "content": "The Helios budget is $42 million.", "tags": ["energy"]},
        headers=headers(user),
    )
    assert note.status_code == 201
    note_id = note.json()["note"]["id"]

    created = user.post(
        "/api/v1/shares",
        json={"resource_type": "saved_note", "resource_id": note_id, "password": "secret12", "expires_in_days": 5},
        headers=headers(user),
    )
    assert created.status_code == 201, created.text
    share = created.json()["share"]
    token = share["token"]
    assert share["has_password"] is True
    assert share["url"] == f"/share/{token}"

    listed = user.get("/api/v1/shares", headers=headers(user)).json()
    assert listed["items"] and all("token" not in item for item in listed["items"])

    anon = new_client()
    need_pw = anon.get(f"/api/v1/share/{token}")
    assert need_pw.status_code == 401
    assert need_pw.json()["detail"] == "password_required"
    wrong = anon.post(f"/api/v1/share/{token}", json={"password": "nope"})
    assert wrong.status_code == 401
    ok = anon.post(f"/api/v1/share/{token}", json={"password": "secret12"})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["resource"]["title"] == "Shared Helios Answer"
    assert body["view_count"] == 1
    assert body["resource"].get("user_id") is None

    again = anon.post(f"/api/v1/share/{token}", json={"password": "secret12"})
    assert again.json()["view_count"] == 2

    revoked = user.delete(f"/api/v1/shares/{share['id']}", headers=headers(user))
    assert revoked.status_code == 200
    gone = anon.post(f"/api/v1/share/{token}", json={"password": "secret12"})
    assert gone.status_code == 410

    # Expired link is rejected.
    open_share = user.post(
        "/api/v1/shares",
        json={"resource_type": "saved_note", "resource_id": note_id},
        headers=headers(user),
    )
    assert open_share.status_code == 201
    token2 = open_share.json()["share"]["token"]
    with SessionLocal() as db:
        row = db.scalar(select(ShareLink).order_by(ShareLink.created_at.desc()).limit(1))
        assert row is not None
        row.expires_at = utcnow() - timedelta(days=1)
        db.commit()
    assert anon.get(f"/api/v1/share/{token2}").status_code == 410

    other = new_client()
    register(other, "share-other")
    assert (
        other.post(
            "/api/v1/shares",
            json={"resource_type": "saved_note", "resource_id": note_id},
            headers=headers(other),
        ).status_code
        == 404
    )


def test_workspaces_members_invites_and_suspension(client):
    owner = new_client()
    register(owner, "ws-owner")
    ws_res = owner.post("/api/v1/workspaces", json={"name": "Energy Team"}, headers=headers(owner))
    assert ws_res.status_code == 201, ws_res.text
    ws = ws_res.json()["workspace"]
    ws_id = ws["id"]
    assert ws["role"] == "owner"

    member = new_client()
    member_data = register(member, "ws-member")
    # Regular owners cannot directly force users into a workspace; they must invite them.
    direct_denied = owner.post(
        f"/api/v1/workspaces/{ws_id}/members",
        json={"email": member_data["email"], "role": "editor"},
        headers=headers(owner),
    )
    assert direct_denied.status_code == 403, direct_denied.text
    member_invite = owner.post(
        f"/api/v1/workspaces/{ws_id}/invites",
        json={"email": member_data["email"], "role": "editor", "expires_in_days": 3},
        headers=headers(owner),
    )
    assert member_invite.status_code == 201, member_invite.text
    accepted_member = member.post(
        "/api/v1/workspaces/invites/accept",
        json={"token": member_invite.json()["token"]},
        headers=headers(member),
    )
    assert accepted_member.status_code == 200, accepted_member.text
    member_view = member.get(f"/api/v1/workspaces/{ws_id}", headers=headers(member))
    assert member_view.status_code == 200
    assert any(m["email"] == member_data["email"] and m["role"] == "editor" for m in member_view.json()["members"])
    assert member.patch(f"/api/v1/workspaces/{ws_id}", json={"name": "Hacked"}, headers=headers(member)).status_code == 403

    invitee = new_client()
    invitee_data = register(invitee, "ws-invitee")
    invite = owner.post(
        f"/api/v1/workspaces/{ws_id}/invites",
        json={"email": invitee_data["email"], "role": "viewer", "expires_in_days": 3},
        headers=headers(owner),
    )
    assert invite.status_code == 201, invite.text
    token = invite.json()["token"]
    pending = invitee.get("/api/v1/workspaces/invites", headers=headers(invitee)).json()
    assert any(item["workspace_id"] == ws_id for item in pending["items"])
    accepted = invitee.post("/api/v1/workspaces/invites/accept", json={"token": token}, headers=headers(invitee))
    assert accepted.status_code == 200, accepted.text
    assert invitee.get(f"/api/v1/workspaces/{ws_id}", headers=headers(invitee)).status_code == 200
    # Re-accepting is rejected.
    assert invitee.post("/api/v1/workspaces/invites/accept", json={"token": token}, headers=headers(invitee)).status_code == 409

    outsider = new_client()
    register(outsider, "ws-outsider")
    assert outsider.get(f"/api/v1/workspaces/{ws_id}", headers=headers(outsider)).status_code == 404

    # Admin moderation can suspend the workspace, blocking member access.
    admin, _info = _staff("admin")
    listing = admin.get("/api/v1/admin/workspaces", params={"search": "Energy Team"}, headers=headers(admin))
    assert listing.status_code == 200, listing.text
    suspended = admin.patch(
        f"/api/v1/admin/workspaces/{ws_id}", json={"is_suspended": True}, headers=headers(admin)
    )
    assert suspended.status_code == 200, suspended.text
    assert member.get(f"/api/v1/workspaces/{ws_id}", headers=headers(member)).status_code == 403
    restored = admin.patch(
        f"/api/v1/admin/workspaces/{ws_id}", json={"is_suspended": False}, headers=headers(admin)
    )
    assert restored.status_code == 200

    # Member can leave; owner can remove someone; owner cannot be removed.
    assert invitee.delete(f"/api/v1/workspaces/{ws_id}/members/{invitee_data['user']['id']}", headers=headers(invitee)).status_code == 200
    removed = owner.delete(f"/api/v1/workspaces/{ws_id}/members/{member_data['user']['id']}", headers=headers(owner))
    assert removed.status_code == 200
    assert owner.delete(f"/api/v1/workspaces/{ws_id}", headers=headers(owner)).status_code == 200


def test_developer_api_keys_and_webhook_ssrf(client, monkeypatch):
    import socket

    from app.services import url_safety

    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if str(host).strip().lower().rstrip(".") == "example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(url_safety.socket, "getaddrinfo", fake_getaddrinfo)

    user = new_client()
    register(user, "dev")
    created = user.post(
        "/api/v1/developer/api-keys",
        json={"name": "CI key", "scopes": ["read"]},
        headers=headers(user),
    )
    assert created.status_code == 201, created.text
    api_key = created.json()["key"]
    key_id = created.json()["api_key"]["id"]
    assert api_key.startswith("pfc_")

    api_client = TestClient(__import__("app.main", fromlist=["app"]).app)
    me = api_client.get("/api/v1/me", headers={"Authorization": f"Bearer {api_key}"})
    assert me.status_code == 200, me.text
    assert me.json()["user"]["email"].startswith("dev-")

    listing = user.get("/api/v1/developer/api-keys", headers=headers(user)).json()
    assert any(item["id"] == key_id and item["active"] for item in listing["items"])
    assert "key" not in listing["items"][0]

    revoked = user.delete(f"/api/v1/developer/api-keys/{key_id}", headers=headers(user))
    assert revoked.status_code == 200
    assert api_client.get("/api/v1/me", headers={"Authorization": f"Bearer {api_key}"}).status_code == 401
    assert api_client.get("/api/v1/me", headers={"Authorization": "Bearer pfc_bad_key"}).status_code == 401

    bad_scope = user.post(
        "/api/v1/developer/api-keys",
        json={"name": "Bad", "scopes": ["root"]},
        headers=headers(user),
    )
    assert bad_scope.status_code == 422

    blocked = user.post(
        "/api/v1/developer/webhooks",
        json={"url": "http://127.0.0.1:9000/hook", "events": ["document.ingested"]},
        headers=headers(user),
    )
    assert blocked.status_code == 422
    bad_event = user.post(
        "/api/v1/developer/webhooks",
        json={"url": "https://example.com/hook", "events": ["nope"]},
        headers=headers(user),
    )
    assert bad_event.status_code == 422
    hook = user.post(
        "/api/v1/developer/webhooks",
        json={"url": "https://example.com/hook", "events": ["document.ingested"]},
        headers=headers(user),
    )
    assert hook.status_code == 201, hook.text
    hook_id = hook.json()["webhook"]["id"]
    assert hook.json()["secret"].startswith("whsec_")
    assert "secret" not in hook.json()["webhook"]
    deliveries = user.get(f"/api/v1/developer/webhooks/{hook_id}/deliveries", headers=headers(user))
    assert deliveries.status_code == 200
    assert user.delete(f"/api/v1/developer/webhooks/{hook_id}", headers=headers(user)).status_code == 200


def test_mfa_setup_login_challenge_recovery_and_disable(client):
    import time

    user = new_client()
    data = register(user, "mfa")
    setup = user.post("/api/v1/mfa/setup", json={"password": data["password"]}, headers=headers(user))
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    recovery = setup.json()["recovery_codes"]
    assert len(recovery) >= 4
    enable = user.post(
        "/api/v1/mfa/enable",
        json={"code": totp_code(secret, for_time=time.time() - 30)},
        headers=headers(user),
    )
    assert enable.status_code == 200, enable.text

    other = new_client()
    no_code = other.post("/api/v1/auth/login", json={"email": data["email"], "password": data["password"]})
    assert no_code.status_code == 401
    assert no_code.json()["detail"] == "mfa_required"
    wrong = other.post(
        "/api/v1/auth/login",
        json={"email": data["email"], "password": data["password"], "mfa_code": "000000"},
    )
    assert wrong.status_code == 401
    good = other.post(
        "/api/v1/auth/login",
        json={"email": data["email"], "password": data["password"], "mfa_code": totp_code(secret)},
    )
    assert good.status_code == 200, good.text

    recovered_client = new_client()
    recovered = recovered_client.post(
        "/api/v1/auth/login",
        json={"email": data["email"], "password": data["password"], "recovery_code": recovery[0]},
    )
    assert recovered.status_code == 200, recovered.text
    status_after = other.get("/api/v1/mfa/status", headers=headers(other)).json()
    assert status_after["enabled"] is True
    assert status_after["remaining_recovery_codes"] == len(recovery) - 1

    disabled = other.post(
        "/api/v1/mfa/disable",
        json={"password": data["password"], "code": totp_code(secret, for_time=time.time() + 30)},
        headers=headers(other),
    )
    assert disabled.status_code == 200, disabled.text
    login_again = new_client().post("/api/v1/auth/login", json={"email": data["email"], "password": data["password"]})
    assert login_again.status_code == 200


def test_admin_settings_secrets_announcements_and_playground(client):
    admin, info = _staff("super_admin")
    user = new_client()
    register(user, "settings-target")
    doc = upload_one(user, "settings-doc.pdf", DOC_A)

    res = admin.patch(
        "/api/v1/admin/settings",
        json={"values": {"llm_api_key": "sk-test-super-secret-1234", "dense_top_k": 12}},
        headers=headers(admin),
    )
    assert res.status_code == 200, res.text
    items = {item["key"]: item for item in res.json()["items"]}
    assert items["llm_api_key"]["value"] != "sk-test-super-secret-1234"
    assert items["llm_api_key"]["value"] == "••••1234"
    assert items["dense_top_k"]["value"] == 12
    # Restore defaults (clearing the secret with "" actually clears the stored key).
    reset = admin.patch(
        "/api/v1/admin/settings",
        json={"values": {"llm_api_key": "", "dense_top_k": 25}},
        headers=headers(admin),
    )
    assert reset.status_code == 200
    reset_items = {item["key"]: item for item in reset.json()["items"]}
    assert reset_items["llm_api_key"]["value"] == ""
    assert get_settings().llm_api_key == ""

    ann = admin.post(
        "/api/v1/admin/announcements",
        json={"title": "Maintenance window", "body": "Saturday 02:00 UTC", "severity": "warning"},
        headers=headers(admin),
    )
    assert ann.status_code == 201, ann.text
    public = new_client().get("/api/v1/config/public").json()
    assert any(a["title"] == "Maintenance window" for a in public["announcements"])
    ann_id = ann.json()["announcement"]["id"]
    assert admin.delete(f"/api/v1/admin/announcements/{ann_id}", headers=headers(admin)).status_code == 200

    plans = admin.get("/api/v1/admin/plans", headers=headers(admin))
    assert plans.status_code == 200
    assert {p["slug"] for p in plans.json()["items"]} >= {"free", "pro", "enterprise"}

    templates = admin.post(
        "/api/v1/admin/prompt-templates",
        json={"slug": "risk-check", "title": "Risk check", "category": "analysis", "body": "List the risks with citations."},
        headers=headers(admin),
    )
    assert templates.status_code == 201, templates.text
    prompts = user.get("/api/v1/prompts", headers=headers(user)).json()
    assert any(p["slug"] == "risk-check" and p["builtin"] is False for p in prompts["items"])

    playground = admin.post(
        "/api/v1/admin/rag/playground",
        json={"query": "How much is the budget for Helios?", "document_ids": [doc["id"]]},
        headers=headers(admin),
    )
    assert playground.status_code == 200, playground.text
    pg = playground.json()
    assert "refusal" in pg and "results" in pg
    assert pg["refusal_decision"] in {"answer", "refuse"}

    timeline = admin.get("/api/v1/admin/analytics/timeseries", params={"metric": "messages", "range": "7d"}, headers=headers(admin))
    assert timeline.status_code == 200
    assert len(timeline.json()["points"]) == 7
    health = admin.get("/api/v1/admin/system/health-detail", headers=headers(admin))
    assert health.status_code == 200
    assert "stale_chunks" in health.json()["embeddings"]


def test_signup_gate_maintenance_mode_and_email_verification(client, monkeypatch):
    from app.api import auth as auth_module

    _set_runtime("signup_open", False)
    try:
        closed = new_client().post(
            "/api/v1/auth/register",
            json={"full_name": "Closed User", "email": unique_email("closed"), "password": "TestPass123"},
        )
        assert closed.status_code == 403
    finally:
        _set_runtime("signup_open", True)

    # Email verification flow with SMTP configured (network send stubbed out & token captured).
    sent_verify_urls: list[str] = []
    _set_runtime("smtp_host", "smtp.example.test")
    monkeypatch.setattr(
        auth_module,
        "send_verification_email",
        lambda to, url: sent_verify_urls.append(url) or True,
    )
    monkeypatch.setattr(auth_module, "send_password_reset_email", lambda to, url: True)
    try:
        from urllib.parse import parse_qs, urlparse

        user = new_client()
        verify_email = unique_email("verify")
        reg = user.post(
            "/api/v1/auth/register",
            json={"full_name": "Verify User", "email": verify_email, "password": "TestPass123"},
        )
        assert reg.status_code == 201, reg.text
        reg_body = reg.json()
        assert reg_body["verification_required"] is True
        assert "verify_token" not in reg_body
        # Must NOT issue session cookies before the email link is verified.
        assert not user.cookies.get("pdfchat_access")
        assert not user.cookies.get("pdfchat_refresh")
        assert user.get("/api/v1/me").status_code == 401
        assert len(sent_verify_urls) == 1
        first_token = parse_qs(urlparse(sent_verify_urls[0]).query)["token"][0]

        # Password login before verification must be blocked with 403.
        blocked_login = login(new_client(), verify_email, "TestPass123")
        assert blocked_login.status_code == 403
        assert blocked_login.headers.get("X-Email-Verification-Required") == "1"
        assert not blocked_login.cookies.get("pdfchat_access")

        # Anti-enumeration resend endpoint returns the same generic 200 for unknown vs unverified.
        resend_real = new_client().post("/api/v1/auth/verify-email/resend", json={"email": verify_email})
        resend_ghost = new_client().post("/api/v1/auth/verify-email/resend", json={"email": unique_email("ghost-v")})
        assert resend_real.status_code == 200 and resend_ghost.status_code == 200
        assert resend_real.json()["message"] == resend_ghost.json()["message"]
        assert len(sent_verify_urls) == 2
        latest_token = parse_qs(urlparse(sent_verify_urls[-1]).query)["token"][0]
        assert latest_token != first_token

        # Old token was invalidated by resend; bogus tokens fail with 400.
        assert new_client().post("/api/v1/auth/verify-email", json={"token": first_token}).status_code == 400
        assert new_client().post("/api/v1/auth/verify-email", json={"token": "x" * 32}).status_code == 400

        # Valid verification link activates the account and signs the user in cleanly.
        verified = user.post("/api/v1/auth/verify-email", json={"token": latest_token})
        assert verified.status_code == 200, verified.text
        v_body = verified.json()
        assert v_body["email_verified"] is True
        assert v_body["auto_signed_in"] is True
        assert user.cookies.get("pdfchat_access")
        me = user.get("/api/v1/me", headers=headers(user)).json()["user"]
        assert me["email_verified"] is True
        assert me["status"] == "active"

        # One-time token replay must fail.
        assert new_client().post("/api/v1/auth/verify-email", json={"token": latest_token}).status_code == 400

        # Normal password login works now.
        assert login(new_client(), verify_email, "TestPass123").status_code == 200

        forgot = new_client().post("/api/v1/auth/forgot-password", json={"email": verify_email})
        assert forgot.status_code == 200
        assert "reset_token" not in forgot.json()
    finally:
        _set_runtime("smtp_host", "")
        monkeypatch.undo()

    # Maintenance mode blocks regular users but not admins.
    _set_runtime("maintenance_mode", True)
    try:
        user = new_client()
        register(user, "maint")  # registration remains allowed for setup
        blocked = user.get("/api/v1/me", headers=headers(user))
        assert blocked.status_code == 503
    finally:
        _set_runtime("maintenance_mode", False)
    assert user.get("/api/v1/me", headers=headers(user)).status_code == 200


def test_auth_email_escaping_and_login_timing_guard(client, monkeypatch):
    from app.api import auth as auth_module
    from app.services import email as email_service

    # Non-http(s) links must be rejected before SMTP send.
    sent: list[dict] = []
    monkeypatch.setattr(
        email_service,
        "send_email",
        lambda to, subject, body, *, html=None: sent.append({"to": to, "html": html}) or True,
    )
    assert email_service.send_verification_email("u@example.test", "javascript:alert(1)") is False
    assert email_service.send_password_reset_email("u@example.test", "data:text/html,<script>") is False
    assert sent == []

    # HTML email templates escape dynamic attributes and text.
    assert email_service.send_verification_email(
        "u@example.test", 'https://pdfchatbot.dpdns.org/verify-email?token=abc&x="><script>'
    ) is True
    assert len(sent) == 1
    assert "<script>" not in sent[0]["html"]
    assert "&quot;&gt;&lt;script&gt;" in sent[0]["html"]

    # Login must still invoke verify_password for unknown emails (constant-time defense).
    calls: list[str | None] = []
    real_verify = auth_module.verify_password

    def spy_verify(password: str, password_hash: str | None) -> bool:
        calls.append(password_hash)
        return real_verify(password, password_hash)

    monkeypatch.setattr(auth_module, "verify_password", spy_verify)
    resp = login(new_client(), unique_email("no-such-user"), "WrongPass123!")
    assert resp.status_code == 401
    assert resp.headers.get("Cache-Control") == "no-store"
    assert calls == [None]


def test_password_change_link_and_security_alert(client, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    from app.api import auth as auth_module
    from app.api import me as me_module
    from app.services import email as email_service

    # Security alert email template escapes HTML and rejects invalid link schemes.
    alert_sent: list[dict] = []
    monkeypatch.setattr(
        email_service,
        "send_email",
        lambda to, subject, body, *, html=None: alert_sent.append({"to": to, "subject": subject, "html": html}) or True,
    )
    assert email_service.send_password_changed_email("u@example.test", "javascript:alert(1)") is False
    assert alert_sent == []
    assert email_service.send_password_changed_email(
        "u@example.test", 'https://pdfchatbot.dpdns.org/forgot-password?x="><script>'
    ) is True
    assert "<script>" not in alert_sent[0]["html"]
    assert "&quot;&gt;&lt;script&gt;" in alert_sent[0]["html"]

    reset_urls: list[str] = []
    changed_alerts: list[str] = []
    _set_runtime("smtp_host", "smtp.example.test")
    monkeypatch.setattr(
        me_module,
        "send_password_reset_email",
        lambda to, url: reset_urls.append(url) or True,
    )
    monkeypatch.setattr(
        me_module,
        "send_password_changed_email",
        lambda to, url=None: changed_alerts.append(to) or True,
    )
    monkeypatch.setattr(
        auth_module,
        "send_password_changed_email",
        lambda to, url=None: changed_alerts.append(to) or True,
    )
    monkeypatch.setattr(auth_module, "send_verification_email", lambda to, url: True)
    try:
        user = new_client()
        data = register(user, "pwlink")
        # Mark email verified directly so the signed-in user can request a change-password link.
        with SessionLocal() as db:
            from app.models import User as UserModel

            u = db.scalar(select(UserModel).where(UserModel.email == data["email"]))
            assert u is not None
            u.email_verified = True
            u.status = "active"
            db.commit()
        user = new_client()
        assert login(user, data["email"], "TestPass123").status_code == 200

        r1 = user.post("/api/v1/me/change-password/request-link", headers=headers(user))
        assert r1.status_code == 200, r1.text
        assert r1.headers.get("Cache-Control") == "no-store"
        assert "reset_token" not in r1.json()
        t1 = parse_qs(urlparse(reset_urls[-1]).query)["token"][0]

        # Requesting a second link invalidates the first one.
        r2 = user.post("/api/v1/me/change-password/request-link", headers=headers(user))
        assert r2.status_code == 200
        t2 = parse_qs(urlparse(reset_urls[-1]).query)["token"][0]
        assert t2 != t1

        # Create an API key to ensure reset-password revokes API keys too.
        key_resp = user.post("/api/v1/developer/api-keys", json={"name": "k1"}, headers=headers(user))
        assert key_resp.status_code == 201, key_resp.text
        created_key_id = key_resp.json()["api_key"]["id"]

        assert (
            new_client().post(
                "/api/v1/auth/reset-password", json={"token": t1, "password": "NewLinkPassword9!"}
            ).status_code
            == 400
        )
        ok = user.post(
            "/api/v1/auth/reset-password", json={"token": t2, "password": "NewLinkPassword9!"}
        )
        assert ok.status_code == 200, ok.text
        assert ok.headers.get("Cache-Control") == "no-store"
        assert not user.cookies.get("pdfchat_access")
        assert changed_alerts == [data["email"]]
        with SessionLocal() as db:
            from app.models import ApiKey

            api_key_row = db.get(ApiKey, created_key_id)
            assert api_key_row is not None and api_key_row.revoked_at is not None

        # Replay fails; old password fails; new password works.
        assert (
            new_client().post(
                "/api/v1/auth/reset-password", json={"token": t2, "password": "AnotherPassword9!"}
            ).status_code
            == 400
        )
        assert login(new_client(), data["email"], "TestPass123").status_code == 401
        fresh = new_client()
        assert login(fresh, data["email"], "NewLinkPassword9!").status_code == 200

        # Direct change-password in Settings also sends security alert.
        ch = fresh.post(
            "/api/v1/me/change-password",
            json={"current_password": "NewLinkPassword9!", "new_password": "FinalPassword9!"},
            headers=headers(fresh),
        )
        assert ch.status_code == 200, ch.text
        assert ch.headers.get("Cache-Control") == "no-store"
        assert len(changed_alerts) == 2
    finally:
        _set_runtime("smtp_host", "")


def test_https_email_providers_brevo_and_resend(monkeypatch):
    from types import SimpleNamespace

    from app.services import email as email_service

    captured: list[dict] = []

    def fake_post(url: str, *, headers=None, json=None, timeout=None):
        captured.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return SimpleNamespace(status_code=201, text='{"id":"ok"}')

    monkeypatch.setattr(email_service.httpx, "post", fake_post)

    # Brevo HTTPS API works without SMTP_HOST.
    brevo_settings = SimpleNamespace(
        brevo_api_key="xkeysib-test-key",
        resend_api_key="",
        smtp_host="",
        smtp_from="PDF Chatbot <sender@example.com>",
        smtp_port=587,
        smtp_user="",
        smtp_password="",
        smtp_tls=True,
    )
    monkeypatch.setattr(email_service, "get_settings", lambda: brevo_settings)
    assert email_service.is_email_configured() is True
    assert email_service.send_email("user@example.com", "Verify", "plain text", html="<p>hi</p>") is True
    assert captured[-1]["url"] == "https://api.brevo.com/v3/smtp/email"
    assert captured[-1]["headers"]["api-key"] == "xkeysib-test-key"
    assert captured[-1]["json"]["sender"] == {"email": "sender@example.com", "name": "PDF Chatbot"}
    assert captured[-1]["json"]["to"] == [{"email": "user@example.com"}]
    assert captured[-1]["json"]["htmlContent"] == "<p>hi</p>"

    # Resend HTTPS API works without SMTP_HOST.
    resend_settings = SimpleNamespace(
        brevo_api_key="",
        resend_api_key="re_test_key",
        smtp_host="",
        smtp_from="noreply@pdfchatbot.dpdns.org",
        smtp_port=587,
        smtp_user="",
        smtp_password="",
        smtp_tls=True,
    )
    monkeypatch.setattr(email_service, "get_settings", lambda: resend_settings)
    assert email_service.is_email_configured() is True
    assert email_service.send_email("user@example.com", "Reset", "reset link", html="<p>reset</p>") is True
    assert captured[-1]["url"] == "https://api.resend.com/emails"
    assert captured[-1]["headers"]["Authorization"] == "Bearer re_test_key"
    assert captured[-1]["json"]["from"] == "PDF Chatbot <noreply@pdfchatbot.dpdns.org>"
    assert captured[-1]["json"]["to"] == ["user@example.com"]
    assert captured[-1]["json"]["html"] == "<p>reset</p>"

    # Non-2xx response returns False safely.
    monkeypatch.setattr(
        email_service.httpx,
        "post",
        lambda url, **kw: SimpleNamespace(status_code=401, text="unauthorized"),
    )
    assert email_service.send_email("user@example.com", "Reset", "reset link") is False


def test_chat_grounding_bbox_and_daily_limit(client):
    user = new_client()
    data = register(user, "grounding")
    doc = upload_one(user, "helios-chat.pdf", DOC_A)
    created = user.post(
        "/api/v1/conversations",
        json={"title": "Helios chat", "scope_mode": "selected", "document_ids": [doc["id"]]},
        headers=headers(user),
    )
    assert created.status_code == 201, created.text
    conv_id = created.json()["conversation"]["id"]
    events = stream_chat(user, conv_id, "What is the budget of the Helios solar project?")
    done = done_event(events)
    assert "grounding" in done
    assert done["grounding"] is not None
    assert "evidence_confidence" in done["grounding"]

    detail = user.get(f"/api/v1/conversations/{conv_id}", headers=headers(user)).json()
    assistant = [m for m in detail["messages"] if m["role"] == "assistant"]
    assert assistant
    assert assistant[-1]["grounding"] is not None
    if assistant[-1]["citations"]:
        assert "bbox" in assistant[-1]["citations"][0] or assistant[-1]["citations"][0].get("bbox_json") is not None

    # Daily chat limit enforcement.
    with SessionLocal() as db:
        from app.models import User as UserModel

        row = db.scalar(select(UserModel).where(UserModel.email == data["email"]))
        assert row is not None
        row.daily_chat_limit = 0
        db.commit()
    limited = user.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "Another question"},
        headers=headers(user),
    )
    assert limited.status_code == 429


def test_metrics_request_id_and_url_safety(client):
    res = new_client().get("/health")
    assert res.status_code == 200
    assert res.headers.get("x-request-id")
    metrics = new_client().get("/metrics")
    assert metrics.status_code == 200
    assert "pdfchat_http_requests_total" in metrics.text

    from app.services.url_safety import validate_public_url

    for bad in (
        "ftp://example.com/file",
        "http://localhost:8000/x",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data",
        "http://user:pass@example.com/x",
        "http://10.0.0.5/internal",
    ):
        with pytest.raises(ValueError):
            validate_public_url(bad)
    with pytest.raises(ValueError):
        validate_public_url("https://192.168.1.10/file")


def test_multiformat_upload_txt_and_docx(client):
    user = new_client()
    register(user, "formats")
    txt = b"Helios solar project\n\nBudget is $42 million.\n"
    res = user.post(
        "/api/v1/documents/upload",
        files=[("files", ("notes.txt", txt, "text/plain"))],
        headers=headers(user),
    )
    assert res.status_code == 201, res.text
    entry = res.json()["items"][0]
    assert entry["error"] is None and entry["document"]["status"] == "ready"
    assert entry["document"]["original_name"] == "notes.txt"

    # Minimal DOCX built with stdlib zip.
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        zf.writestr("word/document.xml", """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Overview</w:t></w:r></w:p>
<w:p><w:r><w:t>The Nimbus wind farm launched in June 2024 with a budget of $18 million.</w:t></w:r></w:p>
</w:body></w:document>""")
    docx = buf.getvalue()
    res2 = user.post(
        "/api/v1/documents/upload",
        files=[("files", ("plan.docx", docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))],
        headers=headers(user),
    )
    assert res2.status_code == 201, res2.text
    entry2 = res2.json()["items"][0]
    assert entry2["error"] is None, entry2
    assert entry2["document"]["status"] == "ready"
    assert entry2["document"]["chunk_count"] >= 1
