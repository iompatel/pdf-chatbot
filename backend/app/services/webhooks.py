from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Webhook, WebhookDelivery, utcnow
from app.services.runtime_config import decrypt_secret
from app.services.url_safety import pin_public_url

logger = logging.getLogger(__name__)

_WEBHOOK_MAX_WORKERS = 4
_WEBHOOK_MAX_PENDING = 64
_pool_lock = threading.Lock()
_webhook_pool: ThreadPoolExecutor | None = None
_pending_semaphore = threading.BoundedSemaphore(_WEBHOOK_MAX_PENDING)


def _get_webhook_pool() -> ThreadPoolExecutor:
    global _webhook_pool
    with _pool_lock:
        if _webhook_pool is None:
            _webhook_pool = ThreadPoolExecutor(
                max_workers=_WEBHOOK_MAX_WORKERS,
                thread_name_prefix="pdfchat-webhook",
            )
        return _webhook_pool


def shutdown_webhook_pool(*, wait: bool = False) -> None:
    global _webhook_pool
    with _pool_lock:
        pool = _webhook_pool
        _webhook_pool = None
    if pool is not None:
        pool.shutdown(wait=wait, cancel_futures=True)


def _signature(secret: str, body: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()


def _send_webhook_http(
    *,
    url: str,
    raw_secret: str,
    event: str,
    payload: dict,
    max_attempts: int = 3,
) -> dict:
    """Perform outbound webhook HTTP delivery with no database session held."""
    body = json.dumps(
        {"event": event, "data": payload, "timestamp": int(time.time())},
        separators=(",", ":"),
    )
    result = {
        "attempts": 0,
        "success": False,
        "status_code": None,
        "response_excerpt": None,
    }
    try:
        target_url, pin_headers, extensions = pin_public_url(url, allow_http=False)
    except ValueError as exc:
        result["response_excerpt"] = f"Blocked URL: {exc}"[:300]
        return result
    secret = decrypt_secret(raw_secret or "")
    if not secret:
        result["response_excerpt"] = "Webhook signing secret is unavailable; delivery blocked."
        return result
    headers = {
        "Content-Type": "application/json",
        "X-PDFChat-Event": event,
        "X-PDFChat-Signature": _signature(secret, body),
        **pin_headers,
    }
    attempts = max(1, int(max_attempts))
    # Reuse a single HTTP client across retries for this pinned target host/SNI so
    # retries keep-alive cleanly without risking cross-host virtual-host reuse.
    with httpx.Client(timeout=5.0, follow_redirects=False) as client:
        for attempt in range(attempts):
            result["attempts"] = attempt + 1
            try:
                with client.stream(
                    "POST",
                    target_url,
                    content=body,
                    headers=headers,
                    extensions=extensions or None,
                ) as response:
                    result["status_code"] = response.status_code
                    excerpt = bytearray()
                    for chunk in response.iter_raw():
                        if not chunk:
                            continue
                        excerpt.extend(chunk[: max(0, 300 - len(excerpt))])
                        if len(excerpt) >= 300:
                            break
                    result["response_excerpt"] = excerpt.decode("utf-8", errors="replace")[:300]
                result["success"] = result["status_code"] is not None and 200 <= result["status_code"] < 300
                if result["success"]:
                    break
            except Exception as exc:
                result["status_code"] = None
                result["response_excerpt"] = str(exc)[:300]
            if attempt < attempts - 1:
                time.sleep(0.2 * (2**attempt))
    return result


def deliver_webhook(db: Session, hook: Webhook, *, event: str, payload: dict, max_attempts: int = 3) -> WebhookDelivery:
    outcome = _send_webhook_http(
        url=hook.url,
        raw_secret=hook.secret_encrypted or "",
        event=event,
        payload=payload,
        max_attempts=max_attempts,
    )
    delivery = WebhookDelivery(
        webhook_id=hook.id,
        event=event,
        payload_json=payload,
        attempts=outcome["attempts"],
        success=outcome["success"],
        status_code=outcome["status_code"],
        response_excerpt=outcome["response_excerpt"],
        created_at=utcnow(),
    )
    db.add(delivery)
    db.flush()
    return delivery


def dispatch_event(db: Session, *, user_id: str, event: str, payload: dict) -> int:
    hooks = db.scalars(
        select(Webhook).where(Webhook.user_id == user_id, Webhook.is_active.is_(True))
    ).all()
    delivered = 0
    for hook in hooks:
        events = hook.events or []
        if events and event not in events:
            continue
        try:
            deliver_webhook(db, hook, event=event, payload=payload)
            delivered += 1
        except Exception:
            logger.exception("Webhook delivery failed for %s", hook.id)
    return delivered


def dispatch_event_async(user_id: str, event: str, payload: dict) -> None:
    """Deliver a webhook event via a bounded worker pool without holding DB sessions during I/O."""
    if not _pending_semaphore.acquire(blocking=False):
        logger.warning("Webhook delivery queue full; dropping event '%s' for user %s", event, user_id)
        return

    def deliver() -> None:
        try:
            from app.core.db import SessionLocal

            db = SessionLocal()
            try:
                rows = db.scalars(
                    select(Webhook).where(Webhook.user_id == user_id, Webhook.is_active.is_(True))
                ).all()
                targets = [
                    (hook.id, hook.url, hook.secret_encrypted or "")
                    for hook in rows
                    if not (hook.events or []) or event in (hook.events or [])
                ]
            finally:
                db.close()

            if not targets:
                return

            outcomes: list[tuple[str, dict]] = []
            for hook_id, url, raw_secret in targets:
                try:
                    outcome = _send_webhook_http(
                        url=url,
                        raw_secret=raw_secret,
                        event=event,
                        payload=payload,
                    )
                    outcomes.append((hook_id, outcome))
                except Exception:
                    logger.exception("Webhook delivery failed for %s", hook_id)

            if not outcomes:
                return

            write_db = SessionLocal()
            try:
                now = utcnow()
                write_db.add_all(
                    [
                        WebhookDelivery(
                            webhook_id=hook_id,
                            event=event,
                            payload_json=payload,
                            attempts=outcome["attempts"],
                            success=outcome["success"],
                            status_code=outcome["status_code"],
                            response_excerpt=outcome["response_excerpt"],
                            created_at=now,
                        )
                        for hook_id, outcome in outcomes
                    ]
                )
                write_db.commit()
            finally:
                write_db.close()
        except Exception:
            logger.debug("Webhook event dispatch failed", exc_info=True)
        finally:
            _pending_semaphore.release()

    try:
        _get_webhook_pool().submit(deliver)
    except Exception:
        _pending_semaphore.release()
        logger.debug("Could not submit webhook task to pool", exc_info=True)
