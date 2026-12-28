from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("app.request")

_ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_MAX_METRIC_PATHS = 500
_MAX_GENERIC_SERIES = 200

_lock = threading.Lock()
_request_counts: dict[tuple[str, str, int], int] = defaultdict(int)
_request_durations: dict[tuple[str, str], float] = defaultdict(float)
_request_duration_counts: dict[tuple[str, str], int] = defaultdict(int)
_error_counts: dict[str, int] = defaultdict(int)
_rag_operations: dict[tuple[str, str], int] = defaultdict(int)
_rag_durations: dict[tuple[str, str], float] = defaultdict(float)
_rag_events: dict[str, int] = defaultdict(int)


@lru_cache(maxsize=1024)
def normalize_metric_path(path: str) -> str:
    """Collapse identifier-like path segments so metric label cardinality stays bounded."""
    parts = []
    for segment in path.split("/"):
        if not segment:
            parts.append(segment)
            continue
        cleaned = segment.split(".", 1)[0]
        digit_count = sum(1 for c in cleaned if c.isdigit())
        looks_like_id = (
            len(cleaned) >= 16
            or (len(cleaned) >= 8 and all(c in "0123456789abcdefABCDEF-" for c in cleaned))
            or (len(cleaned) >= 8 and digit_count >= 2)
            or cleaned.isdigit()
        )
        parts.append("{id}" if looks_like_id else segment)
    return "/".join(parts)


def _normalize_method(method: str) -> str:
    upper = (method or "GET").upper()
    return upper if upper in _ALLOWED_METHODS else "OTHER"


def observe_request(method: str, path: str, status_code: int, duration: float) -> None:
    label_method = _normalize_method(method)
    with _lock:
        if (label_method, path) not in _request_durations and len(_request_durations) >= _MAX_METRIC_PATHS:
            path = "/{other}"
        _request_counts[(label_method, path, int(status_code))] += 1
        _request_durations[(label_method, path)] += float(duration)
        _request_duration_counts[(label_method, path)] += 1
        if status_code >= 500:
            if path not in _error_counts and len(_error_counts) >= _MAX_METRIC_PATHS:
                path = "/{other}"
            _error_counts[path] += 1


def observe_operation(name: str, duration: float, outcome: str = "ok") -> None:
    """Record one timed RAG pipeline operation (embedding, retrieval, rerank, ...)."""
    with _lock:
        key = (name, outcome)
        if key not in _rag_operations and len(_rag_operations) >= _MAX_GENERIC_SERIES:
            key = ("other", "other")
        _rag_operations[key] += 1
        _rag_durations[key] += float(duration)


def record_event(name: str, amount: int = 1) -> None:
    """Increment a RAG pipeline counter (refusals, provider fallbacks, ...)."""
    with _lock:
        if name not in _rag_events and len(_rag_events) >= _MAX_GENERIC_SERIES:
            name = "other"
        _rag_events[name] += int(amount)


def reset_metrics() -> None:
    with _lock:
        _request_counts.clear()
        _request_durations.clear()
        _request_duration_counts.clear()
        _error_counts.clear()
        _rag_operations.clear()
        _rag_durations.clear()
        _rag_events.clear()


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")


def render_prometheus() -> str:
    with _lock:
        counts = dict(_request_counts)
        durations = dict(_request_durations)
        duration_counts = dict(_request_duration_counts)
        errors = dict(_error_counts)
        ops = dict(_rag_operations)
        op_durations = dict(_rag_durations)
        events = dict(_rag_events)
    lines = [
        "# HELP pdfchat_http_requests_total Total HTTP requests processed.",
        "# TYPE pdfchat_http_requests_total counter",
    ]
    for (method, path, status_code), count in sorted(counts.items()):
        label_path = _escape_label(path)
        lines.append(
            f'pdfchat_http_requests_total{{method="{_escape_label(method)}",path="{label_path}",status="{status_code}"}} {count}'
        )
    lines.extend(
        [
            "# HELP pdfchat_http_request_duration_seconds_sum Total request duration in seconds.",
            "# TYPE pdfchat_http_request_duration_seconds_sum counter",
        ]
    )
    for (method, path), total in sorted(durations.items()):
        lines.append(
            f'pdfchat_http_request_duration_seconds_sum{{method="{_escape_label(method)}",path="{_escape_label(path)}"}} {total:.6f}'
        )
    lines.extend(
        [
            "# HELP pdfchat_http_request_duration_seconds_count Request count for duration average.",
            "# TYPE pdfchat_http_request_duration_seconds_count counter",
        ]
    )
    for (method, path), _total in sorted(durations.items()):
        count = duration_counts.get((method, path), 0)
        lines.append(
            f'pdfchat_http_request_duration_seconds_count{{method="{_escape_label(method)}",path="{_escape_label(path)}"}} {count}'
        )
    lines.extend(
        [
            "# HELP pdfchat_http_errors_total Total 5xx errors by path.",
            "# TYPE pdfchat_http_errors_total counter",
        ]
    )
    for path, count in sorted(errors.items()):
        lines.append(f'pdfchat_http_errors_total{{path="{_escape_label(path)}"}} {count}')
    lines.extend(
        [
            "# HELP pdfchat_rag_operation_seconds_sum Total time spent in RAG pipeline operations.",
            "# TYPE pdfchat_rag_operation_seconds_sum counter",
        ]
    )
    for (name, outcome), total in sorted(op_durations.items()):
        lines.append(
            f'pdfchat_rag_operation_seconds_sum{{operation="{_escape_label(name)}",outcome="{_escape_label(outcome)}"}} {total:.6f}'
        )
    lines.extend(
        [
            "# HELP pdfchat_rag_operation_seconds_count Number of RAG pipeline operations.",
            "# TYPE pdfchat_rag_operation_seconds_count counter",
        ]
    )
    for (name, outcome), count in sorted(ops.items()):
        lines.append(
            f'pdfchat_rag_operation_seconds_count{{operation="{_escape_label(name)}",outcome="{_escape_label(outcome)}"}} {count}'
        )
    lines.extend(
        [
            "# HELP pdfchat_rag_events_total RAG pipeline events (refusals, provider fallbacks, ...).",
            "# TYPE pdfchat_rag_events_total counter",
        ]
    )
    for event, count in sorted(events.items()):
        lines.append(f'pdfchat_rag_events_total{{event="{_escape_label(event)}"}} {count}')
    return "\n".join(lines) + "\n"


class ObservabilityMiddleware:
    """Adds X-Request-ID, structured access logs, and in-process Prometheus metrics."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming_id = ""
        for raw_key, raw_value in scope.get("headers", []):
            if raw_key.lower() == b"x-request-id":
                incoming_id = raw_value.decode("latin-1").strip()
                break
        request_id = incoming_id if _REQUEST_ID_RE.fullmatch(incoming_id) else uuid.uuid4().hex[:16]
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.perf_counter()
        status_code = 500
        path = scope.get("path", "/verify")
        method = _normalize_method(scope.get("method", "GET"))

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 500))
                raw_headers = message.get("headers")
                if raw_headers is None:
                    raw_headers = []
                    message["headers"] = raw_headers
                if not any(k.lower() == b"x-request-id" for k, _ in raw_headers):
                    raw_headers.append((b"x-request-id", request_id.encode("latin-1")))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration = time.perf_counter() - started
            # Normalize IDs out of the label so path cardinality stays bounded.
            if status_code in {404, 405}:
                label_path = "/{not_found}"
            elif len(path) < 120:
                label_path = normalize_metric_path(path)
            else:
                label_path = "/<long-path>"
            observe_request(method, label_path, status_code, duration)
            if path not in {"/metrics", "/health", "/livez"}:
                event_payload = {
                    "event": "request",
                    "request_id": request_id,
                    "method": method,
                    "path": label_path,
                    "status": status_code,
                    "duration_ms": round(duration * 1000, 2),
                }
                logger.info(
                    json.dumps(event_payload, separators=(",", ":")),
                    extra={"structured": event_payload},
                )


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        structured = getattr(record, "structured", None)
        payload: dict[str, object] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
        }
        if isinstance(structured, dict):
            payload.update(structured)
        else:
            payload["message"] = record.getMessage()
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
