from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from app.core.config import get_settings


@contextmanager
def connect(*, autocommit: bool = False) -> Iterator[psycopg.Connection]:
    """Open a short-lived PostgreSQL connection; commit on normal exit."""
    settings = get_settings()
    with psycopg.connect(
        **settings.postgres_conninfo,
        row_factory=dict_row,
        connect_timeout=5,
        autocommit=autocommit,
    ) as conn:
        yield conn
