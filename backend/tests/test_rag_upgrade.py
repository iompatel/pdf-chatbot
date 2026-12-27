from __future__ import annotations

import sys
from types import SimpleNamespace

import httpx
import openai
import pytest

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.observability import observe_operation, record_event, render_prometheus, reset_metrics
from app.core.security import hash_password
from app.models import Document, DocumentChunk, SystemSetting, User, utcnow
from app.schemas import Preferences
from app.services import rag
from app.services.embeddings import (
    EmbeddingProviderError,
    ProviderEmbedder,
    reset_embedder,
    stored_vector_dimension,
)
from app.services.ingestion import get_embedder as ingestion_get_embedder
from app.services.llm import reset_llm
from app.services.reranker import provider_ranking_url, rerank_chunks
from app.services.retrieval import (
    RetrievalResult,
    RetrievedChunk,
    _fuse,
    expand_neighbor_context,
    retrieve,
)
from app.services.runtime_config import apply_runtime_overrides, invalidate_cache
from tests.utils import admin_login, headers, login, make_pdf, new_client, register, unique_email, upload_one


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
    client = new_client()
    assert admin_login(client, email, password).status_code == 200
    return client, email


class _FakeEmbeddingResponse:
    def __init__(self, vectors: list[list[float]], *, reverse: bool = False) -> None:
        items = [SimpleNamespace(index=i, embedding=vec) for i, vec in enumerate(vectors)]
        if reverse:
            items.reverse()
        self.data = items


def _make_fake_openai(
    calls: list[dict],
    native_dim: int,
    *,
    reject_dimensions: bool = False,
    error: Exception | None = None,
    honor_dimensions: bool = True,
):
    class FakeOpenAI:
        def __init__(self, *args, **kwargs):
            self.embeddings = self

        def create(self, **kwargs):
            calls.append(kwargs)
            if error is not None:
                raise error
            if reject_dimensions and "dimensions" in kwargs:
                raise RuntimeError("This model does not support 'dimensions', but a value was provided.")
            dim = int(kwargs.get("dimensions") or native_dim) if honor_dimensions else native_dim
            inputs = kwargs.get("input") or [""]
            return _FakeEmbeddingResponse([[0.1] * dim for _ in inputs], reverse=len(inputs) > 1)

    return FakeOpenAI


def test_provider_embedder_sends_nim_input_type_truncate_and_model_spec(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "nvapi-test-key")
    monkeypatch.setattr(settings, "embedding_model", "nvidia/nv-embedqa-e5-v5")
    monkeypatch.setattr(settings, "embedding_dim", 4)
    monkeypatch.setattr(settings, "embedding_input_type", True)
    monkeypatch.setattr(settings, "embedding_truncate", "end")
    monkeypatch.setattr(settings, "embedding_batch_size", 2)
    calls: list[dict] = []
    monkeypatch.setattr(openai, "OpenAI", _make_fake_openai(calls, native_dim=4))

    embedder = ProviderEmbedder()
    assert embedder.model_id == "provider:nvidia/nv-embedqa-e5-v5:4:qp-end"
    vectors = embedder.embed_documents(["one", "two", "three"])
    assert len(vectors) == 3 and all(len(v) == 4 for v in vectors)
    assert len(calls) == 2  # batch size 2 → two requests
    for kwargs in calls:
        assert kwargs["model"] == "nvidia/nv-embedqa-e5-v5"
        assert kwargs["dimensions"] == 4
        assert kwargs["extra_body"] == {"input_type": "passage", "truncate": "END"}

    query = embedder.embed_query("what is the budget?")
    assert len(query) == 4
    assert calls[-1]["extra_body"] == {"input_type": "query", "truncate": "END"}
    # Identical query is served from the in-process cache.
    count = len(calls)
    assert embedder.embed_query("what is the budget?") == query
    assert len(calls) == count

    # Flipping the input-type flag changes the model spec so old vectors become stale.
    monkeypatch.setattr(settings, "embedding_input_type", False)
    plain = ProviderEmbedder()
    assert plain.model_id == "provider:nvidia/nv-embedqa-e5-v5:4:plain-end"
    assert plain.model_id != embedder.model_id


def test_provider_embedder_uses_redis_query_cache_across_instances(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "nvapi-test-key")
    monkeypatch.setattr(settings, "embedding_model", "nvidia/nv-embedqa-e5-v5")
    monkeypatch.setattr(settings, "embedding_dim", 4)
    monkeypatch.setattr(settings, "embedding_input_type", False)
    monkeypatch.setattr(settings, "embedding_truncate", "")
    monkeypatch.setattr(settings, "redis_url", "redis://cache.test:6379/0")

    store: dict[str, str] = {}

    class FakeRedis:
        def ping(self):
            return True

        def get(self, key):
            return store.get(key)

        def set(self, key, value, ex=None):
            store[key] = value
            return True

    fake_client = FakeRedis()
    fake_redis = SimpleNamespace(Redis=SimpleNamespace(from_url=staticmethod(lambda *a, **k: fake_client)))
    monkeypatch.setitem(sys.modules, "redis", fake_redis)
    calls: list[dict] = []
    monkeypatch.setattr(openai, "OpenAI", _make_fake_openai(calls, native_dim=4))

    first = ProviderEmbedder()
    vector = first.embed_query("what is the budget?")
    assert len(calls) == 1

    # A new process/embedder instance reuses the vector from Redis without calling the provider.
    second = ProviderEmbedder()
    assert second.embed_query("what is the budget?") == vector
    assert len(calls) == 1
    assert any(key.startswith("pdfchat:embed:query:provider:nvidia/nv-embedqa-e5-v5:4:plain:") for key in store)

    second.embed_query("different question")
    assert len(calls) == 2


def test_llm_connection_probe_calls_provider_and_redacts_errors(client, monkeypatch):
    admin, _ = _create_staff("super_admin")
    keys = ["llm_base_url", "llm_api_key", "llm_model"]
    calls: list[dict] = []
    error: list[Exception | None] = [None]

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if error[0] is not None:
                raise error[0]
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="OK"))])

    class FakeOpenAI:
        def __init__(self, *args, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    try:
        res = admin.patch(
            "/api/v1/admin/settings",
            json={
                "values": {
                    "llm_base_url": "https://integrate.api.nvidia.com/v1",
                    "llm_api_key": "nvapi-test-key",
                    "llm_model": "meta/llama-3.3-70b-instruct",
                }
            },
            headers=headers(admin),
        )
        assert res.status_code == 200, res.text
        monkeypatch.setattr(openai, "OpenAI", FakeOpenAI)
        probe = admin.post(
            "/api/v1/admin/settings/test-connection", json={"kind": "llm"}, headers=headers(admin)
        )
        assert probe.status_code == 200, probe.text
        data = probe.json()
        assert data["ok"] is True
        assert data["model"] == "meta/llama-3.3-70b-instruct"
        assert "LLM provider responded" in data["message"]
        assert calls[0]["model"] == "meta/llama-3.3-70b-instruct"

        error[0] = RuntimeError("401 unauthorized key nvapi-test-key")
        failed = admin.post(
            "/api/v1/admin/settings/test-connection", json={"kind": "llm"}, headers=headers(admin)
        )
        assert failed.status_code == 200
        assert failed.json()["ok"] is False
        assert "nvapi-test-key" not in failed.json()["message"]
    finally:
        with SessionLocal() as db:
            db.query(SystemSetting).filter(SystemSetting.key.in_(keys)).delete(synchronize_session=False)
            db.commit()
            invalidate_cache()
            apply_runtime_overrides(db)
        reset_llm()
        reset_embedder()


def test_provider_embedder_dimensions_fallback_and_dimension_guard(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "nvapi-test-key")
    monkeypatch.setattr(settings, "embedding_model", "nvidia/nv-embedqa-e5-v5")
    monkeypatch.setattr(settings, "embedding_dim", 4)
    monkeypatch.setattr(settings, "embedding_input_type", False)
    monkeypatch.setattr(settings, "embedding_truncate", "")

    calls: list[dict] = []
    monkeypatch.setattr(openai, "OpenAI", _make_fake_openai(calls, native_dim=4, reject_dimensions=True))
    embedder = ProviderEmbedder()
    assert len(embedder.embed_documents(["hello"])) == 1
    assert embedder.dimensions_supported is False
    assert len(calls) == 2 and "dimensions" in calls[0] and "dimensions" not in calls[1]
    assert "extra_body" not in calls[0]

    # Provider returns fewer dimensions than configured: zero-pad and normalise.
    monkeypatch.setattr(openai, "OpenAI", _make_fake_openai([], native_dim=3))
    padded_embedder = ProviderEmbedder()
    padded_embedder.dim = 4
    monkeypatch.setattr(settings, "embedding_dim", 4)
    vectors = padded_embedder._create(["hello"], input_type="query")
    assert len(vectors[0]) == 4

    # Provider returns more dimensions than configured: fail loudly instead of truncating.
    monkeypatch.setattr(openai, "OpenAI", _make_fake_openai([], native_dim=4, honor_dimensions=False))
    too_big = ProviderEmbedder()
    too_big.dim = 3
    with pytest.raises(EmbeddingProviderError, match="EMBEDDING_DIM=4"):
        too_big._create(["hello"], input_type="query")


def test_provider_error_redacts_keys_and_hints_truncate(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "embedding_base_url", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setattr(settings, "embedding_api_key", "nvapi-super-secret-key")
    monkeypatch.setattr(settings, "embedding_model", "nvidia/nv-embedqa-e5-v5")
    monkeypatch.setattr(settings, "embedding_dim", 4)
    monkeypatch.setattr(settings, "embedding_input_type", True)
    monkeypatch.setattr(settings, "embedding_truncate", "")
    monkeypatch.setattr(
        openai,
        "OpenAI",
        _make_fake_openai([], native_dim=4, error=RuntimeError("input is too long and key nvapi-super-secret-key was sent")),
    )
    embedder = ProviderEmbedder()
    with pytest.raises(EmbeddingProviderError) as err:
        embedder.embed_query("long text")
    message = str(err.value)
    assert "nvapi-super-secret-key" not in message
    assert "EMBEDDING_TRUNCATE=END" in message


def test_embedding_connection_test_calls_provider_with_runtime_settings(client, monkeypatch):
    admin, _ = _create_staff("super_admin")
    keys = [
        "embedding_base_url",
        "embedding_api_key",
        "embedding_model",
        "embedding_input_type",
        "embedding_truncate",
    ]
    calls: list[dict] = []
    try:
        res = admin.patch(
            "/api/v1/admin/settings",
            json={
                "values": {
                    "embedding_base_url": "https://integrate.api.nvidia.com/v1",
                    "embedding_api_key": "nvapi-test-key",
                    "embedding_model": "nvidia/nv-embedqa-e5-v5",
                    "embedding_input_type": True,
                    "embedding_truncate": "END",
                }
            },
            headers=headers(admin),
        )
        assert res.status_code == 200, res.text
        monkeypatch.setattr(openai, "OpenAI", _make_fake_openai(calls, native_dim=1536))
        probe = admin.post(
            "/api/v1/admin/settings/test-connection", json={"kind": "embedding"}, headers=headers(admin)
        )
        assert probe.status_code == 200, probe.text
        data = probe.json()
        assert data["ok"] is True
        assert data["model"] == "nvidia/nv-embedqa-e5-v5"
        assert data["input_type_sent"] is True
        assert data["truncate"] == "END"
        assert data["native_dimension"] == 1536
        assert "Embedding provider responded." in data["message"]
        assert {c["extra_body"]["input_type"] for c in calls} == {"query", "passage"}

        # Failure path: provider error is reported as ok=False without leaking the key.
        monkeypatch.setattr(
            openai,
            "OpenAI",
            _make_fake_openai([], native_dim=1536, error=RuntimeError("401 unauthorized nvapi-test-key")),
        )
        failed = admin.post(
            "/api/v1/admin/settings/test-connection", json={"kind": "embedding"}, headers=headers(admin)
        )
        assert failed.status_code == 200
        assert failed.json()["ok"] is False
        assert "nvapi-test-key" not in failed.json()["message"]
    finally:
        with SessionLocal() as db:
            db.query(SystemSetting).filter(SystemSetting.key.in_(keys)).delete(synchronize_session=False)
            db.commit()
            invalidate_cache()
            apply_runtime_overrides(db)
        reset_embedder()


def test_reindex_stale_embeddings_rbac_and_requeue(client):
    user = new_client()
    register(user, "stale-doc-owner")
    pdf = make_pdf([("Helios", "The Helios solar project budget is $42 million and launched in June 2024.")])
    doc = upload_one(user, "stale-embed.pdf", pdf)
    assert user.post("/api/v1/admin/embeddings/reindex-stale", headers=headers(user)).status_code == 401

    admin, _ = _create_staff("admin")
    with SessionLocal() as db:
        row = db.get(Document, doc["id"])
        row.embedding_model = "provider:old-model:1536:plain"
        db.commit()
    res = admin.post("/api/v1/admin/embeddings/reindex-stale", headers=headers(admin))
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["queued"] >= 1
    assert doc["id"] in data["queued_document_ids"]
    with SessionLocal() as db:
        refreshed = db.get(Document, doc["id"])
        assert refreshed.status == "ready"
        assert refreshed.embedding_model == "local-hash-v1"
        chunk_models = {c.embedding_model for c in db.query(DocumentChunk).filter(DocumentChunk.document_id == doc["id"])}
        assert chunk_models == {"local-hash-v1"}


def test_ingestion_provider_failure_marks_document_failed(client, monkeypatch):
    class FailingEmbedder:
        model_id = "provider:test-model:1536:plain"
        dim = 1536

        def embed_documents(self, texts):
            raise EmbeddingProviderError("Embedding provider error: provider rejected the request.")

        def embed_query(self, text):
            raise EmbeddingProviderError("Embedding provider error: provider rejected the request.")

    user = new_client()
    register(user, "provider-fail")
    pdf = make_pdf([("Notes", "Some readable content for a provider failure test.")])
    monkeypatch.setattr("app.services.ingestion.get_embedder", lambda: FailingEmbedder())
    try:
        uploaded = upload_one(user, "provider-fail.pdf", pdf)
    finally:
        monkeypatch.setattr("app.services.ingestion.get_embedder", ingestion_get_embedder)
    assert uploaded["status"] == "failed"
    assert "provider rejected the request" in (uploaded["error_message"] or "")


def _chunk(cid: str, content: str, *, doc: str = "doc-1", idx: int = 0, score: float = 0.0) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=cid,
        document_id=doc,
        document_name=f"{doc}.pdf",
        document_title=doc,
        page_number=1,
        section_title=None,
        content=content,
        chunk_index=idx,
        score=score,
        rrf_score=score,
    )


def test_provider_reranker_ranking_mapping_and_fail_open(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "reranker_enabled", True)
    monkeypatch.setattr(settings, "reranker_backend", "provider")
    monkeypatch.setattr(settings, "reranker_base_url", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setattr(settings, "reranker_api_key", "nvapi-rerank-key")
    monkeypatch.setattr(settings, "reranker_model", "nvidia/llama-3.2-nv-rerankqa-1b-v2")
    chunks = [_chunk("a", "alpha", score=0.03), _chunk("b", "beta", score=0.02), _chunk("c", "gamma", score=0.01)]
    captured: dict = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"rankings": [{"index": 2, "logit": 0.9}, {"index": 0, "logit": 0.1}, {"index": 1, "logit": 0.5}]}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(httpx, "post", fake_post)
    ordered = rerank_chunks("which gamma?", chunks, top_n=2)
    assert [c.chunk_id for c in ordered] == ["c", "b"]
    assert ordered[0].rerank_score == 0.9
    assert captured["url"] == "https://integrate.api.nvidia.com/v1/ranking"
    assert captured["json"]["model"] == "nvidia/llama-3.2-nv-rerankqa-1b-v2"
    assert captured["json"]["query"] == {"text": "which gamma?"}
    assert captured["json"]["truncate"] == "END"
    assert len(captured["json"]["passages"]) == 3
    assert captured["headers"]["Authorization"] == "Bearer nvapi-rerank-key"

    def failing_post(*args, **kwargs):
        raise httpx.ConnectError("reranker offline")

    monkeypatch.setattr(httpx, "post", failing_post)
    fallback = rerank_chunks("which gamma?", chunks, top_n=2)
    assert [c.chunk_id for c in fallback] == ["a", "b"]  # fused order preserved (top_n slice)


def test_provider_ranking_url_variants():
    assert provider_ranking_url("https://integrate.api.nvidia.com/v1") == "https://integrate.api.nvidia.com/v1/ranking"
    assert provider_ranking_url("http://localhost:8000/v1/") == "http://localhost:8000/v1/ranking"
    assert provider_ranking_url("http://localhost:8000") == "http://localhost:8000/v1/ranking"
    assert provider_ranking_url("https://x/v1/ranking") == "https://x/v1/ranking"
    assert provider_ranking_url("https://x/v1/retrieval/model/reranking") == "https://x/v1/retrieval/model/reranking"


def test_context_budget_and_neighbor_expansion_in_prompt(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "rag_context_token_budget", 400)
    sources = [
        _chunk("a", "alpha " * 800, idx=0),
        _chunk("b", "beta " * 800, doc="doc-2", idx=0),
        _chunk("c", "gamma " * 800, doc="doc-3", idx=0),
    ]
    sources[0].extra_content = "neighbor passage text"
    messages = rag.build_provider_messages(
        prefs=rag.default_preferences(), sources=sources, history=[], question="What is alpha?"
    )
    user_content = messages[-1]["content"]
    assert "Neighboring passages:" in user_content
    assert "neighbor passage text" in user_content
    assert "[1] Document:" in user_content
    assert "[3] Document:" not in user_content  # budget exhausted before the third source
    assert len(user_content) < 2400  # truncated bodies keep the context within budget

    monkeypatch.setattr(settings, "rag_context_token_budget", 6000)
    expanded = rag.build_provider_messages(
        prefs=rag.default_preferences(), sources=sources, history=[], question="What is alpha?"
    )
    assert "[2] Document:" in expanded[-1]["content"]


def test_expand_neighbor_context_attaches_adjacent_chunks(client):
    user = new_client()
    register(user, "neighbor-owner")
    with SessionLocal() as db:
        from app.models import User as UserModel

        owner = db.query(UserModel).filter(UserModel.email.like("neighbor-owner-%")).order_by(UserModel.created_at.desc()).first()
        assert owner is not None
        doc = Document(
            user_id=owner.id,
            title="Neighbor Doc",
            original_name="neighbor.pdf",
            storage_key="unused/neighbor.pdf",
            sha256_hash="a" * 64,
            size_bytes=10,
            status="ready",
        )
        db.add(doc)
        db.flush()
        for idx, content in enumerate(["chunk zero", "chunk one", "chunk two"]):
            db.add(
                DocumentChunk(
                    document_id=doc.id,
                    user_id=owner.id,
                    chunk_index=idx,
                    page_number=idx + 1,
                    content=content,
                    token_count=3,
                )
            )
        db.commit()
        chunks = [_chunk("m", "chunk one", doc=doc.id, idx=1)]
        expand_neighbor_context(db, chunks)
        assert "chunk zero" in chunks[0].extra_content
        assert "chunk two" in chunks[0].extra_content
        assert "chunk one" not in chunks[0].extra_content


def test_mmr_diversifies_near_duplicate_chunks():
    chunks_by_id = {
        "a": _chunk("a", "solar budget million june launch", doc="d1"),
        "b": _chunk("b", "solar budget million june launch", doc="d2"),
        "c": _chunk("c", "wind turbine maintenance schedule", doc="d3"),
    }
    dense = [("a", 0.9), ("b", 0.85), ("c", 0.5)]
    keyword = []
    without_mmr = _fuse(dense, keyword, chunks_by_id, rrf_k=60, top_n=2, max_per_doc=3)
    assert [c.chunk_id for c in without_mmr] == ["a", "b"]
    with_mmr = _fuse(dense, keyword, chunks_by_id, rrf_k=60, top_n=2, max_per_doc=3, mmr_lambda=0.3)
    ids = [c.chunk_id for c in with_mmr]
    assert "a" in ids and "c" in ids


def test_multi_query_variants_and_merge(monkeypatch):
    class FakeLLM:
        def __init__(self, text):
            self.text = text

        def complete(self, messages, **kwargs):
            return self.text

    variants = rag.expand_query_variants("budget", FakeLLM("- project budget amount\n2. solar spending plan\n- project budget amount\n"), 3)
    assert variants == ["project budget amount", "solar spending plan"]
    assert rag.expand_query_variants("budget", None, 3) == []

    class FailingLLM:
        def complete(self, messages, **kwargs):
            raise rag.LLMError("nope")

    assert rag.expand_query_variants("budget", FailingLLM(), 3) == []

    primary = RetrievedChunk(
        chunk_id="p",
        document_id="d",
        document_name="d.pdf",
        document_title="d",
        page_number=1,
        section_title=None,
        content="primary",
        score=0.05,
    )
    alt_chunk = RetrievedChunk(
        chunk_id="q",
        document_id="d",
        document_name="d.pdf",
        document_title="d",
        page_number=2,
        section_title=None,
        content="alternate",
        score=0.04,
    )
    result = RetrievalResult(chunks=[primary], sufficient_evidence=False)
    monkeypatch.setattr(
        rag,
        "retrieve",
        lambda db, **kwargs: RetrievalResult(chunks=[alt_chunk], sufficient_evidence=True, best_dense=0.8, best_keyword=1.2),
    )
    rag._merge_query_variants(
        None, user_id="u", scope_doc_ids=["d"], top_n=5, result=result, variants=["alt query"], rrf_k=60
    )
    assert [c.chunk_id for c in result.chunks] == ["p", "q"]
    assert result.sufficient_evidence is True
    assert result.best_dense == 0.8


def test_rag_metrics_are_rendered_and_reset():
    reset_metrics()
    observe_operation("test.embed", 0.25, "ok")
    observe_operation("test.embed", 0.1, "error")
    record_event("test.event", 2)
    text = render_prometheus()
    assert 'pdfchat_rag_operation_seconds_count{operation="test.embed",outcome="ok"} 1' in text
    assert 'pdfchat_rag_operation_seconds_sum{operation="test.embed",outcome="error"} 0.100000' in text
    assert 'pdfchat_rag_events_total{event="test.event"} 2' in text
    reset_metrics()
    assert "test.event" not in render_prometheus()


def test_stored_vector_dimension_is_none_on_sqlite(client):
    with SessionLocal() as db:
        assert stored_vector_dimension(db) is None


def test_provider_chat_streams_with_neighbor_context_and_multi_query(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", "https://provider.invalid/v1")
    monkeypatch.setattr(settings, "llm_api_key", "test-llm-key")
    monkeypatch.setattr(settings, "llm_model", "test-chat-model")
    monkeypatch.setattr(settings, "rag_expand_neighbors", True)
    monkeypatch.setattr(settings, "rag_multi_query_enabled", True)
    monkeypatch.setattr(settings, "rag_multi_query_count", 3)

    captured: dict = {}

    class FakeLLM:
        def stream_chat(self, messages, **kwargs):
            captured["messages"] = messages
            yield "The Helios solar budget is $42 million [1]."

        def complete(self, messages, **kwargs):
            system = messages[0]["content"] if messages else ""
            if "alternative" in system:
                return "- Helios solar budget amount\n- Helios project funding"
            return "Helios Budget Overview"

    monkeypatch.setattr(rag, "get_llm", lambda: FakeLLM())

    user = new_client()
    register(user, "provider-chat")
    paragraphs = "\n".join(
        f"Detail {i}: the Helios solar budget is $42 million for phase {i} with regional planning notes."
        for i in range(90)
    )
    pdf = make_pdf([("Helios Budget", paragraphs)])
    doc = upload_one(user, "provider-chat.pdf", pdf)
    conv = user.post(
        "/api/v1/conversations",
        json={"scope_mode": "selected", "document_ids": [doc["id"]]},
        headers=headers(user),
    )
    assert conv.status_code == 201, conv.text
    conversation_id = conv.json()["conversation"]["id"]

    from tests.utils import chat_text, done_event, stream_chat

    events = stream_chat(user, conversation_id, "Helios solar budget")
    text = chat_text(events)
    done = done_event(events)
    assert "$42 million" in text
    assert done["low_confidence"] is False
    assert done["model_name"] == "test-chat-model"
    assert done["grounding"]["embedding_model"] == "local-hash-v1"
    assert done["grounding"]["reranked"] is False
    user_message = captured["messages"][-1]["content"]
    assert "<context>" in user_message and "<question>" in user_message
    assert "[1] Document:" in user_message
    assert "Neighboring passages:" in user_message


def test_retrieve_uses_wider_pool_for_reranker(client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "reranker_enabled", True)
    monkeypatch.setattr(settings, "reranker_backend", "provider")
    monkeypatch.setattr(settings, "reranker_base_url", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setattr(settings, "reranker_api_key", "nvapi-test")
    monkeypatch.setattr(settings, "reranker_model", "nvidia/llama-3.2-nv-rerankqa-1b-v2")
    monkeypatch.setattr(settings, "rerank_top_n", 2)

    user = new_client()
    data = register(user, "rerank-pool")
    paragraphs = "\n".join(
        f"Paragraph {i}: the Helios solar budget is $42 million for phase {i} across the northern region."
        for i in range(160)
    )
    pdf = make_pdf([("Helios Budget", paragraphs)])
    upload_one(user, "rerank-pool.pdf", pdf)

    import app.services.reranker as reranker_module

    seen: dict = {}

    def fake_post(url, **kwargs):
        seen["count"] = len(kwargs["json"]["passages"])

        class R:
            def raise_for_status(self):
                return None

            def json(self):
                n = len(kwargs["json"]["passages"])
                return {"rankings": [{"index": i, "logit": float(i)} for i in range(n)]}

        return R()

    monkeypatch.setattr(reranker_module.httpx, "post", fake_post)
    with SessionLocal() as db:
        owner = db.query(User).filter(User.email == data["email"]).one()
        docs = db.query(Document).filter(Document.user_id == owner.id, Document.status == "ready").all()
        result = retrieve(db, user_id=owner.id, query="Helios solar budget", document_ids=[d.id for d in docs], top_n=2)
    assert seen["count"] >= 3  # reranker sees a wider pool than top_n=2
    assert len(result.chunks) == 2
    assert all(c.rerank_score is not None for c in result.chunks)


def test_postgres_retrieval_uses_pgvector_cosine_operator(monkeypatch):
    from sqlalchemy.dialects import postgresql

    from app.services import retrieval as retrieval_module

    captured = []

    class _Result:
        def all(self):
            return []

    class _Db:
        def execute(self, stmt):
            captured.append(stmt)
            return _Result()

    class _Embedder:
        model_id = "local-hash-v1"

        def embed_query(self, text):
            return [0.1, 0.2]

    settings = SimpleNamespace(
        is_postgres=True,
        rerank_top_n=6,
        dense_top_k=8,
        keyword_top_k=8,
    )
    monkeypatch.setattr(retrieval_module, "get_settings", lambda: settings)
    monkeypatch.setattr(retrieval_module, "get_embedder", lambda: _Embedder())

    result = retrieve(_Db(), user_id="u1", query="Helios solar budget", document_ids=["d1"])
    assert result.sufficient_evidence is False
    dense_sql = str(captured[0].compile(dialect=postgresql.dialect()))
    assert "<=>" in dense_sql
