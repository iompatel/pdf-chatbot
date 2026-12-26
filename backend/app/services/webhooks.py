from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Webhook, WebhookDelivery, utcnow
from app.services.runtime_config import decrypt_secret
from app.services.url_safety import pin_public_url

logger = logging.getLogger(__name__)


def _signature(secret: str, body: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()


def deliver_webhook(db: Session, hook: Webhook, *, event: str, payload: dict, max_attempts: int = 3) -> WebhookDelivery:
    body = json.dumps(
        {"event": event, "data": payload, "timestamp": int(time.time())},
        separators=(",", ":"),
    )
    delivery = WebhookDelivery(
        webhook_id=hook.id,
        event=event,
        payload_json=payload,
        attempts=0,
        success=False,
        created_at=utcnow(),
    )
    db.add(delivery)
    db.flush()
    try:
        target_url, pin_headers, extensions = pin_public_url(hook.url, allow_http=False)
    except ValueError as exc:
        delivery.response_excerpt = f"Blocked URL: {exc}"[:300]
        delivery.status_code = None
        return delivery
    raw_secret = hook.secret_encrypted or ""
    secret = decrypt_secret(raw_secret)
    if not secret:
        delivery.response_excerpt = "Webhook signing secret is unavailable; delivery blocked."
        db.flush()
        return delivery
    headers = {
        "Content-Type": "application/json",
        "X-PDFChat-Event": event,
        "X-PDFChat-Signature": _signature(secret, body),
        **pin_headers,
    }
    for attempt in range(max_attempts):
        delivery.attempts = attempt + 1
        try:
            with httpx.Client(timeout=5.0, follow_redirects=False) as client:
                with client.stream(
                    "POST",
                    target_url,
                    content=body,
                    headers=headers,
                    extensions=extensions or None,
                ) as response:
                    delivery.status_code = response.status_code
                    excerpt = bytearray()
                    for chunk in response.iter_raw():
                        if not chunk:
                            continue
                        excerpt.extend(chunk[: max(0, 300 - len(excerpt))])
                        if len(excerpt) >= 300:
                            break
                    delivery.response_excerpt = excerpt.decode("utf-8", errors="replace")[:300]
            delivery.success = delivery.status_code is not None and 200 <= delivery.status_code < 300
            if delivery.success:
                break
        except Exception as exc:
            delivery.status_code = None
            delivery.response_excerpt = str(exc)[:300]
        if attempt < max_attempts - 1:
            time.sleep(0.2 * (2**attempt))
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
    """Deliver a webhook event in a daemon thread so API responses are never blocked."""

    def deliver() -> None:
        try:
            from app.core.db import SessionLocal

            db = SessionLocal()
            try:
                dispatch_event(db, user_id=user_id, event=event, payload=payload)
                db.commit()
            finally:
                db.close()
        except Exception:
            logger.debug("Webhook event dispatch failed", exc_info=True)

    threading.Thread(target=deliver, name="pdfchat-webhook", daemon=True).start()
