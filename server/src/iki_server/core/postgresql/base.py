"""Django's PostgreSQL backend, managing plans and pooled connections.

Django returns a thread's connection to psycopg's pool when a request finishes. A thread
that ends holding one (asgiref ends each request's thread once it's done) would take
its place in the pool with it for good: psycopg counts the connection as in use, so
after enough of them every request waits out the pool's timeout while the database has
room. Here the connection goes back when its wrapper is collected, and a warning says
which request and thread opened it, so the code that kept it can be put right.

The one path known to drop them was a request that came on a connection before the one
ahead of it had quite finished answering: it began in that request's context, so it did
its database work in that request's thread and closed its connections in another
(``iki_server.asgi`` gives each request a context of its own). This stays for whatever
else runs Django in a thread that ends: a slip there costs a warning, not an outage. The
real server's pool test fails on any warning.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import structlog
from django.db.backends.postgresql import base

from iki_server.core.postgresql import version

logger = structlog.get_logger("iki.db")

# A single statement can publish millions of rows. A bundle can grow the
# same tables one record at a time. Count rows on the physical session
# that owns the plans, across transactions and pool checkouts (ADR 0446).
REPLAN_AFTER = 1_000


def _replan_after_inserts(
    execute: Callable[..., Any],
    sql: str,
    params: Any,  # noqa: ANN401 - Django cursor wrapper protocol
    many: bool,
    context: dict[str, Any],
) -> Any:  # noqa: ANN401 - Django cursor wrapper protocol
    result = execute(sql, params, many, context)
    cursor = context["cursor"]
    # The command tag covers CTEs and INSERT ... RETURNING. For executemany,
    # psycopg reports the total affected rows across the batch.
    if cursor.rowcount > 0 and (cursor.statusmessage or "").startswith("INSERT "):
        session = cursor.connection
        session.iki_inserts = getattr(session, "iki_inserts", 0) + cursor.rowcount
        if session.iki_inserts >= REPLAN_AFTER:
            # Use a separate cursor to preserve RETURNING and rowcount. Immediate
            # checks run with the very next statement, before the import commits.
            # The refresh goes straight to the session, so a request's query count
            # stays the same whichever statement it lands after.
            with session.cursor() as refresh:
                refresh.execute("DISCARD PLANS")
            session.iki_inserts = 0
    return result


class DatabaseWrapper(base.DatabaseWrapper):
    def __init__(self, settings_dict: dict[str, Any], alias: str = "default") -> None:
        super().__init__(settings_dict, alias)
        self.execute_wrappers.append(_replan_after_inserts)

    def get_new_connection(self, conn_params: dict[str, Any]) -> Any:  # noqa: ANN401 - psycopg's
        connection = super().get_new_connection(conn_params)
        # Check the server's startup parameters before Django can issue any SQL.
        # An unsupported connection must not go back into the pool for reuse.
        major = connection.info.server_version // 10000
        if major not in version.SUPPORTED_POSTGRES_MAJORS:
            connection.close()
            if (pool := self.pool) is not None:
                pool.putconn(connection)
            raise version.UnsupportedPostgreSQLVersionError(major)
        context = structlog.contextvars.get_contextvars()
        self._opened_by = {
            "thread": threading.current_thread().name,
            # The request's log line has the same ID, and says what it was.
            "request_id": context.get("request_id"),
            "task_id": context.get("task_id"),
        }
        return connection

    def __del__(self) -> None:
        connection = self.__dict__.get("connection")
        # A pooled connection knows its pool while it's out of it, and only then.
        pool = getattr(connection, "_pool", None)
        if pool is None:
            return
        try:
            pool.putconn(connection)
        except Exception:
            # A finalizer mustn't raise; the pool discards a connection it can't take back.
            return
        logger.warning("db.connection_dropped", **self.__dict__.get("_opened_by", {}))
