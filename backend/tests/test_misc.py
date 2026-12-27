from __future__ import annotations

from tests.utils import done_event, headers, make_pdf, register, stream_chat, upload_one

NOTES_PDF = make_pdf(
    [
        ("Roadmap", "The platform team will ship the audit log feature in April 2027 and the mobile app in June 2027."),
        ("Staffing", "The platform team has 9 engineers and plans to add 4 more in the second quarter."),
    ],
    title="Platform Roadmap",
)
SECOND_PDF = make_pdf(
    [("Overview", "Cedar Bank provides small business loans with fixed interest rates starting at 6.5% APR.")],
    title="Cedar Bank Overview",
)


def test_dashboard_summary_and_health(client):
    register(client)
    doc_a = upload_one(client, "Platform Roadmap.pdf", NOTES_PDF)
    doc_b = upload_one(client, "Cedar Bank Overview.pdf", SECOND_PDF)
    col = client.post("/api/v1/collections", json={"name": "Planning", "color": "#FF9500"}, headers=headers(client)).json()["collection"]
    client.patch(f"/api/v1/documents/{doc_b['id']}", json={"collection_id": col["id"]}, headers=headers(client))
    conv = client.post(
        "/api/v1/conversations",
        json={"scope_mode": "selected", "document_ids": [doc_a["id"]]},
        headers=headers(client),
    ).json()["conversation"]
    events = stream_chat(client, conv["id"], "When will the mobile app ship?")
    msg_id = done_event(events)["message_id"]
    client.post("/api/v1/saved", json={"message_id": msg_id}, headers=headers(client))

    summary = client.get("/api/v1/dashboard/summary").json()
    kpis = summary["kpis"]
    assert kpis["documents_total"] == 2
    assert kpis["documents_ready"] == 2
    assert kpis["documents_processing"] == 0
    assert kpis["documents_failed"] == 0
    assert kpis["pages_indexed"] >= 2
    assert kpis["chunks_total"] >= 2
    assert kpis["conversations_total"] == 1
    assert kpis["saved_total"] == 1
    assert kpis["storage_used_bytes"] == doc_a["size_bytes"] + doc_b["size_bytes"]
    assert kpis["storage_quota_bytes"] > kpis["storage_used_bytes"]

    assert len(summary["recent_documents"]) == 2
    assert summary["recent_documents"][0]["id"] in {doc_a["id"], doc_b["id"]}
    assert summary["processing_documents"] == []
    assert len(summary["recent_conversations"]) == 1
    assert summary["recent_conversations"][0]["id"] == conv["id"]
    assert summary["recent_conversations"][0]["doc_count"] == 1
    assert summary["recent_conversations"][0]["documents"][0]["id"] == doc_a["id"]
    assert len(summary["collections"]) == 1 and summary["collections"][0]["document_count"] == 1
    assert summary["collections"][0]["name"] == "Planning"
    assert summary["onboarding"] == {
        "has_documents": True,
        "has_ready_documents": True,
        "has_collections": True,
        "has_conversations": True,
    }

    health = client.get("/api/v1/health").json()
    assert health["status"] == "ok"
    assert health["ai_mode"] == "local" and health["embedding_mode"] == "local"
    assert health["database"] == "sqlite" and health["storage"] == "ok"
    assert "demo_enabled" not in health
    assert client.get("/").json()["api"] == "/api/v1"


def test_export_account_and_delete_all_chats(client):
    register(client)
    doc = upload_one(client, "Platform Roadmap.pdf", NOTES_PDF)
    col = client.post("/api/v1/collections", json={"name": "Work"}, headers=headers(client)).json()["collection"]
    client.patch(f"/api/v1/documents/{doc['id']}", json={"collection_id": col["id"]}, headers=headers(client))
    conv_a = client.post("/api/v1/conversations", json={"scope_mode": "selected", "document_ids": [doc["id"]]}, headers=headers(client)).json()["conversation"]
    conv_b = client.post("/api/v1/conversations", json={"scope_mode": "all"}, headers=headers(client)).json()["conversation"]
    events = stream_chat(client, conv_a["id"], "When will the audit log ship?")
    done = done_event(events)
    note = client.post("/api/v1/saved", json={"message_id": done["message_id"], "tags": ["roadmap"]}, headers=headers(client)).json()["note"]

    export = client.get("/api/v1/me/export")
    assert export.status_code == 200
    assert "attachment" in export.headers["content-disposition"]
    payload = export.json()
    assert payload["user"]["email"]
    assert len(payload["documents"]) == 1
    assert len(payload["collections"]) == 1
    assert len(payload["conversations"]) == 2
    exported_conv = next(c for c in payload["conversations"] if c["id"] == conv_a["id"])
    assert len(exported_conv["messages"]) == 2
    assert exported_conv["messages"][1]["citations"]
    assert len(payload["saved_answers"]) == 1 and payload["saved_answers"][0]["citations"]

    cleared = client.delete("/api/v1/me/chats", headers=headers(client))
    assert cleared.status_code == 200 and cleared.json()["deleted"] == 2
    assert client.get("/api/v1/conversations").json()["total"] == 0
    assert client.get(f"/api/v1/conversations/{conv_a['id']}").status_code == 404
    saved_after = client.get("/api/v1/saved").json()
    assert saved_after["total"] == 1
    assert saved_after["items"][0]["id"] == note["id"]
    assert saved_after["items"][0]["message_id"] is None
    assert saved_after["items"][0]["citations"], "bookmarked answers keep their citations after chats are cleared"
    # Documents and collections are untouched by clearing chats.
    assert client.get("/api/v1/documents").json()["total"] == 1
    assert client.get("/api/v1/collections").json()["items"][0]["document_count"] == 1
    _ = conv_b


def test_document_events_stream_connects(client):
    register(client)
    with client.stream("GET", "/api/v1/documents/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        saw_ready = False
        for raw in response.iter_lines():
            if raw.startswith("event:") and raw.split(":", 1)[1].strip() == "ready":
                saw_ready = True
                break
        assert saw_ready
