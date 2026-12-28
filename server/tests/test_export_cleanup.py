"""Expiry orders a short transaction per export against holds and standby drains."""

import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from typing import Any
from unittest import mock
from uuid import UUID

import pytest
from botocore.exceptions import ClientError
from cleanup_fixtures import place_during_cleanup, refused_cleanup
from django.db import OperationalError, connection, transaction
from django.utils import timezone
from google.api_core import exceptions as google_errors
from org_world import World, build_world
from real_server import server_env

from iki_server.bundles import exports
from iki_server.bundles.models import BundleExport
from iki_server.entities import record_exports
from iki_server.entities.models import EntityExport
from iki_server.files import gcs, storage
from iki_server.files.cleanup import Cleanup
from iki_server.org import holds

pytestmark = pytest.mark.django_db(transaction=True)


def gcs_failure(error: type[Exception]) -> storage.StorageError:
    return gcs.error_from(error("Delete refused"))


@pytest.fixture
def world(s3: Any) -> World:
    return build_world()


@pytest.fixture(params=["bundle", "records"])
def kind(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def ready(
    world: World, kind: str, *, reverse: bool = False
) -> tuple[BundleExport | EntityExport, str]:
    by = world.users["admin"]
    past = timezone.now() - timedelta(minutes=1)
    if kind == "bundle":
        bundle = BundleExport.objects.create(
            project=world.project,
            requested_by=by,
            via="web",
            reason="Inspection",
            selection="All",
            picked=[],
            state="ready",
            sha256="a" * 64,
            expires_at=past,
        )
        key = storage.bundle_key(bundle.pk)
        storage.put_empty(key)
        return bundle, key
    projects = [world.archived.pk, world.project.pk]
    records = EntityExport.objects.create(
        requested_by=by,
        via="web",
        format="csv",
        name="Records.csv",
        selection="All",
        entities=[],
        projects=projects[::-1] if reverse else projects,
        state="ready",
        sha256="a" * 64,
        expires_at=past,
    )
    key = storage.record_export_key(records.pk)
    storage.put_empty(key)
    return records, key


def expire(kind: str, cleanup: Cleanup | None = None) -> int:
    if kind == "bundle":
        return exports.expire(cleanup=cleanup)
    return record_exports.expire(cleanup=cleanup)


def separate[T](work: Callable[[], T]) -> T:
    try:
        return work()
    finally:
        connection.close()


@pytest.mark.parametrize("change", ["hold", "extension", "drain"])
def test_expiry_rechecks_the_candidate_after_locking(world: World, kind: str, change: str) -> None:
    made, key = ready(world, kind)
    original = Cleanup.singles

    def change_candidate() -> None:
        if change == "hold":
            holds.place(world.users["org_admin"], world.project, "Inspection")
        else:
            made.expires_at = timezone.now() + timedelta(days=1)
            made.save(update_fields=["expires_at"])

    def compete(
        self: Cleanup,
        name: str,
        candidates: Iterable[tuple[list[UUID], UUID]],
        delete: Callable[[UUID], bool],
    ) -> int:
        selected = list(candidates)
        assert len(selected) == 1
        if change == "drain":
            with refused_cleanup(type(made)):
                original(self, name, selected, delete)
            return 0
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(separate, change_candidate).result(timeout=10)
        return original(self, name, selected, delete)

    with mock.patch.object(Cleanup, "singles", compete):
        assert expire(kind) == 0
    made.refresh_from_db()
    assert made.state == "ready" and storage.exists(key)


def test_an_export_waits_for_retry_while_the_next_expires(world: World, kind: str) -> None:
    first, blocked = ready(world, kind)
    second, other = ready(world, kind)
    original = storage.delete_for_good

    def delete(key: str) -> int:
        assert storage.cleanup_timeout() is not None
        if key == blocked:
            raise gcs_failure(google_errors.Forbidden)
        return original(key)

    result = Cleanup()
    with mock.patch.object(storage, "delete_for_good", delete):
        assert expire(kind, result) == 1
    assert (result.failures, result.skipped) == (1, 0)
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.state == "ready" and storage.exists(blocked)
    assert second.state == "expired" and not storage.exists(other)
    assert expire(kind) == 1
    assert not storage.exists(blocked)


def collect_during_query() -> None:
    """Run in a child so a deadlock costs only this test."""
    import faulthandler
    import gc

    from psycopg import Cursor
    from psycopg.rows import TupleRow, tuple_row

    def interrupt(
        self: Cleanup,
        kind: str,
        candidates: Iterable[tuple[list[UUID], UUID]],
        delete: Callable[[UUID], bool],
    ) -> int:
        # Keep the interrupted scan alive just as an exception traceback can.
        stream = iter(candidates)
        next(stream)
        cycle: list[object] = [stream]
        cycle.append(cycle)
        raise OperationalError("Interrupted")

    gc.disable()
    with (
        mock.patch.object(Cleanup, "singles", interrupt),
        pytest.raises(OperationalError, match="Interrupted"),
    ):
        exports.expire()

    def collect(cursor: Cursor[TupleRow]) -> Callable[[Sequence[Any]], TupleRow]:
        # psycopg selects the row maker during execute, under its connection lock.
        assert cursor.connection.lock.locked()
        gc.collect()
        return tuple_row(cursor)

    with connection.connection.cursor(row_factory=collect) as cursor:
        faulthandler.dump_traceback_later(5, exit=True)
        cursor.execute("SELECT 1")
        faulthandler.cancel_dump_traceback_later()
        assert cursor.fetchone() == (1,)


def test_interrupted_cleanup_releases_the_cursor_before_collection(
    world: World, tmp_path: Path
) -> None:
    ready(world, "bundle")
    db = connection.settings_dict
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import django; django.setup(); "
            "from test_export_cleanup import collect_during_query; collect_during_query()",
        ],
        env=server_env((db["USER"], db["PASSWORD"]), tmp_path),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_retry_finishes_when_the_delete_succeeded_but_commit_failed(
    world: World, kind: str
) -> None:
    made, key = ready(world, kind)
    with (
        mock.patch.object(
            transaction.get_connection(), "commit", side_effect=OperationalError("Commit failed")
        ),
        pytest.raises(OperationalError, match="Commit failed"),
    ):
        expire(kind)
    made.refresh_from_db()
    assert made.state == "ready" and not storage.exists(key)
    assert expire(kind) == 1
    made.refresh_from_db()
    assert made.state == "expired"


def test_expiry_allows_edits_and_a_waiting_hold_protects_the_next_export(
    world: World, kind: str
) -> None:
    _, first = ready(world, kind)
    _, second = ready(world, kind)
    place_during_cleanup(world, lambda: expire(kind))
    assert not storage.exists(first) and storage.exists(second)


def test_two_workers_only_delete_one_export_once(world: World, kind: str) -> None:
    _, key = ready(world, kind)
    original = storage.delete_for_good

    def compete(stored: str) -> int:
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(separate, lambda: expire(kind)).result(timeout=10) == 0
        return original(stored)

    with mock.patch.object(storage, "delete_for_good", compete):
        assert expire(kind) == 1
    assert not storage.exists(key)


def test_opposite_project_orders_allow_both_workers_to_delete_concurrently(world: World) -> None:
    _, first = ready(world, "records")
    _, second = ready(world, "records", reverse=True)
    together = Barrier(2, timeout=10)
    original = storage.delete_for_good

    def delete(key: str) -> int:
        together.wait()
        return original(key)

    with mock.patch.object(storage, "delete_for_good", delete), ThreadPoolExecutor(2) as pool:
        workers = [pool.submit(separate, record_exports.expire) for _ in range(2)]
        assert [worker.result(timeout=15) for worker in workers] == [1, 1]
    assert not storage.exists(first) and not storage.exists(second)


def test_a_store_outage_limits_each_kind_of_export_independently(world: World) -> None:
    result = Cleanup()
    for kind in ("bundle", "records"):
        for _ in range(5):
            ready(world, kind)
        with mock.patch.object(
            storage,
            "delete_for_good",
            side_effect=gcs_failure(google_errors.ServiceUnavailable),
        ) as delete:
            assert expire(kind, result) == 0
        assert delete.call_count == 3
        assert expire(kind) == 5
    assert (result.failures, result.skipped) == (6, 4)


def test_held_exports_need_no_per_export_locks(world: World, kind: str) -> None:
    _, first = ready(world, kind)
    _, second = ready(world, kind)
    holds.place(world.users["org_admin"], world.project, "Inspection")
    with mock.patch.object(holds, "lock_projects") as lock:
        assert expire(kind) == 0
    lock.assert_not_called()
    assert storage.exists(first) and storage.exists(second)


def test_a_success_breaks_the_run_of_failures(world: World) -> None:
    keys = [ready(world, "records")[1] for _ in range(6)]
    original = storage.delete_for_good

    def delete(key: str) -> int:
        if key not in keys[2::3]:
            raise gcs_failure(google_errors.TooManyRequests)
        return original(key)

    result = Cleanup()
    with mock.patch.object(storage, "delete_for_good", delete):
        assert record_exports.expire(cleanup=result) == 2
    assert (result.failures, result.skipped) == (4, 0)


@pytest.mark.parametrize("backend", ["s3", "gcs"])
def test_four_locked_objects_do_not_stop_the_next_deletion(world: World, backend: str) -> None:
    keys = [ready(world, "bundle")[1] for _ in range(5)]
    original = storage.delete_for_good

    def delete(key: str) -> int:
        if key == keys[-1]:
            return original(key)
        if backend == "s3":
            raise ClientError(
                {
                    "Error": {"Code": "AccessDenied", "Message": "Retention lock"},
                    "ResponseMetadata": {
                        "HTTPStatusCode": 403,
                        "HTTPHeaders": {},
                        "HostId": "test",
                        "RequestId": "test",
                        "RetryAttempts": 0,
                    },
                },
                "DeleteObject",
            )
        raise gcs_failure(google_errors.Forbidden)

    result = Cleanup()
    with mock.patch.object(storage, "delete_for_good", delete):
        assert exports.expire(cleanup=result) == 1
    assert (result.failures, result.skipped) == (4, 0)
    assert all(storage.exists(key) for key in keys[:-1])
    assert not storage.exists(keys[-1])
