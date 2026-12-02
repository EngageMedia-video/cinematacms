"""Which Redis database a URL names, to tell whether the Celery broker shares a cache's.

Kombu reads a broker URL and redis-py reads a cache URL, and the two read some URLs differently, so each URL goes to
the library that connects with it. A URL that its library refuses names no database here: the library reports it when
it connects, and a system check that raised would stop every management command.

A URL names a server by its host, so one server under two names counts as two. A Sentinel broker or cache and a cache
backend other than the two Redis backends below are not compared. server_database asks the server itself, and the
check that calls it runs only on request, because it needs the servers to answer.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable
from typing import NamedTuple

from kombu import Connection
from kombu.transport.redis import DEFAULT_DB, DEFAULT_PORT
from kombu.utils.url import url_to_parts
from redis import ConnectionPool, Redis

LOCAL_HOST = "127.0.0.1"
KOMBU_REDIS_TRANSPORTS = {"redis", "rediss"}
SEVERAL_CACHE_SERVERS = re.compile("[;,]")


class RedisDatabase(NamedTuple):
    server: str
    number: int


class RedisCacheBackend(NamedTuple):
    """How one cache backend of Django reaches Redis."""

    # The part of the OPTIONS of the cache that the backend hands to the connection pool of redis-py.
    pool_options: Callable[[dict], dict]
    # The client that a cache clear flushes the database with.
    write_client: Callable[[object], Redis]


REDIS_CACHE_BACKENDS = {
    "django_redis.cache.RedisCache": RedisCacheBackend(
        pool_options=lambda options: options.get("CONNECTION_POOL_KWARGS") or {},
        write_client=lambda cache: cache.client.get_client(write=True),
    ),
    "django.core.cache.backends.redis.RedisCache": RedisCacheBackend(
        pool_options=lambda options: options,
        write_client=lambda cache: cache._cache.get_client(write=True),
    ),
}


def broker_database(url: str) -> RedisDatabase | None:
    """Return the Redis database that Kombu connects to for this broker URL, or None when it connects to none."""
    try:
        broker = Connection(url)
        if broker.transport_cls not in KOMBU_REDIS_TRANSPORTS:
            return None
        host = broker.hostname or LOCAL_HOST
        if "://" not in host:
            return RedisDatabase(_tcp_server(host, broker.port or DEFAULT_PORT), _kombu_number(broker.virtual_host))
        # Kombu keeps redis+socket:///path?virtual_host=1 whole, and its Redis channel reads it on connection.
        scheme, _, _, _, _, path, query = url_to_parts(host)
        if scheme != "socket":
            return None
        return RedisDatabase("/" + path, _kombu_number(query.get("virtual_host")))
    except Exception:
        return None


def cache_database(url: str, pool_options: dict | None = None) -> RedisDatabase | None:
    """Return the Redis database that redis-py connects to for this cache URL, or None when it does not read it.

    Both cache backends build their connection pool as this does, so the URL wins over the options.
    """
    try:
        connection = ConnectionPool.from_url(url, **(pool_options or {})).connection_kwargs
        number = int(connection.get("db") or 0)
    except Exception:
        return None
    if "path" in connection:
        return RedisDatabase(connection["path"], number)
    return RedisDatabase(_tcp_server(connection.get("host", LOCAL_HOST), connection.get("port", DEFAULT_PORT)), number)


def cache_databases(caches: dict) -> set[RedisDatabase]:
    """Return the Redis database of every server of every Redis cache in a CACHES setting."""
    databases = set()
    for cache in caches.values():
        backend = REDIS_CACHE_BACKENDS.get(cache.get("BACKEND"))
        options = cache.get("OPTIONS") or {}
        served_by_sentinel = "SENTINELS" in options
        if backend is None or served_by_sentinel:
            continue
        location = cache.get("LOCATION") or ()
        urls = SEVERAL_CACHE_SERVERS.split(location) if isinstance(location, str) else location
        databases.update(cache_database(url, backend.pool_options(options)) for url in urls)
    return databases - {None}


def server_database(client: Redis) -> RedisDatabase:
    """Ask the server of a redis-py client which server it is, and pair that with the database of the client.

    The client selects its database when it connects, so a server without that database refuses the question.
    """
    return RedisDatabase(client.info("server")["run_id"], int(client.connection_pool.connection_kwargs.get("db") or 0))


def _kombu_number(virtual_host: str | None) -> int:
    """Read a virtual host as kombu.transport.redis.Channel._prepare_virtual_host does."""
    if not virtual_host or virtual_host == "/":
        return DEFAULT_DB
    return int(virtual_host.removeprefix("/"))


def _tcp_server(host: str, port: int) -> str:
    return f"{_one_name_per_host(host)}:{port}"


def _one_name_per_host(host: str) -> str:
    if host == "localhost":
        return LOCAL_HOST
    try:
        return LOCAL_HOST if ipaddress.ip_address(host).is_loopback else host
    except ValueError:
        return host.lower()
