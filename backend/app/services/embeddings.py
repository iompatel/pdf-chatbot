from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
import time
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from operator import mul
from typing import Any, Protocol

from app.core.config import get_settings
from app.core.observability import observe_operation
from app.services.text import STOPWORDS, stem

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"[a-z0-9]+")
_SECRET_RE = re.compile(r"(?:nvapi-|sk-)[A-Za-z0-9_\-]{6,}")


class EmbeddingProviderError(RuntimeError):
    """Raised when the configured embedding provider cannot serve requests."""


def redact_secrets(message: str) -> str:
    """Mask provider API key fragments before a message is stored, logged or returned."""
    return _SECRET_RE.sub("[redacted]", message)


def _provider_error(exc: Exception) -> EmbeddingProviderError:
    if isinstance(exc, EmbeddingProviderError):
        return exc
    message = redact_secrets(" ".join(str(exc).split()))[:300]
    lowered = message.lower()
    hint = ""
    if "too long" in lowered or "maximum context" in lowered or ("token" in lowered and "limit" in lowered) or "truncate" in lowered:
        hint = " Set EMBEDDING_TRUNCATE=END or lower CHUNK_TARGET_TOKENS for this model."
    elif "401" in message or "unauthorized" in lowered or "api key" in lowered:
        hint = " Check EMBEDDING_API_KEY."
    elif "429" in message or "rate limit" in lowered:
        hint = " The provider rate-limited the request; retry later."
    return EmbeddingProviderError(f"Embedding provider error: {message}{hint}")


class Embedder(Protocol):
    model_id: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    if norm <= 1e-12:
        return vector
    return [v / norm for v in vector]


def _fit_dim(vector: list[float], dim: int) -> list[float]:
    if len(vector) == dim:
        return _normalize(vector)
    if len(vector) > dim:
        return _normalize(vector[:dim])
    return _normalize(vector + [0.0] * (dim - len(vector)))


def _strict_fit_dim(vector: list[float], dim: int, model: str) -> list[float]:
    """Fit a provider vector to the configured storage dimension without losing signal."""
    if len(vector) > dim:
        raise EmbeddingProviderError(
            f"Embedding model '{model}' returned {len(vector)} dimensions but EMBEDDING_DIM is {dim}. "
            f"Set EMBEDDING_DIM={len(vector)} and reindex your documents."
        )
    if len(vector) < dim:
        return _normalize(vector + [0.0] * (dim - len(vector)))
    return _normalize(vector)


class LocalHashEmbedder:
    """Deterministic offline embedder: hashed word + char n-gram features.

    It is lexical by nature (BM25 complements it), requires no model download, and keeps local
    mode fully functional. Production deployments should configure a neural embedding provider.
    """

    model_id = "local-hash-v1"
    dim: int = 1536

    def __init__(self, dim: int = 1536) -> None:
        self.dim = dim

    def _features(self, text: str) -> Counter[str]:
        features: Counter[str] = Counter()
        words = [w for w in _WORD_RE.findall((text or "").lower()) if len(w) > 1 and w not in STOPWORDS]
        stemmed = [stem(w) for w in words]
        for token in stemmed:
            features[f"w:{token}"] += 1.0
            if len(token) > 4:
                padded = f"<{token}>"
                for i in range(len(padded) - 3):
                    features[f"c:{padded[i:i + 4]}"] += 0.3
        for a, b in zip(stemmed, stemmed[1:]):
            features[f"b:{a}_{b}"] += 0.7
        return features

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for feature, count in self._features(text).items():
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "big")
            index = value % self.dim
            sign = 1.0 if (value >> 63) & 1 else -1.0
            weight = 1.0 + math.log1p(count)
            vector[index] += sign * weight
        return _normalize(vector)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed_one(text)


class ProviderEmbedder:
    """OpenAI-compatible embeddings adapter (NVIDIA NIM, OpenAI, Gemini, Ollama, vLLM, ...).

    When ``EMBEDDING_INPUT_TYPE=true`` the adapter sends ``input_type=passage`` for documents
    and ``input_type=query`` for queries, which asymmetric models such as NVIDIA NIM
    ``nv-embedqa`` / Nemotron Embed require. ``EMBEDDING_TRUNCATE`` (e.g. ``END``) is sent
    alongside it for models with input token limits.
    """

    def __init__(self, *, timeout: float = 60.0, max_retries: int = 2) -> None:
        from openai import OpenAI

        settings = get_settings()
        self.dim = int(settings.embedding_dim)
        self.model = settings.embedding_model
        self.input_type_enabled = bool(getattr(settings, "embedding_input_type", False))
        self.truncate = str(getattr(settings, "embedding_truncate", "") or "").strip().upper()
        self.batch_size = max(1, int(getattr(settings, "embedding_batch_size", 48) or 48))
        signature = "qp" if self.input_type_enabled else "plain"
        if self.truncate:
            signature += f"-{self.truncate.lower()}"
        # The signature keeps old vectors stale when embedding behaviour changes.
        self.model_id = f"provider:{self.model}:{self.dim}:{signature}"
        base_url = settings.embedding_base_url or settings.llm_base_url
        api_key = settings.embedding_api_key or settings.llm_api_key
        self.client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=max_retries)
        self._use_dimensions = True
        self._lock = threading.Lock()
        self.native_dim: int | None = None
        self._query_cache: OrderedDict[tuple[str, str], list[float]] = OrderedDict()
        self._redis: Any = None
        self._redis_disabled_until = 0.0
        self._redis_warned = False

    @property
    def dimensions_supported(self) -> bool:
        return self._use_dimensions

    def _extra_body(self, input_type: str | None) -> dict[str, str]:
        extra: dict[str, str] = {}
        if self.input_type_enabled and input_type:
            extra["input_type"] = input_type
        if self.truncate:
            extra["truncate"] = self.truncate
        return extra

    def _create(self, inputs: list[str], *, input_type: str | None = None) -> list[list[float]]:
        kwargs: dict[str, Any] = {"model": self.model, "input": inputs}
        if self._use_dimensions:
            kwargs["dimensions"] = self.dim
        extra = self._extra_body(input_type)
        if extra:
            kwargs["extra_body"] = extra
        started = time.perf_counter()
        try:
            try:
                response = self.client.embeddings.create(**kwargs)
            except Exception as exc:  # Some compatible providers do not support `dimensions`.
                if self._use_dimensions and "dimension" in str(exc).lower():
                    with self._lock:
                        self._use_dimensions = False
                    kwargs.pop("dimensions", None)
                    try:
                        response = self.client.embeddings.create(**kwargs)
                    except Exception as retry_exc:
                        raise _provider_error(retry_exc) from retry_exc
                else:
                    raise _provider_error(exc) from exc
        except Exception:
            observe_operation("embedding.provider_call", time.perf_counter() - started, "error")
            raise
        observe_operation("embedding.provider_call", time.perf_counter() - started, "ok")
        ordered = sorted(response.data, key=lambda item: item.index)
        if len(ordered) != len(inputs) or [int(item.index) for item in ordered] != list(range(len(inputs))):
            raise EmbeddingProviderError(
                f"Embedding model '{self.model}' returned {len(ordered)} vectors for {len(inputs)} inputs."
            )
        vectors: list[list[float]] = []
        for item in ordered:
            raw = [float(v) for v in item.embedding]
            if raw and self.native_dim is None:
                with self._lock:
                    if self.native_dim is None:
                        self.native_dim = len(raw)
            vectors.append(_strict_fit_dim(raw, self.dim, self.model))
        return vectors

    def close(self) -> None:
        close_fn = getattr(self.client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                logger.debug("Ignoring error closing embedding client", exc_info=True)
        with self._lock:
            redis_client = self._redis
            self._redis = None
        redis_close = getattr(redis_client, "close", None)
        if callable(redis_close):
            try:
                redis_close()
            except Exception:
                logger.debug("Ignoring error closing embedding Redis client", exc_info=True)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        batches = [
            [t if t.strip() else "(empty)" for t in texts[start : start + self.batch_size]]
            for start in range(0, len(texts), self.batch_size)
        ]
        if len(batches) == 1:
            return self._create(batches[0], input_type="passage")
        # Run up to 2 independent embedding batches concurrently to overlap HTTP latency
        # without overwhelming provider rate limits; results stay strictly ordered.
        results: list[list[float]] = []
        with ThreadPoolExecutor(max_workers=min(2, len(batches)), thread_name_prefix="pdf-embed") as pool:
            for batch_vectors in pool.map(lambda b: self._create(b, input_type="passage"), batches):
                results.extend(batch_vectors)
        return results

    def _query_cache_key(self, query: str) -> str:
        digest = hashlib.sha256(query.encode("utf-8")).hexdigest()[:32]
        return f"pdfchat:embed:query:{self.model_id}:{digest}"

    def _redis_client(self):
        url = getattr(get_settings(), "redis_url", "")
        if not url:
            return None
        with self._lock:
            if self._redis is not None:
                return self._redis
            if time.monotonic() < self._redis_disabled_until:
                return None
        try:
            import redis  # type: ignore[import-not-found]

            client = redis.Redis.from_url(
                url,
                socket_connect_timeout=0.3,
                socket_timeout=0.5,
                decode_responses=True,
            )
            client.ping()
            with self._lock:
                self._redis = client
            return client
        except Exception:
            with self._lock:
                self._redis_disabled_until = time.monotonic() + 30.0
                should_warn = not self._redis_warned
                self._redis_warned = True
            if should_warn:
                logger.info("Redis query-embedding cache unavailable; using in-process cache only.")
            return None

    def _redis_cached_query(self, query: str) -> list[float] | None:
        client = self._redis_client()
        if client is None:
            return None
        try:
            raw = client.get(self._query_cache_key(query))
            if not raw:
                return None
            vector = [float(value) for value in json.loads(raw)]
            return vector if len(vector) == self.dim else None
        except Exception:
            with self._lock:
                self._redis = None
                self._redis_disabled_until = time.monotonic() + 30.0
            return None

    def _redis_store_query(self, query: str, vector: list[float]) -> None:
        client = self._redis_client()
        if client is None:
            return
        try:
            client.set(
                self._query_cache_key(query),
                json.dumps(vector, separators=(",", ":")),
                ex=7 * 24 * 3600,
            )
        except Exception:
            with self._lock:
                self._redis = None
                self._redis_disabled_until = time.monotonic() + 30.0

    def embed_query(self, text: str) -> list[float]:
        query = text if text and text.strip() else "(empty)"
        key = (self.model_id, query)
        with self._lock:
            cached = self._query_cache.get(key)
            if cached is not None:
                self._query_cache.move_to_end(key)
                return list(cached)
        shared = self._redis_cached_query(query)
        if shared is not None:
            with self._lock:
                self._query_cache[key] = list(shared)
                self._query_cache.move_to_end(key)
                while len(self._query_cache) > 256:
                    self._query_cache.popitem(last=False)
            return shared
        vector = self._create([query], input_type="query")[0]
        with self._lock:
            self._query_cache[key] = list(vector)
            self._query_cache.move_to_end(key)
            while len(self._query_cache) > 256:
                self._query_cache.popitem(last=False)
        self._redis_store_query(query, vector)
        return vector


class LocalModelEmbedder:
    """Optional local neural embedder (sentence-transformers / ONNX), e.g. bge-small-en-v1.5.

    Requires the optional ``sentence-transformers`` package. get_embedder() falls back to
    LocalHashEmbedder automatically when the dependency or model is unavailable.
    """

    def __init__(self, model_name: str, dim: int) -> None:
        from sentence_transformers import SentenceTransformer  # type: ignore

        self._model = SentenceTransformer(model_name)
        self.dim = int(dim)
        self.model_id = f"local-model:{model_name}:{self.dim}"

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(list(texts), normalize_embeddings=True, convert_to_numpy=True)
        return [_fit_dim([float(v) for v in row], self.dim) for row in vectors]

    def embed_query(self, text: str) -> list[float]:
        vector = self._model.encode([text], normalize_embeddings=True, convert_to_numpy=True)[0]
        return _fit_dim([float(v) for v in vector], self.dim)


_embedder: Embedder | None = None
_embedder_lock = threading.Lock()


def get_embedder() -> Embedder:
    global _embedder
    if _embedder is not None:
        return _embedder
    with _embedder_lock:
        if _embedder is None:
            settings = get_settings()
            if settings.embedding_mode == "provider":
                _embedder = ProviderEmbedder()
            elif getattr(settings, "embedding_backend", "hash") == "local_model" and getattr(
                settings, "local_embedding_model", ""
            ):
                try:
                    _embedder = LocalModelEmbedder(settings.local_embedding_model, settings.embedding_dim)
                except Exception:
                    _embedder = LocalHashEmbedder(settings.embedding_dim)
            else:
                _embedder = LocalHashEmbedder(settings.embedding_dim)
        return _embedder


def reset_embedder() -> None:
    global _embedder
    with _embedder_lock:
        old = _embedder
        _embedder = None
    close_fn = getattr(old, "close", None)
    if callable(close_fn):
        close_fn()


def stored_vector_dimension(db: Any) -> int | None:
    """Return the pgvector column dimension for document_chunks.embedding (PostgreSQL only)."""
    settings = get_settings()
    if not settings.is_postgres:
        return None
    try:
        from sqlalchemy import text

        raw = db.execute(
            text(
                "SELECT format_type(a.atttypid, a.atttypmod) "
                "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                "WHERE c.relname = 'document_chunks' AND a.attname = 'embedding' "
                "AND pg_table_is_visible(c.oid) "
                "AND a.attnum > 0 AND NOT a.attisdropped LIMIT 1"
            )
        ).scalar()
    except Exception:
        logger.warning("Could not inspect stored embedding dimension", exc_info=True)
        return None
    match = re.search(r"\((\d+)\)", str(raw or ""))
    return int(match.group(1)) if match else None


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) != len(b):
        n = min(len(a), len(b))
        a = a[:n]
        b = b[:n]
    dot = sum(map(mul, a, b))
    na = sum(map(mul, a, a))
    nb = sum(map(mul, b, b))
    denom = math.sqrt(na * nb)
    if denom <= 1e-12:
        return 0.0
    return dot / denom
