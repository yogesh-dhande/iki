"""Publication changes must serialize with PostgreSQL table maintenance."""

import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from psycopg import sql

from iki_server.core import standby_operations, standby_publisher, standby_transport

pytestmark = pytest.mark.django_db(transaction=True)

TABLE = "iki_analyze_probe"
PUBLICATION = "iki_lock_order"


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    role = f"iki_reader_{uuid4().hex}"
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(role)))
        try:
            cursor.execute(
                "CREATE TABLE public.iki_analyze_probe (id integer PRIMARY KEY) "
                "WITH (autovacuum_enabled = false)"
            )
            cursor.execute("INSERT INTO public.iki_analyze_probe SELECT generate_series(1, 100)")
            monkeypatch.setattr(standby_publisher, "_inventory", lambda *_: [TABLE])
            yield role
        finally:
            cursor.execute("DROP PUBLICATION IF EXISTS iki_lock_order")
            cursor.execute("DROP TABLE IF EXISTS public.iki_analyze_probe")
            cursor.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@pytest.mark.parametrize("refresh", [False, True], ids=["create", "alter"])
def test_analyze_during_the_grant_waits_for_publication(reader: str, refresh: bool) -> None:
    if refresh:
        with connection.cursor() as cursor:
            cursor.execute("CREATE PUBLICATION iki_lock_order")

    with (
        psycopg.connect(**connection.get_connection_params(), autocommit=True) as worker,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        worker.execute("SET statement_timeout = '15s'")
        pid = worker.info.backend_pid
        analysis: Future[Any] | None = None

        def after_grant(execute: Any, query: Any, params: Any, many: bool, context: Any) -> Any:
            nonlocal analysis
            result = execute(query, params, many, context)
            if isinstance(query, sql.Composed) and query.as_string().startswith("GRANT SELECT"):
                # Ordinary DML must still work while the publisher holds its locks.
                worker.execute("INSERT INTO public.iki_analyze_probe VALUES (101)")
                analysis = pool.submit(worker.execute, "ANALYZE public.iki_analyze_probe")
                # If GRANT went first, ANALYZE owns the table lock and waits on our
                # catalog update. Otherwise it must wait for our table lock instead.
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    waiting = connection.connection.execute(
                        "SELECT locktype, mode FROM pg_locks WHERE pid = %s AND NOT granted "
                        "AND (relation = 'public.iki_analyze_probe'::regclass "
                        "OR locktype = 'transactionid')",
                        [pid],
                    ).fetchone()
                    if waiting:
                        assert waiting == ("relation", "ShareUpdateExclusiveLock")
                        break
                    if analysis.done():
                        analysis.result()
                        pytest.fail("ANALYZE did not wait for the publisher")
                else:
                    pytest.fail("ANALYZE never reached the table or the catalog update")
            return result

        with connection.execute_wrapper(after_grant):
            assert standby_publisher.configure_publication(PUBLICATION, reader) == [TABLE]
        assert analysis is not None
        analysis.result(timeout=15)


@pytest.mark.parametrize("budget", ["0", "100ms"])
def test_publisher_lock_timeout_rolls_back_and_can_be_retried(
    reader: str, monkeypatch: pytest.MonkeyPatch, budget: str
) -> None:
    monkeypatch.setattr(standby_operations, "operation", lambda *_: nullcontext())
    monkeypatch.setattr(standby_transport, "require_operator", lambda *_: None)

    def publish() -> None:
        call_command(
            "configure_standby_publisher",
            publication=PUBLICATION,
            reader=reader,
            operator="standby operator",
        )

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [budget])
        # For the shorter policy, resetting lock_timeout to 5s would hit this
        # statement timeout first, instead of the retryable lock error.
        statement_limit = "12s" if budget == "0" else "2s"
        cursor.execute("SELECT set_config('statement_timeout', %s, true)", [statement_limit])
        with psycopg.connect(**connection.get_connection_params()) as blocker:
            # Like anti-wraparound vacuum, this session won't yield its lock.
            blocker.execute("LOCK TABLE public.iki_analyze_probe IN SHARE UPDATE EXCLUSIVE MODE")
            with pytest.raises(CommandError, match="safe to retry publication setup"):
                publish()
        cursor.execute("SHOW lock_timeout")
        assert cursor.fetchone()[0] == budget
        cursor.execute(
            "SELECT has_table_privilege(%s, 'public.iki_analyze_probe', 'SELECT')", [reader]
        )
        assert not cursor.fetchone()[0]
        cursor.execute("SELECT FROM pg_publication WHERE pubname = %s", [PUBLICATION])
        assert cursor.fetchone() is None
        publish()
        cursor.execute(
            "SELECT has_table_privilege(%s, 'public.iki_analyze_probe', 'SELECT')", [reader]
        )
        assert cursor.fetchone()[0]
