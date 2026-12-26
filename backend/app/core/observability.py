from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("app.request")

_lock = threading.Lock()
_request_counts: dict[tuple[str, str, int], int] = defaultdict(int)
_request_durations: dict[tuple[str, str], float] = defaultdict(float)
_request_duration_counts: dict[tuple[str, str], int] = defaultdict(int)
_error_counts: dict[str, int] = defaultdict(int)
_rag_operations: dict[tuple[str, str], int] = defaultdict(int)
_rag_durations: dict[tuple[str, str], float] = defaultdict(float)
_rag_events: dict[str, int] = defaultdict(int)


def normalize_metric_path(path: str) -> str:
    """Collapse identifier-like path segments so metric label cardinality stays bounded."""
    parts = []
    for segment in path.split("/"):
        if not segment:
            parts.append(segment)
            continue
        cleaned = segment.split(".", 1)[0]
        looks_like_id = (
            len(cleaned) >= 16
            or (len(cleaned) >= 8 and all(c in "0123456789abcdefABCDEF-" for c in cleaned))
            or cleaned.isdigit()
        )
        parts.append("{id}" if looks_like_id else segment)
    return "/".join(parts)


def observe_request(method: str, path: str, status_code: int, duration: float) -> None:
    with _lock:
        _request_counts[(method, path, int(status_code))] += 1
        _request_durations[(method, path)] += float(duration)
        _request_duration_counts[(method, path)] += 1
        if status_code >= 500:
            _error_counts[path] += 1


def observe_operation(name: str, duration: float, outcome: str = "ok") -> None:
    """Record one timed RAG pipeline operation (embedding, retrieval, rerank, ...)."""
    with _lock:
        _rag_operations[(name, outcome)] += 1
        _rag_durations[(name, outcome)] += float(duration)


def record_event(name: str, amount: int = 1) -> None:
    """Increment a RAG pipeline counter (refusals, provider fallbacks, ...)."""
    with _lock:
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
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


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
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        request_id = headers.get("x-request-id") or uuid.uuid4().hex[:16]
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.perf_counter()
        status_code = 500
        path = scope.get("path", "/verify")
        method = scope.get("method", "GET").upper()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 500))
                existing = {k.lower() for k, _ in message.get("headers", [])}
                if b"x-request-id" not in existing:
                    message.setdefault("headers", []).append((b"x-request-id", request_id.encode("latin-1")))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            duration = time.perf_counter() - started
            # Normalize IDs out of the label so path cardinality stays bounded.
            label_path = normalize_metric_path(path if len(path) < 120 else "/<long-path>")
            if status_code == 404:
                label_path = "/{not_found}"
            observe_request(method, label_path, status_code, duration)
            if path not in {"/metrics", "/health"}:
                logger.info(
                    json.dumps(
                        {
                            "event": "request",
                            "request_id": request_id,
                            "method": method,
                            "path": label_path,
                            "status": status_code,
                            "duration_ms": round(duration * 1000, 2),
                        },
                        separators=(",", ":"),
                    )
                )


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
