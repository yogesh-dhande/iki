"""Triggers: a plugin's actions run by themselves when entities change, in projects whose
Admins turn them on, as the Admin who did; what a triggered run writes fires nothing
(ADR 0080)."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from api_client import problem
from django.utils import timezone
from org_world import World
from structlog.testing import capture_logs
from test_api_entities import api_as, create, patch
from test_oauth import bearer, signed_in_token
from test_project_files import add
from test_runs import COMPUTE, launch, protein
from test_workers import WorkerClient, keep_connection, worker, world

from iki_server.accounts import service_accounts
from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent, Via
from iki_server.entities import search
from iki_server.entities.models import Entity, ProjectLink
from iki_server.graph import queries
from iki_server.notifications.models import Notification
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.runs import approvals, triggers
from iki_server.runs import services as run_services
from iki_server.runs.models import (
    ActionRun,
    FiringState,
    ProjectTrigger,
    RunApproval,
    RunStatus,
    TriggerFiring,
)
from iki_server.tasks.runner import Runner

pytestmark = pytest.mark.django_db

__all__ = ["keep_connection", "world"]  # fixtures, from test_workers

NEW = "acme/protein.weigh_new_proteins"
NIGHTLY = "acme/protein.fetch_hemoglobin_nightly"
CHANGED = "acme/protein.weigh_changed_proteins"
IN_TESTING = "acme/protein.measure_samples_in_testing"
FLAG = "acme/protein.flag_samples_of_changed_proteins"
RANK = "acme/protein.rank_received_requests"
BOTH = "acme/protein.measure_logged_or_remeasured_samples"
RELEASED = "acme/protein.measure_released_samples"
QUARANTINED = "acme/protein.measure_quarantined_samples"
RELABELLED = "acme/protein.measure_relabelled_samples"


@pytest.fixture(autouse=True)
def proxied(settings: Any) -> None:
    """fetch_proteins, which the scheduled trigger runs, reaches UniProt through the proxy."""
    settings.IKI_EGRESS_PROXY_URL = "http://egress-proxy:3128"


def run_tasks() -> int:
    return Runner(queues=["default"]).run_ready()


def on(world: World, name: str = NEW, who: str = "admin") -> dict[str, Any]:
    made = api_as(world, who).post(f"/projects/{world.project.pk}/triggers/{name}/enable", {})
    assert made.status_code == 200, made.content
    body: dict[str, Any] = made.json()
    return body


def listed(world: World, who: str = "viewer") -> dict[str, dict[str, Any]]:
    found = api_as(world, who).every(f"/projects/{world.project.pk}/triggers")
    return {t["name"]: t for t in found}


def firings(world: World, **query: Any) -> list[dict[str, Any]]:
    found = api_as(world, "viewer").get(f"/projects/{world.project.pk}/trigger-firings", **query)
    items: list[dict[str, Any]] = found.json()["items"]
    return items


def weigh(pod: WorkerClient) -> dict[str, Any]:
    """Completes the leased compute_properties job, weighing its protein."""
    job = pod.lease().json()
    (entity,) = job["inputs"]["protein"]
    document = {
        "apiVersion": "iki/v1",
        "kind": "RunOutput",
        "updates": {"protein": [{"entity": entity["id"], "values": {"molecular_weight": 1.5}}]},
    }
    answer = pod.report(job, "complete", output=document)
    assert answer.status_code == 200, answer.content
    return job  # type: ignore[no-any-return]


# --- The catalog -------------------------------------------------------------------------------


def test_lists_installed_triggers(world: World) -> None:
    every = api_as(world, "viewer").every("/triggers")
    found = {t["name"]: t for t in every}
    assert [t["name"] for t in every] == sorted(found)
    assert {NIGHTLY, FLAG, IN_TESTING, RANK, CHANGED, NEW, BOTH, RELEASED} <= set(found)
    # A state change is a change of its field (ADR 0311), said as a notification says it.
    assert (found[IN_TESTING]["event"], found[IN_TESTING]["field"]) == (["changed"], ["status"])
    assert (found[IN_TESTING]["to"], found[IN_TESTING]["from"]) == (["in_testing"], [])
    assert (found[RELEASED]["to"], found[RELEASED]["from"]) == (["released"], ["reviewed"])
    assert found[BOTH]["event"] == ["created", "changed"]
    assert found[QUARANTINED]["where"] == {
        "field": "due_on",
        "op": "gte",
        "value": "{{ now }}",
    }
    assert found[RELABELLED]["field"] == ["protein.lims_id"]
    assert found[FLAG]["related"] == {
        "samples": {"direction": "downstream", "depth": 2, "edges": ["reference"]},
        "structures": {"direction": "downstream", "depth": 10, "edges": []},
    }
    assert (found[NIGHTLY]["runs_as_account"], found[RANK]["runs_as_account"]) == (True, True)
    assert (found[NIGHTLY]["event"], found[RANK]["event"]) == (["schedule"], ["received"])
    assert found[NEW] == {
        "name": NEW,
        "plugin": "acme/protein",
        "label": "Weigh new proteins",
        "description": None,
        "event": ["created"],
        "field": [],
        "to": [],
        "from": [],
        "where": None,
        "type": "acme/protein.Protein",
        "schedule": "",
        "timezone": "",
        "action": COMPUTE,
        "action_label": "Compute properties",
        "format": "",
        "file_param": "",
        "input": "protein",
        "related": {},
        "params": {},
        "tier": "backend",
        "runs_as_account": False,
    }


def test_triggers_are_off_until_an_admin_turns_one_on(world: World) -> None:
    before = listed(world)[NEW]
    assert before["enabled"] is False
    assert before["enabled_by"] is None and before["last_fired_at"] is None
    assert before["can"] == {"enable": False, "disable": False}
    assert before["why_not_enable"] is None
    assert listed(world, "admin")[NEW]["can"] == {"enable": True, "disable": False}
    # Nothing fires while it's off.
    protein(api_as(world, "editor"), world.project, "kit")
    assert TriggerFiring.objects.count() == 0

    body = on(world)
    assert body["enabled"] is True
    assert body["enabled_by"]["name"] == world.users["admin"].name
    assert body["can"] == {"enable": False, "disable": True}
    event = AuditEvent.objects.get(action="trigger.enabled")
    assert (event.actor, event.project, event.target_label) == (
        world.users["admin"],
        world.project,
        NEW,
    )
    assert event.data == {"trigger": NEW, "action": COMPUTE, "on": ["created"]}
    # Turning it on again changes nothing.
    on(world)
    assert AuditEvent.objects.filter(action="trigger.enabled").count() == 1
    # Only in this project.
    assert not ProjectTrigger.objects.exclude(project=world.project).exists()


def test_only_admins_who_can_run_its_action_turn_it_on(world: World) -> None:
    for who in ("viewer", "editor", "runner"):
        url = f"/projects/{world.project.pk}/triggers/{NEW}/enable"
        problem(api_as(world, who).post(url, {}), 403, "forbidden")
    problem(
        api_as(world, "admin").post(
            f"/projects/{world.project.pk}/triggers/acme/protein.nope/enable", {}
        ),
        404,
        "not_found",
    )
    assert ProjectTrigger.objects.count() == 0


def test_no_token_turns_one_on(world: World) -> None:
    """Its runs are launched as the person: no agent can set that up for them."""
    _, tokens = signed_in_token(world, "admin", scope="read write")
    url = f"/projects/{world.project.pk}/triggers/{NEW}/enable"
    turned = bearer(tokens["access_token"], "POST", url, {})
    assert turned.status_code == 403, turned.content
    assert turned.json()["code"] == "web_only"
    assert ProjectTrigger.objects.count() == 0
    # Turning one off is fine: it only stops runs.
    on(world)
    off = bearer(
        tokens["access_token"],
        "POST",
        f"/projects/{world.project.pk}/triggers/{NEW}/disable",
        {},
    )
    assert off.status_code == 200, off.content
    assert off.json()["enabled"] is False


# --- Firing ------------------------------------------------------------------------------------


def test_a_new_entity_fires_a_run_as_the_admin(world: World) -> None:
    on(world)
    kit = protein(api_as(world, "editor"), world.project, "kit")
    (firing,) = TriggerFiring.objects.all()
    assert (firing.state, firing.event, str(firing.entity_id), firing.revision) == (
        FiringState.PENDING,
        "created",
        kit["id"],
        1,
    )
    assert run_tasks() >= 1
    firing.refresh_from_db()
    assert firing.state == FiringState.LAUNCHED and firing.fired_at is not None
    run = firing.run
    assert run is not None
    assert (run.action, run.requested_by, run.via) == (COMPUTE, world.users["admin"], "trigger")
    assert run.reason == f"Trigger “Weigh new proteins”: {kit['hrid']} was created."
    assert run.status == RunStatus.QUEUED
    launched = AuditEvent.objects.get(action="run.launched")
    assert (launched.actor, launched.via) == (world.users["admin"], Via.TRIGGER)

    body = api_as(world, "viewer").get(f"/runs/{run.hrid}").json()
    assert body["via"] == "trigger"
    assert body["trigger"] == {
        "name": NEW,
        "label": "Weigh new proteins",
        "event": "created",
        "entity": kit["id"],
        "revision": 1,
        "source": None,
        "source_revision": None,
        "by_reference": False,
        "scheduled_for": None,
        "since": None,
        "enabled_by": {"id": str(world.users["admin"].pk), "name": world.users["admin"].name},
    }
    (listed_firing,) = firings(world)
    assert listed_firing["trigger"] == NEW
    assert listed_firing["label"] == "Weigh new proteins"
    assert listed_firing["entity"] == {
        "id": kit["id"],
        "hrid": kit["hrid"],
        "type": "acme/protein.Protein",
    }
    assert listed_firing["run"] == {"id": str(run.pk), "hrid": run.hrid, "status": "queued"}
    assert (listed_firing["state"], listed_firing["error"]) == ("launched", None)
    assert listed(world)[NEW]["last_fired_at"] is not None
    # A person's own runs say nothing of triggers.
    own = launch(api_as(world, "editor"), world.project, {"protein": kit["id"]})
    assert own.json()["trigger"] is None


def test_a_run_page_reports_a_file_trigger(world: World) -> None:
    kit = protein(api_as(world, "editor"), world.project, "kit")
    csv = add(world.project, "plate.csv", "text/csv")
    run_id = launch(api_as(world, "editor"), world.project, {"protein": kit["id"]}).json()["id"]
    ActionRun.objects.filter(pk=run_id).update(via=Via.TRIGGER)
    trigger = ProjectTrigger.objects.create(
        project=world.project,
        trigger="acme/protein.read_collected_csv",
        enabled_by=world.users["admin"],
        enabled_at=timezone.now(),
    )
    TriggerFiring.objects.create(
        trigger=trigger,
        event="file_added",
        file=csv,
        run_id=run_id,
        state=FiringState.LAUNCHED,
        fired_at=timezone.now(),
    )

    shown = api_as(world, "viewer").get(f"/runs/{run_id}")
    assert shown.status_code == 200, shown.content
    assert shown.json()["trigger"]["event"] == "file_added"
    assert shown.json()["trigger"]["entity"] is None


def test_trigger_history_names_the_firing_record_according_to_current_access(world: World) -> None:
    on(world)
    entity = protein(api_as(world, "editor"), world.project, "kit")
    run_tasks()
    run = ActionRun.objects.get()
    # Simulate a firing whose record is now private to its own readers.
    ProjectLink.objects.filter(project=world.project, entity_id=entity["id"]).delete()
    result = api_as(world, "viewer").get(f"/runs/{run.hrid}")
    assert result.status_code == 200, result.content
    assert (
        entity["hrid"].encode() not in result.content
        and entity["id"].encode() not in result.content
    )
    assert result.json()["trigger"]["event"] == "created"
    (firing,) = firings(world)
    assert firing["entity"] is None and firing["revision"] is None


# --- Selecting events (ADR 0311, ADR 0312) ----------------------------------------------------


SAMPLE = "acme/protein.Sample"


def logged(world: World, project: Project | None = None, **values: Any) -> dict[str, Any]:
    made = create(api_as(world, "editor"), project or world.project, values, SAMPLE)
    assert made.status_code == 201, made.content
    body: dict[str, Any] = made.json()
    return body


def edit(world: World, record: dict[str, Any], **values: Any) -> dict[str, Any]:
    api = api_as(world, "editor")
    etag = api.get(f"/entities/{record['id']}")["ETag"]
    changed = patch(api, record["id"], {"values": values}, etag)
    assert changed.status_code == 200, changed.content
    body: dict[str, Any] = changed.json()
    return body


def lab(world: World) -> None:
    """The editor tests samples, the admin reviews them, the viewer is QA."""
    from test_states import ANALYST, QA, REVIEWER, roles

    roles(world, editor=(ANALYST,), admin=(REVIEWER,), viewer=(QA,))


def put(world: World, who: str, record: dict[str, Any], field: str, state: str) -> Any:
    from test_states import set_

    return set_(world, who, record["id"], field, state, "Spilled" if field == "custody" else "")


def fired(name: str) -> list[tuple[str, str, int | None]]:
    return [
        (f.event, str(f.entity_id), f.revision)
        for f in TriggerFiring.objects.filter(trigger__trigger=name).order_by("id")
    ]


def test_one_trigger_fires_on_a_record_made_and_on_its_field_changing(world: World) -> None:
    """`on: [created, changed]`: `field` narrows the change, not the making."""
    on(world, BOTH)
    made = logged(world, label="S-1", concentration={"value": 1.2, "unit": "mg/mL"})
    assert fired(BOTH) == [("created", made["id"], 1)]
    edit(world, made, label="S-1a")
    assert len(fired(BOTH)) == 1
    edit(world, made, concentration={"value": 1.4, "unit": "mg/mL"})
    assert fired(BOTH)[1:] == [("changed", made["id"], 3)]
    run_tasks()
    reasons = [f.run.reason for f in TriggerFiring.objects.order_by("id") if f.run]
    assert [r.rsplit(": ", 1)[1] for r in reasons] == [
        f"{made['hrid']} was created.",
        f"{made['hrid']} changed.",
    ]


def test_a_trigger_from_a_state_fires_only_on_leaving_it(world: World) -> None:
    """`from: [reviewed]`, `to: [released]`: released from review, not straight from testing."""
    lab(world)
    on(world, RELEASED)
    reviewed, rushed = logged(world, label="S-1"), logged(world, label="S-2")
    for step, who in (("in_testing", "editor"), ("in_review", "editor"), ("reviewed", "admin")):
        put(world, who, reviewed, "status", step)
    put(world, "viewer", rushed, "status", "in_testing")
    assert fired(RELEASED) == []
    done = put(world, "viewer", reviewed, "status", "released")
    put(world, "viewer", rushed, "status", "released")
    assert fired(RELEASED) == [("changed", reviewed["id"], done["revision"])]


def test_a_trigger_with_conditions_fires_for_the_records_they_find(world: World) -> None:
    """`where` finds the records as the change leaves them: a sample quarantined before it's
    due, not one already late."""
    lab(world)
    on(world, QUARANTINED)
    today = timezone.now().date()
    late = logged(world, label="S-late", due_on=str(today - timedelta(days=1)))
    soon = logged(world, label="S-soon", due_on=str(today))
    put(world, "viewer", late, "custody", "quarantined")
    put(world, "viewer", soon, "custody", "quarantined")
    assert [entity for _, entity, _ in fired(QUARANTINED)] == [soon["id"]]


def test_a_change_to_what_records_name_fires_for_this_projects_records_only(
    world: World,
) -> None:
    """`field: protein.lims_id` fires for each sample naming the protein whose LIMS ID
    changed: in the protein's own project, where its Admin turned it on, and not for a
    sample of another project it's linked into, even with the trigger on there too."""
    editor = api_as(world, "editor")
    kit = protein(editor, world.project, "kit")
    other = Project.objects.create(team=world.team, name="Elsewhere")
    for who, role in (("editor", ProjectRole.EDITOR), ("admin", ProjectRole.ADMIN)):
        ProjectMembership.objects.create(project=other, user=world.users[who], role=role)
    ProjectLink.objects.create(entity_id=kit["id"], project=other)
    on(world, RELABELLED)
    there = api_as(world, "admin").post(f"/projects/{other.pk}/triggers/{RELABELLED}/enable", {})
    assert there.status_code == 200, there.content
    mine = logged(world, label="S-1", protein=kit["id"])
    logged(world, other, label="S-2", protein=kit["id"])
    logged(world, label="S-3")
    edit(world, mine, label="S-1a")  # its own change isn't its protein's
    relabelled = edit(world, kit, lims_id="P-77")
    (firing,) = TriggerFiring.objects.filter(trigger__trigger=RELABELLED)
    assert (firing.trigger.project, str(firing.entity_id), firing.revision) == (
        world.project,
        mine["id"],
        2,
    )
    assert (str(firing.source_id), firing.source_revision) == (kit["id"], relabelled["revision"])
    run_tasks()
    firing.refresh_from_db()
    assert firing.run is not None
    assert firing.run.reason.endswith(f"{mine['hrid']} refers to {kit['hrid']}, which changed.")
    (listed_firing,) = firings(world, trigger=RELABELLED)
    assert listed_firing["source"] == {
        "id": kit["id"],
        "hrid": kit["hrid"],
        "type": "acme/protein.Protein",
    }
    assert (listed_firing["source_revision"], listed_firing["by_reference"]) == (
        relabelled["revision"],
        True,
    )
    shown = api_as(world, "viewer").get(f"/runs/{firing.run.hrid}").json()["trigger"]
    assert (shown["event"], shown["source"], shown["by_reference"]) == (
        "changed",
        {"id": kit["id"], "hrid": kit["hrid"]},
        True,
    )
    # Its protein out of their sight, a reader sees the sample, and that something it
    # refers to changed, not what.
    ProjectLink.objects.filter(project=world.project, entity_id=kit["id"]).delete()
    Entity.objects.filter(pk=kit["id"]).update(owner_project=other)
    (hidden,) = firings(world, trigger=RELABELLED)
    assert (hidden["entity"]["id"], hidden["source"], hidden["source_revision"]) == (
        mine["id"],
        None,
        None,
    )
    assert hidden["by_reference"] is True
    shown = api_as(world, "viewer").get(f"/runs/{firing.run.hrid}").json()
    assert (shown["trigger"]["source"], shown["trigger"]["by_reference"]) == (None, True)
    assert shown["reason"] == "Triggered by a change to an entity you can’t read."


def test_a_trigger_and_a_notification_with_one_selector_fire_on_the_same_changes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixture's Sample notifications `released`, `quarantined` and `relabelled` each
    have a trigger with the same selector: through one matcher, each fires for exactly the
    records and changes the other does (ADR 0312)."""
    from iki_server.notifications import declared

    pairs = {
        f"{SAMPLE}.released": RELEASED,
        f"{SAMPLE}.quarantined": QUARANTINED,
        f"{SAMPLE}.relabelled": RELABELLED,
    }
    told: list[tuple[str, str]] = []
    fire = declared._fire

    def spy(d: Any, record: Any, change: Any, **kw: Any) -> None:
        if d.kind in pairs:
            told.append((pairs[d.kind], str(record.pk)))
        fire(d, record, change, **kw)

    monkeypatch.setattr(declared, "_fire", spy)
    lab(world)
    for name in pairs.values():
        on(world, name)
    editor = api_as(world, "editor")
    kit, other_kit = protein(editor, world.project, "kit"), protein(editor, world.project, "met")
    today = timezone.now().date()
    first = logged(world, label="S-1", protein=kit["id"], due_on=str(today))
    second = logged(world, label="S-2", protein=kit["id"], due_on=str(today - timedelta(days=1)))
    third = logged(world, label="S-3", protein=other_kit["id"], due_on=str(today))

    def step(change: Any) -> None:
        told.clear()
        before = set(TriggerFiring.objects.values_list("pk", flat=True))
        change()
        firing = [
            (f.trigger.trigger, str(f.entity_id))
            for f in TriggerFiring.objects.exclude(pk__in=before).select_related("trigger")
        ]
        assert sorted(firing) == sorted(told)
        seen.append(len(told))

    seen: list[int] = []
    for state, who in (("in_testing", "editor"), ("in_review", "editor"), ("reviewed", "admin")):
        step(lambda s=state, w=who: put(world, w, first, "status", s))
    step(lambda: put(world, "viewer", first, "status", "released"))
    step(lambda: put(world, "viewer", second, "status", "in_testing"))
    step(lambda: put(world, "viewer", second, "status", "released"))
    step(lambda: put(world, "viewer", second, "custody", "quarantined"))
    step(lambda: put(world, "viewer", third, "custody", "quarantined"))
    step(lambda: edit(world, kit, lims_id="P-77"))
    step(lambda: edit(world, kit, host="Homo sapiens"))
    step(lambda: edit(world, other_kit, lims_id="P-78"))
    # Released once, quarantined once (the one not yet due), relabelled twice then once.
    assert seen == [0, 0, 0, 1, 0, 0, 0, 1, 2, 0, 1]


# --- Related entities (ADR 0123) ----------------------------------------------------------------


def sample(world: World, project: Project, label: str, of: dict[str, Any], **values: Any) -> Any:
    values = {"label": label, "protein": of["id"], **values}
    made = create(api_as(world, "editor"), project, values, "acme/protein.Sample")
    assert made.status_code == 201, made.content
    return made.json()


def summarise(world: World, kit: dict[str, Any]) -> TriggerFiring:
    """Changes the protein's summary, which fires FLAG, and fires it."""
    changed = patch(api_as(world, "editor"), kit["id"], {"values": {"summary": "New"}}, '"1"')
    assert changed.status_code == 200, changed.content
    run_tasks()
    return TriggerFiring.objects.get()


def test_a_trigger_gives_its_action_what_is_related(world: World) -> None:
    """A protein's samples in the project, not archived, go to the action's ``samples``;
    another project's record of the same protein, and its samples, don't."""
    on(world, FLAG)
    editor = api_as(world, "editor")
    kit = protein(editor, world.project, "kit")
    s1 = sample(world, world.project, "S-1", kit)
    s2 = sample(world, world.project, "S-2", kit)
    gone = sample(world, world.project, "S-3", kit)
    assert patch(editor, gone["id"], {"archived": True}, '"1"').status_code == 200
    elsewhere = Project.objects.create(team=world.team, name="Elsewhere")
    for who in ("editor", "admin"):
        ProjectMembership.objects.create(
            project=elsewhere, user=world.users[who], role=ProjectRole.EDITOR
        )
    sample(world, elsewhere, "S-4", protein(editor, elsewhere, "kit"))

    firing = summarise(world, kit)
    assert firing.state == FiringState.LAUNCHED, firing.error
    assert firing.related == {"samples": 2, "structures": 0}
    run = firing.run
    assert run is not None
    given = {(i.name, str(i.entity_id)) for i in run.inputs.all()}
    assert given == {("protein", kit["id"]), ("samples", s1["id"]), ("samples", s2["id"])}
    assert run.reason == (
        f"Trigger “Flag a changed protein's samples”: {kit['hrid']} changed. "
        "With 2 related samples."
    )
    (listed_firing,) = firings(world)
    assert listed_firing["related"] == {"samples": 2, "structures": 0}


def test_with_nothing_related_it_runs_nothing(world: World) -> None:
    on(world, FLAG)
    kit = protein(api_as(world, "editor"), world.project, "kit")
    firing = summarise(world, kit)
    assert (firing.state, firing.run) == (FiringState.SKIPPED, None)
    assert firing.error == {
        "code": "nothing_related",
        "message": f"Nothing is downstream of {kit['hrid']} for `samples`.",
    }


def test_all_that_is_related_or_none(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hold or a recall that reached only some would look done when it isn't."""
    on(world, FLAG)
    kit = protein(api_as(world, "editor"), world.project, "kit")
    for n in range(3):
        sample(world, world.project, f"S-{n}", kit)
    monkeypatch.setattr(triggers, "MAX_RELATED", 2)
    firing = summarise(world, kit)
    assert (firing.state, firing.run) == (FiringState.FAILED, None)
    assert firing.error == {
        "code": "too_many",
        "message": f"More than 2 entities are downstream of {kit['hrid']} for `samples`, the "
        "most it takes, so no run started.",
    }
    assert listed(world)[FLAG]["enabled"] is True


def test_a_walk_too_slow_fails_the_firing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    on(world, FLAG)
    kit = protein(api_as(world, "editor"), world.project, "kit")
    sample(world, world.project, "S-1", kit)

    def slow(*args: Any) -> Any:
        raise search.TooSlow

    monkeypatch.setattr(queries, "related", slow)
    firing = summarise(world, kit)
    assert firing.state == FiringState.FAILED
    assert firing.error is not None and firing.error["code"] == "too_slow"


def test_related_entities_are_what_the_admin_reads(world: World) -> None:
    """The walk is the Admin's: an Admin who can no longer run it walks nothing, and the
    trigger is turned off, as for any firing."""
    on(world, FLAG)
    kit = protein(api_as(world, "editor"), world.project, "kit")
    sample(world, world.project, "S-1", kit)
    ProjectMembership.objects.filter(project=world.project, user=world.users["admin"]).update(
        role=ProjectRole.VIEWER
    )
    firing = summarise(world, kit)
    assert firing.state == FiringState.FAILED
    assert firing.error is not None and firing.error["code"] == "not_allowed"
    assert firing.related is None
    assert listed(world)[FLAG]["enabled"] is False


def test_firing_twice_launches_once(world: World) -> None:
    on(world)
    protein(api_as(world, "editor"), world.project, "kit")
    firing = TriggerFiring.objects.get()
    assert triggers.fire(str(firing.pk)) == "launched"
    assert triggers.fire(str(firing.pk)) == "already fired"
    run_tasks()
    assert ActionRun.objects.count() == 1


def test_a_triggered_runs_changes_fire_nothing(world: World) -> None:
    """Loop protection: weigh_changed_proteins fires on any change to a protein, and the
    runs it starts change proteins."""
    on(world, CHANGED)
    editor = api_as(world, "editor")
    kit = protein(editor, world.project, "kit")
    assert TriggerFiring.objects.count() == 0  # created, not changed
    pod = worker(world)
    # A person's run changes the protein: that fires the trigger.
    launch(editor, world.project, {"protein": kit["id"]})
    weigh(pod)
    (firing,) = TriggerFiring.objects.all()
    assert firing.event == "changed" and firing.revision == 2
    run_tasks()
    firing.refresh_from_db()
    assert firing.run is not None and firing.run.via == "trigger"
    # The triggered run changes it again, and fires nothing.
    weigh(pod)
    firing.run.refresh_from_db()
    assert firing.run.status == RunStatus.SUCCEEDED
    assert TriggerFiring.objects.count() == 1
    run_tasks()
    assert ActionRun.objects.count() == 2


def test_a_change_by_a_person_fires_an_update_trigger(world: World) -> None:
    on(world, CHANGED)
    editor = api_as(world, "editor")
    kit = protein(editor, world.project, "kit")
    changed = patch(editor, kit["id"], {"values": {"host": "Homo sapiens"}}, '"1"')
    assert changed.status_code == 200, changed.content
    (firing,) = TriggerFiring.objects.all()
    assert (firing.event, firing.revision) == ("changed", 2)
    run_tasks()
    firing.refresh_from_db()
    assert firing.run is not None
    assert firing.run.reason.endswith(f"{kit['hrid']} changed.")


def test_entities_of_other_projects_fire_nothing(world: World) -> None:
    on(world)
    other = Project.objects.create(team=world.team, name="Elsewhere")
    ProjectMembership.objects.create(
        project=other, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    protein(api_as(world, "editor"), other, "kit")
    assert TriggerFiring.objects.count() == 0


def test_turned_off_triggers_fire_nothing_more(world: World) -> None:
    on(world)
    editor = api_as(world, "editor")
    protein(editor, world.project, "kit")
    off = api_as(world, "admin").post(f"/projects/{world.project.pk}/triggers/{NEW}/disable", {})
    assert off.status_code == 200, off.content
    body = off.json()
    assert (body["enabled"], body["disabled_by"]["name"]) == (False, world.users["admin"].name)
    assert body["enabled_by"]["name"] == world.users["admin"].name  # who it last ran as
    assert AuditEvent.objects.get(action="trigger.disabled").actor == world.users["admin"]
    # What fired before it was turned off is skipped; nothing new fires.
    run_tasks()
    firing = TriggerFiring.objects.get()
    assert firing.state == FiringState.SKIPPED
    assert firing.error == {"code": "turned_off", "message": "The trigger was turned off first."}
    protein(editor, world.project, "met")
    assert TriggerFiring.objects.count() == 1
    assert ActionRun.objects.count() == 0


def test_an_archived_entity_is_skipped(world: World) -> None:
    on(world)
    editor = api_as(world, "editor")
    kit = protein(editor, world.project, "kit")
    archived = patch(editor, kit["id"], {"archived": True}, '"1"')
    assert archived.status_code == 200, archived.content
    run_tasks()
    firing = TriggerFiring.objects.get()
    assert firing.state == FiringState.SKIPPED
    assert firing.error is not None and firing.error["code"] == "archived"


def test_an_admin_who_loses_their_role_turns_it_off(world: World) -> None:
    on(world)
    ProjectMembership.objects.filter(project=world.project, user=world.users["admin"]).update(
        role=ProjectRole.VIEWER
    )
    protein(api_as(world, "editor"), world.project, "kit")
    run_tasks()
    firing = TriggerFiring.objects.get()
    assert firing.state == FiringState.FAILED
    assert firing.error is not None and firing.error["code"] == "not_allowed"
    row = ProjectTrigger.objects.get()
    assert (row.enabled, row.disabled_by) == (False, None)
    assert "can no longer run" in row.disabled_reason
    event = AuditEvent.objects.get(action="trigger.disabled")
    assert event.actor is None and event.data["reason"] == row.disabled_reason
    told = Notification.objects.get(kind="trigger.turned_off")
    assert told.recipient == world.users["admin"]
    assert told.title == f"“Weigh new proteins” was turned off in {world.project.name}"
    assert told.path == f"/projects/{world.project.slug}/automation/triggers/"
    assert listed(world)[NEW]["disabled_reason"] == row.disabled_reason
    # Another Admin may turn it on again: its runs are then theirs.
    ProjectMembership.objects.filter(project=world.project, user=world.users["admin"]).update(
        role=ProjectRole.ADMIN
    )
    assert on(world)["disabled_reason"] == ""


def test_lost_firings_are_swept_up(world: World) -> None:
    on(world)
    protein(api_as(world, "editor"), world.project, "kit")
    firing = TriggerFiring.objects.get()
    assert triggers.recover() == 0  # too soon: its task will fire it
    TriggerFiring.objects.filter(pk=firing.pk).update(
        created_at=firing.created_at - timedelta(minutes=2)
    )
    assert triggers.recover() == 1
    firing.refresh_from_db()
    assert firing.state == FiringState.LAUNCHED


def test_a_firing_whose_launch_keeps_breaking_fails_without_holding_up_the_rest(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    on(world)
    editor = api_as(world, "editor")
    broken = protein(editor, world.project, "kit")
    protein(editor, world.project, "src")
    # Both tasks were lost; the broken one fired first, so a sweep comes to it first.
    TriggerFiring.objects.update(created_at=timezone.now() - timedelta(minutes=2))
    first, second = TriggerFiring.objects.order_by("id")
    assert str(first.entity_id) == broken["id"]
    launch = run_services.launch

    def launch_or_break(
        user: User, action: Any, project: Project, inputs: Any, *a: Any, **k: Any
    ) -> Any:
        if [first.entity_id] in inputs.values():
            raise RuntimeError("a bug in launching this one")
        return launch(user, action, project, inputs, *a, **k)

    monkeypatch.setattr(run_services, "launch", launch_or_break)
    with capture_logs() as logs:
        assert triggers.recover() == 1
    second.refresh_from_db()
    assert second.state == FiringState.LAUNCHED
    first.refresh_from_db()
    assert (first.state, first.failures, first.run) == (FiringState.PENDING, 1, None)
    (failed,) = [e for e in logs if e["event"] == "trigger_fire_failed"]
    assert failed["firing"] == str(first.pk) and failed["failures"] == 1
    assert failed["log_level"] == "error"
    # It's tried each pass, and fails after the last: never pending for good.
    for _ in range(triggers.MAX_FAILURES - 2):
        assert triggers.recover() == 0
    assert triggers.recover() == 1
    first.refresh_from_db()
    assert (first.state, first.failures, first.run) == (FiringState.FAILED, 5, None)
    assert first.error == {
        "code": "launch_failed",
        "message": "Its run couldn't start: launching it failed 5 times with an unexpected "
        "error, which the server's log records.",
    }
    shown = {f["id"]: f for f in firings(world)}[str(first.pk)]
    assert (shown["state"], shown["error"]) == ("failed", first.error)
    assert triggers.recover() == 0


def test_firings_can_be_narrowed_to_a_trigger(world: World) -> None:
    on(world)
    on(world, CHANGED)
    editor = api_as(world, "editor")
    kit = protein(editor, world.project, "kit")
    patch(editor, kit["id"], {"values": {"host": "Mus musculus"}}, '"1"')
    assert [f["trigger"] for f in firings(world)] == [CHANGED, NEW]  # newest first
    assert [f["trigger"] for f in firings(world, trigger=NEW)] == [NEW]
    outsider = api_as(world, "outsider")
    problem(outsider.get(f"/projects/{world.project.pk}/trigger-firings"), 404, "not_found")


# --- Approval ----------------------------------------------------------------------------------


def test_runs_on_costly_tiers_wait_for_the_admin(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The test deployment's actions run on the backend; holding that tier stands in for the
    container and VM tiers."""
    monkeypatch.setattr(approvals, "APPROVAL_TIERS", approvals.APPROVAL_TIERS | {"backend"})
    on(world)
    kit = protein(api_as(world, "editor"), world.project, "kit")
    run_tasks()
    firing = TriggerFiring.objects.get()
    run = firing.run
    assert run is not None and run.status == RunStatus.AWAITING_APPROVAL
    approval = RunApproval.objects.get()
    assert (approval.requested_by, approval.trigger) == (world.users["admin"], firing.trigger)
    assert (approval.client, approval.agent) == ("", None)
    told = Notification.objects.get(kind="run.approval_requested")
    assert told.recipient == world.users["admin"]
    assert told.title == (
        f"The trigger “Weigh new proteins” asks to start a run of Compute properties in "
        f"{world.project.name}"
    )
    admin = api_as(world, "admin")
    body = admin.get(f"/runs/{run.hrid}").json()
    assert body["approval"]["trigger"] == {"name": NEW, "label": "Weigh new proteins"}
    assert body["approval"]["can"]["decide"] is True
    approved = admin.post(f"/run-approvals/{approval.pk}/approve", {})
    assert approved.status_code == 200, approved.content
    run.refresh_from_db()
    assert run.status == RunStatus.QUEUED
    assert str(firing.entity_id) == kit["id"]


# --- Scheduled ---------------------------------------------------------------------------------


def robot(world: World, role: ProjectRole = ProjectRole.EDITOR) -> User:
    """A service account that's a member of the project."""
    account = service_accounts.create("Nightly sync", "", by=world.users["org_admin"])
    ProjectMembership.objects.create(project=world.project, user=account, role=role)
    return account


def scheduled_on(world: World, account: User) -> dict[str, Any]:
    made = api_as(world, "admin").post(
        f"/projects/{world.project.pk}/triggers/{NIGHTLY}/enable", {"run_as": str(account.pk)}
    )
    assert made.status_code == 200, made.content
    body: dict[str, Any] = made.json()
    return body


def due(world: World) -> ProjectTrigger:
    row = ProjectTrigger.objects.get(project=world.project, trigger=NIGHTLY)
    assert row.next_run_at is not None
    return row


def test_a_scheduled_trigger_runs_as_a_service_account(world: World) -> None:
    before = listed(world, "admin")[NIGHTLY]
    assert (before["event"], before["schedule"], before["timezone"]) == (
        ["schedule"],
        "0 3 * * *",
        "Europe/Zurich",
    )
    # None to run as yet.
    assert before["run_as_choices"] == []
    assert before["why_not_enable"] is not None
    assert "runs as a service account" in before["why_not_enable"]
    account = robot(world)
    assert [c["name"] for c in listed(world, "admin")[NIGHTLY]["run_as_choices"]] == [
        "Nightly sync"
    ]
    assert listed(world)[NIGHTLY]["run_as_choices"] == []  # only Admins see them
    url = f"/projects/{world.project.pk}/triggers/{NIGHTLY}/enable"
    problem(api_as(world, "admin").post(url, {}), 409, "refused")
    human = {"run_as": str(world.users["editor"].pk)}
    problem(api_as(world, "admin").post(url, human), 409, "refused")

    body = scheduled_on(world, account)
    assert body["run_as"]["name"] == "Nightly sync"
    assert body["enabled_by"]["name"] == world.users["admin"].name
    row = due(world)
    at = row.next_run_at
    assert at is not None
    # 03:00 in Zurich is 01:00 or 02:00 UTC.
    assert at.astimezone(UTC).hour in (1, 2)
    assert body["next_run_at"] is not None
    event = AuditEvent.objects.get(action="trigger.enabled")
    assert (event.data["run_as"], event.data["schedule"]) == ("Nightly sync", "0 3 * * *")

    assert triggers.tick(at - timedelta(seconds=1)) == 0
    assert triggers.tick(at + timedelta(seconds=30)) == 1
    firing = TriggerFiring.objects.get()
    assert (firing.event, firing.entity, firing.scheduled_for, firing.since) == (
        "schedule",
        None,
        at,
        None,
    )
    row.refresh_from_db()
    assert row.next_run_at is not None and row.next_run_at > at
    run_tasks()
    firing.refresh_from_db()
    run = firing.run
    assert run is not None
    assert (run.requested_by, run.via, run.params) == (account, "trigger", {"accession": "P69905"})
    assert run.reason.startswith("Scheduled trigger “Fetch hemoglobin nightly”, for ")
    shown = api_as(world, "viewer").get(f"/runs/{run.hrid}").json()["trigger"]
    assert shown["event"] == "schedule" and shown["entity"] is None
    assert shown["enabled_by"]["name"] == world.users["admin"].name
    assert shown["scheduled_for"] is not None and shown["since"] is None


def test_scheduled_runs_never_overlap_and_carry_on_from_the_last_success(world: World) -> None:
    scheduled_on(world, robot(world))
    first_at = due(world).next_run_at
    assert first_at is not None
    triggers.tick(first_at)
    run_tasks()
    # Its run hasn't finished when the time next comes round: skipped.
    second_at = due(world).next_run_at
    assert second_at is not None
    triggers.tick(second_at)
    skipped = TriggerFiring.objects.get(scheduled_for=second_at)
    assert skipped.state == FiringState.SKIPPED
    assert skipped.error is not None and skipped.error["code"] == "still_running"
    # Once it's done, the next one is told when the last success was for.
    pod = worker(world)
    job = pod.lease().json()
    assert job["run"]["trigger"] == {
        "name": NIGHTLY,
        "scheduled_for": first_at.isoformat(),
        "since": None,
    }
    done = pod.report(job, "complete", output={"apiVersion": "iki/v1", "kind": "RunOutput"})
    assert done.status_code == 200, done.content
    third_at = due(world).next_run_at
    assert third_at is not None
    triggers.tick(third_at)
    run_tasks()
    third = TriggerFiring.objects.get(scheduled_for=third_at)
    assert third.state == FiringState.LAUNCHED and third.since == first_at
    job = pod.lease().json()
    assert job["run"]["trigger"]["since"] == first_at.isoformat()
    # Every run starts afresh: an identical earlier one's results aren't reused.
    assert third.run is not None and third.run.reused_from_id is None


@pytest.mark.parametrize("offset", [-1, 1])
def test_a_faulty_schedule_leaves_only_itself_due(
    world: World, monkeypatch: pytest.MonkeyPatch, offset: int
) -> None:
    scheduled_on(world, robot(world))
    row = due(world)
    at = row.next_run_at
    assert at is not None
    other = ProjectTrigger.objects.create(
        project=Project.objects.create(team=world.team, name="Other"),
        trigger=row.trigger,
        enabled_at=row.enabled_at,
        enabled_by=row.enabled_by,
        run_as=row.run_as,
        next_run_at=at + timedelta(seconds=offset),
    )
    now = at + timedelta(seconds=2)
    schedule = triggers._schedule

    def interrupt(current: ProjectTrigger, due_at: datetime, when: datetime) -> None:
        schedule(current, due_at, when)
        if current.pk == other.pk:
            raise RuntimeError("Interrupted after enqueue")

    with monkeypatch.context() as patching, capture_logs() as records:
        patching.setattr(triggers, "_schedule", interrupt)
        assert triggers.tick(now) == 1
        assert triggers.tick(now) == 0
    assert TriggerFiring.objects.get().trigger_id == row.pk
    other.refresh_from_db()
    assert other.next_run_at == at + timedelta(seconds=offset)
    assert [r["trigger"] for r in records if r["event"] == "trigger_schedule_failed"] == [
        str(other.pk),
        str(other.pk),
    ]
    assert triggers.tick(now) == 1
    assert triggers.tick(now) == 0
    assert other.firings.get().scheduled_for == at + timedelta(seconds=offset)


def test_missed_times_run_once(world: World) -> None:
    scheduled_on(world, robot(world))
    at = due(world).next_run_at
    assert at is not None
    assert triggers.tick(at + timedelta(days=3)) == 1
    assert TriggerFiring.objects.count() == 1
    assert due(world).next_run_at > at + timedelta(days=3)  # type: ignore[operator]


def test_a_service_account_that_loses_its_role_turns_it_off(world: World) -> None:
    account = robot(world)
    scheduled_on(world, account)
    ProjectMembership.objects.filter(project=world.project, user=account).update(
        role=ProjectRole.VIEWER
    )
    at = due(world).next_run_at
    assert at is not None
    triggers.tick(at)
    run_tasks()
    firing = TriggerFiring.objects.get()
    assert firing.state == FiringState.FAILED
    row = ProjectTrigger.objects.get(trigger=NIGHTLY)
    assert (row.enabled, row.next_run_at) == (False, None)
    assert row.disabled_reason.startswith("Nightly sync can no longer run")


def test_scheduled_runs_on_costly_tiers_wait_for_the_admin(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(approvals, "APPROVAL_TIERS", approvals.APPROVAL_TIERS | {"backend"})
    account = robot(world)
    scheduled_on(world, account)
    at = due(world).next_run_at
    assert at is not None
    triggers.tick(at)
    run_tasks()
    approval = RunApproval.objects.get()
    assert approval.requested_by == account
    assert approvals.decider(approval) == world.users["admin"]
    told = Notification.objects.get(kind="run.approval_requested")
    assert told.recipient == world.users["admin"]
    admin = api_as(world, "admin")
    run = TriggerFiring.objects.get().run
    assert run is not None
    shown = admin.get(f"/runs/{run.hrid}").json()["approval"]
    assert shown["decider"]["name"] == world.users["admin"].name
    assert shown["can"]["decide"] is True
    approved = admin.post(f"/run-approvals/{approval.pk}/approve", {})
    assert approved.status_code == 200, approved.content


def test_turning_a_scheduled_trigger_off_stops_its_schedule(world: World) -> None:
    scheduled_on(world, robot(world))
    off = api_as(world, "admin").post(
        f"/projects/{world.project.pk}/triggers/{NIGHTLY}/disable", {}
    )
    assert off.json()["next_run_at"] is None
    assert ProjectTrigger.objects.get(trigger=NIGHTLY).next_run_at is None
    assert triggers.tick(timezone.now() + timedelta(days=2)) == 0


def test_scheduled_trigger_keeps_its_due_time_until_writes_resume(world: World) -> None:
    from iki_server.core import read_only

    scheduled_on(world, robot(world))
    row = due(world)
    at = row.next_run_at
    assert at is not None
    read_only.set_mode(enabled=True, explanation="Deployment validation", operator="Operators")
    assert triggers.tick(at) == 0
    assert due(world).next_run_at == at
    assert not TriggerFiring.objects.exists()
    read_only.set_mode(enabled=False, explanation="Validated", operator="Operators")
    assert triggers.tick(at) == 1
    assert TriggerFiring.objects.get().scheduled_for == at


def test_schedules_wait_during_recovery(world: World) -> None:
    from iki_server.core import recovery_mode

    scheduled_on(world, robot(world))
    at = due(world).next_run_at
    assert at is not None
    recovery_mode.enable(explanation="Recovery checks", operator="Operators")
    assert triggers.tick(at) == 0
    assert due(world).next_run_at == at
    assert not TriggerFiring.objects.exists()
    recovery_mode.disable(explanation="Checked", operator="Operators")
    assert triggers.tick(at) == 1


def test_an_accepted_missed_schedule_cannot_generate_a_duplicate(world: World) -> None:
    from iki_server.core import recovery_mode, recovery_reconcile

    scheduled_on(world, robot(world))
    row = due(world)
    row.next_run_at = timezone.now() - timedelta(minutes=1)
    row.save(update_fields=["next_run_at"])
    session = recovery_mode.enable(
        restored_at=timezone.now(), explanation="Reviewing the schedule", operator="Operators"
    )
    recovery_reconcile.reconcile(operator="Operators", explanation="Checking the scheduler logs")
    item = session.items.get(object_id=row.pk)
    recovery_mode.disable(
        operator="Operators", explanation="Skip the unverified interval", accept={item.pk}
    )
    assert triggers.tick() == 0
    assert not TriggerFiring.objects.exists()
    following = due(world).next_run_at
    assert following is not None and following > timezone.now()


def test_each_scheduled_run_keeps_the_admin_who_authorised_its_launch(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(approvals, "APPROVAL_TIERS", approvals.APPROVAL_TIERS | {"backend"})
    account = robot(world)
    scheduled_on(world, account)
    second = world.users["editor"]
    ProjectMembership.objects.filter(user=second, project=world.project).update(
        role=ProjectRole.ADMIN
    )
    for who in ("admin", "editor"):
        at = due(world).next_run_at
        assert at is not None
        triggers.tick(at)
        run_tasks()
        run = ActionRun.objects.latest("id")
        if who == "admin":
            triggers.disable(world.users["admin"], world.project, NIGHTLY, reason="Handover")
            triggers.enable(second, world.project, NIGHTLY, run_as=account)
            assert run.approval_id is not None
            path = f"/run-approvals/{run.approval_id}/decline"
            assert api_as(world, "editor").post(path, {"note": "No"}).status_code == 403
            assert api_as(world, "admin").post(path, {"note": "No"}).status_code == 200
    first, last = ActionRun.objects.order_by("id")
    viewer = api_as(world, "viewer")
    for run, who in ((first, "admin"), (last, "editor")):
        assert run.requested_by == account
        shown = viewer.get(f"/runs/{run.hrid}").json()
        assert shown["trigger"]["enabled_by"]["name"] == world.users[who].name
        assert shown["approval"]["decider"] == shown["trigger"]["enabled_by"]
        event = AuditEvent.objects.get(action="run.launched", target_id=str(run.pk))
        assert event.actor == account
        assert event.data["trigger"] == NIGHTLY
        assert AuditEvent.objects.get(pk=event.data["enablement"]).actor == world.users[who]


def test_only_this_enablement_spends_its_budget(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preauthorisation_fixtures import budget, on_container

    on_container(monkeypatch, COMPUTE)
    on(world)
    admin = api_as(world, "admin")
    budget(admin, "trigger", kinds=("container",))
    for name, expected in (("kit", "queued"), ("met", "awaiting_approval")):
        protein(admin, world.project, name)
        run_tasks()
        assert ActionRun.objects.latest("created_at").status == expected
    assert admin.post(f"/projects/{world.project.pk}/triggers/{NEW}/disable", {}).status_code == 200
    on(world)
    protein(admin, world.project, "src")
    run_tasks()
    again = ActionRun.objects.latest("created_at")
    assert again.status == "awaiting_approval" and again.approval and not again.approval.reason


def test_a_scheduled_run_records_both_authorities(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from preauthorisation_fixtures import budget, on_container

    on_container(monkeypatch, "acme/protein.fetch_proteins")
    account = robot(world, ProjectRole.RUNNER)
    scheduled_on(world, account)
    trigger = due(world)
    granted = budget(api_as(world, "admin"), "trigger", kinds=("container",))
    assert trigger.next_run_at is not None
    triggers.tick(trigger.next_run_at)
    run_tasks()
    firing = TriggerFiring.objects.get()
    run = firing.run
    assert run is not None and run.status == "queued", firing.error
    assert run.requested_by == account and run.approval_id is None
    assert str(run.preauthorisation_id) == granted["id"]
    assert firing.enablement_id == trigger.enablement_id
    event = AuditEvent.objects.get(action="run.launched", target_id=str(run.pk))
    assert event.actor == account
    assert event.data["enablement"] == str(trigger.enablement_id)
    assert event.data["preauthorisation"] == granted["id"]
    assert event.data["authorised_by"] == str(world.users["admin"].pk)

    triggers.disable(world.users["admin"], world.project, NIGHTLY, reason="New schedule")
    scheduled_on(world, account)
    following = due(world)
    assert following.next_run_at is not None
    assert trigger.enablement_id != following.enablement_id
    shown = api_as(world, "viewer").get(f"/runs/{run.hrid}").json()
    assert shown["preauthorisation"] == granted["id"]
    assert shown["trigger"]["enabled_by"]["name"] == world.users["admin"].name


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("release_migration_memory")
def test_launch_authority_upgrade_preserves_runs_from_0071(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Restore the 0071 schema around an existing firing and its pending approval."""
    from django.db import connection, transaction
    from django.db.migrations.executor import MigrationExecutor

    from iki_server.plugins import sync

    monkeypatch.setattr(approvals, "APPROVAL_TIERS", approvals.APPROVAL_TIERS | {"backend"})
    account = robot(world)
    scheduled_on(world, account)
    original = due(world)
    assert original.next_run_at is not None
    triggers.tick(original.next_run_at)
    run_tasks()
    run = ActionRun.objects.get()
    assert run.approval_id is not None
    triggers.disable(world.users["admin"], world.project, NIGHTLY, reason="Handover")
    second = world.users["editor"]
    ProjectMembership.objects.filter(user=second, project=world.project).update(
        role=ProjectRole.ADMIN
    )
    triggers.enable(second, world.project, NIGHTLY, run_as=account)
    current = due(world)
    assert current.enablement_id != original.enablement_id
    # PostgreSQL rolls the schema and the views back together for the next test.
    with transaction.atomic():
        with connection.cursor() as cursor:
            sync.drop_views(cursor)
        executor = MigrationExecutor(connection)
        old = [("iki_runs", "0071_append_only")]
        executor.migrate(old)
        legacy = executor.loader.project_state(old).apps.get_model("iki_runs", "ActionRun")
        assert legacy.objects.get(pk=run.pk).approval_id == run.approval_id
        executor = MigrationExecutor(connection)
        executor.migrate([("iki_runs", "0073_launch_authority")])
        assert TriggerFiring.objects.get(run=run).enablement_id is None
        executor = MigrationExecutor(connection)
        executor.migrate([("iki_runs", "0074_backfill_launch_authority")])
        run.refresh_from_db()
        assert run.requested_by_id == account.pk and run.preauthorisation_id is None
        assert ProjectTrigger.objects.get(pk=original.pk).enablement_id == current.enablement_id
        assert TriggerFiring.objects.get(run=run).enablement_id == original.enablement_id
        approval = RunApproval.objects.get(pk=run.approval_id)
        assert approval.enablement_id == original.enablement_id
        assert approvals.decider(approval) == world.users["admin"]
        transaction.set_rollback(True)
