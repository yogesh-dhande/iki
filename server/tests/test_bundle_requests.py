"""A request between two projects moves with both of them (ADR 0378): its lines and every
change to their states, the receipt that checked its tubes in and each observation, the
results released on them, and what the core takes from whom.

A discovery lab's PK study sends three tubes of day-7 mouse plasma to the bioanalytical core
for intact mass of mAb-7. The core receives two and rejects the third as haemolysed, starts
work on the two, and releases a result on one. Both projects move to another deployment,
each in its own whole-project bundle. The request joins them, so each bundle carries it,
and whichever is imported second completes it: the first lists it as waiting.
"""

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.db import transaction
from org_world import World
from test_bundle_imports import _UndoError, applied, same_people, upload, world
from test_signatures import provider

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export
from iki_server.entities import request_lines, requests, services, states
from iki_server.entities.models import (
    Entity,
    Intake,
    LineState,
    ProjectLink,
    Request,
    RequestLine,
    RequestLineEvent,
    RequestLineResult,
)
from iki_server.notifications.models import Notification
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant, Project, ProjectMembership, ProjectRole
from iki_server.runs.models import TriggerFiring
from iki_server.storage import receipts
from iki_server.storage.models import ObservationEvent, Receipt, ReceiptLine
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _same_people(world: World) -> None:
    same_people(world)


__all__ = ["world"]

ASK = "acme/protein.AssayRequest"
RESULT = "acme/protein.AssayResult"
TUBE = "acme/protein.Tube"
FREEZER = "acme/protein.Freezer"
ANALYST, REVIEWER, QA = "acme/protein.analyst", "acme/protein.reviewer", "acme/protein.qa"
CORE = "Bioanalytical Core"
PLASMA = ("PK7-D7-M01-PL", "PK7-D7-M02-PL", "PK7-D7-M03-PL")
QC = "QC-PL-0098"
HAEMOLYSED = "Haemolysed: the plasma was pink-red on arrival, unfit for intact mass."
WHY = "Moving the mAb-7 PK study to the institute's deployment"


def joined(project: Project, user: User, role: ProjectRole, *lab_roles: str) -> None:
    membership = ProjectMembership.objects.create(project=project, user=user, role=role)
    for lab_role in lab_roles:
        LabRoleGrant.objects.create(membership=membership, role=lab_role)
    permissions.forget(user)


def made(by: User, type_name: str, project: Project, values: dict[str, Any]) -> Entity:
    return Entity.objects.get(pk=services.create(by, type_name, project, values).entity.pk)


@dataclass
class Moved:
    """Both projects' bundles, made at the source and undone there, and how the request and
    the core's intake were when they were made."""

    lab: Path
    core: Path
    request: Any
    hrid: str
    state: dict[str, Any]


def plasma_sent_to_the_core(
    world: World, tmp_path: Path, *, released: bool, extra: bool = False
) -> Moved:
    """The lab (the world's project) sends three plasma tubes to the core, which receives two
    and rejects one, starts on the two, and, ``released``, releases a result on the first;
    then both projects are exported whole and everything is undone, as if it were made on
    another deployment. ``extra``: the courier box also held a QC tube of the core's own,
    which the core scans as an extra, and the lab's bundle is exported by its own Admin, who
    can't read the core's tube."""
    out: dict[str, Any] = {}
    lab = world.project
    admin, scientist = world.users["admin"], world.users["editor"]
    with contextlib.suppress(_UndoError), transaction.atomic():
        lab_admin = admin
        if extra:
            lab_admin = User.objects.create_user(
                "rosa.lindqvist@lab-a.example", "Rosa Lindqvist", email_verified_by=provider()
            )
            joined(lab, lab_admin, ProjectRole.ADMIN)
        core = Project.objects.create(team=world.team, name=CORE, description="LC-MS bioanalysis")
        joined(core, admin, ProjectRole.ADMIN)
        ines = User.objects.create_user(
            "ines.ortega@bioanalytics.example", "Ines Ortega", email_verified_by=provider()
        )
        joined(core, ines, ProjectRole.EDITOR, ANALYST)
        dev = User.objects.create_user(
            "dev.patel@bioanalytics.example", "Dev Patel", email_verified_by=provider()
        )
        joined(core, dev, ProjectRole.EDITOR, REVIEWER, QA)
        requests.set_intake(core, types=[ASK], from_registry=False, sources=[lab], by=admin)
        made(
            ines,
            FREEZER,
            core,
            {"name": "Core freezer 2", "asset_tag": "FRZ-BAC-02", "temperature_c": -80},
        )
        made(ines, TUBE, core, {"barcode": QC})
        tubes = [made(scientist, TUBE, lab, {"barcode": code}) for code in PLASMA]
        asked = made(
            scientist,
            ASK,
            lab,
            {
                "title": "Intact mass of mAb-7 in day-7 mouse plasma",
                "tubes": [str(t.pk) for t in tubes],
                "assays": ["intact_mass"],
                "instructions": "Mice 1 to 3, 50 µL each, kept at -80 °C until thawed.",
            },
        )
        requests.submit(scientist, asked, core, expected_revision=1, reason="PK day 7")
        receipt = receipts.start(ines, asked)
        for code in PLASMA[:2]:
            receipt = receipts.scan(ines, receipt, code).receipt
        if extra:
            found = receipts.scan(ines, receipt, QC)
            receipt = receipts.check(
                ines,
                found.receipt,
                found.line.pk,
                "extra",
                note="The core's QC plasma, back in the courier box",
                line_revision=found.line.line_revision,
                reason="Said what the extra tube was",
            ).receipt
        third = receipt.lines.get(entity=tubes[2])
        receipt = receipts.check(ines, receipt, third.pk, "rejected", note=HAEMOLYSED).receipt
        receipt = receipts.describe(
            ines,
            receipt,
            handed_over_by="World Courier, waybill 7731-0042",
            plan_revision=receipt.plan_revision,
        )
        kept = receipt.lines.filter(entity__in=tubes[:2])
        receipts.complete(
            ines,
            receipt,
            plan_revision=receipt.plan_revision,
            keep_in_custody=[line.pk for line in kept],
        )
        lines = RequestLine.objects.filter(request_id=asked.pk, sample__in=tubes[:2])
        request_lines.set_state(
            ines,
            asked,
            [request_lines.Given(line.pk, line.line_revision) for line in lines],
            LineState.IN_PROGRESS,
            "",
        )
        if released:
            result = made(ines, RESULT, core, {"request": str(asked.pk), "purity": 96.8})
            states.set_state(dev, result, "review", "reviewed", expected_revision=1)
            done = states.set_state(dev, result, "review", "released", expected_revision=2)
            # The test plugin's results name no material: linked to the first tube's line as
            # a result that names one is (ADR 0335).
            request_lines.released(
                dev, Request.objects.get(entity=asked), result, tubes[0].pk, done.number
            )
        out["state"] = state_of(asked.pk)
        out["hrid"] = asked.hrid
        out["request"] = asked.pk
        for name, project, by in (("lab", lab, lab_admin), ("core", core, admin)):
            out[name] = tmp_path / f"{name}.tar.gz"
            export.write(project, None, out[name], by=by, reason=WHY, selection="whole")
        raise _UndoError
    return Moved(out["lab"], out["core"], out["request"], out["hrid"], out["state"])


def state_of(request: Any) -> dict[str, Any]:
    """The request's rows and the core's intake, as anyone could compare them across
    deployments: people by email, projects by name, every row by its ID."""

    def email(user_id: Any) -> str | None:
        return User.objects.get(pk=user_id).email if user_id else None

    found = Request.objects.select_related("service", "entity__owner_project").get(entity=request)
    lines = RequestLine.objects.filter(request=found).order_by("number")
    receipt_rows = Receipt.objects.filter(request_id=request).order_by("id")
    intake = Intake.objects.get(project=found.service)
    return {
        "request": {
            "service": found.service.name,
            "asking": str(found.entity.owner_project),
            "submitted_by": email(found.submitted_by_id),
            "submitted_at": found.submitted_at,
            "revision": found.revision,
        },
        "links": sorted(
            (str(link.entity_id), link.project.name)
            for link in ProjectLink.objects.filter(via_request_id=request).select_related("project")
        ),
        "lines": [
            {
                **{k: v for k, v in line.items() if k != "request_id"},
                "events": [
                    {**e, "user_id": email(e["user_id"])}
                    for e in RequestLineEvent.objects.filter(line_id=line["id"])
                    .order_by("line_revision")
                    .values()
                ],
                "results": list(
                    RequestLineResult.objects.filter(line_id=line["id"]).order_by("id").values()
                ),
            }
            for line in lines.values()
        ],
        "receipts": [
            {
                **{
                    k: email(v) if k.endswith("_by_id") else v
                    for k, v in receipt.items()
                    if k != "project_id"
                },
                "lines": [
                    {**line, "checked_by_id": email(line["checked_by_id"])}
                    for line in ReceiptLine.objects.filter(receipt_id=receipt["id"])
                    .order_by("id")
                    .values()
                ],
                "observations": [
                    {**o, "actor_id": email(o["actor_id"])}
                    for o in ObservationEvent.objects.filter(receipt_id=receipt["id"])
                    .order_by("revision", "id")
                    .values()
                ],
            }
            for receipt in receipt_rows.values()
        ],
        "intake": {
            "types": intake.types,
            "from_registry": intake.from_registry,
            "sources": sorted(intake.sources.values_list("project__name", flat=True)),
        },
    }


def core_here(world: World) -> Project:
    """The project the core moves into here, an Org Admin its Admin."""
    core = Project.objects.create(team=world.team, name=CORE, description="LC-MS bioanalysis")
    joined(core, world.users["admin"], ProjectRole.ADMIN)
    return core


def imported(api: Api, project: Project, path: Path) -> dict[str, Any]:
    planned = upload(api, project, path)
    assert planned["plan"]["applicable"], planned["plan"]["problems"]
    done = applied(api, planned, reason=WHY)
    assert done["state"] == "applied", done
    return planned


@pytest.mark.parametrize("core_first", [True, False], ids=["core first", "lab first"])
def test_a_core_and_the_lab_it_serves_move_in_either_order(
    world: World, tmp_path: Path, core_first: bool
) -> None:
    moved = plasma_sent_to_the_core(world, tmp_path, released=False)
    bundle = reading.read(moved.lab, {}, limit=1024**3)
    assert bundle.manifest["counts"]["requests"] == 1
    assert bundle.manifest["counts"]["intakes"] == 1
    # Nothing of the request is left behind.
    assert not {
        "iki_entities.Request",
        "iki_entities.RequestLine",
        "iki_storage.Receipt",
        "iki_entities.IntakeSource",
    } & set(bundle.manifest["not_carried"])
    api = Api(world.browser("admin"))
    core = core_here(world)
    order = [(core, moved.core), (world.project, moved.lab)]
    if not core_first:
        order.reverse()
    fired = TriggerFiring.objects.count()

    first = imported(api, *order[0])
    # The request waits for the other project, and doesn't keep the first from going.
    waiting = first["plan"]["waiting"]
    other, gone = (
        ("Kinase Atlas", "sent by Kinase Atlas") if core_first else (CORE, f"sent to {CORE}")
    )
    rows = {(w["member"], w["label"], w["project"]["name"]) for w in waiting["first"]}
    assert (("requests", f"{moved.hrid}, {gone}", other)) in rows
    assert first["plan"]["sections"]["requests"]["waits"] == 1
    assert not Request.objects.filter(entity_id=moved.request).exists()
    if core_first:
        # What the core takes arrives with it; the lab it takes from joins when it does.
        assert ("intakes", f"{CORE} takes requests from Kinase Atlas", "Kinase Atlas") in rows
        assert Intake.objects.get(project=core).types == [ASK]
        assert not Intake.objects.get(project=core).sources.exists()
    else:
        assert not Intake.objects.filter(project=core).exists()

    second = imported(api, *order[1])
    assert (second["plan"]["waiting"]["count"], second["plan"]["waiting"]["first"]) == (0, [])
    # What the first left waiting is complete: the second's bundle carried it too.
    assert second["plan"]["completes"]["count"] == first["plan"]["waiting"]["count"]
    assert second["plan"]["sections"]["requests"]["add"] == 1
    assert state_of(moved.request) == moved.state
    # The core's queue has it again, its tubes with it, and the lab its line's states.
    assert set(
        ProjectLink.objects.filter(project=core, via_request_id=moved.request).values_list(
            "entity__hrid", flat=True
        )
    ) == {
        moved.hrid,
        *Entity.objects.filter(type=TUBE, owner_project=world.project).values_list(
            "hrid", flat=True
        ),
    }
    lines = RequestLine.objects.filter(request_id=moved.request).order_by("number")
    assert [(line.state, line.reason) for line in lines] == [
        ("in_progress", ""),
        ("in_progress", ""),
        ("rejected", HAEMOLYSED),
    ]
    assert list(requests.services_for(world.project, [ASK])) == [core]
    event = AuditEvent.objects.filter(action="bundle.imported").order_by("-id").first()
    assert event is not None
    assert event.data["requests"] == {
        "requests": 1,
        "links": 4,
        "lines": 3,
        "events": 8,
        "results": 0,
        "receipts": 1,
        "observations": len(moved.state["receipts"][0]["observations"]),
    }
    # Nothing fired: no trigger heard it arrive, and nobody was told.
    assert TriggerFiring.objects.count() == fired
    assert not Notification.objects.filter(kind__startswith="request").exists()


def test_results_released_on_a_line_come_with_the_core(world: World, tmp_path: Path) -> None:
    moved = plasma_sent_to_the_core(world, tmp_path, released=True)
    api = Api(world.browser("admin"))
    core = core_here(world)
    # The core's result names the request, so the core can't go first: the lab must.
    refused = upload(api, core, moved.core)
    assert not refused["plan"]["applicable"]
    assert any(moved.hrid in p for p in refused["plan"]["problems"]), refused["plan"]["problems"]
    api.post(f"/imports/{refused['id']}/discard")

    imported(api, world.project, moved.lab)
    imported(api, core, moved.core)
    assert state_of(moved.request) == moved.state
    (line,) = RequestLine.objects.filter(request_id=moved.request, state=LineState.RELEASED)
    (result,) = RequestLineResult.objects.filter(line=line)
    # Released back to the lab, as it was there.
    link = ProjectLink.objects.get(entity_id=result.result_id, project=world.project)
    assert link.via_request_id == moved.request
    assert line.events.order_by("line_revision").last().result_id == result.result_id  # type: ignore[union-attr]


def test_importing_both_again_adds_nothing(world: World, tmp_path: Path) -> None:
    moved = plasma_sent_to_the_core(world, tmp_path, released=True)
    api = Api(world.browser("admin"))
    core = core_here(world)
    imported(api, world.project, moved.lab)
    imported(api, core, moved.core)
    counts = {
        model.__name__: model.objects.count()
        for model in (Request, RequestLine, RequestLineEvent, Receipt, ObservationEvent)
    }
    for project, path in ((core, moved.core), (world.project, moved.lab)):
        again = imported(api, project, path)
        section = again["plan"]["sections"]["requests"]
        assert (section["here"], section["add"], section["conflicts"]) == (1, 0, 0)
        assert again["plan"]["sections"]["intakes"]["here"] == 1
    assert {
        model.__name__: model.objects.count()
        for model in (Request, RequestLine, RequestLineEvent, Receipt, ObservationEvent)
    } == counts
    assert state_of(moved.request) == moved.state


def test_a_request_worked_on_here_since_is_a_conflict(world: World, tmp_path: Path) -> None:
    moved = plasma_sent_to_the_core(world, tmp_path, released=False)
    api = Api(world.browser("admin"))
    core = core_here(world)
    imported(api, world.project, moved.lab)
    imported(api, core, moved.core)
    # The core here records the second tube's run failing: its line's history goes on here.
    admin = world.users["admin"]
    asked = Entity.objects.get(pk=moved.request)
    line = RequestLine.objects.get(request_id=moved.request, number=2)
    request_lines.set_state(
        admin,
        asked,
        [request_lines.Given(line.pk, line.line_revision)],
        LineState.FAILED,
        "Column pressure fault during the LC-MS run",
    )
    again = upload(api, core, moved.core)
    assert not again["plan"]["applicable"]
    assert (
        f"{moved.hrid} is a request here already, and its history here isn't the bundle's: Iki "
        "doesn't merge two copies of a request's lines, receipts and results. Import it into a "
        "deployment that hasn't it, or export the bundle again from where it's worked."
    ) in again["plan"]["problems"]
    line.refresh_from_db()
    assert line.state == LineState.FAILED


def test_what_only_the_core_can_read_comes_in_the_cores_bundle(
    world: World, tmp_path: Path
) -> None:
    """The core scanned a QC tube of its own as an extra, which the lab's Admin can't read:
    the lab's bundle carries the request withheld, without its rows, and the core's, which
    names the tube, brings it: kept waiting from the core's import, and written once the
    lab's arrives, without importing the core's again."""
    moved = plasma_sent_to_the_core(world, tmp_path, released=False, extra=True)
    (line,) = reading.read(moved.lab, {}, limit=1024**3).lines("requests.ndjson")
    assert (line["withheld"], line["lines"], line["receipts"]) == (True, [], [])
    (theirs,) = reading.read(moved.core, {}, limit=1024**3).lines("requests.ndjson")
    assert theirs["withheld"] is False
    assert QC in {checked["code"] for checked in theirs["receipts"][0]["lines"]}
    api = Api(world.browser("admin"))
    core = core_here(world)
    first = imported(api, core, moved.core)
    assert first["plan"]["sections"]["requests"]["waits"] == 1
    lab = imported(api, world.project, moved.lab)
    (waits,) = lab["plan"]["waiting"]["first"]
    assert waits["label"] == (
        f"{moved.hrid}: its receipts name what only {CORE} can read, so {CORE}'s bundle brings it"
    )
    assert any(
        row["member"] == "requests" and row["completes"]
        for row in lab["plan"]["completes"]["first"]
    )
    # The core's import kept it whole: the lab's arriving wrote it, and its own withheld copy
    # found it here.
    assert state_of(moved.request) == moved.state
    for made_import in (first, lab):
        shown = Api(world.browser("admin")).get(f"/imports/{made_import['id']}").json()
        rows = [r for r in shown["plan"]["waiting"]["first"] if r["member"] == "requests"]
        assert [r["state"] for r in rows] == ["completed"]
    # The core's bundle again adds nothing.
    again = imported(api, core, moved.core)
    assert again["plan"]["sections"]["requests"]["here"] == 1
