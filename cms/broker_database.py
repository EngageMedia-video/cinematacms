"""Which Redis database a URL names, to tell whether the Celery broker shares a cache's.

Kombu reads a broker URL and redis-py reads a cache URL, and the two read some URLs differently, so each URL goes to
the library that connects with it. A URL that its library refuses names no database here: the library reports it when
it connects, and a system check that raised would stop every management command.

A URL names a server by its host, so one server under two names counts as two. A Sentinel broker or cache and a cache
backend other than the two Redis backends below are not compared.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from typing import NamedTuple

from django.core.cache.backends.base import BaseCache
from django.utils.module_loading import import_string
from kombu import Connection
from kombu.transport.redis import DEFAULT_DB, DEFAULT_PORT
from kombu.utils.url import url_to_parts
from redis import ConnectionPool

LOCAL_HOST = "127.0.0.1"
KOMBU_REDIS_TRANSPORTS = {"redis", "rediss"}


class RedisDatabase(NamedTuple):
    server: str
    number: int


# The part of the OPTIONS of a cache that each Redis cache backend of Django hands to the connection pool of redis-py.
REDIS_CACHE_POOL_OPTIONS: dict[str, Callable[[dict], dict]] = {
    "django_redis.cache.RedisCache": lambda options: options.get("CONNECTION_POOL_KWARGS") or {},
    "django.core.cache.backends.redis.RedisCache": lambda options: options,
}
# The server URLs that each backend, once built, connects to. Neither backend has a public name for the list, and
# cms/tests/test_broker_database.py checks each against the connection that the backend opens.
REDIS_CACHE_SERVERS: dict[str, Callable[[BaseCache], list[str]]] = {
    "django_redis.cache.RedisCache": lambda backend: backend.client._server,
    "django.core.cache.backends.redis.RedisCache": lambda backend: backend._servers,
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
        pool_options = REDIS_CACHE_POOL_OPTIONS.get(cache.get("BACKEND"))
        options = cache.get("OPTIONS") or {}
        served_by_sentinel = "SENTINELS" in options
        if pool_options is None or served_by_sentinel:
            continue
        databases.update(cache_database(url, pool_options(options)) for url in _cache_servers(cache))
    return databases - {None}


def _cache_servers(cache: dict) -> list[str]:
    """Return the server URLs of a cache as its backend splits its LOCATION, without connecting to a server.

    django-redis splits a LOCATION at "," only and Django at "," and ";", so a ";" in a query is part of the URL for
    one backend and a split for the other. The backend is built as django.core.cache.CacheHandler builds it.
    """
    params = dict(cache)
    backend_path = params.pop("BACKEND")
    location = params.pop("LOCATION", "")
    try:
        backend = import_string(backend_path)(location, params)
        return list(REDIS_CACHE_SERVERS[backend_path](backend))
    except Exception:
        return []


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
