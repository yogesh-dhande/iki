"""Moves: a deployment's work going to another, project by project (ADR 0380).

The tests play both deployments with one database: the work is made, the move started and
its bundles written, then all of that is undone, as if it happened elsewhere, and this
deployment takes another ID before it imports the move.
"""

import base64
import contextlib
import hashlib
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
import requests
from api_client import Api, problem
from django.db import transaction
from django.test import override_settings
from org_world import World, build_world
from test_bundles import PDB, stored

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.bundles import moves
from iki_server.bundles.models import (
    BundleExport,
    BundleImport,
    ExportState,
    ImportPerson,
    ImportState,
    Move,
    MoveProjectState,
    OutgoingMove,
    OutgoingMoveState,
)
from iki_server.core import identity, read_only
from iki_server.core.models import UsageJournal
from iki_server.entities import services
from iki_server.entities.models import Entity
from iki_server.files import storage
from iki_server.org.models import (
    OrgRole,
    OrgRoleAssignment,
    Project,
    ProjectMembership,
    ProjectRole,
    Team,
    TeamMembership,
)
from iki_server.org.services import Refused
from iki_server.tasks.runner import Runner
from iki_spec.bundles import keys, reading

pytestmark = pytest.mark.django_db

#: Mature human IL-6, from its N-terminus (UniProt P05231, residues 29-88).
IL6 = "VPPGEDSKDVAAPHRQPLTSSERIDKQIRYILDGISALRKETCNKSNMCESSKEALAENNL"
PUBLIC = "ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4"


@pytest.fixture
def world(s3: Any, settings: Any) -> World:
    made = build_world()
    OrgRoleAssignment.objects.create(user=made.users["admin"], role=OrgRole.ORG_ADMIN)
    return made


def institute(world: World) -> str:
    """The team the move's projects are made in, here: one the Org Admin is a member of.
    The world's own team still has the projects the move undid, by the same names."""
    team, _ = Team.objects.get_or_create(name="Ramirez lab")
    TeamMembership.objects.get_or_create(team=team, user=world.users["admin"])
    return str(team.pk)


def run_tasks() -> None:
    while Runner(queues=["default"]).run_ready():
        pass


def protein(world: World, project: Project, sequence: str, **values: Any) -> Entity:
    made = services.create(
        world.users["admin"], "acme/protein.Protein", project, {"sequence": sequence, **values}
    ).entity
    return cast("Entity", made)


@dataclass
class Moved:
    """What a move from elsewhere brings: its manifest, signature and bundles."""

    id: str
    manifest: str
    signature: str
    bundles: dict[str, bytes]
    source_id: str

    @property
    def document(self) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads(self.manifest)
        return loaded


class _UndoError(Exception):
    pass


def moved_from_elsewhere(world: World, tmp_path: Path, make: Any) -> Moved:
    """Makes what ``make`` makes, moves this deployment's work, and undoes all of it, as if
    it were another deployment's: this one then has another ID."""
    found: dict[str, Any] = {}
    with contextlib.suppress(_UndoError), transaction.atomic():
        make()
        move = moves.start(world.users["admin"], reason="The lab moves to the institute's Iki")
        run_tasks()
        move.refresh_from_db()
        assert move.state == OutgoingMoveState.READY, move.error
        manifest, signature = moves.signed_manifest(move)
        bundles = {}
        for row in move.projects.select_related("export"):
            out = tmp_path / f"{row.export.pk}.tar.gz"
            storage.download_file(storage.bundle_key(row.export.pk), out)
            bundles[str(row.project_id)] = out.read_bytes()
        found = {
            "id": str(move.pk),
            "manifest": manifest.decode(),
            "signature": base64.b64encode(signature).decode(),
            "bundles": bundles,
            "source_id": identity.deployment_id(),
        }
        raise _UndoError
    UsageJournal.objects.update_or_create(pk=1, defaults={"deployment_id": uuid.uuid4()})
    return Moved(**found)


def trust(settings: Any, moved: Moved) -> None:
    settings.IKI_BUNDLE_TRUSTED_KEYS = {moved.source_id: (PUBLIC,)}


def send(api: Api, body: dict[str, Any], moved: Moved) -> None:
    """Sends each archive the import asks for, and completes its import."""
    by_import = {
        p["bundle_import"]["id"]: p["source_project"]
        for p in body["projects"]
        if p["bundle_import"]
    }
    for upload in body["uploads"]:
        data = moved.bundles[by_import[upload["bundle_import"]]]
        assert hashlib.sha256(data).hexdigest() == upload["sha256"]
        for part in upload["parts"]:
            start = (part["number"] - 1) * upload["parts"][0]["size"]
            chunk = data[start : start + part["size"]]
            assert requests.put(part["url"], data=chunk, timeout=30).status_code == 200
        completed = api.post(f"/imports/{upload['bundle_import']}/complete")
        assert completed.status_code == 202, completed.content
    run_tasks()


def import_move(api: Api, world: World, moved: Moved, **extra: Any) -> dict[str, Any]:
    started = api.post(
        "/move-imports",
        {
            "manifest": moved.manifest,
            "signature": moved.signature,
            "team": institute(world),
            **extra,
        },
    )
    assert started.status_code in (200, 201), started.content
    body: dict[str, Any] = started.json()
    send(api, body, moved)
    response = api.get(f"/move-imports/{body['id']}")
    assert response.status_code == 200, response.content
    status: dict[str, Any] = response.json()
    return status


def make_structure(world: World) -> Entity:
    made = services.create(
        world.users["admin"],
        "acme/protein.ProteinStructure",
        world.project,
        {"structure": str(stored(world.project, PDB, "1alu.pdb").pk), "method": "xray"},
    )
    return cast("Entity", made.entity)


def move_with_warning(world: World, tmp_path: Path, settings: Any) -> dict[str, Any]:
    """The receiving lab allows the file, but its scanner has a lower size limit."""
    moved = moved_from_elsewhere(world, tmp_path, lambda: make_structure(world))
    trust(settings, moved)
    settings.IKI_FILES_SCAN_MAX_BYTES = 12
    settings.IKI_FILES_SCAN_OVERSIZE_POLICY = "allow"
    return import_move(Api(world.browser("admin")), world, moved)


def kinase_and_elisa(world: World) -> tuple[Project, Any]:
    """The plasmid prep project, with the structure of the IL-6 it expresses, and an ELISA
    project whose standard refers to it: the ELISA project needs the other one first."""
    elisa = Project.objects.create(team=world.project.team, name="IL-6 ELISA")
    ProjectMembership.objects.create(
        project=elisa, user=world.users["admin"], role=ProjectRole.ADMIN
    )

    def make() -> None:
        structure = make_structure(world)
        services.create(
            world.users["admin"],
            "acme/protein.Protein",
            elisa,
            {
                "sequence": IL6,
                "name": "IL-6 standard",
                "source": str(structure.pk),
            },
        )

    return elisa, make


# --- Where it's from -------------------------------------------------------------------------


def test_a_move_reports_the_oversize_record_and_has_no_signed_manifest(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = Api(world.browser("admin"))
    entry = protein(world, world.project, "MKT", name="First preparation")
    # Each revision is a line of its own (ADR 0397): only one over the limit stops it.
    services.update(
        world.users["admin"],
        entry,
        {"name": "Second preparation"},
        expected_revision=1,
        reason="Reconciled " + "x" * 5000,
    )
    monkeypatch.setattr(reading, "LINE_LIMIT", 4096)
    started = api.post("/moves", {"reason": "Moving my work to the institute's Iki"})
    assert started.status_code == 202, started.content
    run_tasks()
    move = api.get(f"/moves/{started.json()['id']}").json()
    assert move["state"] == "failed", move
    assert f"history.ndjson for {entry.hrid}, revision " in move["error"]
    assert not OutgoingMove.objects.get(pk=move["id"]).manifest
    assert not AuditEvent.objects.filter(action="bundle.exported", project=world.project).exists()


def test_starting_a_move_makes_the_deployment_read_only_and_bundles_each_project(
    world: World,
) -> None:
    api = Api(world.browser("admin"))
    protein(world, world.project, "MKTAYIAK", name="pET28-ABL1 prep")
    payload = {"reason": "Moving my work to the institute's Iki"}
    headers = {"Idempotency-Key": "move"}
    started = api.post("/moves", payload, headers=headers)
    assert started.status_code == 202, started.content
    body = started.json()
    replay = api.post("/moves", payload, headers=headers)
    assert replay.status_code == 202 and replay["Idempotent-Replayed"] == "true"
    assert replay.json()["id"] == body["id"]
    problem(
        api.post("/moves", payload, headers={"Idempotency-Key": "new"}), 409, "deployment_read_only"
    )
    assert body["state"] == "exporting"
    assert f"move {body['id']}" in read_only.reason()
    assert "Moving my work to the institute's Iki" in read_only.reason()
    # Writes wait for the move to end.
    refused = problem(
        api.post(f"/projects/{world.project.pk}/folders", {"name": "Preps"}),
        409,
        "deployment_read_only",
    )
    assert f"move {body['id']}" in refused["detail"]
    run_tasks()
    move = api.get(f"/moves/{body['id']}").json()
    assert move["state"] == "ready", move
    assert {p["name"] for p in move["projects"]} == {world.project.name, world.archived.name}
    assert all(p["export"]["state"] == "ready" for p in move["projects"])
    # A move's bundles are kept until it ends.
    assert not BundleExport.objects.filter(move__move_id=body["id"], expires_at__isnull=False)
    signed = api.get(f"/moves/{body['id']}/manifest").json()
    document = json.loads(signed["manifest"])
    assert document["kind"] == "Move" and document["id"] == body["id"]
    assert document["source"]["deployment_id"] == identity.deployment_id()
    assert document["source"]["label"] == identity.label()
    assert {p["bundle"]["sha256"] for p in document["projects"]} == set(
        BundleExport.objects.filter(move__move_id=body["id"]).values_list("sha256", flat=True)
    )
    actions = list(
        AuditEvent.objects.filter(action__startswith="move.")
        .order_by("occurred_at", "id")
        .values_list("action", flat=True)
    )
    assert actions == ["move.started", "move.ready"]
    assert AuditEvent.objects.filter(action="deployment.read_only_enabled").count() == 1


def test_a_move_needs_an_org_admin_who_administers_every_project(world: World) -> None:
    editor = Api(world.browser("editor"))
    assert editor.post("/moves", {"reason": "r"}).status_code == 403
    ProjectMembership.objects.filter(project=world.archived, user=world.users["admin"]).delete()
    admin = Api(world.browser("admin"))
    refused = admin.post("/moves", {"reason": "Moving labs"})
    assert refused.status_code == 409
    assert world.archived.name in refused.json()["detail"]
    assert read_only.reason() == ""


def test_a_move_doesnt_start_while_read_only_is_on(world: World) -> None:
    read_only.set_mode(enabled=True, explanation="Restoring a backup", operator="ops")
    with pytest.raises(Refused, match="read-only already"):
        moves.start(world.users["admin"], reason="Moving labs")
    assert read_only.reason() == "Restoring a backup"
    assert not OutgoingMove.objects.exists()


def test_abandoning_a_move_leaves_read_only_and_keeps_the_work(world: World) -> None:
    api = Api(world.browser("admin"))
    body = api.post("/moves", {"reason": "Moving labs"}).json()
    run_tasks()
    assert api.post(f"/moves/{body['id']}/abandon", {"reason": ""}).status_code == 422
    abandoned = api.post(f"/moves/{body['id']}/abandon", {"reason": "The institute's Iki slipped"})
    assert abandoned.status_code == 200, abandoned.content
    assert abandoned.json()["state"] == "abandoned"
    assert read_only.reason() == ""
    # Its bundles are kept their week from now.
    assert not BundleExport.objects.filter(move__move_id=body["id"], expires_at__isnull=True)
    event = AuditEvent.objects.get(action="move.abandoned")
    assert event.data["reason"] == "The institute's Iki slipped"
    assert event.data["read_only_lifted"] is True


def test_ending_a_move_needs_the_receipt_of_every_project(world: World) -> None:
    api = Api(world.browser("admin"))
    body = api.post("/moves", {"reason": "Moving labs"}).json()
    run_tasks()
    document = json.loads(api.get(f"/moves/{body['id']}/manifest").json()["manifest"])
    receipt = {
        "kind": "MoveReceipt",
        "move": body["id"],
        "source_deployment": document["source"]["deployment_id"],
        "complete": True,
        "projects": [
            {"source_project": p["id"], "sha256": p["bundle"]["sha256"]}
            for p in document["projects"][:1]
        ],
    }
    path = f"/moves/{body['id']}/end"
    refused = api.post(path, {"reason": "Done", "receipt": receipt})
    assert refused.status_code == 422, refused.content
    assert read_only.reason() != ""
    receipt["projects"] = [
        {"source_project": p["id"], "sha256": p["bundle"]["sha256"]} for p in document["projects"]
    ]
    ended = api.post(path, {"reason": "Everything is on the institute's Iki", "receipt": receipt})
    assert ended.status_code == 200, ended.content
    assert ended.json()["state"] == "ended"
    assert read_only.reason() == ""
    assert AuditEvent.objects.filter(action="move.ended").exists()


def test_an_operator_who_changed_read_only_keeps_it_when_the_move_ends(world: World) -> None:
    move = moves.start(world.users["admin"], reason="Moving labs")
    read_only.set_mode(enabled=True, explanation="Upgrading Postgres", operator="ops")
    moves.abandon(world.users["admin"], move, reason="Not now")
    assert read_only.reason() == "Upgrading Postgres"


def test_order_puts_projects_after_those_they_refer_to_and_cycles_together() -> None:
    a, b, c, d = (uuid.UUID(int=n) for n in range(1, 5))
    names = {a: "Assays", b: "Constructs", c: "Cell lines", d: "Donors"}
    order = moves.order_of({a: {b}, b: {c}, c: {b}, d: set()}, names)
    assert order == [[c, b], [a], [d]] or order == [[b, c], [a], [d]] or order[-1] == [d]
    position = {pk: n for n, group in enumerate(order) for pk in group}
    assert position[b] == position[c] < position[a]
    assert sorted(order[position[b]], key=lambda pk: names[pk]) == order[position[b]]


# --- Where it goes ---------------------------------------------------------------------------


def test_a_move_is_imported_planned_together_and_applied_in_order(
    world: World, tmp_path: Path, settings: Any
) -> None:
    elisa, make = kinase_and_elisa(world)
    moved = moved_from_elsewhere(world, tmp_path, make)
    assert not Entity.objects.filter(owner_project__in=[world.project, elisa]).exists()
    trust(settings, moved)
    api = Api(world.browser("admin"))
    # The archive carries the project. The destination's scanner checks its individual files.
    settings.IKI_FILES_SCAN_MAX_BYTES = len(PDB)
    assert all(len(data) > len(PDB) for data in moved.bundles.values())
    status = import_move(api, world, moved, names={elisa.slug: "IL-6 ELISA (from Alex)"})
    assert status["state"] == "review", status
    assert status["source"]["deployment_id"] == moved.source_id
    projects = {p["name"]: p for p in status["projects"]}
    assert projects["IL-6 ELISA"]["project"]["name"] == "IL-6 ELISA (from Alex)"
    for p in status["projects"]:
        assert p["bundle_import"]["state"] == "planned", p
        assert p["bundle_import"]["plan"]["applicable"], p["bundle_import"]["plan"]
    elisa_plan = projects["IL-6 ELISA"]["bundle_import"]["plan"]
    assert elisa_plan["outside"]["arriving"] == 1
    problem(
        api.post(f"/move-imports/{status['id']}/apply", {"plan": "0" * 64, "reason": "r"}),
        409,
        "stale_plan",
    )
    applied = api.post(
        f"/move-imports/{status['id']}/apply",
        {"plan": status["plan"], "reason": "Alex joins the institute"},
    )
    assert applied.status_code == 202, applied.content
    run_tasks()
    done = api.get(f"/move-imports/{status['id']}").json()
    assert done["state"] == "complete", done
    # The IL-6 standard arrived in the renamed project.
    renamed = Project.objects.get(name="IL-6 ELISA (from Alex)")
    assert Entity.objects.filter(owner_project=renamed).count() == 1
    # Kinase Atlas went first: the ELISA refers to its construct.
    order = list(
        AuditEvent.objects.filter(action="move.project_applied")
        .order_by("pk")
        .values_list("data__source_project", flat=True)
    )
    assert order.index(str(world.project.pk)) < order.index(str(elisa.pk))
    assert AuditEvent.objects.filter(action="move.completed").exists()
    receipt = api.get(f"/move-imports/{status['id']}/receipt").json()
    assert receipt["complete"] and receipt["move"] == moved.id
    assert {p["sha256"] for p in receipt["projects"]} == {
        p["bundle"]["sha256"] for p in moved.document["projects"]
    }
    for made in BundleImport.objects.filter(move_project__move_id=status["id"]):
        assert made.source_deployment == moved.source_id


def test_projects_applied_together_fit_the_bundle_limit_together(
    world: World, tmp_path: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Projects that refer to each other are applied together, with all their archives on
    the task runner's scratch volume at once: together they may come to what one bundle
    may (ADR 0431). Refused before any is downloaded."""
    from iki_server.bundles import applying

    _, make = kinase_and_elisa(world)
    moved = moved_from_elsewhere(world, tmp_path, make)
    trust(settings, moved)
    status = import_move(Api(world.browser("admin")), world, moved)
    ids = [p["bundle_import"]["id"] for p in status["projects"]]
    BundleImport.objects.filter(pk__in=ids).update(state=ImportState.APPLYING, task_id=None)
    group = list(BundleImport.objects.filter(pk__in=ids).select_related("project"))
    together = sum(made.size for made in group)
    assert len(group) > 1 and max(made.size for made in group) < together - 1
    settings.IKI_BUNDLE_MAX_BYTES = together - 1
    monkeypatch.setattr(storage, "download_file", lambda *args: pytest.fail("downloaded"))
    applying.apply_together(group)
    found = {made.pk: BundleImport.objects.get(pk=made.pk) for made in group}
    assert {made.state for made in found.values()} == {ImportState.FAILED}
    (culprit,) = [m for m in found.values() if m.error.startswith("It's applied together")]
    assert f"come to {together:,} bytes" in culprit.error
    assert "IKI_BUNDLE_MAX_BYTES" in culprit.error
    for other in found.values():
        if other.pk != culprit.pk:
            assert other.project.name in culprit.error
            assert other.error.startswith(
                f"Nothing was imported: it's applied together with {culprit.project.name}"
            )


def test_a_move_reports_the_source_policy_alongside_its_plan_warnings(
    world: World, tmp_path: Path, settings: Any
) -> None:
    status = move_with_warning(world, tmp_path, settings)
    assert status["state"] == "review"
    row = next(p for p in status["projects"] if p["source_project"] == str(world.project.pk))
    assert row["regulated_source"] is False
    plan = row["bundle_import"]["plan"]
    assert plan["applicable"]
    [warning] = plan["warnings"]
    assert "1alu.pdb" in warning and "scan limit of 12 bytes" in warning


def test_a_signed_move_without_projects_is_refused_before_it_is_saved(
    world: World, tmp_path: Path, settings: Any
) -> None:
    moved = moved_from_elsewhere(world, tmp_path, lambda: None)
    trust(settings, moved)
    document = moved.document
    del document["projects"]
    manifest = json.dumps(document)
    signature = keys.sign(keys.private_key(settings.IKI_BUNDLE_SIGNING_KEY), manifest.encode())
    refused = Api(world.browser("admin")).post(
        "/move-imports",
        {
            "manifest": manifest,
            "signature": base64.b64encode(signature).decode(),
            "team": institute(world),
        },
    )
    assert refused.status_code == 422, refused.content
    assert "projects" in refused.json()["errors"][0]["detail"]
    assert not Move.objects.exists()


def test_a_move_from_this_deployment_or_an_untrusted_one_is_refused(
    world: World, tmp_path: Path, settings: Any
) -> None:
    moved = moved_from_elsewhere(world, tmp_path, lambda: None)
    api = Api(world.browser("admin"))
    body = {
        "manifest": moved.manifest,
        "signature": moved.signature,
        "team": institute(world),
    }
    settings.IKI_BUNDLE_TRUSTED_KEYS = {}
    refused = api.post("/move-imports", body)
    assert refused.status_code == 422
    assert moved.source_id in refused.json()["errors"][0]["detail"]
    trust(settings, moved)
    tampered = json.loads(moved.manifest)
    tampered["reason"] = "Something else"
    refused = api.post("/move-imports", {**body, "manifest": json.dumps(tampered, indent=2)})
    assert refused.status_code == 422
    UsageJournal.objects.filter(pk=1).update(deployment_id=moved.source_id)
    refused = api.post("/move-imports", body)
    assert refused.status_code == 409
    assert "own work" in refused.json()["detail"]
    assert not Move.objects.exists()


def test_a_conflict_stops_its_project_and_what_needs_it_not_the_rest(
    world: World, tmp_path: Path, settings: Any
) -> None:
    elisa, make = kinase_and_elisa(world)
    moved = moved_from_elsewhere(world, tmp_path, make)
    trust(settings, moved)
    api = Api(world.browser("admin"))
    status = import_move(api, world, moved)
    kinase = next(p for p in status["projects"] if p["source_project"] == str(world.project.pk))
    # The kinase import becomes stale: it's planned again, so the review no longer matches.
    BundleImport.objects.filter(pk=kinase["bundle_import"]["id"]).update(
        state=ImportState.FAILED, error="The store was unreachable."
    )
    token = moves.token(Move.objects.get(pk=status["id"]))
    assert token is not None
    move = Move.objects.get(pk=status["id"])
    rows = {str(r.source_project): r for r in move.projects.all()}
    # Its plan can't be applied: the projects that need it wait.
    BundleImport.objects.filter(pk=kinase["bundle_import"]["id"]).update(
        state=ImportState.PLANNED,
        plan={
            **BundleImport.objects.get(pk=kinase["bundle_import"]["id"]).plan,
            "applicable": False,
            "problems": ["A conflict."],
        },
    )
    token = moves.token(move)
    assert token is not None
    moves.apply(world.users["admin"], move, reason="Alex joins", reviewed=token)
    run_tasks()
    for row in move.projects.all():
        rows[str(row.source_project)] = row
    assert rows[str(world.project.pk)].state == MoveProjectState.FAILED
    assert "A conflict." in rows[str(world.project.pk)].why
    assert rows[str(elisa.pk)].state == MoveProjectState.PENDING
    assert "Waits for" in rows[str(elisa.pk)].why
    archived = rows[str(world.archived.pk)]
    assert archived.state == MoveProjectState.APPLIED
    move.refresh_from_db()
    assert moves.state_of(move) == "stopped"


def test_retrying_resumes_what_isnt_applied_and_keeps_what_is(
    world: World, tmp_path: Path, settings: Any
) -> None:
    _, make = kinase_and_elisa(world)
    moved = moved_from_elsewhere(world, tmp_path, make)
    trust(settings, moved)
    api = Api(world.browser("admin"))
    body = {
        "manifest": moved.manifest,
        "signature": moved.signature,
        "team": institute(world),
    }
    started = api.post("/move-imports", body).json()
    # The connection drops after the first archive.
    first, *rest = started["uploads"]
    send(api, {**started, "uploads": [first]}, moved)
    status = api.get(f"/move-imports/{started['id']}").json()
    assert status["state"] == "importing" and status["plan"] is None
    retried = api.post(f"/move-imports/{started['id']}/retry")
    assert retried.status_code == 200, retried.content
    event = AuditEvent.objects.get(action="move.retried", target_id=started["id"])
    assert event.actor == world.users["admin"]
    assert {p["import"] for p in event.data["projects"]} == {
        u["bundle_import"] for u in started["uploads"]
    }
    assert {u["bundle_import"] for u in retried.json()["uploads"]} == {
        u["bundle_import"] for u in rest
    }
    send(api, retried.json(), moved)
    # Importing the same manifest again resumes it.
    again = api.post("/move-imports", body)
    assert again.status_code == 200 and again.json()["uploads"] == []
    assert Move.objects.count() == 1
    run_tasks()
    status = api.get(f"/move-imports/{started['id']}").json()
    assert status["state"] == "review", status
    applied = api.post(
        f"/move-imports/{started['id']}/apply", {"plan": status["plan"], "reason": "Alex joins"}
    )
    assert applied.status_code == 202
    run_tasks()
    assert api.get(f"/move-imports/{started['id']}").json()["state"] == "complete"
    # What's applied stays applied.
    assert api.post(f"/move-imports/{started['id']}/retry").json()["uploads"] == []
    refused = problem(
        api.post(f"/move-imports/{started['id']}/apply", {"plan": status["plan"], "reason": "r"}),
        409,
        "refused",
    )
    assert "applied already" in refused["detail"]


def test_one_reviewed_mapping_says_who_the_moves_people_are_in_every_project(
    world: World, tmp_path: Path, settings: Any
) -> None:
    """Alex typed their address on their personal Iki, and nobody verified it: the mapping
    the admin reviews says they're the institute's account, for every project of the move.
    Changing it plans each project again, so a review from before can't be applied."""
    admin = world.users["admin"]
    elisa, make = kinase_and_elisa(world)
    moved = moved_from_elsewhere(world, tmp_path, make)
    trust(settings, moved)
    api = Api(world.browser("admin"))
    # A line naming someone only another project's bundle names is no problem for this one.
    csv = (
        f"source,target\n{admin.email},{admin.email}\n"
        "priya.raman@lab-a.example.org,priya.raman@lab-a.example.org\n"
    )
    status = import_move(api, world, moved, people_mapping={"name": "people.csv", "csv": csv})
    assert status["state"] == "review", status
    assert status["people_mapping"]["name"] == "people.csv"
    assert len(status["people_mapping"]["entries"]) == 2
    made = list(BundleImport.objects.filter(move_project__move_id=status["id"]))
    assert len(made) >= 2
    for one in made:
        assert one.people_mapping["entries"] == status["people_mapping"]["entries"]
        assert one.plan["applicable"], one.plan["problems"]
        person = ImportPerson.objects.get(bundle_import=one, source_id=admin.pk)
        assert (person.matched_by, person.user_id) == ("mapping", admin.pk)

    # One of its projects can't have a mapping of its own.
    one = api.get(f"/imports/{made[0].pk}").json()
    assert one["move"] == status["id"]
    refused = problem(
        api.put(f"/imports/{made[0].pk}/people-mapping", {"csv": csv, "name": "mine.csv"}),
        409,
        "refused",
    )
    assert f"iki move people {status['id']}" in refused["detail"]

    # Taken away, every project is planned again: the review before it is stale.
    removed = api.delete(f"/move-imports/{status['id']}/people-mapping")
    assert removed.status_code == 202, removed.content
    run_tasks()
    unmapped = api.get(f"/move-imports/{status['id']}").json()
    assert unmapped["people_mapping"] is None
    assert unmapped["state"] == "review" and unmapped["plan"] != status["plan"]
    for one in BundleImport.objects.filter(move_project__move_id=status["id"]):
        person = ImportPerson.objects.get(bundle_import=one, source_id=admin.pk)
        assert person.user_id is None and person.suggested_id == admin.pk
    problem(
        api.post(f"/move-imports/{status['id']}/apply", {"plan": status["plan"], "reason": "r"}),
        409,
        "stale_plan",
    )
    bad = api.put(f"/move-imports/{status['id']}/people-mapping", {"csv": "who,where\n"})
    assert bad.status_code == 422, bad.content

    given = api.put(
        f"/move-imports/{status['id']}/people-mapping", {"csv": csv, "name": "people.csv"}
    )
    assert given.status_code == 202, given.content
    run_tasks()
    mapped = api.get(f"/move-imports/{status['id']}").json()
    applied = api.post(
        f"/move-imports/{status['id']}/apply", {"plan": mapped["plan"], "reason": "Alex joins"}
    )
    assert applied.status_code == 202, applied.content
    run_tasks()
    done = api.get(f"/move-imports/{status['id']}").json()
    assert done["state"] == "complete", [(p["name"], p["why"]) for p in done["projects"]]
    # Their records are the institute account's, not a placeholder's.
    here = next(p for p in mapped["projects"] if p["source_project"] == str(elisa.pk))
    standard = Entity.objects.get(owner_project_id=here["project"]["id"])
    assert standard.created_by_id == admin.pk
    assert AuditEvent.objects.filter(action="move.people_mapped").count() == 2
    after = problem(api.delete(f"/move-imports/{status['id']}/people-mapping"), 409, "refused")
    assert "complete" in after["detail"]


def test_two_personal_installs_never_share_people_or_projects(
    world: World, tmp_path: Path, settings: Any
) -> None:
    """Two postdocs' laptops are both ``personal``, and, as this test makes them, even hold
    the same project and person IDs. Their moves come to the institute's Iki one after the
    other: neither's people become the other's, nor do its projects."""
    admin = world.users["admin"]

    def on_laptop(owner: str) -> Any:
        def make() -> None:
            User.objects.filter(pk=admin.pk).update(name=owner)
            protein(world, world.project, IL6, name=f"{owner}'s IL-6")

        return make

    with override_settings(IKI_ENVIRONMENT="personal"):
        alex = moved_from_elsewhere(world, tmp_path, on_laptop("Alex Rivera"))
        sam = moved_from_elsewhere(world, tmp_path, on_laptop("Sam Okafor"))
    assert alex.source_id != sam.source_id
    assert alex.document["source"]["deployment"] == sam.document["source"]["deployment"]
    settings.IKI_BUNDLE_TRUSTED_KEYS = {alex.source_id: (PUBLIC,), sam.source_id: (PUBLIC,)}
    api = Api(world.browser("admin"))

    def applied(moved: Moved, **extra: Any) -> dict[str, Any]:
        status = import_move(api, world, moved, **extra)
        assert status["state"] == "review", status
        for p in status["projects"]:
            assert p["bundle_import"]["plan"]["applicable"], p["bundle_import"]["plan"]
        done = api.post(
            f"/move-imports/{status['id']}/apply", {"plan": status["plan"], "reason": "r"}
        )
        assert done.status_code == 202, done.content
        run_tasks()
        final: dict[str, Any] = api.get(f"/move-imports/{status['id']}").json()
        assert final["state"] == "complete", final
        return final

    first = applied(alex)
    # The second laptop's projects have the same IDs, but they're its own: new projects,
    # which need names the team hasn't.
    renames = {p["slug"]: f"{p['name']} (Sam)" for p in sam.document["projects"]}
    refused = api.post(
        "/move-imports",
        {"manifest": sam.manifest, "signature": sam.signature, "team": institute(world)},
    )
    assert refused.status_code == 422, refused.content
    second = applied(sam, names=renames)
    alex_projects = {p["source_project"]: p["project"]["id"] for p in first["projects"]}
    for p in second["projects"]:
        assert p["project"]["id"] != alex_projects[p["source_project"]]
        assert p["project"]["name"].endswith("(Sam)")

    # Each laptop's owner has a placeholder of their own, with where they're from.
    def owner(status: dict[str, Any]) -> User:
        row = ImportPerson.objects.get(
            bundle_import__move_project__move_id=status["id"],
            bundle_import__move_project__source_project=world.project.pk,
            source_id=admin.pk,
        )
        assert row.matched_by != "imported"
        assert row.user is not None
        return row.user

    alex_here, sam_here = owner(first), owner(second)
    assert alex_here.pk != sam_here.pk
    assert (alex_here.name, sam_here.name) == ("Alex Rivera", "Sam Okafor")
    assert alex_here.imported_identity["deployment_id"] == alex.source_id
    assert sam_here.imported_identity["deployment_id"] == sam.source_id
    sams = next(p for p in second["projects"] if p["source_project"] == str(world.project.pk))
    made = Entity.objects.filter(owner_project_id=sams["project"]["id"])
    assert made.filter(created_by=sam_here).exists()
    assert not made.filter(created_by=alex_here).exists()


def test_an_archived_project_is_archived_once_its_import_is_applied(
    world: World, tmp_path: Path, settings: Any
) -> None:
    moved = moved_from_elsewhere(world, tmp_path, lambda: None)
    trust(settings, moved)
    api = Api(world.browser("admin"))
    status = import_move(api, world, moved)
    api.post(f"/move-imports/{status['id']}/apply", {"plan": status["plan"], "reason": "r"})
    run_tasks()
    row = next(p for p in status["projects"] if p["source_project"] == str(world.archived.pk))
    assert Project.objects.get(pk=row["project"]["id"]).is_archived


def test_states_are_shown_with_the_exports_they_wait_for(world: World) -> None:
    move = moves.start(world.users["admin"], reason="Moving labs")
    BundleExport.objects.filter(move__move=move).update(state=ExportState.QUEUED)
    assert OutgoingMove.objects.get(pk=move.pk).state == OutgoingMoveState.EXPORTING


def test_a_move_preserves_regulated_corrections_with_the_importers_reason(
    world: World, tmp_path: Path, settings: Any
) -> None:
    from iki_server.org.services import set_project_regulated

    def regulate() -> None:
        set_project_regulated(
            world.project, True, by=world.users["admin"], reason="Release testing"
        )

    moved = moved_from_elsewhere(world, tmp_path, regulate)
    trust(settings, moved)
    api = Api(world.browser("admin"))
    status = import_move(api, world, moved)
    row = next(p for p in status["projects"] if p["source_project"] == str(world.project.pk))
    assert row["regulated_source"]
    target = Project.objects.get(pk=row["project"]["id"])
    assert not target.regulated
    reason = "Transfer the QC lab"
    api.post(f"/move-imports/{status['id']}/apply", {"plan": status["plan"], "reason": reason})
    run_tasks()
    target = Project.objects.get(pk=target.pk)
    assert target.regulated and target.regulated_changed_by == world.users["admin"]
    assert (
        AuditEvent.objects.get(project=target, action="project.regulated_changed").data["reason"]
        == reason
    )
