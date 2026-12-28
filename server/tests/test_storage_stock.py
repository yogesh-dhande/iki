"""What Storage says is in each thing it keeps (ADR 0180, ADR 0139): each tube's contents, by
its type's amount ``material``, and how much is left after every draw, in its unit as people
write it. A tube or a lot the reader can't read shows nothing of itself, and a box of many
tubes is read in as many queries as a box of one."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from api_client import Api
from django.db import connection
from django.test.utils import CaptureQueriesContext
from org_world import World, build_world
from test_storage import TUBE, box, made, moved, tube

from iki_server.entities import registry
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_spec.model import EntityType

pytestmark = pytest.mark.django_db

LOT, SAMPLE = "acme/protein.Lot", "acme/protein.Sample"


@pytest.fixture
def world() -> World:
    return build_world()


@pytest.fixture
def stocked(redeclare: Callable[[str, EntityType], None]) -> None:
    """A tube whose amount is of its lot, as the inventory plugin's is of its contents: kept
    in mL and shown in μL."""
    declared = registry.types()[TUBE]
    assert declared.amount is not None
    redeclare(
        TUBE,
        replace(
            declared,
            amount=replace(declared.amount, unit="mL", display_unit="uL", material="lot"),
        ),
    )


def contents(api: Api, container: Any) -> dict[str, Any]:
    answer = api.get(f"/storage/containers/{container['id']}")
    assert answer.status_code == 200, answer.content
    return {o["position"]: o for o in answer.json()["contents"]}


def lot(api: Api, project: Any, label: str) -> Any:
    return made(api, project, LOT, {"label": label})


def test_a_box_says_what_each_tube_holds_and_how_much_is_left(world: World, stocked: None) -> None:
    api = Api(world.browser("editor"))
    adh1 = lot(api, world.project, "ADH1-P3")
    cryo = box(api, world.project, "Protein stocks")
    full = tube(api, world.project, "ADH1-1", lot=adh1["id"], amount={"value": "0.5", "unit": "mL"})
    empty = tube(api, world.project, "ADH1-2", lot=adh1["id"])
    bare = tube(api, world.project, "SPARE-1")
    moved(api, (full, cryo, "A1"), (empty, cryo, "A2"), (bare, cryo, "A3"))

    seen = contents(api, cryo)
    material = seen["A1"]["material"]
    assert {k: material[k] for k in ("id", "hrid", "title", "type")} == {
        "id": adh1["id"],
        "hrid": adh1["hrid"],
        "title": adh1["title"],
        "type": LOT,
    }
    assert {k: seen["A1"]["amount"][k] for k in ("value", "unit", "unit_symbol", "display")} == {
        "value": "0.5",
        "unit": "mL",
        "unit_symbol": "mL",
        "display": "500 μL",
    }
    assert seen["A1"]["amount"]["held_by"] is None
    # Of the lot, with none recorded yet; and a tube that names no lot holds nothing named.
    assert (seen["A2"]["material"]["hrid"], seen["A2"]["amount"]) == (adh1["hrid"], None)
    assert (seen["A3"]["material"], seen["A3"]["amount"]) == (None, None)

    # A draw leaves less in it, and the box says so.
    drawn = api.post(
        f"/entities/{full['id']}/amount/draw",
        {"amount": {"value": 100, "unit": "uL"}, "reason": "ADH assay", "confirm": "ADH1-1"},
    )
    assert drawn.status_code == 200, drawn.content
    assert drawn.json()["amount"]["display"] == "400 μL"
    assert drawn.json()["movement"]["given"] == {"value": "100", "unit": "uL", "unit_symbol": "μL"}
    assert contents(api, cryo)["A1"]["amount"]["value"] == "0.4"

    # A scan finds it with the same, and so does what's checked out.
    (match,) = api.get("/storage/scan", code="ADH1-1").json()["matches"]
    assert (match["material"]["hrid"], match["amount"]["display"]) == (adh1["hrid"], "400 μL")
    out = api.post("/storage/check-out", {"entities": [full["id"]], "reason": "To the bench"})
    assert out.status_code == 200, out.content
    (held,) = api.every("/storage/checked-out")
    assert (held["material"]["hrid"], held["amount"]["value"]) == (adh1["hrid"], "0.4")


def test_an_amount_says_its_unit_as_people_write_it(world: World) -> None:
    api = Api(world.browser("editor"))
    sample = made(api, world.project, SAMPLE, {"label": "S-12"}, amount={"value": 50, "unit": "uL"})
    amount = api.get(f"/entities/{sample['id']}/amount").json()
    assert (amount["unit"], amount["unit_symbol"]) == ("uL", "μL")
    assert api.get(f"/entities/{sample['id']}").json()["amount"]["unit_symbol"] == "μL"
    (recorded,) = api.get(f"/entities/{sample['id']}/amount/movements").json()["items"]
    assert (recorded["unit"], recorded["unit_symbol"]) == ("uL", "μL")


def test_a_reader_learns_nothing_of_a_tube_or_lot_they_cant_read(
    world: World, stocked: None
) -> None:
    """A partner's project keeps a lot and a tube: the lot fills a tube of ours, and their
    tube, shared with us while it was put in our box, was taken back out of our project:
    concealed. Our viewer, who can't read their project, sees the lot only as a record they
    can't read, and their tube only as a position taken."""
    admin = Api(world.browser("admin"))
    partner = Project.objects.create(team=world.team, name="Partner CRO")
    ProjectMembership.objects.create(
        project=partner, user=world.users["admin"], role=ProjectRole.ADMIN
    )
    theirs = lot(admin, partner, "CRO-LOT-7")
    cryo = box(admin, world.project, "Shared stocks")
    ours = tube(admin, world.project, "OURS-1", lot=theirs["id"], amount={"value": 1, "unit": "mL"})
    their_tube = tube(admin, partner, "CRO-1", lot=theirs["id"], amount={"value": 2, "unit": "mL"})
    link = f"/entities/{their_tube['id']}/projects/{world.project.pk}"
    assert admin.put(link).status_code == 201
    moved(admin, (ours, cryo, "A1"), (their_tube, cryo, "A2"))
    assert admin.delete(link).status_code == 204

    viewer = Api(world.browser("viewer"))
    answer = viewer.get(f"/storage/containers/{cryo['id']}")
    assert answer.status_code == 200, answer.content
    seen = {o["position"]: o for o in answer.json()["contents"]}
    assert seen["A1"]["material"] == "unreadable"
    assert seen["A1"]["amount"]["value"] == "1"
    assert {k: seen["A2"][k] for k in ("id", "ref", "material", "amount")} == {
        "id": None,
        "ref": None,
        "material": None,
        "amount": None,
    }
    text = answer.content.decode()
    for secret in (theirs["id"], theirs["hrid"], "CRO-LOT-7", their_tube["id"], "CRO-1"):
        assert secret not in text
    # The admin, who reads both, sees both.
    full = contents(admin, cryo)
    assert full["A1"]["material"]["hrid"] == theirs["hrid"]
    assert full["A2"]["amount"]["value"] == "2"


def test_a_box_of_many_tubes_is_read_in_as_many_queries_as_one(world: World, stocked: None) -> None:
    api = Api(world.browser("editor"))
    lots = [lot(api, world.project, f"LOT-{i}") for i in range(3)]

    def filled(name: str, n: int) -> Any:
        cryo = box(api, world.project, name)
        tubes = [
            tube(
                api,
                world.project,
                f"{name}-{i}",
                lot=lots[i % 3]["id"],
                amount={"value": i + 1, "unit": "mL"},
            )
            for i in range(n)
        ]
        moved(api, *((t, cryo, f"A{i + 1}") for i, t in enumerate(tubes)))
        return cryo

    one, many = filled("ONE", 1), filled("MANY", 9)
    contents(api, one)  # Warm what a first read caches, such as the reader's permissions.
    with CaptureQueriesContext(connection) as single:
        contents(api, one)
    with CaptureQueriesContext(connection) as nine:
        seen = contents(api, many)
    assert {o["amount"]["value"] for o in seen.values()} == {str(i) for i in range(1, 10)}
    assert len(nine) == len(single), [q["sql"] for q in nine.captured_queries]
