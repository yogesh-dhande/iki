"""Worker requests cannot change the published cutoff during a recovery drain."""

import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from api_client import problem
from django.db import DEFAULT_DB_ALIAS, connection
from django.utils import timezone
from org_world import build_world
from test_workers import queued, worker

from iki_server.core import cutover_data, fence, read_only, recovery_mode, standby_publisher
from iki_server.core.standby_verify import _relations
from iki_server.runs.models import Worker, WorkerProof

PUBLICATION = "iki_test_drained_worker"


def published_rows() -> dict[str, tuple[int, str]]:
    with cutover_data.read_snapshot(120):
        tables, binary_text_cast = _relations(DEFAULT_DB_ALIAS, PUBLICATION)
        assert {Worker._meta.db_table, WorkerProof._meta.db_table} <= tables.keys()
        result = {}
        for name, oid in sorted(tables.items()):
            evidence = cutover_data.table_evidence(name, oid, binary_text_cast=binary_text_cast)
            result[name] = (evidence.rows, evidence.sha256)
        return result


def wait_for_request_or_fence(reply: Future[Any]) -> None:
    deadline = time.monotonic() + 15
    with connection.cursor() as cursor:
        while not reply.done():
            cursor.execute(
                "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
            )
            if cursor.fetchone()[0]:
                return
            assert time.monotonic() < deadline, (
                "The request neither returned nor reached the fence."
            )
            time.sleep(0.01)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["lease", "heartbeat"])
@pytest.mark.parametrize("mode", ["read-only", "recovery"])
def test_a_drained_source_does_not_change_published_rows(mode: str, operation: str) -> None:
    world = build_world()
    queued(world)
    client = worker(world)
    lease = client.lease()
    assert lease.status_code == 200
    Worker.objects.filter(pk=client.credential).update(
        last_seen_at=timezone.now() - timedelta(minutes=1)
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user")
        actor = cursor.fetchone()[0]
    standby_publisher.configure_publication(PUBLICATION, actor)
    if mode == "read-only":
        read_only.set_mode(enabled=True, explanation="Drain before promotion", operator="62ao")
        error = "deployment_read_only"
    else:
        recovery_mode.enable(explanation="Drain before promotion", operator="62ao")
        error = "deployment_recovery_mode"

    def request() -> Any:
        try:
            if operation == "lease":
                return client.lease()
            return client.report(lease.json(), "heartbeat", state="running")
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with fence.background(recovery_mode.LOCK, read_only.LOCK, exclusive=True):
            before = published_rows()
            reply = executor.submit(request)
            wait_for_request_or_fence(reply)
            during = published_rows()
        problem(reply.result(timeout=15), 409, error)
    after = published_rows()
    for observed in (during, after):
        differences = {
            name: (before.get(name), observed.get(name))
            for name in sorted(before.keys() | observed.keys())
            if before.get(name) != observed.get(name)
        }
        assert not differences, differences
