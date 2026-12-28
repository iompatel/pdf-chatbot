from __future__ import annotations

import io
import json
import uuid
from typing import Any

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer


def csrf(client: TestClient) -> str:
    return client.cookies.get("pdfchat_csrf") or client.cookies.get("pdfchat_admin_csrf") or ""


def admin_csrf(client: TestClient) -> str:
    return client.cookies.get("pdfchat_admin_csrf") or ""


def headers(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": csrf(client)}


def admin_headers(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": admin_csrf(client)}


def new_client() -> TestClient:
    """An isolated cookie jar against the already-running app (no second lifespan)."""
    return TestClient(app=__import__("app.main", fromlist=["app"]).app)


def unique_email(prefix: str = "user") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}@test.pdfchat.app"


def register(client: TestClient, prefix: str = "user", password: str = "TestPass123") -> dict[str, Any]:
    email = unique_email(prefix)
    response = client.post(
        "/api/v1/auth/register",
        json={"full_name": "Test Person", "email": email, "password": password},
    )
    assert response.status_code == 201, response.text
    data = response.json()
    data["email"] = email
    data["password"] = password
    return data


def login(client: TestClient, email: str, password: str) -> Any:
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def admin_login(
    client: TestClient,
    email: str,
    password: str,
    *,
    mfa_code: str | None = None,
    recovery_code: str | None = None,
) -> Any:
    body: dict[str, Any] = {"email": email, "password": password}
    if mfa_code is not None:
        body["mfa_code"] = mfa_code
    if recovery_code is not None:
        body["recovery_code"] = recovery_code
    return client.post("/api/v1/admin/auth/login", json=body)


def make_pdf(sections: list[tuple[str, str]], *, title: str = "Test Document", author: str = "Tester") -> bytes:
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=LETTER,
        leftMargin=0.9 * inch,
        rightMargin=0.9 * inch,
        topMargin=0.9 * inch,
        bottomMargin=0.9 * inch,
        title=title,
        author=author,
    )
    base = getSampleStyleSheet()
    title_style = ParagraphStyle("T", parent=base["Title"], fontName="Helvetica-Bold", fontSize=20, leading=24, alignment=0)
    h2 = ParagraphStyle("H2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=14, leading=18, spaceBefore=10, spaceAfter=5)
    body = ParagraphStyle("B", parent=base["Normal"], fontName="Helvetica", fontSize=10.5, leading=15.5, spaceAfter=8)
    story: list[Any] = [Paragraph(title, title_style), Spacer(1, 10)]
    for idx, (heading, text) in enumerate(sections):
        story.append(Paragraph(heading, h2))
        for para in text.split("\n"):
            if para.strip():
                story.append(Paragraph(para.strip(), body))
        if idx == len(sections) // 2 and len(sections) > 2:
            story.append(PageBreak())
    doc.build(story)
    return buffer.getvalue()


def upload(
    client: TestClient,
    name: str,
    data: bytes,
    *,
    content_type: str = "application/pdf",
    collection_id: str | None = None,
) -> Any:
    files = [("files", (name, data, content_type))]
    form = {"collection_id": collection_id} if collection_id else {}
    return client.post("/api/v1/documents/upload", files=files, data=form, headers=headers(client))


def upload_many(
    client: TestClient,
    items: list[tuple[str, bytes]],
    *,
    collection_id: str | None = None,
) -> Any:
    files = [("files", (name, data, "application/pdf")) for name, data in items]
    form = {"collection_id": collection_id} if collection_id else {}
    return client.post("/api/v1/documents/upload", files=files, data=form, headers=headers(client))


def upload_one(client: TestClient, name: str, data: bytes, **kwargs: Any) -> dict[str, Any]:
    response = upload(client, name, data, **kwargs)
    assert response.status_code == 201, response.text
    item = response.json()["items"][0]
    assert item["error"] is None, item
    assert item["document"] is not None, item
    return item["document"]


def sse_events(response: Any) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    event: str | None = None
    data_lines: list[str] = []
    for raw in response.iter_lines():
        line = raw.rstrip("\r") if isinstance(raw, str) else raw.decode("utf-8").rstrip("\r")
        if line == "":
            if data_lines:
                events.append((event or "message", json.loads("\n".join(data_lines))))
            event, data_lines = None, []
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if data_lines:
        events.append((event or "message", json.loads("\n".join(data_lines))))
    return events


def stream_chat(client: TestClient, conversation_id: str, content: str | None = None, *, regenerate: bool = False) -> list[tuple[str, dict[str, Any]]]:
    url = f"/api/v1/conversations/{conversation_id}/{'regenerate' if regenerate else 'messages'}"
    payload = None if regenerate else {"content": content}
    with client.stream("POST", url, json=payload, headers=headers(client)) as response:
        assert response.status_code == 200, response.read()
        return sse_events(response)


def chat_text(events: list[tuple[str, dict[str, Any]]]) -> str:
    pieces: list[str] = []
    replaced = None
    for name, data in events:
        if name == "token":
            pieces.append(data["text"])
        elif name == "replace":
            replaced = data["content"]
    return replaced if replaced is not None else "".join(pieces)


def done_event(events: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    for name, data in events:
        if name == "done":
            return data
    raise AssertionError(f"No done event in {[e[0] for e in events]}")
