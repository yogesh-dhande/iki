"""Rows that join two projects wait for the other one, and complete themselves when it
arrives (ADR 0378): whichever project is imported first, and whatever import brings the
other end.

Three labs move to the institute's deployment, each project in its own whole-project bundle:

- the IL-6 ELISA bench draws capture antibody from the reagent inventory for a coating step;
- the bioanalytical core's arrival trigger fired for a ranked request the PK lab sent it;
- the PK lab's plasma tubes sit in the core's freezer box.

And a new project that has only its setup so far moves too.
"""

import contextlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from org_world import World
from test_bundle_amounts import technician
from test_bundle_imports import _UndoError, applied, same_people, upload, world
from test_bundle_notebook_work import drew, elisa_entry, stock, work_of
from test_bundle_notebooks import lab
from test_bundle_storage import box_12, ledger, put

from iki_server.accounts.models import User
from iki_server.amounts.models import Movement
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export, members, moves
from iki_server.bundles.models import BundleImport, WaitingRow
from iki_server.entities import requests, services
from iki_server.entities.models import Entity, NotebookStepWork, ProjectLink, Request
from iki_server.graph.models import Edge
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.runs.models import FiringState, ProjectTrigger, TriggerFiring
from iki_server.searches.models import SavedSearch
from iki_server.storage import services as storage
from iki_server.storage.models import Place
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _same_people(world: World) -> None:
    same_people(world)


__all__ = ["lab", "world"]

WHY = "Moving to the institute's Iki"
RANKED = "acme/protein.RankedAssayRequest"
ON_ARRIVAL = "acme/protein.rank_received_requests"
TUBE = "acme/protein.Tube"
CORE = "Bioanalytical Core"


def whole(project: Project, out: Path, by: Any) -> Path:
    export.write(project, None, out, by=by, reason=WHY, selection="The whole project")
    return out


def imported(api: Api, project: Project, path: Path) -> dict[str, Any]:
    """Plans and applies the bundle: what its plan said."""
    planned = upload(api, project, path)
    assert planned["plan"]["applicable"], planned["plan"]["problems"]
    done = applied(api, planned, reason=WHY)
    assert done["state"] == "applied", done
    return planned


def moved_here(world: World, name: str) -> Project:
    """A project of the same name here, for another project's bundle, its Admin the Org
    Admin who imports."""
    project = Project.objects.create(team=world.team, name=name)
    ProjectMembership.objects.create(
        project=project, user=world.users["admin"], role=ProjectRole.ADMIN
    )
    return project


def page(api: Api, planned: dict[str, Any]) -> dict[str, Any]:
    """An import's page, as it is now."""
    return dict(api.get(f"/imports/{planned['id']}").json())


def imported_event() -> dict[str, Any]:
    event = AuditEvent.objects.filter(action="bundle.imported").order_by("-id").first()
    assert event is not None
    return dict(event.data)


# --- A draw from another project's stock -------------------------------------------------------


@dataclass
class Bench:
    elisa: Path
    inventory: Path
    entry: Any
    antibody: Any
    work: list[dict[str, Any]]


#: What a test checks of two projects while they're still where they were made.
Check = Callable[[Project, Project], None]


def coating_draw(world: World, tmp_path: Path, check: Check | None = None) -> Bench:
    """The ELISA entry is the lab's (the world's project); the capture antibody is the reagent
    inventory's. The scientist draws 24 µL of it for the coating step. Both projects are
    exported whole and everything is undone, as if it was all at Lab A."""
    out: dict[str, Any] = {}
    with contextlib.suppress(_UndoError), transaction.atomic():
        inventory = Project.objects.create(team=world.team, name="Reagent Inventory")
        inventory.memberships.create(user=world.users["editor"], role=ProjectRole.EDITOR)
        inventory.memberships.create(user=world.users["admin"], role=ProjectRole.ADMIN)
        made, coat, _ = elisa_entry(world)
        entry = Entity.objects.get(pk=made["id"])
        antibody = stock(world, "Anti-human IL-6 capture antibody, lot 4471", inventory)
        drew(world, entry, coat, antibody, 24)
        out.update(entry=entry.pk, antibody=antibody.pk, work=work_of(entry.pk))
        if check is not None:
            check(world.project, inventory)
        out["elisa"] = whole(world.project, tmp_path / "elisa.tar.gz", world.users["admin"])
        out["inventory"] = whole(inventory, tmp_path / "inventory.tar.gz", world.users["admin"])
        raise _UndoError
    return Bench(out["elisa"], out["inventory"], out["entry"], out["antibody"], out["work"])


@pytest.mark.usefixtures("lab")
@pytest.mark.parametrize(
    "inventory_first", [True, False], ids=["inventory first", "notebook first"]
)
def test_a_draw_from_another_projects_stock_completes_in_either_order(
    world: World, tmp_path: Path, inventory_first: bool
) -> None:
    bench = coating_draw(world, tmp_path)
    # Only the antibody's ledger names the entry: it's listed, and doesn't hold the
    # inventory's bundle up.
    outside = list(reading.read(bench.inventory, {}, limit=1024**3).lines("outside.ndjson"))
    assert [(o["id"], o["why"]) for o in outside] == [(str(bench.entry), "ledger")]
    api = Api(world.browser("admin"))
    inventory = moved_here(world, "Reagent Inventory")
    order = [(inventory, bench.inventory), (world.project, bench.elisa)]
    if not inventory_first:
        order.reverse()

    first = imported(api, *order[0])
    left = sorted(w["member"] for w in first["plan"]["waiting"]["first"])
    if inventory_first:
        # The draw's movement arrives in the antibody's ledger, in order, without what it was
        # used in; the step's record of it waits for the entry.
        assert left == ["amounts", "steps"]
        (draw,) = Movement.objects.filter(entity_id=bench.antibody, change=Decimal(-24))
        assert draw.used_in_id is None
    else:
        # The step's record of the draw waits for the antibody's ledger.
        assert left == ["steps"]
    assert not NotebookStepWork.objects.exists()

    second = imported(api, *order[1])
    assert second["plan"]["waiting"]["count"] == 0
    assert second["plan"]["completes"]["count"] == first["plan"]["waiting"]["count"]
    # Written once, as it was: the draw is the entry's again, and the step names it.
    (draw,) = Movement.objects.filter(entity_id=bench.antibody, change=Decimal(-24))
    assert draw.used_in_id == bench.entry
    # The entry uses the antibody, as if the link had been there from the start.
    assert Edge.objects.filter(node_id=bench.entry, on_id=bench.antibody, kind="used").exists()
    assert work_of(bench.entry) == bench.work
    assert NotebookStepWork.objects.get().movement_id == draw.pk
    assert not WaitingRow.objects.filter(state="waiting").exists()
    assert imported_event()["waiting"] == {
        "completed": first["plan"]["waiting"]["count"],
        "left": 0,
        "conflicts": 0,
    }
    # The first import's page says what it left waiting has since been added.
    shown = page(api, first)["plan"]["waiting"]
    assert shown["completed"] == shown["count"] == first["plan"]["waiting"]["count"]
    assert {row["state"] for row in shown["first"]} == {"completed"}


def test_filling_in_a_movement_is_all_the_app_may_change_of_it(world: World) -> None:
    """The app's database role can't change a movement; an import fills in a link it wrote
    empty, once, and nothing else, through the one function it may run."""
    from io import StringIO

    from django.core.management import call_command

    role = f"iki_test_app_{uuid.uuid4().hex[:8]}"
    stock_tube = services.create(
        world.users["editor"],
        "acme/protein.Sample",
        world.project,
        {"label": "Anti-human IL-6 capture antibody, lot 4471"},
        amount={"value": 500, "unit": "uL"},
        amount_reason="Received from the vendor",
    ).entity
    plate = services.create(
        world.users["editor"], "acme/protein.Sample", world.project, {"label": "IL-6 plate 7"}
    ).entity
    (movement,) = Movement.objects.filter(entity_id=stock_tube.pk)
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {role} NOLOGIN")
    call_command("grant_app_privileges", "--operator", "Ada", "--role", role, stdout=StringIO())

    def as_app(statement: str, *params: Any) -> Any:
        # In the test's transaction, a savepoint released keeps SET LOCAL: reset it.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL ROLE {role}")
            cursor.execute(statement, params)
            row = cursor.fetchone() if cursor.description else None
            cursor.execute("RESET ROLE")
            return row

    with pytest.raises(DatabaseError, match="permission denied"):
        as_app("UPDATE iki_amount_movement SET reason = 'x' WHERE id = %s", movement.pk)
    with pytest.raises(DatabaseError, match="not a movement's link"):
        as_app(
            "SELECT iki_amount_movement_link_arrived(%s, %s, %s)", movement.pk, "reason", plate.pk
        )
    fill = "SELECT iki_amount_movement_link_arrived(%s, 'source', %s)"
    assert as_app(fill, movement.pk, uuid.uuid4()) == (False,)  # not here: nothing filled
    assert as_app(fill, movement.pk, plate.pk) == (True,)
    assert as_app(fill, movement.pk, stock_tube.pk) == (False,)  # filled once, never changed
    movement.refresh_from_db()
    assert movement.source_id == plate.pk
    # Nor does any other role, its owner included: its trigger lets nothing else change.
    for change in ({"reason": "Received from the vendor, 2 vials"}, {"source": stock_tube}):
        with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
            Movement.objects.filter(pk=movement.pk).update(**change)


# --- A trigger's firing about another project's request ---------------------------------------


@dataclass
class Sent:
    lab: Path
    core: Path
    request: Any
    firing: dict[str, Any]


def ranked_request_sent(world: World, tmp_path: Path, check: Check | None = None) -> Sent:
    """The PK lab sends the core a ranked request for one plasma tube. The core's arrival
    trigger fired for it and skipped, the ranker having no rank for the lab yet, and the
    core's Admin turned it off to rank by hand. Both projects are exported whole."""
    out: dict[str, Any] = {}
    lab, admin, scientist = world.project, world.users["admin"], world.users["editor"]
    with contextlib.suppress(_UndoError), transaction.atomic():
        core = Project.objects.create(team=world.team, name=CORE)
        ProjectMembership.objects.create(project=core, user=admin, role=ProjectRole.ADMIN)
        requests.set_intake(core, types=[RANKED], from_registry=False, sources=[lab], by=admin)
        tube = services.create(scientist, TUBE, lab, {"barcode": "PK7-D7-M01-PL"}).entity
        made = services.create(
            scientist,
            RANKED,
            lab,
            {
                "title": "Intact mass of mAb-7 in day-7 mouse plasma",
                "tubes": [str(tube.pk)],
                "assays": ["intact_mass"],
                "instructions": "Mouse 1, 50 µL, kept at -80 °C until thawed.",
                "turnaround": "express",
            },
        )
        asked = Entity.objects.get(pk=made.entity.pk)
        requests.submit(scientist, asked, core, expected_revision=1, reason="PK day 7")
        now = timezone.now()
        trigger = ProjectTrigger.objects.create(
            project=core,
            trigger=ON_ARRIVAL,
            enabled=False,
            enabled_by=admin,
            enabled_at=now,
            disabled_by=admin,
            disabled_at=now,
            disabled_reason="Ranking by hand until Kinase Atlas has a client rank",
        )
        firing = TriggerFiring.objects.create(
            trigger=trigger,
            event="received",
            entity_id=asked.pk,
            revision=1,
            state=FiringState.SKIPPED,
            error={"code": "no_rank", "message": "Kinase Atlas has no client rank yet."},
            fired_at=now,
        )
        out["firing"] = {
            k: v
            for k, v in TriggerFiring.objects.filter(pk=firing.pk).values().get().items()
            if k != "trigger_id"
        }
        out["request"] = asked.pk
        if check is not None:
            check(lab, core)
        out["lab"] = whole(lab, tmp_path / "lab.tar.gz", admin)
        out["core"] = whole(core, tmp_path / "core.tar.gz", admin)
        raise _UndoError
    return Sent(out["lab"], out["core"], out["request"], out["firing"])


def test_a_firing_about_another_projects_request_completes_when_that_project_arrives(
    world: World, tmp_path: Path
) -> None:
    sent = ranked_request_sent(world, tmp_path)
    api = Api(world.browser("admin"))
    core = moved_here(world, CORE)
    first = imported(api, core, sent.core)
    rows = {(w["member"], w["label"]): w for w in first["plan"]["waiting"]["first"]}
    (firing,) = [w for (member, _), w in rows.items() if member == "trigger-firings"]
    assert firing["label"].startswith(f"{ON_ARRIVAL}'s firing of ")
    assert firing["project"]["name"] == "Kinase Atlas"
    assert not TriggerFiring.objects.exists()

    # The lab arrives later; the core's bundle isn't imported again.
    second = imported(api, world.project, sent.lab)
    completes = {row["member"] for row in second["plan"]["completes"]["first"]}
    assert "trigger-firings" in completes and "requests" in completes
    (here,) = TriggerFiring.objects.all()
    assert here.trigger.project == core
    assert {
        k: v
        for k, v in TriggerFiring.objects.filter(pk=here.pk).values().get().items()
        if k != "trigger_id"
    } == sent.firing
    # Settled as it was: nothing launched it again.
    assert here.state == FiringState.SKIPPED and here.run_id is None
    assert Request.objects.get(entity_id=sent.request).service == core
    waited = WaitingRow.objects.get(member="trigger-firings")
    assert (waited.state, waited.ended_by_id) == ("completed", uuid.UUID(second["id"]))
    assert imported_event()["waiting"]["completed"] >= 2


def joined(one: Project, other: Project) -> dict[str, Any]:
    """What a move of the two (ADR 0380) makes of the rows joining them: the other project
    each one's members join it to, and the groups they're applied in."""
    moving = {one.pk, other.pk}
    joins = {p: moves._joins(p, moving) for p in (one, other)}
    return {
        "joins": {p.pk: found for p, found in joins.items()},
        "order": moves.order_of({p.pk: found for p, found in joins.items()}, {}),
    }


@pytest.mark.usefixtures("lab")
def test_a_move_applies_a_draws_two_projects_together(world: World, tmp_path: Path) -> None:
    """The draw is both projects' row: in a move they're applied together, and it's written
    with both its ends, never left waiting."""
    seen: dict[str, Any] = {}

    def check(lab: Project, inventory: Project) -> None:
        seen.update(joined(lab, inventory), lab=lab.pk, inventory=inventory.pk)

    coating_draw(world, tmp_path, check)
    assert seen["joins"] == {seen["lab"]: {seen["inventory"]}, seen["inventory"]: {seen["lab"]}}
    assert [set(group) for group in seen["order"]] == [{seen["lab"], seen["inventory"]}]


def test_a_move_applies_a_lab_and_the_core_it_asks_together(world: World, tmp_path: Path) -> None:
    """The request and the core's intake join the lab and the core both ways; the core's
    trigger fired about the lab's request. One group, applied in one transaction."""
    seen: dict[str, Any] = {}

    def check(lab: Project, core: Project) -> None:
        seen.update(joined(lab, core), lab=lab.pk, core=core.pk)
        firings = next(m for m in members.registered() if m.name == "trigger-firings").joins
        assert firings is not None
        seen["firings"] = set(firings(core))

    ranked_request_sent(world, tmp_path, check)
    assert seen["joins"] == {seen["lab"]: {seen["core"]}, seen["core"]: {seen["lab"]}}
    assert seen["firings"] == {seen["lab"]}
    assert [set(group) for group in seen["order"]] == [{seen["lab"], seen["core"]}]


# --- Tubes in a core's freezer box --------------------------------------------------------------


def told(entity: Any) -> list[dict[str, Any]]:
    """A tube's storage ledger, with whoever did each by their email: a person's account here
    is the one the import mapped them to, and a placeholder's address is theirs at the
    source (ADR 0382)."""
    emails = {
        pk: (identity or {}).get("email") or email
        for pk, email, identity in User.objects.values_list("pk", "email", "imported_identity")
    }
    return [{**e, "user_id": emails.get(e["user_id"])} for e in ledger(entity)]


@dataclass
class Boxed:
    lab: Path
    core: Path
    tubes: list[Any]
    ledgers: dict[Any, list[dict[str, Any]]]
    places: dict[Any, dict[str, Any]]


def tubes_in_the_cores_box(world: World, tmp_path: Path) -> Boxed:
    """Three day-7 plasma tubes of the PK lab, kept in the core's Box 12, at A1 to A3. Both
    projects are exported whole."""
    out: dict[str, Any] = {}
    lab = world.project
    with contextlib.suppress(_UndoError), transaction.atomic():
        core = Project.objects.create(team=world.team, name=CORE)
        ProjectMembership.objects.create(
            project=core, user=world.users["admin"], role=ProjectRole.ADMIN
        )
        ines = technician(world, "ines.ortega@bioanalytics.example", "Ines Ortega", core)
        ProjectMembership.objects.create(project=lab, user=ines, role=ProjectRole.EDITOR)
        _, _, box = box_12(ines, core)
        tubes = []
        for n in (1, 2, 3):
            tube = Entity.objects.get(
                pk=services.create(
                    world.users["editor"], TUBE, lab, {"barcode": f"PK7-D7-M0{n}-PL"}
                ).entity.pk
            )
            ProjectLink.objects.create(entity=tube, project=core, linked_by=ines)
            storage.move(
                ines,
                [storage.Wanted(tube, box, f"A{n}")],
                reason="Received for intact mass, into the core's -80",
            )
            tubes.append(tube.pk)
        out["tubes"] = tubes
        out["ledgers"] = {t: told(t) for t in tubes}
        out["places"] = {
            p["entity_id"]: p for p in Place.objects.filter(entity_id__in=tubes).values()
        }
        out["lab"] = whole(lab, tmp_path / "lab.tar.gz", world.users["admin"])
        out["core"] = whole(core, tmp_path / "core.tar.gz", world.users["admin"])
        raise _UndoError
    return Boxed(out["lab"], out["core"], out["tubes"], out["ledgers"], out["places"])


def test_tubes_in_a_cores_box_are_put_back_when_the_core_arrives(
    world: World, tmp_path: Path
) -> None:
    boxed = tubes_in_the_cores_box(world, tmp_path)
    api = Api(world.browser("admin"))
    first = imported(api, world.project, boxed.lab)
    storage_waits = [w for w in first["plan"]["waiting"]["first"] if w["member"] == "storage"]
    assert len(storage_waits) == 3
    # The tubes are here, and where they're kept waits, whole: no event, no place.
    assert Entity.objects.filter(pk__in=boxed.tubes).count() == 3
    assert not any(ledger(t) for t in boxed.tubes)
    assert not Place.objects.filter(entity_id__in=boxed.tubes).exists()

    core = moved_here(world, CORE)
    second = imported(api, core, boxed.core)
    assert second["plan"]["completes"]["count"] >= 3
    for tube in boxed.tubes:
        assert told(tube) == boxed.ledgers[tube]
    assert {
        p["entity_id"]: p for p in Place.objects.filter(entity_id__in=boxed.tubes).values()
    } == {
        t: {**boxed.places[t], "custodian_id": Place.objects.get(entity_id=t).custodian_id}
        for t in boxed.tubes
    }
    rows = WaitingRow.objects.filter(member="storage")
    assert {r.state for r in rows} == {"completed"}
    assert {r.ended_by_id for r in rows} == {uuid.UUID(second["id"])}
    shown = page(api, first)["plan"]["waiting"]
    assert shown["completed"] == shown["count"]


def test_a_waiting_row_that_would_conflict_waits_on_saying_why(
    world: World, tmp_path: Path
) -> None:
    boxed = tubes_in_the_cores_box(world, tmp_path)
    api = Api(world.browser("admin"))
    first = imported(api, world.project, boxed.lab)
    # Here, before the core moves, a technician racks the first tube in the lab's own box:
    # its ledger here and the core's are two histories now.
    first_tube = Entity.objects.get(pk=boxed.tubes[0])
    _, _, ours = box_12(world.users["admin"], world.project)
    put(world.users["admin"], first_tube, ours, "C3", "Racked here while the core moved")
    here = ledger(first_tube.pk)

    core = moved_here(world, CORE)
    planned = upload(api, core, boxed.core)
    # It doesn't stop the core's import, and its plan says which waits on, and why.
    assert planned["plan"]["applicable"], planned["plan"]["problems"]
    completes = planned["plan"]["completes"]
    assert completes["conflicts"] == 1
    (stays,) = [row for row in completes["first"] if not row["completes"]]
    assert stays["label"] == f"Where {first_tube.hrid} is kept, and how it moved"
    assert stays["why"] == (
        f"{first_tube.hrid} has moved here since, and Iki won't merge two storage ledgers."
    )
    assert applied(api, planned, reason=WHY)["state"] == "applied"
    # The other two are back in the core's box; the first stays where it was put here.
    assert ledger(first_tube.pk) == here
    for tube in boxed.tubes[1:]:
        assert told(tube) == boxed.ledgers[tube]
    waits = WaitingRow.objects.get(member="storage", key=str(first_tube.pk))
    assert (waits.state, waits.why) == ("waiting", stays["why"])
    assert imported_event()["waiting"]["conflicts"] == 1
    shown = {row["label"]: row for row in page(api, first)["plan"]["waiting"]["first"]}
    assert shown[stays["label"]]["state"] == "waiting"
    assert shown[stays["label"]]["why"] == stays["why"]


# --- A project with only its setup -------------------------------------------------------------


def test_a_project_with_only_its_setup_moves_whole(world: World, tmp_path: Path) -> None:
    """A new screening project: no records yet, a saved search its scientist set up for the
    hits to come."""
    out = tmp_path / "screen.tar.gz"
    with contextlib.suppress(_UndoError), transaction.atomic():
        screen = Project.objects.create(team=world.team, name="GPCR fragment screen")
        ProjectMembership.objects.create(
            project=screen, user=world.users["admin"], role=ProjectRole.ADMIN
        )
        SavedSearch.objects.create(
            project=screen,
            name="Fragment hits above 30% inhibition",
            query={"type": "acme/protein.Protein", "q": "fragment hit"},
            created_by=world.users["admin"],
        )
        # Picking nothing is still nothing to export.
        with pytest.raises(export.ExportError, match="pick at least one entity"):
            export.write(
                screen,
                [],
                tmp_path / "none.tar.gz",
                by=world.users["admin"],
                reason=WHY,
                selection="Nothing",
            )
        whole(screen, out, world.users["admin"])
        raise _UndoError
    bundle = reading.read(out, {}, limit=1024**3)
    assert bundle.manifest["counts"]["entities"] == 0
    assert bundle.manifest["counts"]["searches"] == 1
    api = Api(world.browser("admin"))
    screen = moved_here(world, "GPCR fragment screen")
    planned = imported(api, screen, out)
    assert planned["plan"]["counts"]["entities"] == 0
    (search,) = SavedSearch.objects.filter(project=screen)
    assert search.name == "Fragment hits above 30% inhibition"
    assert BundleImport.objects.get(pk=planned["id"]).state == "applied"
