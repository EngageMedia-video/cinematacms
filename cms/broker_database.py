"""Which Redis database a URL names, to tell whether the Celery broker shares the cache's."""

from __future__ import annotations

import ipaddress
from typing import NamedTuple

from redis import ConnectionPool

LOCAL_HOST = "127.0.0.1"


class RedisDatabase(NamedTuple):
    server: str
    number: int


def redis_database(url: str) -> RedisDatabase | None:
    """Return the database that redis-py connects to for this URL, or None when redis-py does not read the URL.

    Kombu selects the same database for every broker URL that it accepts.
    """
    try:
        connection = ConnectionPool.from_url(url).make_connection()
    except TypeError, ValueError:
        return None
    if hasattr(connection, "path"):
        return RedisDatabase(connection.path, connection.db)
    return RedisDatabase(f"{_one_name_per_host(connection.host)}:{connection.port}", connection.db)


def _one_name_per_host(host: str) -> str:
    if host == "localhost":
        return LOCAL_HOST
    try:
        return LOCAL_HOST if ipaddress.ip_address(host).is_loopback else host
    except ValueError:
        return host.lower()
