from __future__ import annotations

import itertools
import json
import logging
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

_MAX_SUBSCRIBERS_PER_USER = 8
_MAX_GLOBAL_SUBSCRIBERS = 256
_QUEUE_MAXSIZE = 64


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

    def publish(self, user_id: str, event_type: str, data: dict[str, Any] | None = None) -> int:
        if not user_id or not event_type:
            return 0
        event = RealtimeEvent(
            id=f"{int(time.time() * 1000)}-{next(self._counter)}",
            event=event_type,
            user_id=user_id,
            data=dict(data or {}),
            ts=time.time(),
        )
        with self._lock:
            targets = list(self._subscribers.get(user_id, ()))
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

    def reset_for_tests(self) -> None:
        with self._lock:
            self._subscribers.clear()
            self._total = 0


event_bus = EventBus()


def publish_event(user_id: str, event_type: str, data: dict[str, Any] | None = None) -> int:
    """Publish a user-scoped realtime invalidation event without ever raising to callers."""
    try:
        return event_bus.publish(user_id, event_type, data)
    except Exception:
        logger.debug("Ignoring realtime publish failure for %s", event_type, exc_info=True)
        return 0
