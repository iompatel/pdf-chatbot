from __future__ import annotations

import itertools
import json
import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

_MAX_SUBSCRIBERS_PER_USER = 8
_MAX_GLOBAL_SUBSCRIBERS = 256
_QUEUE_MAXSIZE = 64
_REDIS_EVENTS_CHANNEL = "pdfchat:events"
_REDIS_PUB_QUEUE_MAXSIZE = 256
_REDIS_PUB_COOLDOWN_SECONDS = 30.0


@dataclass(frozen=True)
class RealtimeEvent:
    id: str
    event: str
    user_id: str
    data: dict[str, Any]
    ts: float

    def to_sse(self) -> str:
        payload = json.dumps(
            {
                "type": self.event,
                "ts": int(self.ts * 1000),
                **self.data,
            },
            separators=(",", ":"),
            default=str,
        )
        return f"id: {self.id}\nevent: {self.event}\ndata: {payload}\n\n"


class EventBus:
    """Thread-safe bounded in-process pub-sub bus scoped strictly by user_id."""

    def __init__(
        self,
        *,
        max_per_user: int = _MAX_SUBSCRIBERS_PER_USER,
        max_global: int = _MAX_GLOBAL_SUBSCRIBERS,
        queue_size: int = _QUEUE_MAXSIZE,
    ) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, list[queue.Queue[RealtimeEvent]]] = {}
        self._total = 0
        self._counter = itertools.count(1)
        self._max_per_user = max_per_user
        self._max_global = max_global
        self._queue_size = queue_size
        self.instance_id = uuid.uuid4().hex

    @property
    def active_connections(self) -> int:
        with self._lock:
            return self._total

    def subscribe(self, user_id: str) -> queue.Queue[RealtimeEvent] | None:
        with self._lock:
            user_queues = self._subscribers.get(user_id)
            if self._total >= self._max_global:
                return None
            if user_queues is not None and len(user_queues) >= self._max_per_user:
                return None
            q: queue.Queue[RealtimeEvent] = queue.Queue(maxsize=self._queue_size)
            self._subscribers.setdefault(user_id, []).append(q)
            self._total += 1
            return q

    def unsubscribe(self, user_id: str, q: queue.Queue[RealtimeEvent]) -> None:
        with self._lock:
            user_queues = self._subscribers.get(user_id)
            if not user_queues:
                return
            try:
                user_queues.remove(q)
                self._total = max(0, self._total - 1)
            except ValueError:
                return
            if not user_queues:
                self._subscribers.pop(user_id, None)

    def build_event(
        self,
        user_id: str,
        event_type: str,
        data: dict[str, Any] | None = None,
        *,
        event_id: str | None = None,
        ts: float | None = None,
    ) -> RealtimeEvent | None:
        if not user_id or not event_type:
            return None
        return RealtimeEvent(
            id=event_id or f"{int(time.time() * 1000)}-{next(self._counter)}",
            event=event_type,
            user_id=user_id,
            data=dict(data or {}),
            ts=float(ts) if ts is not None else time.time(),
        )

    def deliver(self, event: RealtimeEvent) -> int:
        with self._lock:
            targets = list(self._subscribers.get(event.user_id, ()))
        delivered = 0
        for q in targets:
            try:
                q.put_nowait(event)
                delivered += 1
            except queue.Full:
                # Drop oldest event so a slow client never stalls ingestion/API threads.
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(event)
                    delivered += 1
                except queue.Full:
                    pass
        return delivered

    def publish(self, user_id: str, event_type: str, data: dict[str, Any] | None = None) -> int:
        event = self.build_event(user_id, event_type, data)
        if event is None:
            return 0
        return self.deliver(event)

    def reset_for_tests(self) -> None:
        with self._lock:
            self._subscribers.clear()
            self._total = 0


event_bus = EventBus()

_bridge_lock = threading.Lock()
_bridge_stop = threading.Event()
_bridge_thread: threading.Thread | None = None
_bridge_url = ""
_redis_pub_client: Any = None
_redis_pub_url = ""
_redis_pub_lock = threading.Lock()
_redis_pub_queue: queue.Queue[tuple[str, RealtimeEvent]] = queue.Queue(
    maxsize=_REDIS_PUB_QUEUE_MAXSIZE
)
_redis_pub_stop = threading.Event()
_redis_pub_thread: threading.Thread | None = None
_redis_pub_cooldown_until = 0.0


def _redis_publish(url: str, event: RealtimeEvent) -> None:
    """Best-effort cross-replica fan-out with tight timeouts and a failure circuit breaker."""
    global _redis_pub_client, _redis_pub_url, _redis_pub_cooldown_until
    now = time.monotonic()
    with _redis_pub_lock:
        if now < _redis_pub_cooldown_until:
            return
    import redis  # type: ignore[import-not-found]

    payload = json.dumps(
        {
            "origin": event_bus.instance_id,
            "id": event.id,
            "event": event.event,
            "user_id": event.user_id,
            "data": event.data,
            "ts": event.ts,
        },
        separators=(",", ":"),
        default=str,
    )
    with _redis_pub_lock:
        if _redis_pub_client is None or _redis_pub_url != url:
            if _redis_pub_client is not None:
                try:
                    _redis_pub_client.close()
                except Exception:
                    pass
            _redis_pub_client = redis.Redis.from_url(
                url, decode_responses=True, socket_connect_timeout=0.5, socket_timeout=0.75
            )
            _redis_pub_url = url
        client = _redis_pub_client
    try:
        client.publish(_REDIS_EVENTS_CHANNEL, payload)
        with _redis_pub_lock:
            _redis_pub_cooldown_until = 0.0
    except Exception:
        with _redis_pub_lock:
            _redis_pub_cooldown_until = time.monotonic() + _REDIS_PUB_COOLDOWN_SECONDS
            if _redis_pub_client is client:
                try:
                    client.close()
                except Exception:
                    pass
                _redis_pub_client = None
                _redis_pub_url = ""
        raise


def _redis_publish_loop() -> None:
    while not _redis_pub_stop.is_set():
        try:
            url, event = _redis_pub_queue.get(timeout=0.5)
        except queue.Empty:
            continue
        with _redis_pub_lock:
            if time.monotonic() < _redis_pub_cooldown_until:
                continue
        try:
            _redis_publish(url, event)
        except Exception:
            logger.debug("Ignoring Redis realtime publish failure for %s", event.event, exc_info=True)


def _enqueue_redis_publish(url: str, event: RealtimeEvent) -> None:
    """Queue a Redis fan-out event without blocking the request thread."""
    global _redis_pub_thread
    with _redis_pub_lock:
        if time.monotonic() < _redis_pub_cooldown_until:
            return
        if _redis_pub_thread is None or not _redis_pub_thread.is_alive():
            _redis_pub_stop.clear()
            _redis_pub_thread = threading.Thread(
                target=_redis_publish_loop,
                name="pdfchat-events-pub",
                daemon=True,
            )
            _redis_pub_thread.start()
    try:
        _redis_pub_queue.put_nowait((url, event))
    except queue.Full:
        # Drop oldest queued fan-out event so request paths never stall or grow unbounded.
        try:
            _redis_pub_queue.get_nowait()
        except queue.Empty:
            pass
        try:
            _redis_pub_queue.put_nowait((url, event))
        except queue.Full:
            pass


def _handle_redis_payload(raw: Any) -> None:
    if not isinstance(raw, str) or not raw:
        return
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        return
    if not isinstance(obj, dict) or obj.get("origin") == event_bus.instance_id:
        return
    user_id = obj.get("user_id")
    event_type = obj.get("event")
    if not isinstance(user_id, str) or not isinstance(event_type, str) or not user_id or not event_type:
        return
    data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
    raw_ts = obj.get("ts")
    try:
        ts = float(raw_ts) if raw_ts is not None else time.time()
    except (TypeError, ValueError):
        ts = time.time()
    event_id = obj.get("id") if isinstance(obj.get("id"), str) else None
    event = event_bus.build_event(user_id, event_type, data, event_id=event_id, ts=ts)
    if event is not None:
        event_bus.deliver(event)


def _redis_bridge_loop(url: str) -> None:
    try:
        import redis  # type: ignore[import-not-found]
    except Exception:
        return
    while not _bridge_stop.is_set():
        client = None
        pubsub = None
        try:
            client = redis.Redis.from_url(
                url, decode_responses=True, socket_connect_timeout=2.0, socket_timeout=5.0
            )
            pubsub = client.pubsub(ignore_subscribe_messages=True)
            pubsub.subscribe(_REDIS_EVENTS_CHANNEL)
            while not _bridge_stop.is_set():
                message = pubsub.get_message(timeout=1.0)
                if message and message.get("type") == "message":
                    _handle_redis_payload(message.get("data"))
        except Exception:
            logger.debug("Redis realtime bridge unavailable; retrying", exc_info=True)
            _bridge_stop.wait(2.0)
        finally:
            try:
                if pubsub is not None:
                    pubsub.close()
            except Exception:
                pass
            try:
                if client is not None:
                    client.close()
            except Exception:
                pass


def start_event_bridge() -> None:
    """Fan out realtime events across processes when REDIS_URL is configured."""
    global _bridge_thread, _bridge_url
    try:
        from app.core.config import get_settings

        url = str(getattr(get_settings(), "redis_url", "") or "").strip()
    except Exception:
        url = ""
    if not url:
        return
    with _bridge_lock:
        if _bridge_thread is not None and _bridge_thread.is_alive():
            if _bridge_url == url:
                return
            _bridge_stop.set()
            _bridge_thread.join(timeout=2.5)
        _bridge_stop.clear()
        _bridge_url = url
        _bridge_thread = threading.Thread(
            target=_redis_bridge_loop, args=(url,), name="pdfchat-events-redis", daemon=True
        )
        _bridge_thread.start()


def stop_event_bridge() -> None:
    global _bridge_thread, _bridge_url, _redis_pub_client, _redis_pub_url
    global _redis_pub_thread, _redis_pub_cooldown_until
    _bridge_stop.set()
    _redis_pub_stop.set()
    thread = _bridge_thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=2.0)
    pub_thread = _redis_pub_thread
    if pub_thread is not None and pub_thread is not threading.current_thread():
        pub_thread.join(timeout=1.5)
    with _bridge_lock:
        _bridge_thread = None
        _bridge_url = ""
    while True:
        try:
            _redis_pub_queue.get_nowait()
        except queue.Empty:
            break
    with _redis_pub_lock:
        _redis_pub_thread = None
        _redis_pub_cooldown_until = 0.0
        if _redis_pub_client is not None:
            try:
                _redis_pub_client.close()
            except Exception:
                pass
        _redis_pub_client = None
        _redis_pub_url = ""


def publish_event(user_id: str, event_type: str, data: dict[str, Any] | None = None) -> int:
    """Publish a user-scoped realtime invalidation event without ever raising or blocking callers."""
    event = event_bus.build_event(user_id, event_type, data)
    if event is None:
        return 0
    try:
        delivered = event_bus.deliver(event)
    except Exception:
        logger.debug("Ignoring local realtime publish failure for %s", event_type, exc_info=True)
        delivered = 0
    try:
        from app.core.config import get_settings

        url = str(getattr(get_settings(), "redis_url", "") or "").strip()
        if url:
            _enqueue_redis_publish(url, event)
    except Exception:
        logger.debug("Ignoring Redis realtime enqueue failure for %s", event_type, exc_info=True)
    return delivered
