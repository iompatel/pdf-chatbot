from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models import Document, UsageDaily, User, utcnow
from app.schemas import Preferences
from app.services.mfa import totp_code
from app.services.parsers import inspect_file, parse_file
from app.services.pdf_parser import PdfParseError
from app.services.retrieval import _intent_sampling
from app.services.runtime_config import decrypt_secret, encrypt_secret
from tests.utils import headers, login, make_pdf, new_client, register, unique_email, upload_one


def _create_staff(role: str, password: str = "StaffPass123") -> tuple[object, str]:
    email = unique_email(role)
    with SessionLocal() as db:
        user = User(
            email=email,
            password_hash=hash_password(password),
            full_name=f"{role.title()} Person",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=500 * 1024 * 1024,
            role=role,
            status="active",
        )
        db.add(user)
        db.commit()
    c = new_client()
    assert login(c, email, password).status_code == 200
    return c, email


def test_parse_file_enforces_page_limit_for_all_formats():
    data = ("Solar project notes.\n\f" * 6).encode("utf-8")
    assert inspect_file(data, filename="notes.txt")["page_count"] >= 6
    with pytest.raises(PdfParseError, match="page limit"):
        parse_file(data, filename="notes.txt", max_pages=3)
    parsed = parse_file(data, filename="notes.txt", max_pages=10)
    assert parsed.page_count >= 6


def test_qa_bank_quiz_and_failed_quiz_respect_daily_quota(client):
    user = new_client()
    data = register(user, "qaquota")
    pdf = make_pdf([("Helios", "The Helios solar budget is $42 million and launched in June 2024.")])
    doc = upload_one(user, "qa-quota.pdf", pdf)
    with SessionLocal() as db:
        row = db.query(User).filter(User.email == data["email"]).one()
        row.daily_quiz_limit = 1
        db.commit()
    bank = user.post(
        "/api/v1/qa/generate",
        json={"document_ids": [doc["id"]], "style": "short", "max_items": 4},
        headers=headers(user),
    )
    assert bank.status_code == 201, bank.text
    bank_id = bank.json()["bank"]["id"]
    limited = user.post(f"/api/v1/qa/{bank_id}/quiz", headers=headers(user))
    assert limited.status_code == 429
    with SessionLocal() as db:
        usage = db.get(UsageDaily, (utcnow().date(), data["user"]["id"]))
        assert usage is not None and usage.quizzes_generated == 1

    failed_user = new_client()
    failed_data = register(failed_user, "quizfail")
    upload_one(failed_user, "quiz-fail.pdf", pdf)
    with SessionLocal() as db:
        row = db.query(User).filter(User.email == failed_data["email"]).one()
        row.daily_quiz_limit = 1
        db.commit()
    bad = failed_user.post(
        "/api/v1/quiz/generate",
        json={"selected_pdf_ids": [], "source_scope": "single_pdf", "question_count": 5},
        headers=headers(failed_user),
    )
    assert bad.status_code == 422
    with SessionLocal() as db:
        usage = db.get(UsageDaily, (utcnow().date(), failed_data["user"]["id"]))
        assert usage is None or usage.quizzes_generated == 0


def test_daily_quota_is_checked_before_quiz_generation(client, monkeypatch):
    user = new_client()
    data = register(user, "quotaorder")
    pdf = make_pdf([("Helios", "The Helios solar budget is $42 million and launched in June 2024.")])
    doc = upload_one(user, "quota-order.pdf", pdf)
    with SessionLocal() as db:
        row = db.query(User).filter(User.email == data["email"]).one()
        row.daily_quiz_limit = 0
        db.commit()
    called = {"quiz": False, "qa": False}

    def _quiz(*args, **kwargs):
        called["quiz"] = True
        return []

    def _qa(*args, **kwargs):
        called["qa"] = True
        return []

    monkeypatch.setattr("app.api.quiz.generate_quiz", _quiz)
    monkeypatch.setattr("app.api.qa.generate_quiz", _qa)
    quiz_res = user.post(
        "/api/v1/quiz/generate",
        json={"selected_pdf_ids": [doc["id"]], "source_scope": "single_pdf", "question_count": 5},
        headers=headers(user),
    )
    assert quiz_res.status_code == 429
    qa_res = user.post(
        "/api/v1/qa/generate",
        json={"document_ids": [doc["id"]], "style": "short", "max_items": 4},
        headers=headers(user),
    )
    assert qa_res.status_code == 429
    assert called == {"quiz": False, "qa": False}


def test_document_new_version_is_latest(client):
    user = new_client()
    register(user, "doctest")
    v1 = upload_one(user, "version-v1.pdf", make_pdf([("Helios", "Helios budget is $1 million in 2024.")]))
    pdf2 = make_pdf([("Helios", "Helios budget is $2 million in 2025.")])
    res = user.post(
        "/api/v1/documents/upload",
        files={"files": ("version-v2.pdf", pdf2, "application/pdf")},
        data={"parent_document_id": v1["id"]},
        headers=headers(user),
    )
    assert res.status_code == 201, res.text
    v2 = res.json()["items"][0]["document"]
    assert v2["is_latest"] is True
    old = user.get(f"/api/v1/documents/{v1['id']}").json()["document"]
    assert old["is_latest"] is False
    user.delete(f"/api/v1/documents/{v2['id']}", headers=headers(user))
    user.delete(f"/api/v1/documents/{v1['id']}", headers=headers(user))


def test_search_all_interleaves_scopes(client):
    user = new_client()
    register(user, "searchall")
    upload_one(user, "search-one.pdf", make_pdf([("Helios", "Helios project produces 120 megawatts of power.")]))
    upload_one(user, "search-two.pdf", make_pdf([("Helios", "Helios project is located in Nevada.")]))
    user.post(
        "/api/v1/saved",
        json={"title": "Helios note", "content": "Helios uses solar panels.", "tags": []},
        headers=headers(user),
    )
    res = user.get("/api/v1/search", params={"q": "Helios", "limit": 2})
    assert res.status_code == 200, res.text
    data = res.json()
    kinds = {item["kind"] for item in data["items"]}
    assert "doc" in kinds and "note" in kinds
    assert data["total"] >= 3


def test_admin_cannot_change_security_sensitive_settings(client):
    admin_c, _ = _create_staff("admin")
    res = admin_c.patch(
        "/api/v1/admin/settings",
        json={"values": {"smtp_host": "attacker.example", "llm_base_url": "https://attacker.example/v1"}},
        headers=headers(admin_c),
    )
    assert res.status_code == 403


def test_impersonation_cannot_mint_keys_or_enable_mfa(client):
    super_c, _ = _create_staff("super_admin")
    target = new_client()
    target_data = register(target, "impersonate")
    target_id = target_data["user"]["id"]
    started = super_c.post(f"/api/v1/admin/users/{target_id}/impersonate", headers=headers(super_c))
    assert started.status_code == 200, started.text
    try:
        key = super_c.post(
            "/api/v1/developer/api-keys",
            json={"name": "nope", "scopes": ["write"]},
            headers=headers(super_c),
        )
        assert key.status_code == 403
        setup = super_c.post("/api/v1/mfa/setup", headers=headers(super_c))
        assert setup.status_code == 403
    finally:
        stopped = super_c.post("/api/v1/admin/impersonation/stop", headers=headers(super_c))
        assert stopped.status_code == 200


def test_password_change_revokes_api_keys(client):
    user = new_client()
    data = register(user, "keyrevoke")
    created = user.post(
        "/api/v1/developer/api-keys",
        json={"name": "Reset me", "scopes": ["read"]},
        headers=headers(user),
    )
    assert created.status_code == 201, created.text
    api_key = created.json()["key"]
    key_client = new_client()
    auth = {"Authorization": f"Bearer {api_key}"}
    assert key_client.get("/api/v1/me", headers=auth).status_code == 200
    changed = user.post(
        "/api/v1/me/change-password",
        json={"current_password": data["password"], "new_password": "NewTestPass123!"},
        headers=headers(user),
    )
    assert changed.status_code == 200, changed.text
    assert key_client.get("/api/v1/me", headers=auth).status_code == 401


def test_announcement_times_and_role_targeting(client):
    super_c, _ = _create_staff("super_admin")
    created = super_c.post(
        "/api/v1/admin/announcements",
        json={
            "title": "Timezone announcement",
            "body": "Aware timestamps must not crash public config.",
            "starts_at": "2020-01-01T00:00:00Z",
            "ends_at": "2035-01-01T00:00:00Z",
            "target_role": "super_admin",
            "is_active": True,
        },
        headers=headers(super_c),
    )
    assert created.status_code == 201, created.text
    aid = created.json()["announcement"]["id"]
    try:
        anonymous = new_client().get("/api/v1/config/public")
        assert anonymous.status_code == 200
        assert all(a["id"] != aid for a in anonymous.json()["announcements"])
        signed_in = super_c.get("/api/v1/config/public")
        assert signed_in.status_code == 200
        assert any(a["id"] == aid for a in signed_in.json()["announcements"])
    finally:
        super_c.delete(f"/api/v1/admin/announcements/{aid}", headers=headers(super_c))


def test_demo_login_uses_server_side_credentials(client, monkeypatch):
    settings = get_settings()
    email = unique_email("demo")
    password = "DemoPass123!"
    monkeypatch.setattr(settings, "demo_email", email)
    monkeypatch.setattr(settings, "demo_password", password)
    with SessionLocal() as db:
        db.add(
            User(
                email=email,
                password_hash=hash_password(password),
                full_name="Demo User",
                email_verified=True,
                preferences=Preferences().model_dump(),
                storage_quota_b=500 * 1024 * 1024,
            )
        )
        db.commit()
    demo_c = new_client()
    res = demo_c.post("/api/v1/auth/demo", json={"remember": False})
    assert res.status_code == 200, res.text
    me = demo_c.get("/api/v1/me")
    assert me.status_code == 200 and me.json()["user"]["email"] == email


def test_docx_normal_paragraph_not_treated_as_heading():
    import io
    import zipfile

    from app.services.parsers import parse_file

    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Overview</w:t></w:r></w:p>'
        '<w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr><w:r><w:t>Short body line</w:t></w:r></w:p>'
        "</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", xml)
    parsed = parse_file(buf.getvalue(), filename="styles.docx")
    blocks = parsed.pages[0].blocks
    assert any(b.text == "Overview" and b.is_heading for b in blocks)
    assert any(b.text == "Short body line" and not b.is_heading for b in blocks)


def test_unverified_user_blocked_when_smtp_configured(client, monkeypatch):
    import app.services.runtime_config as runtime_config

    user = new_client()
    data = register(user, "unverified")
    with SessionLocal() as db:
        row = db.query(User).filter(User.email == data["email"]).one()
        row.email_verified = False
        db.commit()
    real_get_setting = runtime_config.get_setting
    monkeypatch.setattr(
        runtime_config,
        "get_setting",
        lambda db, key, default=None: "smtp.example.test" if key == "smtp_host" else real_get_setting(db, key, default),
    )
    blocked = user.get("/api/v1/documents")
    assert blocked.status_code == 403
    allowed = user.get("/api/v1/me")
    assert allowed.status_code == 200


def test_admin_lists_hide_privileged_owner_content(client):
    super_c, _ = _create_staff("super_admin")
    admin_c, _ = _create_staff("admin")
    created = super_c.post(
        "/api/v1/saved",
        json={"title": "Super secret note", "content": "Top secret", "tags": []},
        headers=headers(super_c),
    )
    assert created.status_code == 201, created.text
    note_id = created.json()["note"]["id"]
    admin_list = admin_c.get("/api/v1/admin/saved", params={"search": "Super secret note"}).json()
    assert all(item["id"] != note_id for item in admin_list["items"])
    assert admin_c.get(f"/api/v1/admin/saved/{note_id}").status_code == 403
    super_list = super_c.get("/api/v1/admin/saved", params={"search": "Super secret note"}).json()
    assert any(item["id"] == note_id for item in super_list["items"])


def test_moderator_cannot_view_or_modify_privileged_content(client):
    owner_c, _ = _create_staff("admin")
    mod_c, _ = _create_staff("moderator")
    pdf = make_pdf(
        [
            (
                "Admin Doc",
                "The Helios solar project budget is $42 million. It launched in June 2024 across three regions. "
                "The Helios project has 18 turbines and produces 120 megawatts of power.",
            ),
            (
                "Nimbus Wind Farm",
                "The Nimbus wind farm has 18 turbines and costs $18 million to operate. "
                "It was completed in May 2023 and produces 90 megawatts of power.",
            ),
        ]
    )
    doc = upload_one(owner_c, "admin-doc.pdf", pdf)
    conv = owner_c.post(
        "/api/v1/conversations",
        json={"title": "Admin chat", "scope_mode": "all", "document_ids": []},
        headers=headers(owner_c),
    )
    assert conv.status_code == 201, conv.text
    conv_id = conv.json()["conversation"]["id"]
    quiz = owner_c.post(
        "/api/v1/quiz/generate",
        json={"selected_pdf_ids": [doc["id"]], "question_count": 5, "question_type": "mcq"},
        headers=headers(owner_c),
    )
    assert quiz.status_code == 201, quiz.text
    quiz_id = quiz.json()["quiz_id"]

    assert mod_c.get(f"/api/v1/admin/documents/{doc['id']}").status_code == 403
    assert mod_c.post(f"/api/v1/admin/documents/{doc['id']}/reindex").status_code == 403
    assert mod_c.post(
        "/api/v1/admin/documents/reindex-bulk", json={"document_ids": [doc["id"]]}
    ).status_code == 403
    assert mod_c.post("/api/v1/admin/documents/bulk-delete", json={"ids": [doc["id"]]}).status_code == 403
    assert mod_c.get(f"/api/v1/admin/conversations/{conv_id}").status_code == 403
    assert mod_c.patch(f"/api/v1/admin/conversations/{conv_id}", json={"title": "Hacked"}).status_code == 403
    assert mod_c.delete(f"/api/v1/admin/conversations/{conv_id}").status_code == 403
    assert mod_c.post("/api/v1/admin/conversations/bulk-delete", json={"ids": [conv_id]}).status_code == 403
    assert mod_c.get(f"/api/v1/admin/quizzes/{quiz_id}").status_code == 403
    assert mod_c.patch(f"/api/v1/admin/quizzes/{quiz_id}", json={"title": "Hacked"}).status_code == 403
    assert mod_c.delete(f"/api/v1/admin/quizzes/{quiz_id}").status_code == 403
    with SessionLocal() as db:
        assert db.get(Document, doc["id"]) is not None


def test_oauth_identity_serialized_and_passwordless_flows(client, monkeypatch):
    import app.services.firebase_auth as firebase_auth

    claims = {
        "sub": "firebase-identity-1",
        "email": unique_email("firebase-id"),
        "email_verified": True,
        "name": "Firebase Person",
    }
    monkeypatch.setattr(firebase_auth, "verify_firebase_id_token", lambda token: claims)
    browser = new_client()
    res = browser.post("/api/v1/auth/firebase", json={"id_token": "x" * 30})
    assert res.status_code == 200, res.text
    user = res.json()["user"]
    assert user["has_password"] is False
    assert user["preferences"]["oauth_provider"] == "firebase"

    me = browser.get("/api/v1/me").json()["user"]
    assert me["has_password"] is False and me["preferences"]["oauth_provider"] == "firebase"

    # Updating preferences must not strip the stored OAuth provider.
    updated = browser.patch("/api/v1/me", json={"preferences": {"theme": "dark"}}, headers=headers(browser))
    assert updated.status_code == 200, updated.text
    assert updated.json()["user"]["preferences"]["oauth_provider"] == "firebase"
    assert updated.json()["user"]["preferences"]["theme"] == "dark"

    # Passwordless accounts can set a first password without a current password.
    changed = browser.post(
        "/api/v1/me/change-password",
        json={"new_password": "NewPassword123"},
        headers=headers(browser),
    )
    assert changed.status_code == 200, changed.text
    assert browser.get("/api/v1/me").json()["user"]["has_password"] is True

    # Missing email_verified claim is rejected rather than treated as verified.
    claims.pop("email_verified")
    unverified = new_client().post("/api/v1/auth/firebase", json={"id_token": "y" * 30})
    assert unverified.status_code == 400

    # Forgot-password now works for passwordless accounts as well.
    claims = {
        "sub": "firebase-identity-2",
        "email": unique_email("firebase-reset"),
        "email_verified": True,
        "name": "Reset Person",
    }
    monkeypatch.setattr(firebase_auth, "verify_firebase_id_token", lambda token: claims)
    other = new_client()
    assert other.post("/api/v1/auth/firebase", json={"id_token": "z" * 30}).status_code == 200
    forgot = new_client().post("/api/v1/auth/forgot-password", json={"email": claims["email"]})
    assert forgot.status_code == 200
    assert forgot.json().get("reset_token")


def test_quiz_questions_include_live_feedback_fields(client):
    user = new_client()
    register(user, "quizfeedback")
    pdf = make_pdf([("Helios", "The Helios solar project has a $42 million budget and launched in June 2024.")])
    doc = upload_one(user, "feedback.pdf", pdf)
    gen = user.post(
        "/api/v1/quiz/generate",
        json={"selected_pdf_ids": [doc["id"]], "question_count": 5, "question_type": "mcq"},
        headers=headers(user),
    )
    assert gen.status_code == 201, gen.text
    questions = gen.json()["questions"]
    assert questions
    for q in questions:
        assert "correct_answer_index" in q
        assert "explanation" in q and "source_document" in q


def test_collection_parent_cycle_is_rejected(client):
    user = new_client()
    register(user, "cycles")
    a = user.post("/api/v1/collections", json={"name": "Alpha"}, headers=headers(user)).json()["collection"]["id"]
    b = user.post("/api/v1/collections", json={"name": "Beta"}, headers=headers(user)).json()["collection"]["id"]
    assert user.patch(f"/api/v1/collections/{a}", json={"parent_id": b}, headers=headers(user)).status_code == 200
    cycle = user.patch(f"/api/v1/collections/{b}", json={"parent_id": a}, headers=headers(user))
    assert cycle.status_code == 422


def test_mfa_disable_rejects_replayed_code(client):
    user = new_client()
    data = register(user, "mfareplaydisable")
    setup = user.post("/api/v1/mfa/setup", json={"password": data["password"]}, headers=headers(user)).json()
    secret = setup["secret"]
    code = totp_code(secret)
    assert user.post("/api/v1/mfa/enable", json={"code": code}, headers=headers(user)).status_code == 200
    replay = user.post(
        "/api/v1/mfa/disable",
        json={"password": data["password"], "code": code},
        headers=headers(user),
    )
    assert replay.status_code == 401
    fresh = totp_code(secret, for_time=time.time() + 30)
    disabled = user.post(
        "/api/v1/mfa/disable",
        json={"password": data["password"], "code": fresh},
        headers=headers(user),
    )
    assert disabled.status_code == 200, disabled.text


def test_intent_sampling_spreads_budget_across_many_documents():
    doc_ids = [f"doc-{i}" for i in range(10)]
    rows = [
        SimpleNamespace(
            id=f"chunk-{doc_id}",
            document_id=doc_id,
            page_number=1,
            section_title=None,
            content=f"Content for {doc_id}",
            original_name=f"{doc_id}.pdf",
            title=doc_id,
        )
        for doc_id in doc_ids
    ]
    picked = _intent_sampling(rows, doc_ids, top_n=4, rrf_k=60)
    picked_docs = [chunk.document_id for chunk in picked]
    assert len(picked_docs) == 4
    assert len(set(picked_docs)) == 4
    # Budget is spread over the whole list rather than truncated to the first four docs.
    assert any(doc_id not in doc_ids[:4] for doc_id in picked_docs)


def test_secret_encryption_uses_aead_and_rejects_tampering():
    encrypted = encrypt_secret("super-secret-value")
    assert encrypted.startswith("enc:v2:")
    assert decrypt_secret(encrypted) == "super-secret-value"
    tampered = encrypted[:-2] + ("AA" if not encrypted.endswith("AA") else "BB")
    assert decrypt_secret(tampered) == ""
