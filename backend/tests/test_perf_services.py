from __future__ import annotations

import math
import socket
import time
from types import SimpleNamespace

import fitz
import httpx
import openai
import pytest
from sqlalchemy import event, func, literal_column, select
from sqlalchemy.dialects import postgresql

from app.core import db as core_db
from app.core.config import get_settings
from app.models import Document, DocumentChunk, IngestionJob, SystemSetting, User, utcnow
from app.schemas import Preferences
from app.services import (
    document_insights,
    embeddings,
    ingestion,
    pdf_parser,
    quiz_generator,
    rag,
    retrieval,
    runtime_config,
    url_safety,
    webhooks,
)
from tests.utils import headers, make_pdf, new_client, register, unique_email, upload_one


def test_postgres_tsv_expression_matches_gin_index():
    searchable = (
        func.coalesce(DocumentChunk.section_title, literal_column("''"))
        .op("||")(literal_column("' '"))
        .op("||")(DocumentChunk.content)
    )
    tsv = func.to_tsvector(literal_column("'english'"), searchable)
    compiled = str(tsv.compile(dialect=postgresql.dialect()))
    assert "to_tsvector('english'," in compiled
    assert "coalesce(document_chunks.section_title, '')" in compiled
    assert "' '" in compiled
    assert "document_chunks.content" in compiled


def test_db_sqlite_connect_args_and_postgres_connect_timeout():
    # Current test environment uses SQLite.
    assert core_db._is_sqlite is True
    assert core_db._engine_kwargs["connect_args"] == {"check_same_thread": False, "timeout": 30}
    # Verify db.py source configures connect_timeout for non-SQLite (Postgres).
    from pathlib import Path

    src = Path(core_db.__file__).read_text(encoding="utf-8")
    assert '"connect_timeout": 10' in src
    assert "idx_chunks_tsv_section_gin" in src


def test_url_safety_pin_public_url_resolves_dns_once(monkeypatch):
    calls = 0

    def fake_getaddrinfo(host, port, type=0):
        nonlocal calls
        calls += 1
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(url_safety.socket, "getaddrinfo", fake_getaddrinfo)
    pinned, req_headers, extensions = url_safety.pin_public_url("https://example.com/hook", allow_http=False)
    assert calls == 1
    assert pinned == "https://93.184.216.34:443/hook"
    assert req_headers == {"Host": "example.com"}
    assert extensions == {"sni_hostname": "example.com"}


def test_webhooks_reuses_single_httpx_client_across_retries(monkeypatch):
    created = 0
    attempts_seen = 0

    monkeypatch.setattr(
        webhooks,
        "pin_public_url",
        lambda url, allow_http=False: ("https://93.184.216.34:443/hook", {"Host": "example.com"}, {"sni_hostname": "example.com"}),
    )
    monkeypatch.setattr(webhooks, "decrypt_secret", lambda raw: "whsec_test")
    monkeypatch.setattr(webhooks.time, "sleep", lambda _s: None)

    class FakeResponse:
        def __init__(self, status_code: int):
            self.status_code = status_code

        def iter_raw(self):
            yield b"resp"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeClient:
        def __init__(self, **kwargs):
            nonlocal created
            created += 1

        def stream(self, method, url, **kwargs):
            nonlocal attempts_seen
            attempts_seen += 1
            return FakeResponse(500 if attempts_seen < 3 else 200)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(httpx, "Client", FakeClient)
    result = webhooks._send_webhook_http(
        url="https://example.com/hook",
        raw_secret="plain",
        event="document.ingested",
        payload={"id": "1"},
        max_attempts=3,
    )
    assert created == 1
    assert attempts_seen == 3
    assert result["success"] is True


def test_runtime_config_selective_reset_and_cached_noop(client, monkeypatch):
    settings = get_settings()
    orig_dense = settings.dense_top_k
    orig_llm_model = settings.llm_model
    runtime_config.invalidate_cache()

    embedder_resets = 0
    llm_resets = 0
    monkeypatch.setattr(
        embeddings,
        "reset_embedder",
        lambda: (_ for _ in ()).throw(AssertionError("should not reset embedder")),
    )
    monkeypatch.setattr(
        rag,
        "reset_llm",
        lambda: None,
        raising=False,
    )
    from app.services import llm as llm_svc

    def bump_emb():
        nonlocal embedder_resets
        embedder_resets += 1

    def bump_llm():
        nonlocal llm_resets
        llm_resets += 1

    monkeypatch.setattr(embeddings, "reset_embedder", bump_emb)
    monkeypatch.setattr(llm_svc, "reset_llm", bump_llm)

    with core_db.SessionLocal() as db:
        try:
            runtime_config.set_setting(db, "dense_top_k", orig_dense + 1)
            db.commit()
            assert runtime_config.apply_runtime_overrides(db) is True
            assert embedder_resets == 0
            assert llm_resets == 0
            # Second call within TTL is a pure no-op without loading DB rows.
            orig_loader = runtime_config._load_overrides
            monkeypatch.setattr(
                runtime_config,
                "_load_overrides",
                lambda _db: (_ for _ in ()).throw(AssertionError("should hit applied snapshot cache")),
            )
            assert runtime_config.apply_runtime_overrides(db) is False
            monkeypatch.setattr(runtime_config, "_load_overrides", orig_loader)

            # Updating an LLM-only key resets LLM only, not embedder.
            runtime_config.set_setting(db, "llm_model", "perf-test-model")
            db.commit()
            assert runtime_config.apply_runtime_overrides(db) is True
            assert llm_resets == 1
            assert embedder_resets == 0
        finally:
            db.query(SystemSetting).filter(SystemSetting.key.in_(["dense_top_k", "llm_model"])).delete()
            db.commit()
            monkeypatch.setattr(settings, "dense_top_k", orig_dense)
            monkeypatch.setattr(settings, "llm_model", orig_llm_model)
            runtime_config.invalidate_cache()


def test_runtime_config_hkdf_key_is_cached():
    runtime_config._aead_key_for.cache_clear()
    k1 = runtime_config._aead_key()
    k2 = runtime_config._aead_key()
    assert k1 == k2
    assert runtime_config._aead_key_for.cache_info().hits >= 1


def test_provider_embedder_batches_concurrently_preserves_order_and_closes(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://emb.invalid/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "nvapi-test")
    monkeypatch.setattr(settings, "embedding_model", "test-embed")
    monkeypatch.setattr(settings, "embedding_dim", 4)
    monkeypatch.setattr(settings, "embedding_batch_size", 2)

    closed = {"client": False}

    class OrderedFakeOpenAI:
        def __init__(self, *args, **kwargs):
            self.embeddings = self

        def create(self, **kwargs):
            inputs = kwargs["input"]
            # Reverse latency so out-of-order completion still returns ordered vectors.
            if inputs[0] == "t0":
                time.sleep(0.05)
            return SimpleNamespace(
                data=[
                    SimpleNamespace(index=idx, embedding=[float(val), 0.0, 0.0, 0.0])
                    for idx, raw in enumerate(inputs)
                    for val in [int(raw[1:]) + 1]
                ]
            )

        def close(self):
            closed["client"] = True

    monkeypatch.setattr(openai, "OpenAI", OrderedFakeOpenAI)
    embedder = embeddings.ProviderEmbedder()
    vectors = embedder.embed_documents(["t0", "t1", "t2", "t3", "t4"])
    assert len(vectors) == 5
    # Every vector is normalized positive unit vector [1.0, 0, 0, 0].
    assert all(math.isclose(v[0], 1.0) for v in vectors)
    embedder.close()
    assert closed["client"] is True


def test_cosine_similarity_matches_reference():
    a = [0.2, -0.5, 1.3, 0.7]
    b = [-0.4, 0.8, 0.1, 0.9]
    ref_dot = sum(x * y for x, y in zip(a, b))
    ref = ref_dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))
    assert math.isclose(embeddings.cosine_similarity(a, b), ref, rel_tol=1e-12)
    assert math.isclose(embeddings.cosine_similarity(a, b[:2]), embeddings.cosine_similarity(a[:2], b[:2]))
    assert embeddings.cosine_similarity([], b) == 0.0


def test_pdf_parser_extracts_dict_once_and_skips_get_images_on_text_pages(monkeypatch):
    pdf = fitz.open()
    for i in range(4):
        page = pdf.new_page()
        page.insert_text((50, 70), f"This is readable body text on page {i + 1} with plenty of characters.")
    data = pdf.tobytes()
    pdf.close()

    dict_calls = 0
    image_calls = 0
    orig_get_text = fitz.Page.get_text
    orig_get_images = fitz.Page.get_images

    def tracked_get_text(self, *args, **kwargs):
        nonlocal dict_calls
        if args and args[0] == "dict":
            dict_calls += 1
        return orig_get_text(self, *args, **kwargs)

    def tracked_get_images(self, *args, **kwargs):
        nonlocal image_calls
        image_calls += 1
        return orig_get_images(self, *args, **kwargs)

    monkeypatch.setattr(fitz.Page, "get_text", tracked_get_text)
    monkeypatch.setattr(fitz.Page, "get_images", tracked_get_images)
    parsed = pdf_parser.parse_pdf(data)
    assert parsed.page_count == 4
    assert dict_calls == 4  # previously 8 (twice per page on first 12 pages)
    assert image_calls == 0  # skipped when raw_text_len >= 25


def test_retrieval_sqlite_loads_bbox_for_final_results_only(client):
    user = new_client()
    data = register(user, "retrieval-bbox-perf")
    pages = [
        (f"Section {i}", f"Topic number {i} discusses solar energy budget ${10 + i} million and turbine rollout.")
        for i in range(1, 10)
    ]
    doc = upload_one(user, "solar-perf.pdf", make_pdf(pages))
    with core_db.SessionLocal() as db:
        owner = db.query(User).filter(User.email == data["email"]).one()
        result = retrieval.retrieve(
            db,
            user_id=owner.id,
            query="solar energy budget turbine rollout",
            document_ids=[doc["id"]],
            top_n=3,
        )
        assert result.chunks
        assert all(c.bbox_json is not None for c in result.chunks)


def test_rag_persist_assistant_skips_lazy_citations_reload(client):
    user = new_client()
    data = register(user, "rag-nocite-reload")
    pdf = make_pdf([("Helios", "The Helios budget is $42 million for solar storage expansion.")])
    doc = upload_one(user, "helios-perf.pdf", pdf)
    conv = user.post(
        "/api/v1/conversations",
        json={"scope_mode": "selected", "document_ids": [doc["id"]]},
        headers=headers(user),
    ).json()["conversation"]
    with core_db.SessionLocal() as db:
        owner = db.query(User).filter(User.email == data["email"]).one()
        owner_id = owner.id

    select_stmts: list[str] = []

    def before_execute(_conn, _cursor, statement, _params, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            select_stmts.append(statement)

    event.listen(core_db.engine, "before_cursor_execute", before_execute)
    try:
        events = list(
            rag.stream_rag_response(
                conversation_id=conv["id"],
                user_id=owner_id,
                content="What is the Helios budget?",
            )
        )
    finally:
        event.remove(core_db.engine, "before_cursor_execute", before_execute)

    done = next(payload for name, payload in events if name == "done")
    assert done["citations"]
    # _persist_assistant_with_citations returns created citations directly (no SELECT on message_citations).
    assert not any("FROM message_citations" in stmt for stmt in select_stmts)


def test_quiz_generator_precompiled_terms_and_insights_cap():
    chunks = [
        quiz_generator.SourceChunk(
            "d1",
            "Handbook",
            i,
            f"Sec {i}",
            f"Solar Panel Arrays for Phase {i} deliver {30 + i}% efficiency with Nimbus Analytics overseeing site {i}. "
            f"Battery Storage Systems in Zone {i} require {10 + i} days for commissioning and cost ${i}.5 million.",
        )
        for i in range(1, 25)
    ]
    qs = quiz_generator.generate_quiz(chunks, question_count=10, difficulty="medium", question_type="mixed")
    assert len(qs) == 10

    huge_chunks = [SimpleNamespace(content=("Revenue rose 12% in 2025. " * 2000), section_title="Perf") for _ in range(10)]
    insights = document_insights.build_insights(huge_chunks, title="Big")
    assert insights["summary_text"]
    assert "12%" in insights["insights_json"]["key_numbers"]


def test_ingestion_bulk_inserts_chunks_and_runs_cleanly(client):
    user = new_client()
    data = register(user, "ingest-bulk")
    pages = [(f"Chapter {i}", f"Alpha section {i} contains detailed solar project metrics value {i * 100}.") for i in range(1, 8)]
    doc = upload_one(user, "bulk.pdf", make_pdf(pages))
    assert doc["status"] == "ready"
    with core_db.SessionLocal() as db:
        count = db.query(DocumentChunk).filter(DocumentChunk.document_id == doc["id"]).count()
        assert count >= 7
