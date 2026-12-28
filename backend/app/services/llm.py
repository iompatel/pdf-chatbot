from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_COOLDOWN_SECONDS = 60.0
_COMPLETION_CACHE_MAX = 128


class LLMError(Exception):
    """Raised when the configured language-model provider fails."""


class LLMAdapter:
    """Provider-agnostic chat adapter with pooled HTTP keep-alive, fallback model
    circuit breaking (load-balancer failover), and bounded deterministic caching.
    """

    def __init__(self) -> None:
        import httpx
        from openai import OpenAI

        settings = get_settings()
        timeout_s = max(10.0, float(getattr(settings, "llm_timeout_s", 45.0) or 45.0))
        self.model = settings.llm_model.strip()
        raw_fallbacks = getattr(settings, "llm_fallback_models", "") or ""
        extras = [m.strip() for m in raw_fallbacks.split(",") if m.strip() and m.strip() != self.model]
        self.models: list[str] = [self.model, *dict.fromkeys(extras)]
        self._http_client = httpx.Client(
            timeout=httpx.Timeout(timeout_s, connect=5.0, read=timeout_s, write=15.0, pool=5.0),
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=30.0),
        )
        self.client = OpenAI(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            http_client=self._http_client,
            max_retries=1,
        )
        self._state_lock = threading.Lock()
        self._cooldown_until: dict[str, float] = {}
        self._cache_ttl = max(0.0, float(getattr(settings, "llm_cache_ttl_s", 120.0) or 0.0))
        self._cache: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def close(self) -> None:
        for obj in (self.client, self._http_client):
            close_fn = getattr(obj, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    logger.debug("Ignoring error closing LLM client", exc_info=True)

    def _ordered_models(self) -> list[str]:
        now = time.monotonic()
        with self._state_lock:
            healthy = [m for m in self.models if self._cooldown_until.get(m, 0.0) <= now]
        return healthy if healthy else list(self.models)

    def _mark_failed(self, model: str) -> None:
        with self._state_lock:
            self._cooldown_until[model] = time.monotonic() + _COOLDOWN_SECONDS

    def _mark_healthy(self, model: str) -> None:
        with self._state_lock:
            self._cooldown_until.pop(model, None)

    def _cache_key(self, model: str, messages: list[dict[str, Any]], max_tokens: int) -> str:
        raw = json.dumps({"m": model, "max": max_tokens, "msg": messages}, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1400,
    ) -> Iterator[str]:
        last_exc: Exception | None = None
        for model in self._ordered_models():
            stream = None
            emitted_any = False
            try:
                stream = self.client.chat.completions.create(
                    model=model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=temperature,
                    max_tokens=max_tokens,
                    stream=True,
                )
                for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta
                    piece = getattr(delta, "content", None)
                    if piece:
                        emitted_any = True
                        yield piece
                self._mark_healthy(model)
                return
            except Exception as exc:  # pragma: no cover - network/provider dependent
                last_exc = exc
                self._mark_failed(model)
                logger.warning("LLM streaming failed on model=%s (%s); trying fallback", model, type(exc).__name__)
                if emitted_any:
                    raise LLMError("The AI provider stream was interrupted.") from exc
            finally:
                if stream is not None:
                    close_fn = getattr(stream, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            logger.debug("Ignoring error closing LLM stream", exc_info=True)
        raise LLMError("The AI provider request failed.") from last_exc

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 500,
    ) -> str:
        use_cache = self._cache_ttl > 0 and temperature == 0.0
        primary_key = self._cache_key(self.model, messages, max_tokens) if use_cache else ""
        if use_cache:
            now = time.monotonic()
            with self._state_lock:
                entry = self._cache.get(primary_key)
                if entry is not None and entry[0] > now:
                    self._cache.move_to_end(primary_key)
                    return entry[1]
                if entry is not None:
                    self._cache.pop(primary_key, None)

        last_exc: Exception | None = None
        for model in self._ordered_models():
            try:
                response = self.client.chat.completions.create(
                    model=model,
                    messages=messages,  # type: ignore[arg-type]
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
                text = response.choices[0].message.content or ""
                self._mark_healthy(model)
                if use_cache and text:
                    with self._state_lock:
                        self._cache[primary_key] = (time.monotonic() + self._cache_ttl, text)
                        self._cache.move_to_end(primary_key)
                        while len(self._cache) > _COMPLETION_CACHE_MAX:
                            self._cache.popitem(last=False)
                return text
            except Exception as exc:  # pragma: no cover
                last_exc = exc
                self._mark_failed(model)
                logger.warning("LLM completion failed on model=%s (%s); trying fallback", model, type(exc).__name__)
        raise LLMError("The AI provider request failed.") from last_exc


_llm: LLMAdapter | None = None
_llm_lock = threading.Lock()


def get_llm() -> LLMAdapter | None:
    global _llm
    settings = get_settings()
    if not settings.llm_enabled:
        return None
    if _llm is not None:
        return _llm
    with _llm_lock:
        if _llm is None:
            _llm = LLMAdapter()
        return _llm


def reset_llm() -> None:
    global _llm
    with _llm_lock:
        old = _llm
        _llm = None
    if old is not None:
        old.close()
