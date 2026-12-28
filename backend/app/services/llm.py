from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """Raised when the configured language-model provider fails."""


class LLMAdapter:
    """Provider-agnostic chat adapter over the OpenAI-compatible protocol."""

    def __init__(self) -> None:
        from openai import OpenAI

        settings = get_settings()
        self.model = settings.llm_model
        self.client = OpenAI(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            timeout=90.0,
            max_retries=1,
        )

    def close(self) -> None:
        close_fn = getattr(self.client, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                logger.debug("Ignoring error closing LLM client", exc_info=True)

    def stream_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1400,
    ) -> Iterator[str]:
        stream = None
        try:
            stream = self.client.chat.completions.create(
                model=self.model,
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
                    yield piece
        except Exception as exc:  # pragma: no cover - network/provider dependent
            logger.warning("LLM provider streaming failed: %s", type(exc).__name__)
            raise LLMError("The AI provider request failed.") from exc
        finally:
            if stream is not None:
                close_fn = getattr(stream, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        logger.debug("Ignoring error closing LLM stream", exc_info=True)

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.0,
        max_tokens: int = 500,
    ) -> str:
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,  # type: ignore[arg-type]
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return response.choices[0].message.content or ""
        except Exception as exc:  # pragma: no cover
            logger.warning("LLM provider completion failed: %s", type(exc).__name__)
            raise LLMError("The AI provider request failed.") from exc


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
