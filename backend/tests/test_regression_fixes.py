from __future__ import annotations

import io
import time
import zipfile
from datetime import timedelta

import fitz
import httpx
import pytest
from starlette.testclient import TestClient

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.observability import observe_request, render_prometheus, reset_metrics
from app.core.security import create_token, hash_password
from app.core.storage import get_storage
from app.models import Document, User, WorkspaceInvite, utcnow
from app.schemas import Preferences
from app.services import parsers
from app.services.mfa import totp_code
from app.services.pdf_parser import PdfParseError
from app.services.runtime_config import apply_runtime_overrides, invalidate_cache, mask_secret, set_setting
from tests.utils import (
    done_event,
    headers,
    login,
    make_pdf,
    new_client,
    admin_login,
    register,
    stream_chat,
    unique_email,
    upload_one,
)


def _create_super_admin() -> tuple[TestClient, str]:
    email = unique_email("superadmin")
    password = "SuperPass123!"
    with SessionLocal() as db:
        user = User(
            email=email,
            password_hash=hash_password(password),
            full_name="Super Admin",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=500 * 1024 * 1024,
            role="super_admin",
            status="active",
        )
        db.add(user)
        db.commit()
    client = new_client()
    assert admin_login(client, email, password).status_code == 200
    return client, password


# --------------------------------------------------------------------------- 1. Flashcards from quiz mistakes


def test_flashcards_generate_from_quiz_mistakes_and_attach_document(client):
    user = new_client()
    register(user, "quiz-cards")
    pdf = make_pdf(
        [
            (
                "Solar Overview",
                "The Helios solar plant has a $42 million budget and launched in March 2025. "
                "It generates 120 megawatts of power and cuts emissions by 35% annually. "
                "Grid capacity requires 14 substations across the northern corridor.",
            )
        ],
        title="Helios Solar Brief",
    )
    doc = upload_one(user, "helios-mistakes.pdf", pdf)
    gen = user.post(
        "/api/v1/quiz/generate",
        json={"selected_pdf_ids": [doc["id"]], "question_count": 5, "question_type": "mcq"},
        headers=headers(user),
    )
    assert gen.status_code == 201, gen.text
    quiz = gen.json()
    quiz_id = quiz["quiz_id"]

    # Pick intentionally wrong options for every MCQ question.
    wrong_answers: dict[str, str] = {}
    right_answers: dict[str, str] = {}
    for q in quiz["questions"]:
        correct_idx = int(q["correct_answer_index"])
        labels = list(q["options"].keys())
        right_answers[q["id"]] = labels[correct_idx]
        wrong_idx = (correct_idx + 1) % len(labels)
        wrong_answers[q["id"]] = labels[wrong_idx]

    submitted = user.post(
        f"/api/v1/quiz/{quiz_id}/submit",
        json={"answers": wrong_answers},
        headers=headers(user),
    )
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["score"] == 0

    deck = user.post(
        "/api/v1/flashcards/decks",
        json={"title": "Mistakes Deck"},
        headers=headers(user),
    )
    assert deck.status_code == 201
    deck_id = deck.json()["deck"]["id"]

    generated = user.post(
        f"/api/v1/flashcards/decks/{deck_id}/generate",
        json={"source": "quiz_mistakes", "source_id": quiz_id, "limit": 10},
        headers=headers(user),
    )
    assert generated.status_code == 201, generated.text
    assert generated.json()["created"] == len(quiz["questions"])
    cards = user.get(f"/api/v1/flashcards/decks/{deck_id}/cards", headers=headers(user)).json()["cards"]
    assert len(cards) == len(quiz["questions"])
    assert all(c["document_id"] == doc["id"] for c in cards)
    assert all("Correct answer:" in c["back"] for c in cards)

    # A 100%-correct quiz still raises 422 cleanly.
    gen2 = user.post(
        "/api/v1/quiz/generate",
        json={"selected_pdf_ids": [doc["id"]], "question_count": 5, "question_type": "mcq"},
        headers=headers(user),
    )
    assert gen2.status_code == 201
    q2 = gen2.json()
    right_map = {
        q["id"]: list(q["options"].keys())[int(q["correct_answer_index"])]
        for q in q2["questions"]
    }
    assert user.post(f"/api/v1/quiz/{q2['quiz_id']}/submit", json={"answers": right_map}, headers=headers(user)).status_code == 200
    no_mistakes = user.post(
        f"/api/v1/flashcards/decks/{deck_id}/generate",
        json={"source": "quiz_mistakes", "source_id": q2["quiz_id"]},
        headers=headers(user),
    )
    assert no_mistakes.status_code == 422


# --------------------------------------------------------------------------- 2. Admin secret clearing vs masked placeholder


def test_admin_settings_secret_clear_and_mask_skip(client):
    admin, _ = _create_super_admin()
    try:
        res = admin.patch(
            "/api/v1/admin/settings",
            json={"values": {"llm_api_key": "sk-secret-value-9999"}},
            headers=headers(admin),
        )
        assert res.status_code == 200
        assert get_settings().llm_api_key == "sk-secret-value-9999"

        # Sending masked placeholder or bullets keeps the stored secret intact.
        masked = mask_secret("sk-secret-value-9999")
        keep_masked = admin.patch(
            "/api/v1/admin/settings",
            json={"values": {"llm_api_key": masked}},
            headers=headers(admin),
        )
        assert keep_masked.status_code == 200
        assert "llm_api_key" not in keep_masked.json()["updated"]
        assert get_settings().llm_api_key == "sk-secret-value-9999"

        keep_bullets = admin.patch(
            "/api/v1/admin/settings",
            json={"values": {"llm_api_key": "••••••••"}},
            headers=headers(admin),
        )
        assert keep_bullets.status_code == 200
        assert "llm_api_key" not in keep_bullets.json()["updated"]
        assert get_settings().llm_api_key == "sk-secret-value-9999"

        # Empty string clears the secret in DB and effective settings.
        cleared = admin.patch(
            "/api/v1/admin/settings",
            json={"values": {"llm_api_key": ""}},
            headers=headers(admin),
        )
        assert cleared.status_code == 200
        assert "llm_api_key" in cleared.json()["updated"]
        assert get_settings().llm_api_key == ""
        items = {item["key"]: item for item in cleared.json()["items"]}
        assert items["llm_api_key"]["value"] == ""

        # None also clears the secret.
        res2 = admin.patch(
            "/api/v1/admin/settings",
            json={"values": {"llm_api_key": "sk-second-key-8888"}},
            headers=headers(admin),
        )
        assert res2.status_code == 200
        cleared_none = admin.patch(
            "/api/v1/admin/settings",
            json={"values": {"llm_api_key": None}},
            headers=headers(admin),
        )
        assert cleared_none.status_code == 200
        assert get_settings().llm_api_key == ""
    finally:
        with SessionLocal() as db:
            invalidate_cache()
            apply_runtime_overrides(db)


# --------------------------------------------------------------------------- 3. Providers + OAuth/Firebase MFA challenge


def test_providers_google_requires_both_id_and_secret(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "oauth_google_client_id", "client-id-only")
    monkeypatch.setattr(settings, "oauth_google_client_secret", "")
    res = new_client().get("/api/v1/auth/providers")
    assert res.status_code == 200
    assert res.json()["google"] is False

    monkeypatch.setattr(settings, "oauth_google_client_secret", "client-secret")
    res2 = new_client().get("/api/v1/auth/providers")
    assert res2.status_code == 200
    assert res2.json()["google"] is True


def test_firebase_and_google_mfa_challenge_flow(client, monkeypatch):
    import app.api.auth as auth_module
    import app.services.firebase_auth as firebase_auth

    settings = get_settings()
    email = unique_email("oauth-mfa")
    claims = {
        "sub": "fb-mfa-uid",
        "email": email,
        "email_verified": True,
        "name": "MFA OAuth User",
    }
    monkeypatch.setattr(firebase_auth, "verify_firebase_id_token", lambda token: claims)

    # Create passwordless Firebase user and enroll MFA.
    browser = new_client()
    created = browser.post("/api/v1/auth/firebase", json={"id_token": "x" * 30})
    assert created.status_code == 200, created.text
    user_id = created.json()["user"]["id"]

    setup = browser.post("/api/v1/mfa/setup", headers=headers(browser)).json()
    secret = setup["secret"]
    recovery = setup["recovery_codes"]
    now_t = time.time()
    assert (
        browser.post(
            "/api/v1/mfa/enable",
            json={"code": totp_code(secret, for_time=now_t - 30)},
            headers=headers(browser),
        ).status_code
        == 200
    )

    # 1. Firebase sign-in without code returns 200 challenge token and sets NO auth cookies.
    fb_client = new_client()
    challenge_res = fb_client.post("/api/v1/auth/firebase", json={"id_token": "x" * 30})
    assert challenge_res.status_code == 200, challenge_res.text
    body = challenge_res.json()
    assert body["mfa_required"] is True
    assert body["detail"] == "mfa_required"
    assert body["mfa_token"]
    assert not fb_client.cookies.get("pdfchat_access")

    # Wrong code / invalid token rejected.
    bad_code = fb_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_token": body["mfa_token"], "mfa_code": "000000"},
    )
    assert bad_code.status_code == 401
    bad_typ_token = create_token({"typ": "other", "sub": user_id}, expires_seconds=300, settings=settings)
    assert (
        fb_client.post(
            "/api/v1/auth/mfa/challenge",
            json={"mfa_token": bad_typ_token, "mfa_code": totp_code(secret, for_time=now_t)},
        ).status_code
        == 401
    )

    # Completing challenge with valid TOTP sets cookies and signs in.
    ok_challenge = fb_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_token": body["mfa_token"], "mfa_code": totp_code(secret, for_time=now_t)},
    )
    assert ok_challenge.status_code == 200, ok_challenge.text
    assert ok_challenge.json()["user"]["id"] == user_id
    assert fb_client.get("/api/v1/me").status_code == 200

    # 2. Direct Firebase sign-in with mfa_code / recovery_code works too.
    fb_direct = new_client()
    bad_direct = fb_direct.post(
        "/api/v1/auth/firebase",
        json={"id_token": "x" * 30, "mfa_code": "000000"},
    )
    assert bad_direct.status_code == 401
    ok_direct = fb_direct.post(
        "/api/v1/auth/firebase",
        json={"id_token": "x" * 30, "mfa_code": totp_code(secret, for_time=now_t + 30)},
    )
    assert ok_direct.status_code == 200, ok_direct.text
    assert ok_direct.json()["user"]["id"] == user_id
    assert fb_direct.get("/api/v1/me").status_code == 200

    # 3. Google OAuth callback returns 200 challenge when MFA is enabled, completable via /mfa/challenge.
    monkeypatch.setattr(settings, "oauth_google_client_id", "google-client-id")
    monkeypatch.setattr(settings, "oauth_google_client_secret", "google-client-secret")

    class FakeResponse:
        def __init__(self, payload: dict) -> None:
            self._payload = payload
            self.status_code = 200

        def json(self) -> dict:
            return self._payload

    class FakeHttpxClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            pass

        def post(self, url, **kwargs):
            return FakeResponse({"access_token": "google-access-token"})

        def get(self, url, **kwargs):
            return FakeResponse(
                {
                    "email": email,
                    "email_verified": True,
                    "given_name": "MFA",
                    "family_name": "User",
                }
            )

    monkeypatch.setattr(auth_module.httpx, "Client", FakeHttpxClient)
    google_client = new_client()
    init_res = google_client.post("/api/v1/auth/oauth/google", json={"provider": "google"})
    assert init_res.status_code == 200, init_res.text
    from urllib.parse import parse_qs, urlparse

    state = parse_qs(urlparse(init_res.json()["oauth_url"]).query)["state"][0]
    cb_res = google_client.get("/api/v1/auth/callback/google", params={"code": "auth-code", "state": state})
    assert cb_res.status_code == 200, cb_res.text
    cb_body = cb_res.json()
    assert cb_body["mfa_required"] is True
    assert cb_body["detail"] == "mfa_required"
    assert cb_body["mfa_token"]
    assert not google_client.cookies.get("pdfchat_access")

    completed_google = google_client.post(
        "/api/v1/auth/mfa/challenge",
        json={"mfa_token": cb_body["mfa_token"], "recovery_code": recovery[0]},
    )
    assert completed_google.status_code == 200, completed_google.text
    assert completed_google.json()["user"]["id"] == user_id
    assert google_client.get("/api/v1/me").status_code == 200

    # 4. Un-enrolled enforce_mfa_roles still blocks with 403.
    unenrolled_email = unique_email("fb-enforced")
    unenrolled_claims = {
        "sub": "fb-enforced-uid",
        "email": unenrolled_email,
        "email_verified": True,
        "name": "Enforced User",
    }
    monkeypatch.setattr(firebase_auth, "verify_firebase_id_token", lambda token: unenrolled_claims)
    first_in = new_client().post("/api/v1/auth/firebase", json={"id_token": "x" * 30})
    assert first_in.status_code == 200
    with SessionLocal() as db:
        set_setting(db, "enforce_mfa_roles", "user")
        db.commit()
        apply_runtime_overrides(db)
    try:
        blocked = new_client().post("/api/v1/auth/firebase", json={"id_token": "x" * 30})
        assert blocked.status_code == 403
    finally:
        with SessionLocal() as db:
            set_setting(db, "enforce_mfa_roles", "")
            db.commit()
            invalidate_cache()
            apply_runtime_overrides(db)


# --------------------------------------------------------------------------- 4. Document versioning v1..v5, workspace listing, import-url password


def test_document_versioning_past_v3_and_workspace_listing(client):
    owner = new_client()
    register(owner, "ver-owner")
    versions = []
    parent_id = None
    for v in range(1, 6):
        pdf = make_pdf([(f"Version {v}", f"Unique content for document version {v} in 202{v}.")])
        if parent_id is None:
            doc = upload_one(owner, f"doc-v{v}.pdf", pdf)
        else:
            res = owner.post(
                "/api/v1/documents/upload",
                files={"files": (f"doc-v{v}.pdf", pdf, "application/pdf")},
                data={"parent_document_id": parent_id},
                headers=headers(owner),
            )
            assert res.status_code == 201, res.text
            doc = res.json()["items"][0]["document"]
        versions.append(doc)
        parent_id = doc["id"]

    root_id = versions[0]["id"]
    for idx, ver in enumerate(versions, start=1):
        fetched = owner.get(f"/api/v1/documents/{ver['id']}").json()["document"]
        assert fetched["version"] == idx
        if idx == 1:
            assert fetched["parent_document_id"] is None
        else:
            assert fetched["parent_document_id"] == root_id
        assert fetched["is_latest"] is (idx == 5)

    # Workspace-shared listing & events snapshot + invite-by-id accept.
    ws_res = owner.post("/api/v1/workspaces", json={"name": "Shared Docs Team"}, headers=headers(owner))
    assert ws_res.status_code == 201
    ws_id = ws_res.json()["workspace"]["id"]
    latest_doc = versions[-1]
    attach = owner.post(
        f"/api/v1/workspaces/{ws_id}/documents/{latest_doc['id']}",
        headers=headers(owner),
    )
    assert attach.status_code == 200

    member = new_client()
    member_data = register(member, "ws-doc-member")
    invite_res = owner.post(
        f"/api/v1/workspaces/{ws_id}/invites",
        json={"email": member_data["email"], "role": "viewer"},
        headers=headers(owner),
    )
    assert invite_res.status_code == 201
    invite_id = invite_res.json()["invite"]["id"]

    # Wrong user gets 403 on invite-by-id accept.
    outsider = new_client()
    register(outsider, "ws-doc-outsider")
    assert (
        outsider.post(f"/api/v1/workspaces/invites/{invite_id}/accept", headers=headers(outsider)).status_code
        == 403
    )

    # Invitee accepts one-click by invite_id without raw token.
    accepted = member.post(
        f"/api/v1/workspaces/invites/{invite_id}/accept",
        headers=headers(member),
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["workspace"]["id"] == ws_id
    # Re-accepting is 409.
    assert (
        member.post(f"/api/v1/workspaces/invites/{invite_id}/accept", headers=headers(member)).status_code
        == 409
    )

    listed = member.get("/api/v1/documents").json()
    assert any(item["id"] == latest_doc["id"] for item in listed["items"])
    assert outsider.get("/api/v1/documents").json()["total"] == 0

    from app.api.documents import _document_event_payload, _events_snapshot

    assert latest_doc["id"] in _events_snapshot(member_data["user"]["id"])
    assert _document_event_payload(member_data["user"]["id"], latest_doc["id"]) is not None
    assert latest_doc["id"] not in _events_snapshot(outsider.get("/api/v1/me").json()["user"]["id"])

    # Expired invite-by-id returns 410; suspended workspace blocks access and hides docs.
    invite2_res = owner.post(
        f"/api/v1/workspaces/{ws_id}/invites",
        json={"email": unique_email("expired-inv"), "role": "viewer"},
        headers=headers(owner),
    )
    exp_id = invite2_res.json()["invite"]["id"]
    with SessionLocal() as db:
        inv_row = db.get(WorkspaceInvite, exp_id)
        inv_row.expires_at = utcnow() - timedelta(hours=1)
        db.commit()
    exp_user = new_client()
    with SessionLocal() as db:
        exp_email = db.get(WorkspaceInvite, exp_id).email
    exp_user.post(
        "/api/v1/auth/register",
        json={"full_name": "Expired User", "email": exp_email, "password": "StrongPass1"},
    )
    assert exp_user.post(f"/api/v1/workspaces/invites/{exp_id}/accept", headers=headers(exp_user)).status_code == 410

    # Suspending workspace hides shared docs from member listing; unsuspending restores them.
    admin, _ = _create_super_admin()
    assert admin.patch(f"/api/v1/admin/workspaces/{ws_id}", json={"is_suspended": True}, headers=headers(admin)).status_code == 200
    assert member.get("/api/v1/documents").json()["total"] == 0
    assert admin.patch(f"/api/v1/admin/workspaces/{ws_id}", json={"is_suspended": False}, headers=headers(admin)).status_code == 200
    assert member.get("/api/v1/documents").json()["total"] == 1


def test_import_url_password_protected_pdf(client, monkeypatch):
    import app.api.documents as docs_module

    pdf_doc = fitz.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), "Secret imported PDF contents about Project Atlas.")
    encrypted = pdf_doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="secret")
    pdf_doc.close()

    monkeypatch.setattr(docs_module, "pin_public_url", lambda url: (url, {}, {}))

    class FakeStreamResp:
        status_code = 200
        headers = {"content-type": "application/pdf"}

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            pass

        def iter_bytes(self):
            yield encrypted

    class FakeHttpxClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            pass

        def stream(self, method, url, **kwargs):
            return FakeStreamResp()

    monkeypatch.setattr(docs_module.httpx, "Client", FakeHttpxClient)

    user = new_client()
    register(user, "import-pw")
    res = user.post(
        "/api/v1/documents/import-url",
        json={"url": "https://example.com/locked.pdf"},
        headers=headers(user),
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["requires_password"] is True
    assert body["error_code"] == "PASSWORD_REQUIRED"
    doc = body["document"]
    assert doc["requires_password"] is True
    assert doc["status"] == "failed"

    unlocked = user.post(
        f"/api/v1/documents/{doc['id']}/unlock",
        json={"password": "secret"},
        headers=headers(user),
    )
    assert unlocked.status_code == 200, unlocked.text
    assert unlocked.json()["document"]["status"] == "ready"
    assert unlocked.json()["document"]["requires_password"] is False


# --------------------------------------------------------------------------- 5. Admin upload password-protected + batch fault isolation


def test_admin_upload_password_pdf_and_batch_error_isolation(client, monkeypatch):
    admin, _ = _create_super_admin()
    target = new_client()
    target_data = register(target, "admin-target")
    target_id = target_data["user"]["id"]

    pdf_doc = fitz.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), "Admin uploaded locked PDF.")
    locked_bytes = pdf_doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
    pdf_doc.close()

    res_locked = admin.post(
        "/api/v1/admin/documents",
        files=[("files", ("locked-admin.pdf", locked_bytes, "application/pdf"))],
        data={"user_id": target_id},
        headers=headers(admin),
    )
    assert res_locked.status_code == 201, res_locked.text
    item = res_locked.json()["items"][0]
    assert item["error_code"] == "PASSWORD_REQUIRED"
    assert item["document"]["requires_password"] is True
    assert item["document"]["status"] == "failed"

    # Simulate a storage write failure on the first file in a 2-file batch.
    storage = get_storage()
    real_save = storage.save
    calls = {"n": 0}

    def flaky_save(key: str, data: bytes) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("Simulated disk failure")
        return real_save(key, data)

    monkeypatch.setattr(storage, "save", flaky_save)
    good_a = make_pdf([("First", "First batch file content for storage failure simulation.")])
    good_b = make_pdf([("Second", "Second batch file content that must still succeed cleanly.")])
    batch = admin.post(
        "/api/v1/admin/documents",
        files=[
            ("files", ("first.pdf", good_a, "application/pdf")),
            ("files", ("second.pdf", good_b, "application/pdf")),
        ],
        data={"user_id": target_id},
        headers=headers(admin),
    )
    assert batch.status_code == 201, batch.text
    body = batch.json()
    assert body["uploaded"] == 1
    assert body["items"][0]["error"]
    assert body["items"][0]["document"] is None
    assert body["items"][1]["error"] is None
    assert body["items"][1]["document"]["status"] == "ready"


# --------------------------------------------------------------------------- 6. Parsers: XLSX >400 rows, _safe_zip spoofed size, txt/md/csv page estimation


def test_parsers_xlsx_full_rows_safe_zip_spoofed_and_text_pages(monkeypatch):
    # 1. XLSX >400 rows are NOT silently truncated.
    shared_items = "".join(f"<si><t>RowItem{i}</t></si>" for i in range(520))
    rows_xml = "".join(
        f'<row r="{i + 1}"><c r="A{i + 1}" t="s"><v>{i}</v></c></row>'
        for i in range(520)
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            f'<?xml version="1.0"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{shared_items}</sst>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            f'<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rows_xml}</sheetData></worksheet>',
        )
    parsed_xlsx = parsers.parse_file(buf.getvalue(), filename="big.xlsx")
    full_text = "\n".join(b.text for b in parsed_xlsx.pages[0].blocks)
    assert "RowItem518" in full_text and "RowItem519" in full_text
    assert len(parsed_xlsx.pages[0].blocks) == 519  # 1 header + 519 data rows

    # 2. _safe_zip enforces cumulative decompressed bytes on actual read bytes (even when info.file_size is spoofed).
    bomb_buf = io.BytesIO()
    big_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        + ("<w:p><w:r><w:t>" + ("A" * 5000) + "</w:t></w:r></w:p>") * 10
        + "</w:body></w:document>"
    ).encode("utf-8")
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", big_xml)
    raw_zip = bomb_buf.getvalue()
    monkeypatch.setattr(parsers, "MAX_UNCOMPRESSED_BYTES", 8192)

    import copy

    class SpoofedZip(parsers._SafeZipFile):
        def infolist(self):
            spoofed = []
            for info in super().infolist():
                clone = copy.copy(info)
                clone.file_size = 10
                spoofed.append(clone)
            return spoofed

    monkeypatch.setattr(parsers, "_SafeZipFile", SpoofedZip)
    with pytest.raises(PdfParseError, match="too large after decompression"):
        parsers.parse_file(raw_zip, filename="bomb.docx")
    monkeypatch.undo()

    # 3. inspect_file and parse_file agree on page_count for multi-page .txt, .md, .csv without \f.
    long_txt = "\n\n".join(f"Paragraph {i}: " + ("word " * 80) for i in range(25))
    for ext in ("txt", "md"):
        raw = long_txt.encode("utf-8")
        meta = parsers.inspect_file(raw, filename=f"long.{ext}")
        parsed = parsers.parse_file(raw, filename=f"long.{ext}")
        assert meta["page_count"] > 1
        assert meta["page_count"] == parsed.page_count

    csv_rows = ["Name,Department,Notes"] + [
        f"User{i},Engineering,Detailed project summary entry number {i} for quarterly review"
        for i in range(120)
    ]
    raw_csv = "\n".join(csv_rows).encode("utf-8")
    csv_meta = parsers.inspect_file(raw_csv, filename="wide.csv")
    csv_parsed = parsers.parse_file(raw_csv, filename="wide.csv")
    assert csv_meta["page_count"] > 1
    assert csv_meta["page_count"] == csv_parsed.page_count


# --------------------------------------------------------------------------- 7. RAG done payload latency_ms + citations


def test_rag_done_event_includes_latency_and_citations(client):
    user = new_client()
    register(user, "rag-done")
    pdf = make_pdf(
        [("Overview", "Project Horizon has a budget of $12.5 million and 18 engineers on staff.")],
        title="Horizon Brief",
    )
    doc = upload_one(user, "horizon.pdf", pdf)
    conv = user.post(
        "/api/v1/conversations",
        json={"scope_mode": "selected", "document_ids": [doc["id"]]},
        headers=headers(user),
    ).json()["conversation"]

    events = stream_chat(user, conv["id"], "What is the budget of Project Horizon?")
    done = done_event(events)
    assert isinstance(done["latency_ms"], int) and done["latency_ms"] >= 0
    assert isinstance(done["citations"], list) and len(done["citations"]) >= 1
    assert done["citations"][0]["document_id"] == doc["id"]
    assert done["citations"][0]["citation_num"] >= 1

    refusal_events = stream_chat(user, conv["id"], "What is the policy on lunar habitats?")
    refusal_done = done_event(refusal_events)
    assert isinstance(refusal_done["latency_ms"], int) and refusal_done["latency_ms"] >= 0
    assert refusal_done["citations"] == []


# --------------------------------------------------------------------------- 8. Observability lock + 9. Search jump_url + 10. HSTS middleware


def test_observability_prometheus_renders_duration_counts():
    reset_metrics()
    observe_request("GET", "/health", 200, 0.012)
    text = render_prometheus()
    assert 'pdfchat_http_request_duration_seconds_count{method="GET",path="/health"} 1' in text
    assert 'pdfchat_http_request_duration_seconds_sum{method="GET",path="/health"} 0.012000' in text
    reset_metrics()


def test_search_quiz_jump_url_format(client):
    user = new_client()
    register(user, "search-quiz")
    pdf = make_pdf(
        [("Solar", "Project Solarium budget is $55 million and runs 14 turbines across Nevada.")],
        title="Solarium Report",
    )
    doc = upload_one(user, "solarium.pdf", pdf)
    gen = user.post(
        "/api/v1/quiz/generate",
        json={"selected_pdf_ids": [doc["id"]], "question_count": 5, "question_type": "mcq"},
        headers=headers(user),
    )
    assert gen.status_code == 201
    quiz_id = gen.json()["quiz_id"]

    # In-progress quiz jump_url.
    res1 = user.get("/api/v1/search", params={"q": "Solarium", "scope": "quizzes"})
    assert res1.status_code == 200
    assert res1.json()["items"][0]["jump_url"] == f"/quiz?quizId={quiz_id}"

    # Completed quiz jump_url.
    assert user.post(f"/api/v1/quiz/{quiz_id}/submit", json={"answers": {}}, headers=headers(user)).status_code == 200
    res2 = user.get("/api/v1/search", params={"q": "Solarium", "scope": "quizzes"})
    assert res2.status_code == 200
    assert res2.json()["items"][0]["jump_url"] == f"/quiz?quizId={quiz_id}"


def test_hsts_header_sent_only_for_https(monkeypatch):
    from app.main import app

    settings = get_settings()
    monkeypatch.setattr(settings, "cookie_secure", False)
    monkeypatch.setattr(settings, "trust_proxy_headers", False)

    # Plain HTTP does not emit HSTS even with spoofed X-Forwarded-Proto.
    http_client = TestClient(app, base_url="http://testserver")
    res_plain = http_client.get("/health", headers={"X-Forwarded-Proto": "https"})
    assert "strict-transport-security" not in {k.lower() for k in res_plain.headers}

    # Trusted proxy header with X-Forwarded-Proto: https emits HSTS.
    monkeypatch.setattr(settings, "trust_proxy_headers", True)
    res_proxied = http_client.get("/health", headers={"X-Forwarded-Proto": "https"})
    assert res_proxied.headers.get("strict-transport-security") == "max-age=31536000; includeSubDomains"

    # Direct HTTPS scheme emits HSTS.
    monkeypatch.setattr(settings, "trust_proxy_headers", False)
    https_client = TestClient(app, base_url="https://testserver")
    res_https = https_client.get("/health")
    assert res_https.headers.get("strict-transport-security") == "max-age=31536000; includeSubDomains"

    # cookie_secure=True emits HSTS.
    monkeypatch.setattr(settings, "cookie_secure", True)
    res_cookie_sec = http_client.get("/health")
    assert res_cookie_sec.headers.get("strict-transport-security") == "max-age=31536000; includeSubDomains"


def test_s3_storage_error_handling_and_whitespace_trim(monkeypatch):
    import sys
    import types
    from botocore.exceptions import ClientError
    from app.core.storage import S3Storage

    calls: list[tuple[str, dict]] = []
    init_kwargs: dict = {}

    class FakeBody:
        def __init__(self, data: bytes) -> None:
            self._data = data
            self.closed = False

        def read(self) -> bytes:
            return self._data

        def close(self) -> None:
            self.closed = True

    last_body: list[FakeBody] = []

    class FakeClient:
        def __init__(self) -> None:
            self.head_error: Exception | None = None
            self.head_obj_error: Exception | None = None

        def head_bucket(self, **kw):
            calls.append(("head_bucket", kw))
            if self.head_error:
                raise self.head_error

        def create_bucket(self, **kw):
            calls.append(("create_bucket", kw))

        def put_object(self, **kw):
            calls.append(("put_object", kw))

        def get_object(self, **kw):
            calls.append(("get_object", kw))
            body = FakeBody(b"hello")
            last_body.append(body)
            return {"Body": body}

        def head_object(self, **kw):
            calls.append(("head_object", kw))
            if self.head_obj_error:
                raise self.head_obj_error

        def delete_object(self, **kw):
            calls.append(("delete_object", kw))

    fake_client = FakeClient()

    fake_boto3 = types.ModuleType("boto3")

    def fake_factory(service, **kw):
        init_kwargs.update(kw)
        return fake_client

    fake_boto3.client = fake_factory  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)

    settings = get_settings()
    monkeypatch.setattr(settings, "s3_bucket", "  my-bucket \n")
    monkeypatch.setattr(settings, "s3_endpoint_url", " https://s3.us-east-005.backblazeb2.com\n")
    monkeypatch.setattr(settings, "s3_region", " us-east-005 ")
    monkeypatch.setattr(settings, "s3_access_key_id", "\n005abc ")
    monkeypatch.setattr(settings, "s3_secret_access_key", " K005secret\n")

    store = S3Storage()
    assert store.bucket == "my-bucket"
    assert init_kwargs["endpoint_url"] == "https://s3.us-east-005.backblazeb2.com"
    assert init_kwargs["region_name"] == "us-east-005"
    assert init_kwargs["aws_access_key_id"] == "005abc"
    assert init_kwargs["aws_secret_access_key"] == "K005secret"

    # health() and ensure_bucket() must NOT call create_bucket() on auth/signature errors.
    auth_err = ClientError(
        {"Error": {"Code": "SignatureDoesNotMatch", "Message": "bad sig"}, "ResponseMetadata": {"HTTPStatusCode": 403}},
        "HeadBucket",
    )
    fake_client.head_error = auth_err
    ok, msg = store.health()
    assert ok is False and "SignatureDoesNotMatch" in msg
    with pytest.raises(ClientError):
        store.ensure_bucket()
    assert all(name != "create_bucket" for name, _ in calls)

    # ensure_bucket() DOES create on 404 (without AWS LocationConstraint when custom endpoint_url is set).
    fake_client.head_error = ClientError(
        {"Error": {"Code": "404", "Message": "Not Found"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
        "HeadBucket",
    )
    store.ensure_bucket()
    create_calls = [kw for name, kw in calls if name == "create_bucket"]
    assert create_calls == [{"Bucket": "my-bucket"}]

    # exists() returns False on 404 and re-raises 403.
    fake_client.head_obj_error = ClientError(
        {"Error": {"Code": "NoSuchKey", "Message": "missing"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
        "HeadObject",
    )
    assert store.exists("doc.pdf") is False
    fake_client.head_obj_error = auth_err
    with pytest.raises(ClientError):
        store.exists("doc.pdf")

    # save() detects MIME type and read() closes response body.
    store.save("notes.txt", b"hi")
    put_calls = [kw for name, kw in calls if name == "put_object"]
    assert put_calls[-1]["ContentType"] == "text/plain"
    assert store.read("notes.txt") == b"hello"
    assert last_body[-1].closed is True
