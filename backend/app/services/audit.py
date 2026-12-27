from __future__ import annotations

import dataclasses
import re
from datetime import date, datetime
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from app.models import AuditLog, User, utcnow

REDACTED = "[REDACTED]"

# Keys whose values must never be persisted in the audit trail.
_SENSITIVE_KEY_RE = re.compile(
    r"(password|passwd|passphrase|secret|api[_-]?key|authorization|cookie|private[_-]?key|"
    r"credential|token_hash|refresh_token|access_token|reset_token|id_token|session_token|"
    r"recovery[_-]?codes?|totp(?:[_-]?(?:code|uri|secret|seed|key))?|\btotp\b|"
    r"service[_-]?account|csrf|mfa[_-]?code|\botp(?:[_-]?code)?\b|"
    r"^token$|^tokens?[_-]|(^|[_-])token$)",
    re.IGNORECASE,
)
_SECRET_VALUE_RE = re.compile(r"(?:nvapi-|sk-)[A-Za-z0-9_\-]{6,}")


def _is_sensitive_key(key: Any) -> bool:
    return bool(_SENSITIVE_KEY_RE.search(str(key)))


def redact(value: Any) -> Any:
    """Recursively replace values stored under secret-looking keys."""
    if isinstance(value, dict):
        return {
            key: REDACTED if _is_sensitive_key(key) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [redact(item) for item in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return redact(dataclasses.asdict(value))
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return redact(model_dump())
        except Exception:
            return REDACTED
    if isinstance(value, (bytes, bytearray)):
        return "[BINARY]"
    if isinstance(value, str):
        return _SECRET_VALUE_RE.sub(REDACTED, value)
    if isinstance(value, (int, float, bool, datetime, date)) or value is None:
        return value
    return _SECRET_VALUE_RE.sub(REDACTED, str(value))


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def sanitize_snapshot(snapshot: Any) -> Any:
    if snapshot is None:
        return None
    return _jsonable(redact(snapshot))


def _request_ip(request: Request | None) -> str | None:
    if request is None:
        return None
    from app.api.deps import client_ip

    return client_ip(request)


def record_audit(
    db: Session,
    *,
    actor: User | None,
    action: str,
    target_type: str,
    target_id: str | None = None,
    before: Any = None,
    after: Any = None,
    request: Request | None = None,
    actor_email: str | None = None,
) -> AuditLog:
    """Add an immutable audit log row (committed with the caller's transaction)."""
    entry = AuditLog(
        actor_user_id=actor.id if actor is not None else None,
        actor_email=(actor.email if actor is not None else actor_email),
        action=action[:100],
        target_type=target_type[:64],
        target_id=str(target_id)[:64] if target_id is not None else None,
        before_json=sanitize_snapshot(before),
        after_json=sanitize_snapshot(after),
        ip_address=_request_ip(request),
        user_agent=(request.headers.get("user-agent") or "")[:500] if request is not None else None,
        created_at=utcnow(),
    )
    db.add(entry)
    return entry


def audit_out(entry: AuditLog) -> dict[str, Any]:
    from app.serializers import iso

    return {
        "id": entry.id,
        "actor_user_id": entry.actor_user_id,
        "actor_email": entry.actor_email,
        "action": entry.action,
        "target_type": entry.target_type,
        "target_id": entry.target_id,
        "before_json": entry.before_json,
        "after_json": entry.after_json,
        "ip_address": entry.ip_address,
        "user_agent": entry.user_agent,
        "created_at": iso(entry.created_at),
    }
