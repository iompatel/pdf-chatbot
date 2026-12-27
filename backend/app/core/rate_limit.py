from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict, deque

logger = logging.getLogger(__name__)

_MAX_KEYS = 10_000
_SWEEP_INTERVAL_SECONDS = 10.0


class SlidingWindowRateLimiter:
    """Sliding-window rate limiter with an optional shared Redis backend.

    Uses Redis sorted sets when REDIS_URL is configured (so multiple API instances share
    counters); falls back to the in-process store when Redis is unavailable.
    """

    def __init__(self) -> None:
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._expiry: dict[str, float] = {}
        self._lock = threading.Lock()
        self._redis_lock = threading.Lock()
        self._next_sweep = 0.0
        self._redis = None
        self._redis_checked = False
        self._redis_retry_at = 0.0

    def _redis_client(self):
        client = self._redis
        if client is not None:
            return client
        now = time.monotonic()
        if self._redis_checked and not self._redis_retry_at:
            return None
        if now < self._redis_retry_at:
            return None
        with self._redis_lock:
            if self._redis is not None:
                return self._redis
            now = time.monotonic()
            if self._redis_checked and not self._redis_retry_at:
                return None
            if now < self._redis_retry_at:
                return None
            self._redis_checked = True
            try:
                from app.core.config import get_settings

                url = get_settings().redis_url
                if not url:
                    self._redis_retry_at = 0.0
                    return None
                import redis  # type: ignore[import-not-found]

                candidate = redis.Redis.from_url(
                    url, socket_connect_timeout=0.5, socket_timeout=0.5, decode_responses=True
                )
                candidate.ping()
                self._redis = candidate
                self._redis_retry_at = 0.0
            except Exception as exc:  # pragma: no cover - only when Redis is configured
                logger.warning("Redis rate limiter unavailable, using in-process fallback: %s", exc)
                self._redis = None
                self._redis_retry_at = time.monotonic() + 30.0
            return self._redis

    _REDIS_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
local count = redis.call('ZCARD', key)
if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  if oldest and oldest[2] then
    return math.max(1, math.floor((tonumber(oldest[2]) + window - now) / 1000))
  end
  return math.max(1, math.floor(window / 1000))
end
redis.call('ZADD', key, now, member)
redis.call('EXPIRE', key, math.floor(window / 1000) + 1)
return 0
"""

    def _check_redis(self, key: str, limit: int, window_seconds: int) -> int | None | bool:
        client = self._redis_client()
        if client is None:
            return False
        now_ms = int(time.time() * 1000)
        window_ms = window_seconds * 1000
        bucket_key = f"ratelimit:{key}"
        try:
            member = f"{now_ms}:{threading.get_ident()}:{time.monotonic_ns()}"
            result = client.eval(
                self._REDIS_SLIDING_WINDOW_LUA, 1, bucket_key, now_ms, window_ms, limit, member
            )
            retry = int(result or 0)
            return retry if retry > 0 else None
        except Exception as exc:  # pragma: no cover - only when Redis is configured
            logger.warning("Redis rate limiter check failed, using in-process fallback: %s", exc)
            with self._redis_lock:
                if self._redis is client:
                    self._redis = None
                    self._redis_retry_at = time.monotonic() + 30.0
            return False

    def check(self, key: str, limit: int, window_seconds: int) -> int | None:
        """Return retry-after seconds when the limit is exceeded, otherwise None."""
        if window_seconds <= 0:
            return None
        if limit <= 0:
            return max(1, int(window_seconds))
        if self._redis_client() is not None:
            result = self._check_redis(key, limit, window_seconds)
            if result is not False:
                return result
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._events.get(key)
            if bucket is None:
                if len(self._events) >= _MAX_KEYS:
                    if now >= self._next_sweep:
                        self._next_sweep = now + _SWEEP_INTERVAL_SECONDS
                        stale = [k for k, expires_at in self._expiry.items() if expires_at <= now]
                        for k in stale:
                            self._events.pop(k, None)
                            self._expiry.pop(k, None)
                    while len(self._events) >= _MAX_KEYS:
                        evicted_key, _ = self._events.popitem(last=False)
                        self._expiry.pop(evicted_key, None)
                bucket = deque()
                self._events[key] = bucket
            else:
                self._events.move_to_end(key)
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(bucket[0] + window_seconds - now))
                return retry_after
            bucket.append(now)
            self._expiry[key] = now + window_seconds
            return None

    def reset(self) -> None:
        with self._lock:
            self._events.clear()
            self._expiry.clear()
            self._next_sweep = 0.0
        with self._redis_lock:
            self._redis = None
            self._redis_checked = False
            self._redis_retry_at = 0.0


limiter = SlidingWindowRateLimiter()
