"""Owned Redis operations for restricted-media token and rate-limit state.

Only this module may acquire the Django Redis connection for application
state.  Higher-level token code supplies opaque storage keys, while this seam
keeps those keys and values out of metrics, logs, and spans.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from django.conf import settings
from kombu.transport.redis import PRIORITY_STEPS
from kombu.transport.redis import Channel as RedisChannel
from redis import Redis

from files.metrics import record_telemetry_failure

from .authentication_telemetry import AuthenticationDependencyUnavailable
from .cache_telemetry import (
    CACHE_FAMILIES,
    CACHE_OPERATIONS,
    CACHE_RESULTS,
    _normalize,
    _safe_cache_span,
    _safe_counter,
    _safe_duration,
    _safe_event,
    _slow_threshold,
)

BROKER_SOCKET_TIMEOUT_SECONDS = 2

# DECR alone would create a missing counter without an expiry.
_RELEASE_ATTEMPT_LUA = """
for _, key in ipairs(KEYS) do
    if tonumber(redis.call('GET', key) or '0') > 0 then
        redis.call('DECR', key)
    end
end
"""

# Store one viewing pass and index it in sorted sets scored by expiration,
# pruning expired pass keys as new entries are recorded and bounding active
# passes per session.
_STORE_VIEWING_PASS_LUA = """
redis.call('SETEX', KEYS[1], tonumber(ARGV[1]), ARGV[2])
local set_ttl = tonumber(ARGV[3])
local now_ts = tonumber(ARGV[4])
local expires_at = tonumber(ARGV[5])
local max_per_session = tonumber(ARGV[6]) or 0
for i = 2, 3 do
    if redis.call('TYPE', KEYS[i])['ok'] == 'set' then
        redis.call('DEL', KEYS[i])
    end
    redis.call('ZREMRANGEBYSCORE', KEYS[i], '-inf', now_ts)
    redis.call('ZADD', KEYS[i], expires_at, KEYS[1])
    redis.call('EXPIRE', KEYS[i], set_ttl)
end
if max_per_session > 0 then
    local existing = redis.call('ZRANGE', KEYS[3], 0, -1)
    for _, key in ipairs(existing) do
        if key ~= KEYS[1] and redis.call('EXISTS', key) == 0 then
            redis.call('ZREM', KEYS[3], key)
            redis.call('ZREM', KEYS[2], key)
        end
    end
    local count = redis.call('ZCARD', KEYS[3])
    if count > max_per_session then
        local excess = count - max_per_session
        local candidates = redis.call('ZRANGE', KEYS[3], 0, excess)
        local removed = 0
        for _, key in ipairs(candidates) do
            if key ~= KEYS[1] and removed < excess then
                redis.call('DEL', key)
                redis.call('ZREM', KEYS[3], key)
                redis.call('ZREM', KEYS[2], key)
                removed = removed + 1
            end
        end
    end
end
return 1
"""


class RestrictedMediaRedisAdapter:
    """Record one logical operation around each restricted-media Redis workflow."""

    def __init__(self, connection: Any | None = None, *, clock: Callable[[], float] | None = None):
        self.connection = connection
        self.clock = clock or time.perf_counter

    def _connection(self) -> Any:
        if self.connection is None:
            from django_redis import get_redis_connection

            self.connection = get_redis_connection("default")
        return self.connection

    def _run(
        self,
        family: str,
        operation: str,
        callback: Callable[[Any], Any],
        *,
        fallback: Any,
        classify: Callable[[Any], str],
        dependency_required: bool = False,
    ) -> Any:
        normalized_family = _normalize(family, CACHE_FAMILIES, field="family", fallback="cache_probe")
        normalized_operation = _normalize(operation, CACHE_OPERATIONS, field="operation", fallback="other")
        value = fallback
        result = "error"
        is_error = False
        dependency_error = None
        try:
            started = self.clock()
        except Exception:
            started = 0.0
            record_telemetry_failure("timing", "cache", "start")

        try:
            with _safe_cache_span(normalized_family, normalized_operation) as span:
                value = callback(self._connection())
                result = _normalize(classify(value), CACHE_RESULTS, field="result", fallback="other")
                if span is not None:
                    try:
                        span.set_attribute("cinematacms.cache.result", result)
                    except Exception:
                        record_telemetry_failure("traces", "cache", "attribute")
        except Exception as caught_error:
            is_error = True
            result = "error"
            dependency_error = caught_error

        try:
            duration = max(0.0, self.clock() - started)
        except Exception:
            duration = 0.0
            record_telemetry_failure("timing", "cache", "finish")

        _safe_counter(normalized_family, normalized_operation, result)
        _safe_duration(normalized_family, normalized_operation, result, duration)
        if is_error:
            _safe_event("cinematacms.cache.operation.failed", normalized_family, normalized_operation, result, duration)
        if duration >= _slow_threshold():
            _safe_event("cinematacms.cache.operation.slow", normalized_family, normalized_operation, result, duration)
        if is_error and dependency_required:
            raise AuthenticationDependencyUnavailable() from dependency_error
        return value

    def store_token(self, access_key: str, media_set_key: str, payload: str, ttl: int) -> bool:
        def callback(redis: Any) -> bool:
            pipe = redis.pipeline()
            pipe.setex(access_key, ttl, payload)
            pipe.sadd(media_set_key, access_key)
            pipe.expire(media_set_key, ttl)
            pipe.execute()
            return True

        return bool(
            self._run(
                "restricted_media_token",
                "write",
                callback,
                fallback=False,
                classify=lambda _: "success",
                dependency_required=True,
            )
        )

    def get_token(self, access_key: str) -> Any:
        return self._run(
            "restricted_media_token",
            "token_validate",
            lambda redis: redis.get(access_key),
            fallback=None,
            classify=lambda value: "hit" if value is not None else "miss",
            dependency_required=True,
        )

    def refresh_token(self, access_key: str, media_set_key: str, ttl: int) -> bool:
        def callback(redis: Any) -> bool:
            pipe = redis.pipeline()
            pipe.expire(access_key, ttl)
            pipe.expire(media_set_key, ttl)
            pipe.execute()
            return True

        return bool(
            self._run(
                "restricted_media_token",
                "write",
                callback,
                fallback=False,
                classify=lambda _: "success",
            )
        )

    def store_viewing_pass(
        self,
        pass_key: str,
        media_set_key: str,
        session_set_key: str,
        payload: str,
        ttl: int,
        set_ttl: int,
        *,
        now: float | None = None,
        expires_at: float | None = None,
        max_per_session: int = 0,
    ) -> bool:
        now_ts = time.time() if now is None else float(now)
        expires_ts = (now_ts + set_ttl) if expires_at is None else float(expires_at)

        def callback(redis: Any) -> bool:
            return bool(
                redis.eval(
                    _STORE_VIEWING_PASS_LUA,
                    3,
                    pass_key,
                    media_set_key,
                    session_set_key,
                    ttl,
                    payload,
                    set_ttl,
                    now_ts,
                    expires_ts,
                    max(0, int(max_per_session)),
                )
            )

        return bool(
            self._run(
                "restricted_media_token",
                "write",
                callback,
                fallback=False,
                classify=lambda _: "success",
                dependency_required=True,
            )
        )

    def refresh_viewing_pass(self, pass_key: str, ttl: int) -> bool:
        # Media and session tracking sets already live for the full max_age of their newest pass,
        # so refreshing one pass must not shorten a set shared with a newer pass.
        return bool(
            self._run(
                "restricted_media_token",
                "write",
                lambda redis: (redis.expire(pass_key, ttl), True)[1],
                fallback=False,
                classify=lambda _: "success",
            )
        )

    def take_token(self, access_key: str) -> Any:
        """Read and delete one token in a single transaction, so it can be used only once."""

        def callback(redis: Any) -> Any:
            pipe = redis.pipeline(transaction=True)
            pipe.get(access_key)
            pipe.delete(access_key)
            return pipe.execute()[0]

        return self._run(
            "restricted_media_token",
            "token_validate",
            callback,
            fallback=None,
            classify=lambda value: "hit" if value is not None else "miss",
            dependency_required=True,
        )

    def delete_tokens(self, access_keys: list[str]) -> int:
        return int(
            self._run(
                "restricted_media_token",
                "invalidate",
                lambda redis: int(redis.delete(*access_keys)) if access_keys else 0,
                fallback=0,
                classify=lambda _: "success",
            )
        )

    def invalidate_tokens(self, media_set_key: str, script: str) -> int:
        return int(
            self._run(
                "restricted_media_token",
                "invalidate",
                lambda redis: int(redis.eval(script, 1, media_set_key)),
                fallback=0,
                classify=lambda _: "success",
                dependency_required=True,
            )
        )

    def check_rate_limit(self, key: str, max_attempts: int, *more_limits: tuple[str, int]) -> bool:
        limits = [(key, max_attempts), *more_limits]

        def callback(redis: Any) -> bool:
            counts = redis.mget([limit_key for limit_key, _ in limits])
            return not any(
                attempts is not None and int(attempts) >= limit
                for attempts, (_, limit) in zip(counts, limits, strict=True)
            )

        return bool(
            self._run(
                "restricted_media_rate_limit",
                "rate_limit",
                callback,
                fallback=False,
                classify=lambda allowed: "miss" if allowed else "hit",
                dependency_required=True,
            )
        )

    def reserve_attempt(self, counters: list[tuple[str, int]]) -> list[int]:
        def callback(redis: Any) -> list[int]:
            pipe = redis.pipeline(transaction=True)
            for counter_key, window in counters:
                # The window starts at the first attempt; later ones do not extend it.
                pipe.set(counter_key, 0, ex=window, nx=True)
                pipe.incr(counter_key)
            return [int(count) for count in pipe.execute()[1::2]]

        return self._run(
            "restricted_media_rate_limit",
            "rate_limit",
            callback,
            fallback=[],
            classify=lambda _: "success",
            dependency_required=True,
        )

    def release_attempt(self, keys: list[str]) -> bool:
        return bool(
            self._run(
                "restricted_media_rate_limit",
                "rate_limit",
                lambda redis: (redis.eval(_RELEASE_ATTEMPT_LUA, len(keys), *keys), True)[1],
                fallback=False,
                classify=lambda _: "success",
            )
        )

    def reset_rate_limit(self, key: str, *more_keys: str) -> bool:
        return bool(
            self._run(
                "restricted_media_rate_limit",
                "invalidate",
                lambda redis: (redis.delete(key, *more_keys), True)[1],
                fallback=False,
                classify=lambda _: "success",
            )
        )


restricted_media_redis = RestrictedMediaRedisAdapter()


class ObservabilityRedisAdapter:
    """Read Redis-backed operational state without exposing queue names as telemetry values."""

    def __init__(self) -> None:
        self.broker: Redis | None = None

    def _broker(self) -> Redis:
        if self.broker is None:
            self.broker = Redis.from_url(
                settings.CELERY_BROKER_URL,
                socket_connect_timeout=BROKER_SOCKET_TIMEOUT_SECONDS,
                socket_timeout=BROKER_SOCKET_TIMEOUT_SECONDS,
            )
        return self.broker

    def queue_depth(self, queue: str) -> int:
        broker = self._broker()
        return sum(int(broker.llen(name)) for name in _priority_list_names(queue))


def _priority_list_names(queue: str) -> list[str]:
    """Name every Redis list that holds messages of one Celery queue.

    The transport keeps the highest priority step under the queue's own name and
    each lower step under the name plus its separator and step number.
    """
    return [queue] + [f"{queue}{RedisChannel.sep}{step}" for step in PRIORITY_STEPS if step]


observability_redis = ObservabilityRedisAdapter()
