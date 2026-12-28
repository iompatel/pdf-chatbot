from __future__ import annotations

import logging
import math
import threading
import time
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.observability import observe_operation

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_RERANKER = "cross-encoder/ms-marco-MiniLM-L-6-v2"
DEFAULT_PROVIDER_RERANKER = "nvidia/llama-3.2-nv-rerankqa-1b-v2"

_model: Any = None
_model_name: str | None = None
_http_client: httpx.Client | None = None
_lock = threading.Lock()


def _get_http_client() -> httpx.Client:
    global _http_client
    if _http_client is not None:
        return _http_client
    with _lock:
        if _http_client is None:
            _http_client = httpx.Client(
                timeout=15.0,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
        return _http_client


def _get_cross_encoder(model_name: str) -> Any | None:
    global _model, _model_name
    with _lock:
        if _model is not None and _model_name == model_name:
            return _model
        try:
            from sentence_transformers import CrossEncoder  # type: ignore

            _model = CrossEncoder(model_name)
            _model_name = model_name
            return _model
        except Exception:
            logger.info("Optional cross-encoder reranker unavailable; skipping rerank stage.")
            return None


def provider_ranking_url(base_url: str) -> str:
    """Resolve the NIM reranking endpoint from a base URL (accepts a full ranking URL too)."""
    base = base_url.strip().rstrip("/")
    if base.endswith("/ranking") or base.endswith("/reranking"):
        return base
    if base.endswith("/v1"):
        base = base[:-3]
    return f"{base}/v1/ranking"


def _local_rerank(query: str, chunks: list[Any], *, top_n: int | None) -> list[Any]:
    settings = get_settings()
    started = time.perf_counter()
    model_name = settings.reranker_model or DEFAULT_LOCAL_RERANKER
    model = _get_cross_encoder(model_name)
    if model is None:
        observe_operation("rerank.local", time.perf_counter() - started, "skipped")
        return chunks
    try:
        pairs = [(query, getattr(chunk, "content", "")[:1800]) for chunk in chunks]
        scores = model.predict(pairs)
        ranked = sorted(zip(chunks, [float(s) for s in scores]), key=lambda item: item[1], reverse=True)
        ordered = []
        for chunk, score in ranked:
            chunk.rerank_score = round(score, 5)
            ordered.append(chunk)
        observe_operation("rerank.local", time.perf_counter() - started, "ok")
        return ordered[:top_n] if top_n else ordered
    except Exception:
        logger.exception("Reranker failed; falling back to fused order")
        observe_operation("rerank.local", time.perf_counter() - started, "error")
        return chunks


def _provider_rerank(query: str, chunks: list[Any], *, top_n: int | None) -> list[Any]:
    settings = get_settings()
    started = time.perf_counter()
    base = settings.reranker_base_url or settings.embedding_base_url or settings.llm_base_url
    key = settings.reranker_api_key or settings.embedding_api_key or settings.llm_api_key
    if not base or not key:
        logger.warning("Provider reranker selected but no base URL/API key is configured; keeping fused order.")
        observe_operation("rerank.provider", time.perf_counter() - started, "skipped")
        return chunks
    model = settings.reranker_model or DEFAULT_PROVIDER_RERANKER
    payload = {
        "model": model,
        "query": {"text": query},
        "passages": [{"text": (getattr(chunk, "content", "") or "")[:8000]} for chunk in chunks],
        "truncate": "END",
    }
    try:
        url = provider_ranking_url(base)
        req_headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        timeout = float(getattr(settings, "reranker_timeout_s", 15.0) or 15.0)
        # Prefer pooled client unless a caller/test monkeypatched httpx.post directly.
        if httpx.post is not _ORIGINAL_HTTPX_POST:
            response = httpx.post(url, json=payload, headers=req_headers, timeout=timeout)
        else:
            response = _get_http_client().post(url, json=payload, headers=req_headers, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        rankings = data.get("rankings") if isinstance(data, dict) else None
        if not isinstance(rankings, list) or not rankings:
            raise ValueError("Reranker response did not include rankings.")
        best_by_index: dict[int, float] = {}
        for item in rankings:
            if not isinstance(item, dict):
                continue
            try:
                index = int(item.get("index", -1))
                score = float(item.get("logit", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if not (0 <= index < len(chunks)) or not math.isfinite(score):
                continue
            prev = best_by_index.get(index)
            if prev is None or score > prev:
                best_by_index[index] = score
        if not best_by_index:
            raise ValueError("Reranker returned no usable rankings.")
        scored = sorted(best_by_index.items(), key=lambda pair: pair[1], reverse=True)
        ordered: list[Any] = []
        for index, score in scored:
            chunk = chunks[index]
            chunk.rerank_score = round(score, 5)
            ordered.append(chunk)
        observe_operation("rerank.provider", time.perf_counter() - started, "ok")
        return ordered[:top_n] if top_n else ordered
    except Exception:
        logger.warning("Provider reranker failed; keeping fused order.", exc_info=True)
        observe_operation("rerank.provider", time.perf_counter() - started, "error")
        return chunks


_ORIGINAL_HTTPX_POST = httpx.post


def rerank_chunks(query: str, chunks: list[Any], *, top_n: int | None = None) -> list[Any]:
    """Optional neural rerank stage between RRF fusion and final selection.

    Uses an NVIDIA NIM (or compatible) ``/v1/ranking`` provider when
    ``RERANKER_BACKEND=provider``; otherwise an optional local cross-encoder.
    Falls back to the fused order on any failure.
    """
    settings = get_settings()
    if not getattr(settings, "reranker_enabled", False) or not chunks:
        return chunks
    if getattr(settings, "reranker_backend", "local") == "provider":
        result = _provider_rerank(query, chunks, top_n=top_n)
    else:
        result = _local_rerank(query, chunks, top_n=top_n)
    return result[:top_n] if top_n else result
