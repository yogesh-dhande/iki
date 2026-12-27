"""A self-hosted collector has project-scoped, versioned rules and preserves evidence."""

import hashlib
from datetime import timedelta
from typing import Any

import pytest
import requests
from api_client import problem
from django.utils import timezone
from org_world import World, build_world
from test_files import api_as, run_tasks
from test_registrations import LAB, lab, put  # noqa: F401 - shared storage fixture
from test_self_hosted import approved, second_project
from test_workers import ROOMY, WorkerClient
from test_workers import worker as backend_worker

from iki_server.audit.models import AuditEvent
from iki_server.entities.models import Entity, ProjectLink
from iki_server.files import instrument_collection
from iki_server.files.collection_models import CollectionRuleVersion
from iki_server.notifications.models import Notification

pytestmark = pytest.mark.django_db

CSV = (
    b"User: Instrument Operator,Path: MARS,Test run no.: 12\r\n"
    b"Test name: QC Check,Date: 03/03/2016,Time: 12:16\r\n"
    b"Well,Reading\r\nA1,1.25\r\n"
)


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture(autouse=True)
def keep_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    from iki_server.realtime import views

    monkeypatch.setattr(views, "close_old_connections", lambda: None)


def machine(
    world: World, *, labels: list[str] | None = None, projects: list[Any] | None = None
) -> WorkerClient:
    token = api_as(world, "compute_admin").post(
        "/compute/registration-tokens",
        {
            "label": "Instrument collector",
            "tier": "self_hosted",
            "collection_only": True,
            "teams": [str(world.team.pk)],
            "projects": [str(project.pk) for project in projects or []],
            "labels": labels or [],
        },
    )
    assert token.status_code == 201, token.content
    registration = WorkerClient(token.json()["token"])
    body = {"name": "Fake reader", "version": "0.1.0", "capacity": ROOMY, "plugins": []}
    assert registration.post("/register", body).status_code == 403
    registered = registration.post("/register", {**body, "collection_only": True})
    assert registered.status_code == 201, registered.content
    approved(world, registered.json()["id"])
    worker = WorkerClient(registered.json()["id"])
    assert worker.call("GET", "/plugins").status_code == 401
    assert worker.lease().status_code == 401
    return worker


def rules(world: World) -> str:
    return f"/projects/{world.project.pk}/collection-rules"


def configuration(**overrides: Any) -> dict[str, Any]:
    return {
        "instrument": "Reader 12",
        "label": "plates",
        "folder": "/results",
        "include": ["**/*.csv"],
        "exclude": ["**/qc-*.csv"],
        "quiet_seconds": 60,
        "effective_from": "all",
        **overrides,
    }


def create(world: World, **overrides: Any) -> dict[str, Any]:
    result = api_as(world, "admin").post(rules(world), configuration(**overrides))
    assert result.status_code == 200, result.content
    body: dict[str, Any] = result.json()
    return body


def approve(world: World, rule: dict[str, Any]) -> Any:
    return api_as(world, "compute_admin").post(
        f"{rules(world)}/{rule['id']}/control",
        {"version": 1, "change": "approve"},
    )


def start(world: World, rule: dict[str, Any]) -> Any:
    return api_as(world, "admin").post(
        f"{rules(world)}/{rule['id']}/control",
        {"version": 1, "change": "start"},
    )


def observe(
    collector: WorkerClient,
    rule: str,
    data: bytes | None,
    *,
    after: float = 0,
    path: str = "Plate-RUN-000012.csv",
    version: int = 1,
    modified: str | None = None,
) -> Any:
    now = timezone.now() + timedelta(seconds=after)
    return collector.post(
        f"{rule}/observe",
        {
            "version": version,
            "relative_path": path,
            "observed_at": now.isoformat(),
            "modified_at": (modified or now.isoformat()) if data is not None else None,
            "size": len(data) if data is not None else None,
            "sha256": hashlib.sha256(data).hexdigest() if data is not None else None,
        },
    )


def collect(
    collector: WorkerClient,
    rule: str,
    data: bytes,
    *,
    after: float = 0,
    relative: str = "Plate-RUN-000012.csv",
    version: int = 1,
    modified: str | None = None,
) -> dict[str, Any]:
    response = observe(
        collector, rule, data, after=after, path=relative, version=version, modified=modified
    )
    assert response.status_code == 200, response.content
    body: dict[str, Any] = response.json()
    assert body["state"] == "pending", body
    transfer = f"{rule}/files/{body['id']}"
    [part] = collector.post(f"{transfer}/parts", {"version": version, "numbers": [1]}).json()
    sent = requests.put(part["url"], data=data, timeout=10)
    assert sent.status_code == 200, sent.text
    assert collector.post(f"{transfer}/parts", {"version": version, "numbers": [1]}).json() == []
    assert collector.post(f"{transfer}/complete", {"version": version}).status_code == 200
    run_tasks()
    ready = observe(
        collector, rule, data, after=after, path=relative, version=version, modified=modified
    )
    assert ready.status_code == 200, ready.content
    body = ready.json()
    assert body["state"] == "ready", body
    return body


def test_rule_permissions_scope_versions_and_audit(world: World) -> None:
    assert api_as(world, "editor").post(rules(world), configuration()).status_code == 403
    assert api_as(world, "outsider").get(rules(world)).status_code == 404
    rule = create(world)
    path = f"/collection/rules/{rule['id']}"
    assert backend_worker(world).call("GET", "/collection/rules").status_code == 401
    unapproved = machine(world, labels=["plates"])
    assert unapproved.call("GET", "/collection/rules").json() == []
    assert (
        api_as(world, "admin")
        .post(
            f"{rules(world)}/{rule['id']}/control",
            {"version": 1, "change": "approve"},
        )
        .status_code
        == 403
    )
    assert start(world, rule).status_code == 409
    assert approve(world, rule).status_code == 200
    assert start(world, rule).json()["status"] == "starting"
    narrow = machine(world, labels=["plates"], projects=[second_project(world)])
    assert narrow.call("GET", "/collection/rules").json() == []
    assert narrow.post(f"{path}/health", {"version": 1}).status_code == 404
    unlabelled = machine(world)
    assert unlabelled.post(f"{path}/health", {"version": 1}).status_code == 404
    collector = machine(world, labels=["plates"])
    assert collector.call("GET", "/collection/rules").json()[0]["id"] == rule["id"]
    assert collector.post(f"{path}/health", {"version": 1, "backlog": 2}).status_code == 204
    other = machine(world, labels=["plates"])
    assert other.post(f"{path}/health", {"version": 1}).status_code == 409

    admin = api_as(world, "admin")
    path = f"{rules(world)}/{rule['id']}"
    # Who saved its edition, and which worker holds it now, by name.
    read = admin.get(path).json()
    assert (read["configured_by"]["name"], read["chosen_worker"]) == ("Admin", None)
    assert read["configured_at"] and read["worker_name"] == "Fake reader"
    assert admin.get(path).json()["backlog"] == 2
    assert admin.get(path).json()["heartbeat_at"]
    assert admin.get(path).json()["status"] == "online"
    assert (
        collector.post(
            f"/collection/rules/{rule['id']}/health",
            {"version": 1, "folder_missing": True},
        ).status_code
        == 204
    )
    assert admin.get(path).json()["status"] == "folder_not_found"
    change = {"version": 1, "config": configuration(enabled=False)}
    assert admin.put(path, change).json()["version"] == 2
    assert admin.put(path, change).status_code == 409
    assert collector.call("GET", "/collection/rules").json() == []
    assert [
        (v["version"], v["configured_by"]["name"]) for v in admin.every(f"{path}/versions")
    ] == [
        (2, "Admin"),
        (1, "Admin"),
    ]
    [initial, revised] = AuditEvent.objects.filter(action="collection.rule_configured").order_by(
        "id"
    )
    assert initial.actor_id == world.users["admin"].pk
    assert revised.data["before"]["enabled"] is True
    assert revised.data["after"]["enabled"] is False


def test_resume_read_link_and_flag_without_replacing_bytes(world: World, s3: Any) -> None:
    admin = api_as(world, "admin")
    rule = create(world)
    assert approve(world, rule).status_code == 200
    assert start(world, rule).status_code == 200
    public = f"{rules(world)}/{rule['id']}"
    worker = f"/collection/rules/{rule['id']}"
    collector = machine(world, labels=["plates"])
    assert collector.post(f"{worker}/health", {"version": 1}).status_code == 204
    assert observe(collector, worker, CSV, path="qc-A.csv").status_code == 422
    first = collect(collector, worker, CSV)
    changed_bytes = CSV.replace(b"1.25", b"9.00")
    later = collect(collector, worker, changed_bytes, after=1)
    for when in (2, 3):
        assert observe(collector, worker, None, after=when).json()["state"] == "missing"
    assert observe(collector, worker, CSV, after=4).json()["id"] == first["id"]
    copies = {row["id"]: row for row in admin.every(f"{public}/files")}
    assert set(copies) == {first["id"], later["id"]}
    original = copies[first["id"]]
    assert copies[later["id"]]["original_id"] == first["id"]
    # Each names its file, and a later version the file first collected from its path.
    assert original["file_name"] == "Plate-RUN-000012.csv"
    assert (original["original_file_id"], copies[later["id"]]["original_file_id"]) == (
        None,
        original["file_id"],
    )
    file_id = original["file_id"]
    assert admin.get(f"/files/{file_id}").json()["facts"]["protocol"]["value"] == "QC Check"
    assert admin.get(f"/projects/{world.project.pk}/files/{file_id}/collection").json() == original
    assert len(admin.every(f"{public}/files", unmatched="true")) == 2

    entity = Entity.objects.create(
        type="iki/core.NotebookEntry", hrid="ELN-000012", owner_project=world.project
    )
    ProjectLink.objects.create(project=world.project, entity=entity)
    linked = admin.post(
        f"/projects/{world.project.pk}/collected-files/{first['id']}/link",
        {"entity_id": entity.hrid},
    )
    assert linked.status_code == 200, linked.content
    assert linked.json()["entity_id"] == str(entity.pk)
    assert len(admin.every(f"{public}/files", unmatched="true")) == 1
    [now_linked] = [row for row in admin.every(f"{public}/files") if row["id"] == first["id"]]
    assert now_linked["link"]["record"] == {
        "id": str(entity.pk),
        "hrid": "ELN-000012",
        "type": "iki/core.NotebookEntry",
    }
    assert now_linked["link"]["run"] is None

    from iki_server.org.services import set_project_regulated

    set_project_regulated(
        world.project, True, by=world.users["admin"], reason="Instrument qualification"
    )
    url = f"/projects/{world.project.pk}/collected-files/{later['id']}/link"
    target = {"entity_id": str(entity.pk)}
    for why in ({}, {"reason": " "}):
        refused = admin.post(url, {**target, **why})
        assert refused.status_code == 409 and refused.json()["errors"][0]["pointer"] == "#/reason"
    explanation = "Matched instrument and sample logs"
    approved = admin.post(url, {**target, "reason": explanation})
    assert approved.status_code == 200, approved.content
    event = AuditEvent.objects.get(action="collection.linked", target_id=later["id"])
    assert event.data["reason"] == explanation and event.actor == world.users["admin"]

    [restored, missing, changed] = admin.every(f"{public}/flags")
    assert (missing["kind"], missing["previous_sha256"], missing["observed_sha256"]) == (
        "missing",
        copies[later["id"]]["sha256"],
        None,
    )
    assert (changed["kind"], changed["previous_sha256"], changed["observed_sha256"]) == (
        "changed",
        original["sha256"],
        copies[later["id"]]["sha256"],
    )
    assert (restored["previous_sha256"], restored["observed_sha256"]) == (
        changed["observed_sha256"],
        changed["previous_sha256"],
    )
    assert AuditEvent.objects.filter(action="collection.source_flagged").count() == 3
    evidence = AuditEvent.objects.get(action="collection.collected", target_id=first["id"]).data
    assert evidence["instrument"] == "Reader 12"
    assert evidence["source_modified_at"] and evidence["worker"] == original["worker_id"]


def test_default_effective_date_is_the_activation_instant(world: World) -> None:
    rule = create(world, effective_from=None)
    assert rule["effective_from"] is None
    assert approve(world, rule).status_code == 200
    active = start(world, rule).json()
    assert active["effective_from"] == active["started_at"]


def test_quiet_notification_reaches_active_project_admin_once(world: World) -> None:
    rule = create(world)
    assert approve(world, rule).status_code == 200
    assert start(world, rule).status_code == 200
    then = timezone.now() + timedelta(minutes=5)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(timezone, "now", lambda: then)
        assert instrument_collection.quiet_rules() == 1
        assert instrument_collection.quiet_rules() == 0
    [message] = Notification.objects.filter(kind="files.collection_quiet")
    assert message.recipient_id == world.users["admin"].pk
    assert CollectionRuleVersion.objects.count() == 1


def test_preview_content_link_group_and_backfill(world: World, s3: Any) -> None:
    import base64

    plate = Entity.objects.create(
        type="iki/core.NotebookEntry",
        hrid="ELN-000083",
        owner_project=world.project,
    )
    csv = CSV.replace(b"Test run no.: 12", b"Test run no.: 12,Plate ID: ELN-000083")
    rule = create(
        world,
        effective_from="2026-11-01T00:00:00Z",
        linking={"content_field": "plate_id", "entity_type": "iki/core.NotebookEntry"},
        grouping={"by": "folder"},
    )
    assert approve(world, rule).status_code == 200
    admin = api_as(world, "admin")
    path = f"/collection/rules/{rule['id']}"
    public = f"{rules(world)}/{rule['id']}"
    collector = machine(world, labels=["plates"])
    worker_rule = collector.call("GET", "/collection/rules").json()[0]
    assert worker_rule["started_at"] is None
    assert collector.post(f"{path}/health", {"version": 1}).status_code == 204
    old = "acquisition/export.csv"
    old_time = "2026-10-01T00:00:00Z"
    report = {"relative_path": old, "size": len(csv), "complete": True, "modified_at": old_time}
    assert (
        collector.post(
            f"{path}/preview",
            {
                "version": 1,
                "preview_id": worker_rule["preview_id"],
                "finished": True,
                "files": [{**report, "csv_prefix": base64.b64encode(csv).decode()}],
            },
        ).status_code
        == 204
    )
    preview_page = admin.get(f"{public}/preview").json()
    [preview] = preview_page["items"]
    assert (preview_page["before"], preview_page["on_or_after"]) == (1, 0)
    assert preview["entity_id"] == str(plate.pk)
    assert preview["record"] == {
        "id": str(plate.pk),
        "hrid": "ELN-000083",
        "type": "iki/core.NotebookEntry",
    }
    assert preview["run"] is None
    assert preview["acquisition"] == "acquisition"
    assert admin.every(f"{public}/files") == []

    assert start(world, rule).status_code == 200
    assert collector.post(f"{path}/health", {"version": 1}).status_code == 204
    assert observe(collector, path, csv, path=old, modified=old_time).json()["state"] == "skipped"
    backfill = admin.put(
        public,
        {
            "version": 1,
            "config": {**rule["config"], "effective_from": "all"},
        },
    )
    assert backfill.status_code == 200, backfill.content
    assert backfill.json()["started_at"] and backfill.json()["approved_at"]
    assert admin.get(f"{public}/preview").json()["on_or_after"] == 1
    assert collector.post(f"{path}/health", {"version": 2}).status_code == 204
    collect(collector, path, csv, version=2, relative=old, modified=old_time)
    [collected] = admin.every(f"{public}/files")
    assert collected["link"]["entity_id"] == str(plate.pk)
    [acquisition] = admin.every(f"{public}/acquisitions")
    assert collected["acquisition_id"] == acquisition["id"]
    assert collected["acquisition_key"] == acquisition["key"] == "acquisition"
    assert collected["source_modified_at"].startswith("2026-10-01")
    assert collected["first_seen_at"]
    assert (
        admin.put(
            public,
            {
                "version": 2,
                "config": rule["config"],
            },
        ).status_code
        == 200
    )
    assert [collected["id"]] == [item["id"] for item in admin.every(f"{public}/files")]


def test_in_place_checks_the_worker_digest_against_a_pinned_version(
    world: World,
    lab: dict[str, Any],  # noqa: F811 - fixture name
) -> None:
    name = "Plate-RUN-000012.csv"
    uri, version = put(lab, name, CSV)
    rule = create(world, mode="in_place", object_prefix=f"s3://{LAB}/{lab['runs']}/")
    assert approve(world, rule).status_code == 200
    assert start(world, rule).status_code == 200
    path = f"/collection/rules/{rule['id']}"
    collector = machine(world, labels=["plates"])
    assert collector.post(f"{path}/health", {"version": 1}).status_code == 204
    assert observe(collector, path, CSV).json()["state"] == "checking"
    different = CSV.replace(b"1.25", b"3.25")
    put(lab, name, different)
    run_tasks()
    assert observe(collector, path, CSV).json()["state"] == "ready"
    [collected] = api_as(world, "admin").every(f"{rules(world)}/{rule['id']}/files")
    file = api_as(world, "admin").get(f"/files/{collected['file_id']}").json()
    assert file["origin"]["uri"] == uri
    assert file["origin"]["version"] == version
    assert (
        observe(collector, path, CSV.replace(b"1.25", b"9.25"), after=1).json()["state"]
        == "checking"
    )
    run_tasks()
    assert (
        observe(collector, path, CSV.replace(b"1.25", b"9.25"), after=1).json()["state"] == "failed"
    )


def test_in_place_collects_only_from_a_location_that_serves_the_project(
    world: World,
    lab: dict[str, Any],  # noqa: F811 - fixture name
    settings: Any,
) -> None:
    settings.IKI_FILES_REGISTER_LOCATIONS = [
        {"uri": f"s3://{LAB}/runs/", "teams": [world.other_team.slug]}
    ]
    refused = api_as(world, "admin").post(
        rules(world), configuration(mode="in_place", object_prefix=f"s3://{LAB}/{lab['runs']}/")
    )
    detail = problem(refused, 409, "refused")["detail"]
    assert detail.startswith(
        "Files can be registered in Kinase Atlas only from the locations your administrators "
        "approved for it (none are set up)."
    )


def test_recovery_pauses_collection_dispatch_and_leaves_rules_readable(world: World) -> None:
    from iki_server.core import recovery_mode

    rule = create(world)
    assert approve(world, rule).status_code == 200
    assert start(world, rule).status_code == 200
    collector = machine(world, labels=["plates"])
    worker_path = f"/collection/rules/{rule['id']}"
    assert collector.call("GET", "/collection/rules").json()[0]["id"] == rule["id"]

    recovery_mode.enable(operator="Operator", explanation="Checking recovered file collection")
    problem(collector.call("GET", "/collection/rules"), 409, "deployment_recovery_mode")
    problem(
        collector.post(f"{worker_path}/health", {"version": 1}), 409, "deployment_recovery_mode"
    )
    assert api_as(world, "admin").get(f"{rules(world)}/{rule['id']}").status_code == 200

    recovery_mode.disable(operator="Operator", explanation="File collection verified")
    assert collector.call("GET", "/collection/rules").json()[0]["id"] == rule["id"]


def test_a_project_admin_picks_from_the_collectors_that_cover_the_project(world: World) -> None:
    reader = machine(world, labels=["plates", "lab-3"])
    other = second_project(world)
    machine(world, labels=["elsewhere"], projects=[other])
    both = machine(world, labels=["both"], projects=[world.project, other])
    backend_worker(world)
    admin = api_as(world, "admin")
    path = f"/projects/{world.project.pk}/collection-workers"
    # Its team's, unless it lists others of the team's projects and not this one; a page
    # at a time, as every list is.
    first = admin.get(f"{path}?limit=1").json()
    assert first["next_cursor"]
    rest = admin.get(f"{path}?limit=1&cursor={first['next_cursor']}").json()
    assert rest["next_cursor"] is None
    listed = {w["id"]: w for w in first["items"] + rest["items"]}
    assert set(listed) == {reader.credential, both.credential}
    found = listed[reader.credential]
    assert (found["name"], found["labels"], found["online"]) == (
        "Fake reader",
        ["lab-3", "plates"],
        True,
    )
    assert admin.every(path) == first["items"] + rest["items"]
    assert api_as(world, "editor").get(path).status_code == 403
    # A rule that names it reads back with its name.
    rule = create(world, label=None, worker_id=reader.credential)
    assert rule["chosen_worker"] == {"id": reader.credential, "name": "Fake reader"}
    assert admin.every(rules(world))[0]["chosen_worker"]["name"] == "Fake reader"


def test_a_compute_admin_lists_the_rules_waiting_for_approval(world: World) -> None:
    from iki_server.files.collection_config import CollectionRuleConfig
    from iki_server.org.models import Project

    waiting = create(world)
    approved = create(world, instrument="Reader 13")
    assert approve(world, approved).status_code == 200
    # One in a project archived since: nobody collects for it, so nobody approves it.
    archived = second_project(world)
    instrument_collection.configure(
        archived,
        world.users["admin"],
        CollectionRuleConfig.model_validate(configuration(instrument="Old reader")),
    )
    Project.objects.filter(pk=archived.pk).update(archived_at=timezone.now())
    compute = api_as(world, "compute_admin")
    [listed] = compute.every("/compute/collection-rules")
    assert listed["id"] == waiting["id"]
    assert listed["project"] == {
        "id": str(world.project.pk),
        "name": world.project.name,
        "slug": world.project.slug,
    }
    assert (listed["config"]["instrument"], listed["config"]["folder"]) == ("Reader 12", "/results")
    assert listed["configured_by"]["name"] == "Admin"
    assert api_as(world, "admin").get("/compute/collection-rules").status_code == 403
    # Approving it takes it off the list; a changed source puts it back.
    assert approve(world, waiting).status_code == 200
    assert compute.every("/compute/collection-rules") == []
    moved = api_as(world, "admin").put(
        f"{rules(world)}/{waiting['id']}",
        {"version": 1, "config": configuration(folder="/results/plates")},
    )
    assert moved.status_code == 200, moved.content
    assert [r["id"] for r in compute.every("/compute/collection-rules")] == [waiting["id"]]
