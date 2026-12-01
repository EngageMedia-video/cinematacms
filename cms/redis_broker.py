"""The Redis database of the Celery broker.

deploy/render-app-env.py and deploy/observability/install.sh load this file by path on the system Python, so it
imports only the standard library.
"""

import re
import sys
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

REDIS_DEFAULT_DATABASE_COUNT = 16
DATABASE_NUMBER = re.compile(r"[0-9]+")


def path_database(redis_url):
    """Return the database number in the path of a Redis URL, 0 when the path is empty, or None when it is not a number.

    redis-py and Kombu decode the path before they read it, so /%31 is database 1.
    """
    path = unquote(urlsplit(redis_url).path).strip("/")
    if not path:
        return 0
    return int(path) if DATABASE_NUMBER.fullmatch(path) else None


def broker_url_beside_cache(cache_url):
    """Return the cache's Redis with another database number, for the Celery broker.

    A cache clear flushes the cache's whole database, so the queued tasks live in the next one.
    Raises ValueError when the URL does not name one of the databases Redis serves by default in its path.
    """
    parts = urlsplit(cache_url)
    cache_database = path_database(cache_url)
    readable = (
        parts.scheme in {"redis", "rediss"}
        and "db" not in parse_qs(parts.query)
        and cache_database is not None
        and cache_database < REDIS_DEFAULT_DATABASE_COUNT
    )
    if not readable:
        raise ValueError(
            f"cannot choose a broker database beside the cache URL {parts.scheme}://…{parts.path}; set CELERY_BROKER_URL"
        )
    broker_database = (cache_database + 1) % REDIS_DEFAULT_DATABASE_COUNT
    return urlunsplit(parts._replace(path=f"/{broker_database}"))


if __name__ == "__main__":
    # redis-py and Kombu fall back to database 0 for a path that is not a number.
    print(path_database(sys.argv[1]) or 0)
