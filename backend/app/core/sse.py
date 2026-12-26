from __future__ import annotations

import json
import re
from typing import Any

_NEWLINE_RE = re.compile(r"[\r\n]+")


def _clean_field(value: str) -> str:
    return _NEWLINE_RE.sub(" ", str(value))


def sse_line(event: str | None, data: Any) -> str:
    """Format one Server-Sent Event frame. JSON encoding guarantees a single `data:` line."""
    lines: list[str] = []
    if event:
        lines.append(f"event: {_clean_field(event)}")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    lines.append(f"data: {payload}")
    return "\n".join(lines) + "\n\n"


def sse_comment(text: str = "keepalive") -> str:
    return f": {_clean_field(text)}\n\n"


SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
}
