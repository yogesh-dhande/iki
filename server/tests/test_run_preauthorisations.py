"""Costly launches under a person's monthly authority (ADR 0050)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from django.db import connections
from django.utils import timezone
from org_world import World, post
from preauthorisation_fixtures import PATH, budget, on_container, priced_vm
from test_api_entities import api_as
from test_oauth import bearer, poll, signed_in_token, start_device
from test_run_approvals import world
from test_runs import COMPUTE, PREDICT, launch, protein

from iki_server.audit.models import AuditEvent
from iki_server.runs.models import ActionRun, RunPreauthorisation

pytestmark = pytest.mark.django_db
__all__ = ["world"]


def start(world: World, token: str, record: str, *, action: str = PREDICT) -> dict[str, Any]:
    made = bearer(
        token,
        "POST",
        f"/actions/{action}/runs",
        {"project": str(world.project.pk), "inputs": {"protein": record}, "reuse": False},
    )
    assert made.status_code == 201, made.content
    return dict(made.json())


@pytest.mark.parametrize("source", ["token", "grant", "cli"])
def test_budget_follows_the_credential(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: str
) -> None:
    priced_vm(monkeypatch, tmp_path)
    runner = api_as(world, "runner")
    record = protein(runner, world.project)["id"]
    if source == "cli":
        started = start_device(scope="read write run")
        browser = world.browser("runner")
        entered = post(browser, "/oauth/device/", {"user_code": started["user_code"]})
        done = post(
            browser, entered["Location"], {"granted": ["read", "write", "run"], "access": "all"}
        )
        assert done.status_code == 200
        token = poll(started["device_code"]).json()["access_token"]
    else:
        _, tokens = signed_in_token(world, "runner", scope="read write run")
        token = tokens["access_token"]
    given = budget(runner, "token" if source == "token" else "grant")
    covered = start(world, token, record)
    assert covered["status"] == "queued"
    assert covered["preauthorisation"] == given["id"]
    assert ActionRun.objects.get(pk=covered["id"]).reserved_cost == 1
    held = start(world, token, record)
    assert held["status"] == "awaiting_approval" and held["preauthorisation"] is None
    assert "exceed" in held["approval"]["reason"]
    [shown] = [c["preauthorisation"] for c in runner.every(PATH) if c["preauthorisation"]]
    assert tuple(Decimal(shown[k]) for k in ("spent", "reserved", "remaining")) == (
        Decimal(0),
        Decimal(1),
        Decimal(0),
    )
    assert launch(runner, world.project, {"protein": record}, PREDICT).json()["status"] == "queued"


def test_only_the_person_can_set_change_and_revoke(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    runner = api_as(world, "runner")
    record = protein(runner, world.project)["id"]
    _, tokens = signed_in_token(world, "runner", scope="read write run")
    token = tokens["access_token"]
    [item] = [c for c in runner.every(PATH) if c["kind"] == "token"]
    path = f"{PATH}/{item['credential']}"
    assert bearer(token, "PUT", path, {"amount": "10"}).status_code == 403
    assert api_as(world, "admin").put(path, {"amount": "10"}).status_code == 403
    assert not RunPreauthorisation.objects.exists()
    later = (timezone.now() + timedelta(days=2)).isoformat()
    assert runner.put(path, {"amount": "10", "expires_at": later}).status_code == 409
    given = budget(runner, "token")
    assert given["expires_at"] == item["expires_at"]
    assert bearer(token, "PUT", path, {"amount": "20"}).status_code == 403
    assert bearer(token, "DELETE", path).status_code == 403
    assert start(world, token, record)["status"] == "queued"
    assert Decimal(runner.put(path, {"amount": "2"}).json()["remaining"]) == 1
    assert runner.delete(path).status_code == 204
    assert start(world, token, record)["status"] == "awaiting_approval"
    assert list(
        AuditEvent.objects.filter(
            action__startswith="run.preauthorisation_", actor=world.users["runner"]
        )
        .order_by("occurred_at")
        .values_list("action", flat=True)
    ) == [
        "run.preauthorisation_set",
        "run.preauthorisation_changed",
        "run.preauthorisation_revoked",
    ]


@pytest.mark.django_db(transaction=True)
def test_only_one_concurrent_launch_can_reserve_the_last_dollar(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    runner = api_as(world, "runner")
    records = [protein(runner, world.project, n)["id"] for n in ("kit", "met")]
    _, tokens = signed_in_token(world, "runner", scope="read write run")
    budget(runner, "grant")
    barrier = Barrier(2)

    def launch_together(record: str) -> str:
        try:
            barrier.wait(timeout=10)
            return str(start(world, tokens["access_token"], record)["status"])
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as threads:
        assert sorted(threads.map(launch_together, records)) == ["awaiting_approval", "queued"]


def test_agent_delegations_share_one_grant_across_tokens(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from test_delegation import Bot, delegate

    priced_vm(monkeypatch, tmp_path)
    runner = api_as(world, "runner")
    record = protein(runner, world.project)["id"]
    bot = Bot(world, role="runner")
    consent = delegate(world, bot, "runner", ("read", "write", "run"))
    given = budget(runner, "grant")
    assert given["expires_at"] is not None
    token = bot.token(consent.grant)
    assert start(world, token, record)["status"] == "queued"
    assert start(world, bot.token(consent.grant), record)["status"] == "awaiting_approval"
    assert (
        bearer(token, "PUT", f"{PATH}/{given['credential']}", {"amount": "100"}).status_code == 403
    )


def test_coverage_requires_the_persons_launch_rights(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    editor = api_as(world)
    signed_in_token(world, scope="read write run")
    [item] = [c for c in editor.every(PATH) if c["kind"] == "grant"]
    answer = editor.put(f"{PATH}/{item['credential']}", {"amount": "1", "kinds": ["vm"]})
    assert answer.status_code == 403


def test_an_excluded_kind_and_an_expired_budget_wait_for_a_person(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    runner = api_as(world, "runner")
    record = protein(runner, world.project)["id"]
    _, tokens = signed_in_token(world, "runner", scope="read write run")
    token = tokens["access_token"]
    budget(runner, "grant", kinds=("container",))
    held = start(world, token, record)
    approval = api_as(world, "admin").get(f"/run-approvals/{held['approval']['id']}").json()
    assert not approval["can"]["decide"]
    assert (
        approval["reason"]
        == held["approval"]["reason"]
        == "This kind of run needs a person's approval."
    )
    budget(runner, "grant")
    RunPreauthorisation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert "ended" in start(world, token, record)["approval"]["reason"]


def test_a_batch_reserves_only_if_the_whole_launch_fits(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    priced_vm(monkeypatch, tmp_path)
    runner = api_as(world, "runner")
    records = [protein(runner, world.project, name)["id"] for name in ("kit", "met")]
    _, tokens = signed_in_token(world, "runner", scope="read write run")
    for amount, expected in (("1", "awaiting_approval"), ("2", "queued")):
        given = budget(runner, "grant", amount)
        assert Decimal(given["reserved"]) == 0
        made = bearer(
            tokens["access_token"],
            "POST",
            f"/actions/{PREDICT}/runs/batch",
            {"each": "protein", "entities": records, "project": str(world.project.pk)},
        )
        assert made.status_code == 201, made.content
        assert [r["status"] for r in made.json()["runs"]] == [expected, expected]
    assert Decimal(budget(runner, "grant", "3")["reserved"]) == 2


def test_service_account_asks_the_person_who_set_its_budget(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from test_delegation import Bot
    from test_oauth import basic, form_post

    from iki_server.org.models import ProjectMembership, ProjectRole

    priced_vm(monkeypatch, tmp_path)
    bot = Bot(world, role="runner", acts_for_people=False)
    admin = world.users["org_admin"]
    ProjectMembership.objects.create(project=world.project, user=admin, role=ProjectRole.RUNNER)
    browser = api_as(world, "org_admin")
    record = protein(browser, world.project)["id"]
    issued = form_post(
        "/oauth/token/",
        {"grant_type": "client_credentials", "scope": "read write run"},
        Authorization=basic(bot.client.client_id, bot.secret),
    )
    token = issued.json()["access_token"]
    [credential] = browser.every(PATH)
    assert credential["client_id"] == bot.client.client_id
    assert credential["issued_at"] and credential["grant"] is None
    assert token not in str(credential)
    budget(browser, "token")
    assert start(world, token, record)["status"] == "queued"
    approval = start(world, token, record)["approval"]
    assert approval["decider"]["id"] == str(admin.pk)
    answer = browser.post(f"/run-approvals/{approval['id']}/approve", {})
    assert answer.status_code == 200, answer.content


def test_a_reproduction_needs_a_live_original_grant_and_its_own_budget(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.oauth import services as oauth
    from iki_server.oauth.models import Consent
    from iki_server.runs import services
    from iki_server.runs.models import Job, JobState, RunOutput, RunStatus

    on_container(monkeypatch, COMPUTE)
    monkeypatch.setattr(services, "plugin_sha", lambda plugin: "a" * 40)
    runner = api_as(world, "runner")
    client, tokens = signed_in_token(world, "runner", scope="read write run")
    token = tokens["access_token"]
    given = budget(runner, "token", kinds=("container",))
    first = start(world, token, protein(runner, world.project)["id"], action=COMPUTE)
    run = ActionRun.objects.get(pk=first["id"])
    consent = Consent.objects.get(client=client)
    assert run.agent and run.agent.grant == consent.grant
    event = AuditEvent.objects.get(action="run.launched", target_id=first["id"])
    assert event.agent == run.agent
    assert event.data["preauthorisation"] == given["id"]
    assert event.data["authorised_by"] == str(world.users["runner"].pk)

    # Complete the job without a charge. Its reservation is free for one reproduction.
    job = Job.objects.get(run=run)
    Job.objects.filter(pk=job.pk).update(state=JobState.SUCCEEDED)
    RunOutput.objects.create(
        job=job, run=run, document={"apiVersion": "iki/v1", "kind": "RunOutput"}
    )
    ActionRun.objects.filter(pk=run.pk).update(
        status=RunStatus.SUCCEEDED, finished_at=timezone.now()
    )
    path = f"/runs/{run.hrid}/reproduce"
    for status in ("queued", "awaiting_approval"):
        copy = bearer(token, "POST", path, {"reason": "Check"})
        assert copy.status_code == 201, copy.content
        assert copy.json()["status"] == status
        assert copy.json()["preauthorisation"] == (given["id"] if status == "queued" else None)

    oauth.revoke_consent(consent, by=world.users["runner"])
    refused = runner.post(path, {"reason": "Check"})
    assert refused.status_code == 409 and "grant" in refused.json()["detail"]
    assert ActionRun.objects.count() == 3
