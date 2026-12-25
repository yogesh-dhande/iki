"""A container's counts move with it in its bundle (ADR 0378): what was recorded in each
position when the count started, what was scanned there and by whom, what was decided about
each finding, and every observation, as they were.

Box 12 of Freezer B, at -80 °C, holds three E. coli glycerol stocks. Marcus counts it: the
pUC19 stock is where it should be, the pET-28a stock is in B2 rather than A2, and the BL21
stock is in A3. He moves the pET-28a stock's record to where it was found, and completes
the count. The box moves to the institute's Iki with its count; a count here that went its
own way, or one open here while the bundle's is open too, is a problem the plan names.
"""

from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from org_world import World
from test_bundle_amounts import technician
from test_bundle_imports import applied, bundle_of, same_people, upload, world
from test_bundle_storage import box_12, glycerol_stock, put

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.bundles import reading
from iki_server.entities.models import Entity
from iki_server.storage import reconciliations as counting
from iki_server.storage.models import (
    ObservationEvent,
    Place,
    ReceiptStatus,
    Reconciliation,
    ReconciliationLine,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _same_people(world: World) -> None:
    same_people(world)


__all__ = ["world"]

PUC19, PET28, BL21 = "DH5a-pUC19-GLY-01", "DH5a-pET28a-GLY-02", "BL21-DE3-GLY-03"
NOTE = "Quarterly count of Freezer B, box 12"


def stocked_box(by: User, world: World) -> tuple[Entity, dict[str, Entity]]:
    """Box 12 with its three glycerol stocks at A1, A2 and A3."""
    _, _, box = box_12(by, world.project)
    stocks = {}
    for code, position in ((PUC19, "A1"), (PET28, "A2"), (BL21, "A3")):
        stocks[code] = glycerol_stock(by, world.project, code)
        put(by, stocks[code], box, position, "Frozen down from the overnight culture")
    return box, stocks


def counted(by: User, box: Entity) -> Reconciliation:
    """Marcus's count: the pET-28a stock is found in B2, and its record is moved there."""
    count = counting.start(by, box)
    counting.scan(
        by,
        count,
        [
            counting.Scan("A1", PUC19),
            counting.Scan("A2", None),
            counting.Scan("A3", BL21),
            counting.Scan("B2", PET28),
        ],
    )
    line = ReconciliationLine.objects.get(reconciliation=count, code=PET28)
    counting.resolve(
        by,
        count,
        line.pk,
        "moved",
        "Found one row down after the defrost",
        line_revision=line.line_revision,
    )
    count.refresh_from_db()
    return counting.complete(by, count, plan_revision=count.plan_revision, note=NOTE)


def as_stored(count: Any) -> dict[str, Any]:
    """The count, its lines and observations, as stored."""
    return {
        "count": Reconciliation.objects.filter(pk=count).values().get(),
        "lines": list(ReconciliationLine.objects.filter(reconciliation_id=count).values()),
        "observations": list(
            ObservationEvent.objects.filter(reconciliation_id=count).order_by("id").values()
        ),
    }


def test_a_box_arrives_with_its_count_and_who_did_what(world: World, tmp_path: Path) -> None:
    source: dict[str, Any] = {}

    def at_the_bench() -> list[Any]:
        priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
        marcus = technician(world, "marcus.webb@lab-a.example", "Marcus Webb")
        box, stocks = stocked_box(priya, world)
        count = counted(marcus, box)
        source.update(
            box=box.pk,
            count=count.pk,
            stocks={code: s.pk for code, s in stocks.items()},
            stored=as_stored(count.pk),
            marcus=str(marcus.pk),
        )
        # Only the box is picked: its count names the stocks, which go too.
        return [box]

    path = bundle_of(world, tmp_path, at_the_bench)
    bundle = reading.read(path, {}, limit=1024**3)
    assert bundle.manifest["counts"]["reconciliations"] == 1
    [line] = bundle.lines("reconciliations.ndjson")
    assert line["status"] == "completed" and line["note"] == NOTE
    assert {e["id"] for e in bundle.records("entities.ndjson")} >= {
        str(i) for i in source["stocks"].values()
    }
    observed = len(source["stored"]["observations"])
    # Four scans, the decision, and the completion.
    assert [o["kind"] for o in line["observations"]].count("scan") == 4
    assert line["observations"][-1]["kind"] == "status"

    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    assert made["plan"]["sections"]["reconciliations"] == {
        "counts": 1,
        "observations": observed,
        "here": 0,
        "conflicts": 0,
        "left": 0,
    }
    done = applied(api, made, reason="Freezer B's strain collection moves to the institute")
    assert done["state"] == "applied", done

    marcus = User.objects.get(imported_identity__email="marcus.webb@lab-a.example")
    assert marcus.is_placeholder
    here = as_stored(source["count"])
    there = source["stored"]
    # The count as it was, its people as they are here.
    assert here["count"] == {
        **there["count"],
        "started_by_id": marcus.pk,
        "completed_by_id": marcus.pk,
    }
    who = ("scanned_by_id", "resolved_by_id")
    assert sorted(here["lines"], key=lambda x: x["id"]) == sorted(
        ({**x, **{k: marcus.pk for k in who if x[k] is not None}} for x in there["lines"]),
        key=lambda x: x["id"],
    )
    # Every observation as recorded, by Marcus here, naming him as he is here.
    assert [o["id"] for o in here["observations"]] == [o["id"] for o in there["observations"]]
    assert {o["actor_id"] for o in here["observations"]} == {marcus.pk}
    for mine, theirs in zip(here["observations"], there["observations"], strict=True):
        assert {**mine, "actor_id": None, "before": None, "after": None} == {
            **theirs,
            "actor_id": None,
            "before": None,
            "after": None,
        }
        for side in ("before", "after"):
            if theirs[side] and theirs[side].get("scanned_by"):
                assert theirs[side]["scanned_by"] == source["marcus"]
                assert mine[side] == {**theirs[side], "scanned_by": str(marcus.pk)}
    decided = next(o for o in here["observations"] if o["kind"] == "resolution")
    assert decided["after"]["resolution"] == "moved"
    assert decided["after"]["resolved_by"] == str(marcus.pk)

    # The count reads here as it did there, and the stock is where it was found.
    shown = api.get(f"/reconciliations/{source['count']}").json()
    assert (shown["status"], shown["note"]) == ("completed", NOTE)
    history = api.every(f"/reconciliations/{source['count']}/observations")
    assert len(history) == observed
    moved = Place.objects.get(pk=source["stocks"][PET28])
    assert (moved.container_id, moved.row, moved.column) == (source["box"], 2, 2)
    event = AuditEvent.objects.get(action="bundle.imported")
    assert event.data["reconciliations"] == {
        "counts": 1,
        "observations": observed,
        "lines": len(there["lines"]),
    }
    # Nothing was counted, scanned or decided here.
    assert not AuditEvent.objects.filter(
        action__in=("storage.reconciled", "storage.observation_recorded")
    ).exists()

    # The same bundle again adds nothing: the count is here as it is.
    again = upload(api, world.project, path)
    assert again["plan"]["applicable"], again["plan"]["problems"]
    assert again["plan"]["sections"]["reconciliations"]["here"] == 1


def test_a_count_that_went_on_here_isnt_merged(world: World, tmp_path: Path) -> None:
    priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
    box, _ = stocked_box(priya, world)
    count = counting.start(priya, box)
    counting.scan(priya, count, [counting.Scan("A1", PUC19)])

    def scanned_on() -> list[Any]:
        counting.scan(priya, count, [counting.Scan("A3", BL21)])
        return [box]

    path = bundle_of(world, tmp_path, scanned_on)
    # Meanwhile, here, the count is cancelled: the box went to the -20 for the defrost.
    count.refresh_from_db()
    counting.cancel(
        priya,
        count,
        plan_revision=count.plan_revision,
        reason="Freezer B is being defrosted",
    )
    made = upload(Api(world.browser("admin")), world.project, path)
    assert not made["plan"]["applicable"]
    started = count.started_at.date().isoformat()
    assert (
        f"{box.hrid}'s count of {started} went on both here and where the bundle is from, and "
        f"Iki won't merge two counts: import it into a project that hasn't {box.hrid}, or "
        "export the bundle without it."
    ) in made["plan"]["problems"]
    assert Reconciliation.objects.get(pk=count.pk).status == ReceiptStatus.CANCELLED


def test_an_open_count_here_goes_on_with_what_was_scanned_there(
    world: World, tmp_path: Path
) -> None:
    priya = technician(world, "priya.raman@lab-a.example", "Priya Raman")
    box, _ = stocked_box(priya, world)
    count = counting.start(priya, box)
    counting.scan(priya, count, [counting.Scan("A1", PUC19)])
    scanned: list[str] = []

    def scanned_on() -> list[Any]:
        counting.scan(priya, count, [counting.Scan("A3", BL21)])
        scanned.extend(
            str(pk)
            for pk in ObservationEvent.objects.filter(reconciliation=count)
            .order_by("id")
            .values_list("pk", flat=True)
        )
        return [box]

    path = bundle_of(world, tmp_path, scanned_on)
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    assert made["plan"]["sections"]["reconciliations"]["observations"] == 1
    assert applied(api, made)["state"] == "applied"
    assert [
        str(pk)
        for pk in ObservationEvent.objects.filter(reconciliation=count)
        .order_by("id")
        .values_list("pk", flat=True)
    ] == scanned
    found = {
        x.code: (x.found_row, x.found_column)
        for x in ReconciliationLine.objects.filter(reconciliation=count)
    }
    assert found[PUC19] == (1, 1) and found[BL21] == (1, 3)
    # It's still open here, to finish.
    assert Reconciliation.objects.get(pk=count.pk).status == ReceiptStatus.OPEN
