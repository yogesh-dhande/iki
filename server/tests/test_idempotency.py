"""POST receipts bind a submission to the identities it created (ADR 0414)."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import Any

import psycopg
import psycopg_pool
import pytest
from api_client import Api, problem
from django.core.management import call_command
from django.db import OperationalError, connections
from django.utils import timezone
from org_world import build_world

from iki_server.api.replays import CREATIONS
from iki_server.core import read_only
from iki_server.core.models import IdempotencyReceipt
from iki_server.org import services
from iki_server.org.models import Project, ProjectMembership, Team, TeamMembership

pytestmark = pytest.mark.django_db
KEY = {"Idempotency-Key": "one-submission"}


def test_all_creates_and_launches_publish_the_header() -> None:
    paths = Api().get("/openapi.json").json()["paths"]
    covered = set()
    for path in paths.values():
        if "post" not in path:
            continue
        post = path["post"]
        offered = [p for p in post.get("parameters", []) if p["name"] == "Idempotency-Key"]
        if {"201", "202"} & post["responses"].keys():
            assert offered, post["operationId"]
        if offered:
            assert len(offered) == 1 and offered[0]["in"] == "header"
            assert not offered[0]["required"]
            covered.add(post["operationId"])
    assert covered == CREATIONS.keys()


def test_current_record_and_current_access_on_replay() -> None:
    world = build_world()
    api = Api(world.browser("team_member"))
    body = {"name": "A", "team": str(world.team.pk)}
    made = api.post("/projects", body, headers=KEY)
    assert made.status_code == 201 and "Idempotent-Replayed" not in made
    pk = made.json()["id"]
    receipt = IdempotencyReceipt.objects.get()
    assert receipt.resources == [["project", pk]]
    Project.objects.filter(pk=pk).update(name="Edited")
    body = dict(reversed(body.items()))
    replay = api.post("/projects", body, headers=KEY)
    assert replay.status_code == 201 and replay["Idempotent-Replayed"] == "true"
    assert replay.json()["id"] == pk and replay.json()["name"] == "Edited"
    problem(
        api.post("/projects", {**body, "name": "B"}, headers=KEY), 422, "idempotency_key_reused"
    )
    ProjectMembership.objects.filter(project_id=pk).delete()
    problem(api.post("/projects", body, headers=KEY), 404, "not_found")
    assert not Project.objects.filter(name__in=["A", "B"]).exists()


def test_failures_leave_the_key_free_and_receipts_expire_at_24_hours() -> None:
    world = build_world()
    api = Api(world.browser("org_admin"))
    duplicate = api.post("/teams", {"name": world.team.name}, headers=KEY)
    assert problem(duplicate, 409, "already_exists")["existing"] == {"id": str(world.team.pk)}
    problem(
        api.post("/teams", {"name": "A"}, headers={"Idempotency-Key": "a,b"}),
        422,
        "validation_failed",
    )
    assert not IdempotencyReceipt.objects.exists()
    assert api.post("/teams", {"name": "A"}, headers=KEY).status_code == 201
    old = timezone.now() - IdempotencyReceipt.lifetime
    IdempotencyReceipt.objects.update(created_at=old)
    assert api.post("/teams", {"name": "B"}, headers=KEY).status_code == 201
    call_command("maintain")
    assert IdempotencyReceipt.objects.count() == 1
    IdempotencyReceipt.objects.update(created_at=old)
    call_command("maintain")
    assert not IdempotencyReceipt.objects.exists()


def test_same_key_per_caller_and_operation() -> None:
    world = build_world()
    TeamMembership.objects.create(team=world.team, user=world.users["org_admin"])
    admin = Api(world.browser("org_admin"))
    team = admin.post("/teams", {"name": "A"}, headers=KEY)
    assert team.status_code == 201
    body = {"team": str(world.team.pk), "name": "B"}
    assert admin.post("/projects", body, headers=KEY).status_code == 201
    member = Api(world.browser("team_member"))
    duplicate = member.post("/projects", body, headers=KEY)
    assert "existing" not in problem(duplicate, 409, "already_exists")
    assert member.post("/projects", {**body, "name": "C"}, headers=KEY).status_code == 201


@pytest.mark.django_db(transaction=True)
def test_a_concurrent_submission_never_waits_for_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    world = build_world()
    first, second = (Api(world.browser("org_admin")) for _ in range(2))
    entered, finish = Event(), Event()
    create = services.create_team

    def paused(*args: Any, **kwargs: Any) -> Team:
        entered.set()
        assert finish.wait(15)
        return create(*args, **kwargs)

    monkeypatch.setattr(services, "create_team", paused)

    def send() -> int:
        try:
            return first.post("/teams", {"name": "A"}, headers=KEY).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(send)
        try:
            assert entered.wait(15)
            problem(second.post("/teams", {"name": "A"}, headers=KEY), 409, "in_progress")
        finally:
            finish.set()
        assert result.result() == 201
    assert Team.objects.filter(name="A").count() == 1


def _logged_error(case: str, driver: type[psycopg.OperationalError]) -> psycopg.OperationalError:
    """PostgreSQL 18 errors with the database and relation numbers removed."""
    logged = json.loads((Path(__file__).parent / "data/postgres_errors.json").read_text())[case]
    assert f"{driver.__module__}.{driver.__name__}" == logged["driver"]
    assert driver.sqlstate == logged["sqlstate"]
    return driver(logged["message"])


@pytest.mark.parametrize(
    "lost",
    [
        _logged_error("kill", psycopg.OperationalError),
        _logged_error("full", psycopg.errors.DiskFull),
        psycopg_pool.PoolTimeout("couldn't get a connection after 10.00 sec"),
        psycopg.errors.AdminShutdown("terminating connection due to administrator command"),
        psycopg.errors.ConnectionFailure("connection to server was lost"),
        psycopg.errors.TooManyConnections("sorry, too many clients already"),
    ],
)
def test_a_database_outage_is_unavailable_and_the_same_key_makes_it_once(
    monkeypatch: pytest.MonkeyPatch, lost: psycopg.OperationalError
) -> None:
    """The submission's transaction rolls back with its receipt, so sending it again under
    its key makes it, once (ADR 0432)."""
    world = build_world()
    api = Api(world.browser("org_admin"))
    create = services.create_team

    def outage(*args: Any, **kwargs: Any) -> Team:
        create(*args, **kwargs)
        raise OperationalError(str(lost)) from lost

    monkeypatch.setattr(services, "create_team", outage)
    refused = api.post("/teams", {"name": "A"}, headers=KEY)
    body = problem(refused, 503, "unavailable")
    assert str(lost) not in body["detail"]
    if isinstance(lost, psycopg.errors.DiskFull):
        assert "disk space" in body["detail"] and "base/" not in body["detail"]
    assert refused["Retry-After"] == "10"
    assert not Team.objects.filter(name="A").exists()
    assert not IdempotencyReceipt.objects.exists()
    monkeypatch.setattr(services, "create_team", create)
    made = api.post("/teams", {"name": "A"}, headers=KEY)
    assert made.status_code == 201 and "Idempotent-Replayed" not in made
    again = api.post("/teams", {"name": "A"}, headers=KEY)
    assert again["Idempotent-Replayed"] == "true" and again.json()["id"] == made.json()["id"]
    assert Team.objects.filter(name="A").count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("committed", [False, True])
def test_connection_lost_taking_or_releasing_the_write_lock(
    monkeypatch: pytest.MonkeyPatch, committed: bool
) -> None:
    world = build_world()
    api = Api(world.browser("org_admin"))
    window = read_only.background_window

    @contextmanager
    def disconnected() -> Iterator[str]:
        if committed:
            with window() as why:
                yield why
        lost = _logged_error("kill", psycopg.OperationalError)
        raise OperationalError(str(lost)) from lost

    with monkeypatch.context() as patch:
        patch.setattr(read_only, "background_window", disconnected)
        failed = api.post("/teams", {"name": "A"}, headers=KEY)
    problem(failed, 503, "unavailable")
    assert failed["Retry-After"] == "10"
    assert Team.objects.filter(name="A").exists() is committed
    assert IdempotencyReceipt.objects.exists() is committed

    made = api.post("/teams", {"name": "A"}, headers=KEY)
    assert made.status_code == 201
    assert ("Idempotent-Replayed" in made) is committed
    assert str(Team.objects.get(name="A").pk) == made.json()["id"]


@pytest.mark.parametrize(
    "error",
    [
        psycopg.errors.QueryCanceled("canceling statement due to statement timeout"),
        psycopg.errors.DeadlockDetected("deadlock detected"),
        psycopg.errors.LockNotAvailable("could not obtain lock"),
    ],
)
def test_other_database_errors_are_not_an_outage(
    monkeypatch: pytest.MonkeyPatch, error: psycopg.OperationalError
) -> None:
    world = build_world()

    def failing(*args: Any, **kwargs: Any) -> Team:
        raise OperationalError(str(error)) from error

    monkeypatch.setattr(services, "create_team", failing)
    problem(Api(world.browser("org_admin")).post("/teams", {"name": "A"}), 500, "internal_error")
