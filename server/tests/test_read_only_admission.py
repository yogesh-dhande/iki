"""Read-only admission across concurrent PostgreSQL sessions (ADR 0433)."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Barrier
from typing import Any

import pytest
from api_client import Api, problem
from browser import Response
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from org_world import World, build_world
from task_fixtures import add
from test_workers import worker

from iki_server.audit.models import AuditEvent
from iki_server.bundles.models import BundleExport, OutgoingMove
from iki_server.core import read_only, recovery_mode
from iki_server.org.models import (
    OrgRole,
    OrgRoleAssignment,
    Project,
    ProjectMembership,
    ProjectRole,
)
from iki_server.tasks.runner import Runner

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def world(s3: Any) -> World:
    made = build_world()
    OrgRoleAssignment.objects.create(user=made.users["admin"], role=OrgRole.ORG_ADMIN)
    return made


def _session[T](work: Callable[[], T]) -> T:
    try:
        return work()
    finally:
        connection.close()


def _waiting() -> None:
    """Advance only once our admitted write actually blocks the exclusive request."""
    end = time.monotonic() + 10
    with connection.cursor() as cursor:
        while time.monotonic() < end:
            cursor.execute(
                "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted AND locktype='advisory' "
                "AND mode='ExclusiveLock' AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
            )
            if cursor.fetchone()[0]:
                return
            time.sleep(0.01)
    pytest.fail("The switch did not wait for the admitted writer")


def _start(api: Api) -> Response:
    return api.post("/moves", {"reason": "A new deployment for the lab"})


@pytest.mark.parametrize("change", ["project", "org_role", "project_role", "deactivated"])
def test_move_uses_projects_and_roles_at_the_freeze(world: World, change: str) -> None:
    admin = world.users["admin"]
    api = Api(world.browser("admin"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with read_only.write_window() as why:
            assert not why
            move = pool.submit(_session, lambda: _start(api))
            _waiting()
            if change == "project":
                project = Project.objects.create(team=world.team, name="New lab")
                ProjectMembership.objects.create(
                    project=project, user=admin, role=ProjectRole.ADMIN
                )
            elif change == "deactivated":
                admin.is_active = False
                admin.save(update_fields=["is_active"])
            elif change == "org_role":
                OrgRoleAssignment.objects.filter(user=admin, role=OrgRole.ORG_ADMIN).delete()
            else:
                ProjectMembership.objects.filter(project=world.project, user=admin).delete()
        result = move.result(timeout=15)
    if change == "project":
        assert result.status_code == 202, result.content
        assert {p["name"] for p in result.json()["projects"]} == {
            world.project.name,
            world.archived.name,
            "New lab",
        }
        assert BundleExport.objects.count() == 3
    else:
        problem(result, 409, "refused")
        assert not read_only.reason()
        assert not AuditEvent.objects.filter(action="deployment.read_only_enabled").exists()
        assert not OutgoingMove.objects.exists() and not BundleExport.objects.exists()


def test_concurrent_moves_take_the_fence_directly(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    both = Barrier(2)
    enter = read_only.enter

    def together(*args: Any, **kwargs: Any) -> None:
        both.wait(timeout=10)
        enter(*args, **kwargs)

    monkeypatch.setattr(read_only, "enter", together)
    clients = [Api(world.browser("admin")) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda client: _session(lambda: _start(client)), clients))
    started, refused = sorted(results, key=lambda result: result.status_code)
    assert started.status_code == 202
    problem(refused, 409, "refused")
    assert OutgoingMove.objects.count() == 1


def _enable() -> bool:
    return read_only.set_mode(enabled=True, operator="Operator", explanation="Scheduled work")


def test_later_writers_return_while_admitted_work_finishes() -> None:
    world = build_world()
    api = Api(world.browser("admin"))
    machine = worker(world)
    task = add.enqueue(1, 2)
    runner = Runner(queues=["default"])
    claimed = runner.claim()
    assert claimed is not None and str(claimed.pk) == str(task.id)

    def later() -> None:
        with read_only.write_window() as why:
            assert why
        with recovery_mode.background_writes() as (_, reason):
            assert reason == why
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()"
            )
            assert cursor.fetchone() == (0,)
        # A task claimed before the switch returns to the queue with its full budget.
        runner.run(claimed)
        claimed.refresh_from_db()
        assert claimed.attempts == 0 and claimed.lease_token is None
        assert runner.claim() is None
        for reply in (api.post("/entities", {}), machine.lease()):
            problem(reply, 503, "unavailable")
            assert int(reply["Retry-After"]) > 0
        html = api.browser.get("/oauth/authorize/")
        assert html.status_code == 503 and int(html["Retry-After"]) > 0
        assert api.get("/projects").status_code == 200

    with ThreadPoolExecutor(max_workers=2) as pool:
        with read_only.background_window() as why:
            assert not why
            switch = pool.submit(_session, _enable)
            _waiting()
            with read_only.write_window() as nested:
                assert not nested
            pool.submit(_session, later).result(timeout=5)
            assert not switch.done() and not read_only.reason()
        assert switch.result(timeout=10)
    problem(api.post("/entities", {}), 409, "deployment_read_only")


def test_timeout_reports_progress_and_reopens_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read_only, "PROGRESS_SECONDS", 0.02)
    progress = StringIO()

    def attempt() -> None:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '300ms'")
            with pytest.raises(CommandError, match="Timed out"):
                call_command(
                    "read_only_mode",
                    "enable",
                    operator="Operator",
                    reason="Maintenance",
                    stderr=progress,
                )
            cursor.execute("SHOW lock_timeout")
            assert cursor.fetchone() == ("300ms",)
        assert not read_only.reason()
        with read_only.background_window() as why:
            assert not why

    with ThreadPoolExecutor(max_workers=1) as pool, read_only.background_window():
        pool.submit(_session, attempt).result(timeout=10)
    assert "Waiting for writes to finish" in progress.getvalue()
    assert not AuditEvent.objects.filter(action="deployment.read_only_enabled").exists()
    assert _enable()


def test_move_timeout_can_retry_with_the_same_key(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(read_only, "WAIT_MS", 100)
    api = Api(world.browser("admin"))

    def start() -> Response:
        return api.post(
            "/moves", {"reason": "A new deployment"}, headers={"Idempotency-Key": "move"}
        )

    with ThreadPoolExecutor(max_workers=1) as pool, read_only.write_window():
        reply = pool.submit(_session, start).result(timeout=10)
        problem(reply, 503, "unavailable")
        assert int(reply["Retry-After"]) > 0
    assert not OutgoingMove.objects.exists()
    assert start().status_code == 202
