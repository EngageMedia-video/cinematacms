"""The Redis database of the Celery broker.

deploy/render-app-env.py loads this file by path on the system Python, so it imports only the standard library.
"""

from urllib.parse import parse_qs, urlsplit, urlunsplit

REDIS_DEFAULT_DATABASE_COUNT = 16


def broker_url_beside_cache(cache_url):
    """Return the cache's Redis with another database number, for the Celery broker.

    A cache clear flushes the cache's whole database, so the queued tasks live in the next one.
    Raises ValueError when the URL does not name one of the databases Redis serves by default in its path.
    """
    parts = urlsplit(cache_url)
    path_database = parts.path.strip("/") or "0"
    readable = (
        parts.scheme in {"redis", "rediss"}
        and "db" not in parse_qs(parts.query)
        and path_database.isdigit()
        and int(path_database) < REDIS_DEFAULT_DATABASE_COUNT
    )
    if not readable:
        raise ValueError(
            f"cannot choose a broker database beside the cache URL {parts.scheme}://…{parts.path}; set CELERY_BROKER_URL"
        )
    broker_database = (int(path_database) + 1) % REDIS_DEFAULT_DATABASE_COUNT
    return urlunsplit(parts._replace(path=f"/{broker_database}"))
