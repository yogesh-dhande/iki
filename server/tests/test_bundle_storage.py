"""Where a record is kept moves with it in its bundle (ADR 0378): its container's grid, its
place and who has it, and every move and handover of its ledger, as they were; and the
freezer, rack and box it's in come too.

A DH5-alpha + pUC19 glycerol stock in Box 12 of Freezer B's rack 3, a retain scanned at each
move: put at A1, moved to B4, checked out and handed from one technician to another. A
ledger that moved here since, a container nowhere to be found, or a position something
else holds here is a problem the plan names.
"""

from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from org_world import World
from test_bundle_amounts import antibody, before_ledgers, technician
from test_bundle_imports import applied, bundle_of, upload, world

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.bundles import export
from iki_server.entities import services
from iki_server.entities.models import Entity, ProjectLink
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.storage import services as storage
from iki_server.storage.models import Container, Event, Place
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db
__all__ = ["world"]

FREEZER, RACK, BOX = (f"acme/protein.{t}" for t in ("Freezer", "Rack", "Box"))
RETAIN = "acme/protein.RetainTube"
GLYCEROL = "DH5a-pUC19-GLY-01"


def made(by: User, type_name: str, values: dict[str, Any], project: Project) -> Entity:
    return Entity.objects.get(pk=services.create(by, type_name, project, values).entity.pk)


def box_12(by: User, project: Project) -> tuple[Entity, Entity, Entity]:
    """Freezer B, at -80 °C, its rack 3, and Box 12 of E. coli glycerol stocks in the rack."""
    freezer = made(
        by,
        FREEZER,
        {"name": "Freezer B", "asset_tag": "FRZ-B-80", "temperature_c": -80},
        project,
    )
    rack = made(by, RACK, {"name": "Freezer B, rack 3"}, project)
    box = made(
        by, BOX, {"name": "Box 12, E. coli glycerol stocks", "rows": 9, "columns": 9}, project
    )
    storage.move(
        by,
        [storage.Wanted(rack, freezer), storage.Wanted(box, rack, "A3")],
        reason="Racked in Freezer B",
    )
    return freezer, rack, box


def glycerol_stock(by: User, project: Project, barcode: str = GLYCEROL) -> Entity:
    """A DH5-alpha + pUC19 glycerol stock, kept as a retain: scanned at every move."""
    return made(by, RETAIN, {"barcode": barcode}, project)


def put(by: User, record: Entity, box: Entity, position: str, why: str) -> None:
    barcode = services.current_values_of([record])[record.pk]["barcode"]
    storage.move(
        by,
        [storage.Wanted(record, box, position)],
        reason=why,
        confirmations={record.pk: barcode},
    )


def ledger(entity: Any) -> list[dict[str, Any]]:
    return [dict(e) for e in Event.objects.filter(entity_id=entity).order_by("id").values()]


def kept(entities: list[Any]) -> dict[str, Any]:
    """Each one's grid and place, as stored."""
    return {
        "grids": {
            c["entity_id"]: c for c in Container.objects.filter(entity_id__in=entities).values()
        },
        "places": {
            p["entity_id"]: p for p in Place.objects.filter(entity_id__in=entities).values()
        },
    }


def test_a_record_arrives_where_it_was_with_whoever_has_it(world: World, tmp_path: Path) -> None:
    source: dict[str, Any] = {}

    def at_the_bench() -> list[Any]:
        priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
        marcus = technician(world, "marcus.webb@lab-a.example", "Marcus Webb")
        freezer, rack, box = box_12(priya, world.project)
        stock = glycerol_stock(priya, world.project)
        put(priya, stock, box, "A1", "Frozen down from the overnight culture")
        put(priya, stock, box, "B4", "Box 12 re-sorted by strain")
        storage.check_out(priya, [stock], to=priya, reason="Streaking onto LB-ampicillin")
        storage.hand_over(priya, stock, to=marcus, reason="Marcus picks colonies for minipreps")
        ids = [freezer.pk, rack.pk, box.pk, stock.pk]
        source.update(ids=ids, stock=stock.pk, ledger=ledger(stock.pk), kept=kept(ids))
        # Only the stock is picked: the box it's in, and what holds that, go too.
        return [stock]

    path = bundle_of(world, tmp_path, at_the_bench)
    bundle = reading.read(path, {}, limit=1024**3)
    assert {e["id"] for e in bundle.records("entities.ndjson")} == {str(i) for i in source["ids"]}
    assert bundle.manifest["counts"]["storage"] == 4
    api = Api(world.browser("admin"))
    made_import = upload(api, world.project, path)
    assert made_import["plan"]["applicable"], made_import["plan"]["problems"]
    assert made_import["plan"]["sections"]["storage"] == {
        "ledgers": 4,
        "events": 6,
        "grids": 3,
        "here": 0,
        "conflicts": 0,
        "left": 0,
    }
    done = applied(api, made_import, reason="Moving the strain collection to the institute")
    assert done["state"] == "applied", done

    people = {
        u.imported_identity["email"]: u
        for u in User.objects.filter(imported_identity__email__endswith="@lab-a.example")
    }
    priya, marcus = people["priya.raman@lab-a.example"], people["marcus.webb@lab-a.example"]
    assert priya.is_placeholder and marcus.is_placeholder
    # The grids and places as they were, the stock with Marcus, its custodian here too.
    here = kept(source["ids"])
    there = source["kept"]
    assert here["grids"] == there["grids"]
    stock_there = there["places"][source["stock"]]
    assert here["places"] == {
        **there["places"],
        source["stock"]: {**stock_there, "custodian_id": marcus.pk},
    }
    assert (stock_there["row"], stock_there["column"]) == (2, 4)  # B4
    # Every event as it was: its ID, its time, from and to, and who, scan and why.
    events = ledger(source["stock"])
    assert [e["kind"] for e in events] == ["placed", "moved", "checked_out", "handed_over"]
    who = ("user_id", "from_custodian_id", "custodian_id")
    assert [{**e, **dict.fromkeys(who)} for e in events] == [
        {**e, **dict.fromkeys(who)} for e in source["ledger"]
    ]
    assert {e["user_id"] for e in events} == {priya.pk}
    handover = events[-1]
    assert (handover["from_custodian_id"], handover["custodian_id"]) == (priya.pk, marcus.pk)
    assert [e["confirmed"] for e in events[:2]] == [GLYCEROL, GLYCEROL]
    location = api.get(f"/entities/{source['stock']}/location").json()
    assert location["position"] == "B4"
    event = AuditEvent.objects.get(action="bundle.imported")
    assert event.data["storage"] == {"ledgers": 4, "events": 6, "grids": 3, "places": 3}


def test_a_ledger_here_gets_the_moves_it_hasnt_yet(world: World, tmp_path: Path) -> None:
    priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
    _, _, box = box_12(priya, world.project)
    stock = glycerol_stock(priya, world.project)
    put(priya, stock, box, "A1", "Frozen down from the overnight culture")
    moved: list[str] = []

    def resorted() -> list[Any]:
        put(priya, stock, box, "B4", "Box 12 re-sorted by strain")
        moved.extend(e["id"] for e in ledger(stock.pk)[1:])
        return [stock]

    path = bundle_of(world, tmp_path, resorted)
    api = Api(world.browser("admin"))
    made_import = upload(api, world.project, path)
    assert made_import["plan"]["applicable"], made_import["plan"]["problems"]
    assert made_import["plan"]["sections"]["storage"]["events"] == 1
    assert applied(api, made_import)["state"] == "applied"
    assert [e["id"] for e in ledger(stock.pk)][1:] == moved
    place = Place.objects.get(pk=stock.pk)
    assert (place.container_id, place.row, place.column) == (box.pk, 2, 4)


def test_a_record_moved_both_here_and_there_isnt_merged(world: World, tmp_path: Path) -> None:
    priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
    _, _, box = box_12(priya, world.project)
    stock = glycerol_stock(priya, world.project)
    put(priya, stock, box, "A1", "Frozen down from the overnight culture")

    def resorted() -> list[Any]:
        put(priya, stock, box, "B4", "Box 12 re-sorted by strain")
        return [stock]

    path = bundle_of(world, tmp_path, resorted)
    put(priya, stock, box, "C7", "Moved next to the other pUC19 stocks")
    made_import = upload(Api(world.browser("admin")), world.project, path)
    assert not made_import["plan"]["applicable"]
    assert (
        f"{stock.hrid} has moved both here and where the bundle is from, and Iki won't merge "
        f"two storage ledgers: import it into a project that hasn't {stock.hrid}, or export "
        "the bundle without it."
    ) in made_import["plan"]["problems"]
    assert Place.objects.get(pk=stock.pk).row == 3


def test_a_ledger_naming_another_projects_box_waits_for_it_whole(
    world: World, tmp_path: Path
) -> None:
    named: dict[str, str] = {}

    def in_the_cores_box() -> list[Any]:
        core = Project.objects.create(team=world.team, name="Strain core")
        ProjectMembership.objects.create(
            project=core, user=world.users["admin"], role=ProjectRole.ADMIN
        )
        priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
        ProjectMembership.objects.create(project=core, user=priya, role=ProjectRole.EDITOR)
        _, _, theirs = box_12(priya, core)
        stock = glycerol_stock(priya, world.project)
        # Shared with the core, which keeps it in its box.
        ProjectLink.objects.create(entity=stock, project=core, linked_by=priya)
        put(priya, stock, theirs, "A1", "Kept in the strain core's box")
        named.update(stock=stock.hrid, box=theirs.hrid, id=str(stock.pk))
        return [stock]

    # Made at Lab A, whose strain core's boxes aren't here: the stock comes, and where it's
    # kept waits for the box, whole (ADR 0378).
    path = bundle_of(world, tmp_path, in_the_cores_box)
    api = Api(world.browser("admin"))
    made_import = upload(api, world.project, path)
    assert made_import["plan"]["applicable"], made_import["plan"]["problems"]
    (waits,) = made_import["plan"]["waiting"]["first"]
    assert (waits["member"], waits["label"], waits["entities"]) == (
        "storage",
        f"Where {named['stock']} is kept, and how it moved",
        [named["box"]],
    )
    assert applied(api, made_import)["state"] == "applied"
    assert Entity.objects.filter(pk=named["id"]).exists()
    assert not ledger(named["id"]) and not Place.objects.filter(entity_id=named["id"]).exists()


def test_a_position_something_else_holds_here_is_a_conflict(world: World, tmp_path: Path) -> None:
    priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
    _, _, box = box_12(priya, world.project)
    arrived: list[str] = []

    def frozen_there() -> list[Any]:
        stock = glycerol_stock(priya, world.project)
        put(priya, stock, box, "B4", "Frozen down at Lab A")
        arrived.append(stock.hrid)
        return [stock]

    path = bundle_of(world, tmp_path, frozen_there)
    # Meanwhile, here, another stock went into B4.
    here = glycerol_stock(priya, world.project, "DH5a-pET28-GLY-03")
    put(priya, here, box, "B4", "Frozen down here")
    made_import = upload(Api(world.browser("admin")), world.project, path)
    assert not made_import["plan"]["applicable"]
    assert (
        f"{arrived[0]} is at B4 in {box.hrid} where the bundle is from, and {here.hrid} is "
        f"there here: move {here.hrid} elsewhere, then plan the import again."
    ) in made_import["plan"]["problems"]
    assert made_import["plan"]["sections"]["storage"]["conflicts"] == 1


def test_a_bundle_made_before_ledgers_went_still_applies(world: World, tmp_path: Path) -> None:
    stocked: list[Any] = []

    def frozen_there() -> list[Any]:
        _, _, box = box_12(world.users["admin"], world.project)
        stock = glycerol_stock(world.users["admin"], world.project)
        put(world.users["admin"], stock, box, "A1", "Frozen down at Lab A")
        stocked.append(stock.pk)
        return [stock]

    with before_ledgers():
        path = bundle_of(world, tmp_path, frozen_there)
    assert "storage" not in reading.read(path, {}, limit=1024**3).manifest["counts"]
    api = Api(world.browser("admin"))
    made_import = upload(api, world.project, path)
    assert made_import["plan"]["applicable"], made_import["plan"]["problems"]
    assert made_import["plan"]["sections"]["storage"]["ledgers"] == 0
    assert applied(api, made_import)["state"] == "applied"
    # It arrives as a record nobody has put anywhere yet.
    assert Entity.objects.filter(pk=stocked[0]).exists()
    assert not Place.objects.filter(pk=stocked[0]).exists()


def test_a_whole_project_goes_with_its_ledgers(world: World, tmp_path: Path) -> None:
    priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
    _, _, box = box_12(priya, world.project)
    put(priya, glycerol_stock(priya, world.project), box, "A1", "Frozen down")
    antibody(world, priya)
    out = tmp_path / "project.tar.gz"
    export.write(
        world.project,
        None,
        out,
        by=world.users["admin"],
        reason="Moving to the institute's Iki",
        selection="The whole project",
    )
    bundle = reading.read(out, {}, limit=1024**3)
    assert bundle.manifest["counts"]["amounts"] == 1
    # Freezer B, its rack, Box 12 and the stock.
    assert bundle.manifest["counts"]["storage"] == 4
    listed = {m["path"] for m in bundle.manifest["members"]}
    assert {"amounts.ndjson", "storage.ndjson"} <= listed
