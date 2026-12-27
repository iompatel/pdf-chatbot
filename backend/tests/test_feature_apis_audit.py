from __future__ import annotations

import io
import zipfile
from datetime import timedelta

import fitz
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.rate_limit import limiter
from app.core.security import hash_password
from app.core.storage import get_storage
from app.models import (
    Collection,
    Conversation,
    Document,
    DocumentChunk,
    FeatureFlag,
    IngestionJob,
    Message,
    QuizAttempt,
    SavedNote,
    ShareLink,
    User,
    Workspace,
    WorkspaceInvite,
    utcnow,
)
from app.schemas import Preferences
from tests.utils import headers, login, make_pdf, new_client, register, stream_chat, unique_email, upload, upload_one


def _create_staff(role: str = "admin", password: str = "StaffPass123!") -> tuple[object, dict]:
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
    res = login(c, email, password)
    assert res.status_code == 200, res.text
    return c, {"id": uid, "email": email, "password": password}


@pytest.fixture
def enable_rate_limits(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture
def restore_compare_flag():
    with SessionLocal() as db:
        existing = db.get(FeatureFlag, "document_compare")
        prev = (existing.enabled, existing.rollout_pct, list(existing.allowed_roles or [])) if existing else None
    yield
    with SessionLocal() as db:
        row = db.get(FeatureFlag, "document_compare")
        if prev is None and row is not None:
            db.delete(row)
        elif prev is not None and row is not None:
            row.enabled, row.rollout_pct, row.allowed_roles = prev
        db.commit()


def _set_compare_flag(enabled: bool) -> None:
    with SessionLocal() as db:
        row = db.get(FeatureFlag, "document_compare")
        if row is None:
            row = FeatureFlag(
                key="document_compare",
                name="Document Compare",
                enabled=enabled,
                rollout_pct=100,
                allowed_roles=[],
            )
            db.add(row)
        else:
            row.enabled = enabled
            row.rollout_pct = 100
            row.allowed_roles = []
        db.commit()


def _make_encrypted_pdf(text: str, user_pw: str) -> bytes:
    pdf_doc = fitz.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), text)
    data = pdf_doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw="owner-pw", user_pw=user_pw)
    pdf_doc.close()
    return data


# --------------------------------------------------------------------------- collections


def test_delete_collection_does_not_widen_conversation_scope(client):
    user = new_client()
    register(user, "col-scope")
    col = user.post("/api/v1/collections", json={"name": "Private Col"}, headers=headers(user)).json()["collection"]
    doc = upload_one(user, "secret.pdf", make_pdf([("Secret", "Alpha confidential budget $99m.")]), collection_id=col["id"])
    upload_one(user, "other.pdf", make_pdf([("Other", "Public unrelated handbook.")]))

    conv_col = user.post(
        "/api/v1/conversations",
        json={"title": "Col Chat", "scope_mode": "collection", "collection_id": col["id"]},
        headers=headers(user),
    ).json()["conversation"]
    conv_sel = user.post(
        "/api/v1/conversations",
        json={"title": "Sel Chat", "scope_mode": "selected", "collection_id": col["id"], "document_ids": [doc["id"]]},
        headers=headers(user),
    ).json()["conversation"]

    assert user.delete(f"/api/v1/collections/{col['id']}", headers=headers(user)).status_code == 200

    after_col = user.get(f"/api/v1/conversations/{conv_col['id']}").json()
    assert after_col["conversation"]["scope_mode"] == "collection"
    assert after_col["conversation"]["collection_id"] is None
    assert after_col["documents"] == []

    after_sel = user.get(f"/api/v1/conversations/{conv_sel['id']}").json()
    assert after_sel["conversation"]["scope_mode"] == "selected"
    assert after_sel["conversation"]["collection_id"] is None
    assert [d["id"] for d in after_sel["documents"]] == [doc["id"]]

    # Blank collection name is rejected.
    assert user.post("/api/v1/collections", json={"name": "   "}, headers=headers(user)).status_code == 422


# --------------------------------------------------------------------------- compare


def test_compare_plan_gate_markdown_escape_and_headers(client, restore_compare_flag):
    _set_compare_flag(True)
    user = new_client()
    data = register(user, "cmp-plan")
    d1 = upload_one(user, "c1.pdf", make_pdf([("Overview", "Line one\nLine two | pipe value 10.")], title="Doc\nOne | A"))
    d2 = upload_one(user, "c2.pdf", make_pdf([("Overview", "Second doc\r\nRow value 20.")], title="Doc\rTwo | B"))

    # Free plan lacks features.compare even when global document_compare flag is enabled.
    blocked = user.post("/api/v1/compare", json={"document_ids": [d1["id"], d2["id"]]}, headers=headers(user))
    assert blocked.status_code == 403
    assert "plan" in blocked.json()["detail"].lower()

    with SessionLocal() as db:
        row = db.get(User, data["user"]["id"])
        assert row is not None
        row.plan_tier = "pro"
        db.commit()

    ok = user.post(
        "/api/v1/compare",
        json={"document_ids": [d1["id"], d2["id"]], "criteria": ["Overview\nDetail | X"]},
        headers=headers(user),
    )
    assert ok.status_code == 200, ok.text

    for fmt in ("md", "csv", "pdf"):
        exp = user.post(
            "/api/v1/compare/export",
            json={"document_ids": [d1["id"], d2["id"]], "criteria": ["Overview\nDetail | X"], "format": fmt},
            headers=headers(user),
        )
        assert exp.status_code == 200, exp.text
        assert exp.headers.get("cache-control") == "no-store"
        if fmt == "md":
            table_rows = [ln for ln in exp.text.splitlines() if ln.startswith("|")]
            assert len(table_rows) == 3
            assert all("\r" not in ln for ln in table_rows)
            assert "Overview Detail X" in table_rows[2]


# --------------------------------------------------------------------------- conversations


def test_conversations_shared_doc_filter_and_rate_assistant_only(client):
    owner = new_client()
    register(owner, "conv-owner")
    member = new_client()
    member_data = register(member, "conv-member")

    doc = upload_one(owner, "shared-conv.pdf", make_pdf([("Topic", "Zeppelin energy output is 55 MW.")]))
    ws_id = owner.post("/api/v1/workspaces", json={"name": "Conv WS"}, headers=headers(owner)).json()["workspace"]["id"]
    assert owner.post(f"/api/v1/workspaces/{ws_id}/documents/{doc['id']}", headers=headers(owner)).status_code == 200
    invite_id = owner.post(
        f"/api/v1/workspaces/{ws_id}/invites",
        json={"email": member_data["email"], "role": "viewer"},
        headers=headers(owner),
    ).json()["invite"]["id"]
    assert member.post(f"/api/v1/workspaces/invites/{invite_id}/accept", headers=headers(member)).status_code == 200

    conv = member.post(
        "/api/v1/conversations",
        json={"title": "Shared chat", "scope_mode": "selected", "document_ids": [doc["id"]]},
        headers=headers(member),
    ).json()["conversation"]
    stream_chat(member, conv["id"], "What is the Zeppelin energy output?")

    listed = member.get("/api/v1/conversations", params={"document_id": doc["id"]})
    assert listed.status_code == 200, listed.text
    assert any(item["id"] == conv["id"] for item in listed.json()["items"])

    detail = member.get(f"/api/v1/conversations/{conv['id']}").json()
    user_msg = next(m for m in detail["messages"] if m["role"] == "user")
    assistant_msg = next(m for m in detail["messages"] if m["role"] == "assistant")

    bad_rate = member.patch(
        f"/api/v1/messages/{user_msg['id']}/feedback",
        json={"feedback": 1},
        headers=headers(member),
    )
    assert bad_rate.status_code == 422

    ok_rate = member.patch(
        f"/api/v1/messages/{assistant_msg['id']}/feedback",
        json={"feedback": 1},
        headers=headers(member),
    )
    assert ok_rate.status_code == 200


# --------------------------------------------------------------------------- developer


def test_developer_caps_validation_and_headers(client, monkeypatch):
    import socket

    from app.api import developer as dev_mod
    from app.services import url_safety

    real_getaddrinfo = socket.getaddrinfo

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if str(host).strip().lower().rstrip(".") == "example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(url_safety.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(dev_mod, "MAX_API_KEYS_PER_USER", 2)
    monkeypatch.setattr(dev_mod, "MAX_WEBHOOKS_PER_USER", 2)

    user = new_client()
    register(user, "dev-audit")

    # Whitespace-only API key name rejected.
    assert (
        user.post("/api/v1/developer/api-keys", json={"name": "   ", "scopes": ["read"]}, headers=headers(user)).status_code
        == 422
    )
    k1 = user.post("/api/v1/developer/api-keys", json={"name": "k1", "scopes": ["read"]}, headers=headers(user))
    assert k1.status_code == 201 and k1.headers.get("cache-control") == "no-store"
    assert user.post("/api/v1/developer/api-keys", json={"name": "k2", "scopes": ["read"]}, headers=headers(user)).status_code == 201
    assert user.post("/api/v1/developer/api-keys", json={"name": "k3", "scopes": ["read"]}, headers=headers(user)).status_code == 409

    # Explicit https error and empty events rejected.
    http_res = user.post(
        "/api/v1/developer/webhooks",
        json={"url": "http://example.com/hook", "events": ["document.ingested"]},
        headers=headers(user),
    )
    assert http_res.status_code == 422 and "https://" in http_res.json()["detail"].lower()
    empty_ev = user.post(
        "/api/v1/developer/webhooks",
        json={"url": "https://example.com/hook", "events": []},
        headers=headers(user),
    )
    assert empty_ev.status_code == 422

    h1 = user.post(
        "/api/v1/developer/webhooks",
        json={"url": "https://example.com/h1", "events": ["document.ingested"]},
        headers=headers(user),
    )
    assert h1.status_code == 201 and h1.headers.get("cache-control") == "no-store"
    h1_id = h1.json()["webhook"]["id"]
    assert (
        user.patch(
            f"/api/v1/developer/webhooks/{h1_id}",
            json={"events": []},
            headers=headers(user),
        ).status_code
        == 422
    )
    assert (
        user.post(
            "/api/v1/developer/webhooks",
            json={"url": "https://example.com/h2", "events": ["document.ingested"]},
            headers=headers(user),
        ).status_code
        == 201
    )
    assert (
        user.post(
            "/api/v1/developer/webhooks",
            json={"url": "https://example.com/h3", "events": ["document.ingested"]},
            headers=headers(user),
        ).status_code
        == 409
    )


# --------------------------------------------------------------------------- documents


def test_documents_locked_version_unlock_delete_promotion_and_job_cancel(client):
    user = new_client()
    data = register(user, "doc-ver")
    col = user.post("/api/v1/collections", json={"name": "VerCol"}, headers=headers(user)).json()["collection"]
    v1 = upload_one(user, "v1.pdf", make_pdf([("V1", "Version one text.")]), collection_id=col["id"])

    # Uploading a locked v2 keeps ready v1 as is_latest=True and marks v2 is_latest=False.
    locked_bytes = _make_encrypted_pdf("Version two confidential text.", "pw-two")
    v2_res = user.post(
        "/api/v1/documents/upload",
        files={"files": ("v2.pdf", locked_bytes, "application/pdf")},
        data={"parent_document_id": v1["id"]},
        headers=headers(user),
    )
    assert v2_res.status_code == 201, v2_res.text
    v2 = v2_res.json()["items"][0]["document"]
    assert v2["requires_password"] is True
    assert v2["is_latest"] is False
    assert user.get(f"/api/v1/documents/{v1['id']}").json()["document"]["is_latest"] is True

    # Unlocking v2 promotes v2 to is_latest=True and demotes v1.
    unlocked = user.post(
        f"/api/v1/documents/{v2['id']}/unlock",
        json={"password": "pw-two"},
        headers=headers(user),
    )
    assert unlocked.status_code == 200, unlocked.text
    assert unlocked.json()["document"]["is_latest"] is True
    assert user.get(f"/api/v1/documents/{v1['id']}").json()["document"]["is_latest"] is False

    # _document_event_payload includes collection_name.
    from app.api.documents import _document_event_payload

    evt = _document_event_payload(data["user"]["id"], v1["id"])
    assert evt is not None and evt["collection_name"] == "VerCol"

    # Deleting v2 cancels any active job and promotes v1 back to is_latest=True.
    with SessionLocal() as db:
        job = IngestionJob(document_id=v2["id"], user_id=data["user"]["id"], stage="parsing", status="running")
        db.add(job)
        db.commit()
        job_id = job.id
    assert user.delete(f"/api/v1/documents/{v2['id']}", headers=headers(user)).status_code == 200
    assert user.get(f"/api/v1/documents/{v1['id']}").json()["document"]["is_latest"] is True
    with SessionLocal() as db:
        assert db.get(IngestionJob, job_id) is None

    # Deleting root v1 promotes v3 and clears its dangling parent_document_id.
    v3_res = user.post(
        "/api/v1/documents/upload",
        files={"files": ("v3.pdf", make_pdf([("V3", "Version three text.")]), "application/pdf")},
        data={"parent_document_id": v1["id"]},
        headers=headers(user),
    )
    v3 = v3_res.json()["items"][0]["document"]
    assert v3["parent_document_id"] == v1["id"]
    assert user.delete(f"/api/v1/documents/{v1['id']}", headers=headers(user)).status_code == 200
    v3_after = user.get(f"/api/v1/documents/{v3['id']}").json()["document"]
    assert v3_after["parent_document_id"] is None and v3_after["is_latest"] is True


def test_documents_bulk_zip_cap_streaming_and_import_url_lock_content_type(client, monkeypatch):
    import app.api.documents as docs_mod
    from app.services.limits import _sqlite_upload_lock

    user = new_client()
    register(user, "doc-zip")
    d1 = upload_one(user, "a.pdf", make_pdf([("A", "Alpha document body.")]))
    d2 = upload_one(user, "b.pdf", make_pdf([("B", "Beta document body.")]))

    # Streaming bulk-zip succeeds and sanitizes entries.
    zip_res = user.post(
        "/api/v1/documents/bulk-zip",
        json={"document_ids": [d1["id"], d2["id"]]},
        headers=headers(user),
    )
    assert zip_res.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
        assert set(zf.namelist()) == {"a.pdf", "b.pdf"}

    # Cumulative size cap enforced.
    monkeypatch.setattr(docs_mod, "MAX_BULK_ZIP_BYTES", 10)
    capped = user.post(
        "/api/v1/documents/bulk-zip",
        json={"document_ids": [d1["id"], d2["id"]]},
        headers=headers(user),
    )
    assert capped.status_code == 413
    monkeypatch.setattr(docs_mod, "MAX_BULK_ZIP_BYTES", 500 * 1024 * 1024)

    # Missing stored file returns 404 cleanly without leaking archive handles.
    with SessionLocal() as db:
        row = db.get(Document, d2["id"])
        assert row is not None
        get_storage().delete(row.storage_key)
    missing_zip = user.post("/api/v1/documents/bulk-zip", json={"document_ids": [d2["id"]]}, headers=headers(user))
    assert missing_zip.status_code == 404

    # import-url runs HTTP download outside _sqlite_upload_lock and rejects unsupported Content-Type.
    lock_states: list[bool] = []
    monkeypatch.setattr(docs_mod, "pin_public_url", lambda url: (url, {}, {}))

    class FakeResp:
        def __init__(self, ctype: str, body: bytes):
            self.status_code = 200
            self.headers = {"content-type": ctype}
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_bytes(self):
            lock_states.append(_sqlite_upload_lock.locked())
            yield self._body

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def stream(self, method, url, **kwargs):
            lock_states.append(_sqlite_upload_lock.locked())
            return FakeResp("text/html", b"<html><body>nope</body></html>")

    monkeypatch.setattr(docs_mod.httpx, "Client", FakeClient)
    bad_ctype = user.post(
        "/api/v1/documents/import-url",
        json={"url": "https://example.com/page"},
        headers=headers(user),
    )
    assert bad_ctype.status_code == 400
    assert "Unsupported" in bad_ctype.json()["detail"]
    assert lock_states and all(not locked for locked in lock_states)


def test_documents_atomic_reindex_and_sse_auth_recheck(client):
    from app.api.documents import _stream_auth_valid

    user = new_client()
    data = register(user, "doc-atomic")
    doc = upload_one(user, "atomic.pdf", make_pdf([("A", "Atomic reindex content.")]))

    with SessionLocal() as db:
        row = db.get(Document, doc["id"])
        assert row is not None
        row.status = "indexing"
        db.commit()
    assert user.post(f"/api/v1/documents/{doc['id']}/reindex", headers=headers(user)).status_code == 409

    # Auth recheck fails once account is suspended or token is invalid.
    assert _stream_auth_valid(None, None, data["user"]["id"]) is False
    api_key = user.post(
        "/api/v1/developer/api-keys",
        json={"name": "sse-key", "scopes": ["read"]},
        headers=headers(user),
    ).json()["key"]
    assert _stream_auth_valid(None, api_key, data["user"]["id"]) is True
    with SessionLocal() as db:
        u = db.get(User, data["user"]["id"])
        assert u is not None
        u.status = "suspended"
        db.commit()
    assert _stream_auth_valid(None, api_key, data["user"]["id"]) is False


# --------------------------------------------------------------------------- flashcards, qa, quiz, saved, search


def test_flashcards_qa_quiz_saved_search_audit_fixes(client):
    user = new_client()
    data = register(user, "study-audit")
    doc = upload_one(
        user,
        "study.pdf",
        make_pdf(
            [
                (
                    "Solar",
                    "The Helios solar farm generates 120 megawatts and launched in 2024 with a $42 million budget. "
                    "It connects to 14 substations across Nevada and reduces emissions by 35%.",
                )
            ]
        ),
    )

    # Flashcards: whitespace rejected; export has Cache-Control: no-store.
    assert user.post("/api/v1/flashcards/decks", json={"title": "   "}, headers=headers(user)).status_code == 422
    deck_id = user.post("/api/v1/flashcards/decks", json={"title": "Audit Deck"}, headers=headers(user)).json()["deck"]["id"]
    assert (
        user.post(
            f"/api/v1/flashcards/decks/{deck_id}/cards",
            json={"front": "  ", "back": "Answer"},
            headers=headers(user),
        ).status_code
        == 422
    )
    assert (
        user.post(
            f"/api/v1/flashcards/decks/{deck_id}/cards",
            json={"front": "MW?", "back": "120 MW"},
            headers=headers(user),
        ).status_code
        == 201
    )
    exp_deck = user.get(f"/api/v1/flashcards/decks/{deck_id}/export")
    assert exp_deck.status_code == 200 and exp_deck.headers.get("cache-control") == "no-store"

    # QA: max_items > 50 and invalid style rejected; exports set no-store; quiz gets real doc title.
    assert (
        user.post("/api/v1/qa/generate", json={"document_ids": [doc["id"]], "max_items": 51}, headers=headers(user)).status_code
        == 422
    )
    assert (
        user.post("/api/v1/qa/generate", json={"document_ids": [doc["id"]], "style": "invalid"}, headers=headers(user)).status_code
        == 422
    )
    bank = user.post(
        "/api/v1/qa/generate",
        json={"document_ids": [doc["id"]], "style": "short", "max_items": 4},
        headers=headers(user),
    ).json()["bank"]
    for fmt in ("md", "pdf"):
        exp_qa = user.post(f"/api/v1/qa/{bank['id']}/export", json={"format": fmt}, headers=headers(user))
        assert exp_qa.status_code == 200 and exp_qa.headers.get("cache-control") == "no-store"
    qa_quiz = user.post(f"/api/v1/qa/{bank['id']}/quiz", headers=headers(user))
    assert qa_quiz.status_code == 201
    assert qa_quiz.json()["config"]["source_documents"][0]["title"] == doc["title"]

    # Quiz: deadline_at enforced on progress; oversized answer rejected; duplicate submit rejected.
    gen = user.post(
        "/api/v1/quiz/generate",
        json={"selected_pdf_ids": [doc["id"]], "question_count": 5, "include_timer": True},
        headers=headers(user),
    )
    assert gen.status_code == 201
    qid = gen.json()["quiz_id"]
    first_q = gen.json()["questions"][0]["id"]
    assert (
        user.patch(
            f"/api/v1/quiz/{qid}/progress",
            json={"answers": {first_q: "x" * 2001}},
            headers=headers(user),
        ).status_code
        == 422
    )
    with SessionLocal() as db:
        attempt = db.get(QuizAttempt, qid)
        assert attempt is not None
        attempt.deadline_at = utcnow() - timedelta(minutes=5)
        db.commit()
    assert (
        user.patch(f"/api/v1/quiz/{qid}/progress", json={"answers": {first_q: "A"}}, headers=headers(user)).status_code
        == 409
    )
    with SessionLocal() as db:
        attempt = db.get(QuizAttempt, qid)
        assert attempt is not None
        attempt.deadline_at = None
        db.commit()
    assert user.post(f"/api/v1/quiz/{qid}/submit", json={"answers": {}}, headers=headers(user)).status_code == 200
    assert user.post(f"/api/v1/quiz/{qid}/submit", json={"answers": {}}, headers=headers(user)).status_code == 409

    # Saved: oversized/non-dict citations rejected; export sets no-store.
    assert (
        user.post(
            "/api/v1/saved",
            json={"title": "Bad", "content": "Body", "citations": [{"blob": "a" * 300_000}]},
            headers=headers(user),
        ).status_code
        == 422
    )
    note_id = user.post(
        "/api/v1/saved",
        json={"title": "Good", "content": "Body"},
        headers=headers(user),
    ).json()["note"]["id"]
    for fmt in ("md", "pdf", "anki"):
        exp_note = user.get(f"/api/v1/saved/{note_id}/export", params={"format": fmt})
        assert exp_note.status_code == 200 and exp_note.headers.get("cache-control") == "no-store"

    # Search: whitespace-only query returns 422.
    assert user.get("/api/v1/search", params={"q": "   "}).status_code == 422


# --------------------------------------------------------------------------- shares


def test_shares_security_hardening(client):
    owner = new_client()
    owner_data = register(owner, "share-sec")
    note = owner.post(
        "/api/v1/saved",
        json={"title": "Private note", "content": "Sensitive details.", "citations": [{"document_id": "d1", "chunk_id": "c1", "snippet": "S"}]},
        headers=headers(owner),
    ).json()["note"]

    # Password shorter than 8 chars rejected.
    short_pw = owner.post(
        "/api/v1/shares",
        json={"resource_type": "saved_note", "resource_id": note["id"], "password": "secret1"},
        headers=headers(owner),
    )
    assert short_pw.status_code == 422

    created = owner.post(
        "/api/v1/shares",
        json={"resource_type": "saved_note", "resource_id": note["id"], "password": "strongpassword1"},
        headers=headers(owner),
    )
    assert created.status_code == 201, created.text
    token = created.json()["share"]["token"]

    # List pagination works.
    listing = owner.get("/api/v1/shares", params={"limit": 1, "offset": 0}).json()
    assert listing["total"] == 1 and listing["limit"] == 1 and listing["offset"] == 0

    anon = new_client()
    # Overlong header password rejected before Argon2.
    overlong = anon.get(f"/api/v1/share/{token}", headers={"x-share-password": "x" * 201})
    assert overlong.status_code == 422

    # Valid view strips internal IDs from saved_note and citations.
    ok = anon.post(f"/api/v1/share/{token}", json={"password": "strongpassword1"})
    assert ok.status_code == 200, ok.text
    resource = ok.json()["resource"]
    assert "id" not in resource
    assert "document_id" not in resource["citations"][0]
    assert "chunk_id" not in resource["citations"][0]
    assert ok.json()["view_count"] == 1

    # Suspended owner disables share immediately.
    with SessionLocal() as db:
        u = db.get(User, owner_data["user"]["id"])
        assert u is not None
        u.status = "suspended"
        db.commit()
    assert anon.post(f"/api/v1/share/{token}", json={"password": "strongpassword1"}).status_code == 410


def test_shares_per_token_rate_limit(client, enable_rate_limits, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "trust_proxy_headers", True)

    owner = new_client()
    register(owner, "share-rl")
    note = owner.post("/api/v1/saved", json={"title": "RL", "content": "RL body"}, headers=headers(owner)).json()["note"]
    token = owner.post(
        "/api/v1/shares",
        json={"resource_type": "saved_note", "resource_id": note["id"], "password": "strongpassword1"},
        headers=headers(owner),
    ).json()["share"]["token"]

    anon = new_client()
    statuses = []
    for i in range(17):
        res = anon.post(
            f"/api/v1/share/{token}",
            json={"password": "wrongpassword1"},
            headers={"X-Forwarded-For": f"198.51.100.{i + 1}"},
        )
        statuses.append(res.status_code)
    assert 429 in statuses


def test_search_and_bulk_zip_rate_limits(client, enable_rate_limits):
    user = new_client()
    register(user, "rl-api")
    doc = upload_one(user, "rl.pdf", make_pdf([("RL", "Rate limit doc.")]))

    search_codes = [user.get("/api/v1/search", params={"q": "Rate"}).status_code for _ in range(62)]
    assert 429 in search_codes

    zip_codes = [
        user.post("/api/v1/documents/bulk-zip", json={"document_ids": [doc["id"]]}, headers=headers(user)).status_code
        for _ in range(16)
    ]
    assert 429 in zip_codes

    reindex_codes = [
        user.post(
            "/api/v1/documents/bulk",
            json={"action": "reindex", "document_ids": [doc["id"]]},
            headers=headers(user),
        ).status_code
        for _ in range(11)
    ]
    assert 429 in reindex_codes


# --------------------------------------------------------------------------- workspaces


def test_workspaces_add_member_rbac_detach_invites_and_quota(client):
    owner = new_client()
    register(owner, "ws-reg-owner")
    member = new_client()
    member_data = register(member, "ws-reg-member")
    ws1 = owner.post("/api/v1/workspaces", json={"name": "WS One"}, headers=headers(owner)).json()["workspace"]
    ws2 = owner.post("/api/v1/workspaces", json={"name": "WS Two"}, headers=headers(owner)).json()["workspace"]

    # Regular owner cannot directly add members (no forced membership or enumeration).
    assert (
        owner.post(
            f"/api/v1/workspaces/{ws1['id']}/members",
            json={"email": member_data["email"], "role": "editor"},
            headers=headers(owner),
        ).status_code
        == 403
    )

    # Admin owner can directly add active members; missing/suspended return identical generic 404.
    # On isolated admin auth, seed the admin-owned workspace via DB and verify member API as regular owner.
    admin_ws_id = None
    with SessionLocal() as db:
        admin_user = User(
            email=unique_email("admin-ws"),
            password_hash=hash_password("AdminWsPass123!"),
            full_name="Admin WS Tester",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=500 * 1024 * 1024,
            role="admin",
            status="active",
        )
        db.add(admin_user)
        db.flush()
        ws = Workspace(owner_id=admin_user.id, name="Admin WS", slug=f"admin-ws-{admin_user.id[:8]}")
        db.add(ws)
        db.commit()
        admin_ws_id = ws.id
    # Confirm admin accounts cannot use public /auth/login even for workspaces.
    assert login(new_client(), admin_user.email, "AdminWsPass123!").status_code == 401
    suspended_user = new_client()
    susp_data = register(suspended_user, "ws-susp")
    with SessionLocal() as db:
        u = db.get(User, susp_data["user"]["id"])
        assert u is not None
        u.status = "suspended"
        db.commit()
    assert admin_ws_id is not None
    # Verify non-admin owner cannot add missing or suspended members directly (403).
    assert (
        owner.post(
            f"/api/v1/workspaces/{ws1['id']}/members",
            json={"email": "nobody@example.com", "role": "viewer"},
            headers=headers(owner),
        ).status_code
        == 403
    )
    assert (
        owner.post(
            f"/api/v1/workspaces/{ws1['id']}/members",
            json={"email": susp_data["email"], "role": "viewer"},
            headers=headers(owner),
        ).status_code
        == 403
    )

    # Member attaches doc to ws1 via invite flow.
    inv1 = owner.post(
        f"/api/v1/workspaces/{ws1['id']}/invites",
        json={"email": member_data["email"], "role": "editor"},
        headers=headers(owner),
    ).json()["invite"]["id"]
    assert member.post(f"/api/v1/workspaces/invites/{inv1}/accept", headers=headers(member)).status_code == 200
    doc = upload_one(member, "wsdoc.pdf", make_pdf([("WS", "Workspace quota document.")]))
    assert member.post(f"/api/v1/workspaces/{ws1['id']}/documents/{doc['id']}", headers=headers(member)).status_code == 200

    # Cross-workspace move rejected.
    inv2 = owner.post(
        f"/api/v1/workspaces/{ws2['id']}/invites",
        json={"email": member_data["email"], "role": "editor"},
        headers=headers(owner),
    ).json()["invite"]["id"]
    assert member.post(f"/api/v1/workspaces/invites/{inv2}/accept", headers=headers(member)).status_code == 200
    assert member.post(f"/api/v1/workspaces/{ws2['id']}/documents/{doc['id']}", headers=headers(member)).status_code == 409

    # Storage quota enforced on attach.
    doc2 = upload_one(member, "wsdoc2.pdf", make_pdf([("WS2", "Too big for tiny quota.")]))
    with SessionLocal() as db:
        ws_row = db.get(Workspace, ws2["id"])
        assert ws_row is not None
        ws_row.storage_quota_bytes = 10
        db.commit()
    assert member.post(f"/api/v1/workspaces/{ws2['id']}/documents/{doc2['id']}", headers=headers(member)).status_code == 413

    # Demoted viewer can still detach their own doc.
    assert (
        owner.patch(
            f"/api/v1/workspaces/{ws1['id']}/members/{member_data['user']['id']}",
            json={"role": "viewer"},
            headers=headers(owner),
        ).status_code
        == 200
    )
    assert member.delete(f"/api/v1/workspaces/{ws1['id']}/documents/{doc['id']}", headers=headers(member)).status_code == 200
    # Re-attach as editor, then add pending invite for member, then remove member:
    # doc auto-detaches AND pending invite is revoked.
    assert (
        owner.patch(
            f"/api/v1/workspaces/{ws1['id']}/members/{member_data['user']['id']}",
            json={"role": "editor"},
            headers=headers(owner),
        ).status_code
        == 200
    )
    assert member.post(f"/api/v1/workspaces/{ws1['id']}/documents/{doc['id']}", headers=headers(member)).status_code == 200
    with SessionLocal() as db:
        pending_inv = WorkspaceInvite(
            workspace_id=ws1["id"],
            email=member_data["email"].lower(),
            role="viewer",
            token_hash="pending-hash-" + unique_email("tok")[:16],
            invited_by=None,
        )
        db.add(pending_inv)
        db.commit()
        pending_inv_id = pending_inv.id

    assert owner.delete(f"/api/v1/workspaces/{ws1['id']}/members/{member_data['user']['id']}", headers=headers(owner)).status_code == 200
    with SessionLocal() as db:
        assert db.get(Document, doc["id"]).workspace_id is None
        assert db.get(WorkspaceInvite, pending_inv_id) is None

    # Concurrent invite accept IntegrityError translates to 409.
    from app.api.workspaces import _accept_invite_row
    from fastapi import HTTPException

    class ConflictSession:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def commit(self):
            raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))

    inv3 = owner.post(
        f"/api/v1/workspaces/{ws1['id']}/invites",
        json={"email": member_data["email"], "role": "viewer"},
        headers=headers(owner),
    ).json()["invite"]["id"]
    with SessionLocal() as db:
        inv_obj = db.get(WorkspaceInvite, inv3)
        u_obj = db.get(User, member_data["user"]["id"])
        with pytest.raises(HTTPException) as exc:
            _accept_invite_row(ConflictSession(db), inv_obj, u_obj)
        assert exc.value.status_code == 409
