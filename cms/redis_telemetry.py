"""Owned Redis operations for restricted-media token and rate-limit state.

Only this module may acquire the Django Redis connection for application
state.  Higher-level token code supplies opaque storage keys, while this seam
keeps those keys and values out of metrics, logs, and spans.
"""

from __future__ import annotations

import json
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

    def check_rate_limit(self, key: str, max_attempts: int) -> bool:
        def callback(redis: Any) -> bool:
            attempts = redis.get(key)
            return not (attempts is not None and int(attempts) >= max_attempts)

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

    def record_failed_attempt(self, key: str, window: int) -> int:
        def callback(redis: Any) -> int:
            pipe = redis.pipeline()
            pipe.incr(key)
            pipe.expire(key, window)
            return int(pipe.execute()[0])

        return int(
            self._run(
                "restricted_media_rate_limit",
                "rate_limit",
                callback,
                fallback=0,
                classify=lambda _: "success",
            )
        )

    def reset_rate_limit(self, key: str) -> bool:
        return bool(
            self._run(
                "restricted_media_rate_limit",
                "invalidate",
                lambda redis: (redis.delete(key), True)[1],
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

    def unacknowledged_messages(self, queue: str, limit: int) -> list[dict]:
        """Return the messages waiting in a queue and those delivered to a worker but not yet acknowledged.

        A delivery moves a message from a queue list to the transport's unacked hash and a restore
        moves it back, so one transaction reads both. The hash holds the deliveries of every queue.
        Raises BrokerSnapshotTooLarge when a list or the hash holds more than limit messages, and
        never transfers more than limit + 1 messages of a list or limit messages of the hash.
        """
        too_large = BrokerSnapshotTooLarge(f"{queue} or the unacked hash holds more than {limit} messages")

        def read_snapshot(transaction):
            # HVALS has no range, so the hash is counted first. It is watched, so the read runs again if it changed.
            if transaction.hlen(RedisChannel.unacked_key) > limit:
                raise too_large
            transaction.multi()
            for name in _priority_list_names(queue):
                transaction.lrange(name, 0, limit)
            transaction.hvals(RedisChannel.unacked_key)

        *waiting_by_priority, delivered = self._broker().transaction(read_snapshot, RedisChannel.unacked_key)
        if any(len(messages) > limit for messages in waiting_by_priority):
            raise too_large
        waiting = [json.loads(message) for messages in waiting_by_priority for message in messages]
        return waiting + [json.loads(delivery)[0] for delivery in delivered]


class BrokerSnapshotTooLarge(Exception):
    pass


def _priority_list_names(queue: str) -> list[str]:
    """Name every Redis list that holds messages of one Celery queue.

    The transport keeps the highest priority step under the queue's own name and
    each lower step under the name plus its separator and step number.
    """
    return [queue] + [f"{queue}{RedisChannel.sep}{step}" for step in PRIORITY_STEPS if step]


observability_redis = ObservabilityRedisAdapter()
