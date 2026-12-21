"""Exercise competing transactions during storage cleanup."""

import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from unittest import mock

import pytest
from django.db import DatabaseError, connection, models, transaction
from org_world import World
from psycopg import sql

from iki_server.audit.models import AuditEvent
from iki_server.core import standby_drain
from iki_server.files import storage
from iki_server.org import holds, services


@contextmanager
def refused_cleanup(model: type[models.Model]) -> Iterator[None]:
    """Refuse the update like a drained publisher. Roll the trigger back with the refusal."""
    with pytest.raises(DatabaseError) as refused, transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute(
                "CREATE FUNCTION refuse_cleanup() RETURNS trigger LANGUAGE plpgsql AS $$"
                " BEGIN RAISE EXCEPTION 'Draining' USING ERRCODE = 'IK001'; END; $$"
            )
            cursor.execute(
                sql.SQL(
                    "CREATE TRIGGER refuse_cleanup BEFORE UPDATE ON {}"
                    " FOR EACH ROW EXECUTE FUNCTION refuse_cleanup()"
                )
                .format(sql.Identifier(model._meta.db_table))
                .as_string()
            )
        with mock.patch.object(storage, "client", side_effect=AssertionError("Storage touched")):
            yield
    assert standby_drain.refusal(refused.value) is not None


def place_during_cleanup(world: World, cleanup: Callable[[], int]) -> None:
    """An edit and its audit event commit while a hold waits inside the first delete."""

    def compete() -> None:
        try:
            services.update_project(
                world.project, world.project.name, "Edited during cleanup", by=world.users["admin"]
            )
            holds.place(world.users["org_admin"], world.project, "Inspection")
        finally:
            connection.close()

    original = storage.delete_for_good
    waiting: Future[None] | None = None

    def delete(key: str) -> int:
        nonlocal waiting
        assert waiting is None, "Cleanup continued past a waiting hold"
        result = original(key)
        waiting = pool.submit(compete)
        end = time.monotonic() + 15
        with connection.cursor() as cursor:
            while True:
                cursor.execute(
                    "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                    "AND locktype = 'advisory' AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
                )
                if cursor.fetchone()[0]:
                    break
                assert not waiting.done() and time.monotonic() < end
                time.sleep(0.01)
        assert AuditEvent.objects.filter(action="project.updated", project=world.project).exists()
        return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        with mock.patch.object(storage, "delete_for_good", delete):
            assert cleanup() == 1
        assert waiting is not None
        waiting.result(timeout=15)
    assert holds.is_held(world.project)
