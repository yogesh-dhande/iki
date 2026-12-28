"""A row with any number of children writes each child as a line of its own (ADR 0397): a
trigger's settled firings, and the records placed in a folder. However many a schedule has
fired, or a folder holds, no line of the bundle grows with them, and they're read back,
planned and applied a batch at a time.

The reader's line limit is cut here, so the bundle reads only because each child is a line:
a thousand firings in one line would take about 450 KiB, over a limit of 32 KiB, and 300
records' IDs about 12 KiB, over one of 8 KiB.
"""

import contextlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from bundle_memory import TUBE, filed, fired
from django.db import transaction
from org_world import World
from test_bundle_imports import SOURCE, applied, made_at, same_people, upload, world

from iki_server.bundles import export
from iki_server.bundles.members import folders, triggers
from iki_server.entities import services
from iki_server.entities.models import Entity, FolderPlacement
from iki_server.runs.models import FiringState, ProjectTrigger, TriggerFiring
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db
__all__ = ["world"]

LIMIT = 32 * 1024
TIMES = 1_000
#: The tubes on the shelf, and the limit their placements' lines are read within.
TUBES = 300
TUBES_LIMIT = 8 * 1024


@pytest.fixture(autouse=True)
def _short_lines(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    same_people(world)
    monkeypatch.setattr(reading, "LINE_LIMIT", LIMIT)
    # Batches smaller than the children, so each is read across several.
    monkeypatch.setattr(triggers, "BATCH", 300)
    monkeypatch.setattr(folders, "BATCH", 300)


class _UndoError(Exception):
    pass


def at_lab_a(world: World, tmp_path: Path, make: Callable[[], dict[str, Any]]) -> tuple[Path, Any]:
    """The whole project's bundle, made at Lab A after ``make``, which is then undone, as if
    it was all done there; with what ``make`` gave."""
    path = tmp_path / "project.tar.gz"
    made: dict[str, Any] = {}
    with contextlib.suppress(_UndoError), transaction.atomic(), made_at(SOURCE):
        made.update(make())
        export.write(
            world.project,
            None,
            path,
            by=world.users["admin"],
            reason="Moving the lab's work to the institute's Iki",
            selection="The whole project",
        )
        raise _UndoError
    return path, made


def _longest(bundle: reading.Bundle, member: str) -> int:
    return max(len(raw) for raw, _ in bundle.texts(member))


def test_a_schedule_that_fired_a_thousand_times_moves_a_firing_a_line(
    world: World, tmp_path: Path
) -> None:
    def nightly() -> dict[str, Any]:
        trigger = fired(world, TIMES)
        settled = TriggerFiring.objects.filter(trigger=trigger).order_by("pk")
        return {
            "trigger": str(trigger.pk),
            "firings": [str(f) for f in settled.values_list("pk", flat=True)],
        }

    path, source = at_lab_a(world, tmp_path, nightly)
    bundle = reading.read(path, {}, limit=1024**3)
    assert bundle.manifest["counts"]["triggers"] == 1
    assert bundle.manifest["counts"]["trigger-firings"] == TIMES
    lines = list(bundle.lines("trigger-firings.ndjson"))
    assert [(f["trigger"], f["ordinal"]) for f in lines] == [
        (source["trigger"], n) for n in range(1, TIMES + 1)
    ]
    assert [f["id"] for f in lines] == source["firings"]
    assert _longest(bundle, "trigger-firings.ndjson") < 1024
    assert _longest(bundle, "triggers.ndjson") < 1024

    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    sections = made["plan"]["sections"]
    assert sections["triggers"]["add"] == 1
    assert sections["trigger-firings"] == {"firings": TIMES, "here": 0}
    assert applied(api, made)["state"] == "applied"
    trigger = ProjectTrigger.objects.get(project=world.project)
    arrived = TriggerFiring.objects.filter(trigger=trigger).order_by("pk")
    assert [str(f) for f in arrived.values_list("pk", flat=True)] == source["firings"]
    assert set(arrived.values_list("state", flat=True)) == {FiringState.SKIPPED}

    # Imported again, each firing is here already.
    again = upload(api, world.project, path)["plan"]["sections"]
    assert again["trigger-firings"] == {"firings": 0, "here": TIMES}


def test_a_folder_holding_hundreds_of_records_moves_a_record_a_line(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reading, "LINE_LIMIT", TUBES_LIMIT)
    monkeypatch.setattr(folders, "BATCH", 120)

    def shelf() -> dict[str, Any]:
        for n in range(1, TUBES + 1):
            services.create(world.users["admin"], TUBE, world.project, {"barcode": f"B214-{n}"})
        return {"folder": str(filed(world).pk)}

    path, source = at_lab_a(world, tmp_path, shelf)
    bundle = reading.read(path, {}, limit=1024**3)
    placed = list(bundle.lines("folder-placements.ndjson"))
    assert {p["folder"] for p in placed} == {source["folder"]}
    assert [p["ordinal"] for p in placed] == list(range(1, TUBES + 1))
    assert len({p["record"] for p in placed}) == TUBES
    assert _longest(bundle, "folder-placements.ndjson") < 256
    assert _longest(bundle, "folders.ndjson") < 1024

    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["sections"]["folder-placements"] == {"placements": TUBES}
    assert applied(api, made)["state"] == "applied"
    here = FolderPlacement.objects.filter(folder_id=source["folder"])
    assert {str(e) for e in here.values_list("membership__entity_id", flat=True)} == {
        p["record"] for p in placed
    }
    assert Entity.objects.filter(owner_project=world.project).count() == TUBES

    # Imported again, each record is in the folder already.
    again = upload(api, world.project, path)["plan"]["sections"]
    assert again["folder-placements"] == {"placements": 0}


def _read(
    monkeypatch: pytest.MonkeyPatch, parents: list[str], children: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The children :meth:`reading.Bundle.children` gives of a bundle with these lines."""
    lines = {"folders.ndjson": [{"id": p} for p in parents], "folder-placements.ndjson": children}
    monkeypatch.setattr(reading.Bundle, "lines", lambda _, member: iter(lines[member]))
    bundle = reading.Bundle(Path("bundle.tar.gz"), "", 0, {}, None)
    return list(bundle.children("folder-placements.ndjson", "folders.ndjson", "folder"))


def test_a_folders_records_are_together_in_its_order_and_numbered_without_a_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def at(folder: str, ordinal: int) -> dict[str, Any]:
        return {"folder": folder, "ordinal": ordinal}

    whole = [at("cloning", 1), at("cloning", 2), at("culture", 1)]
    assert _read(monkeypatch, ["cloning", "empty", "culture"], whole) == whole
    with pytest.raises(reading.BundleError, match="aren't numbered from 1 without a gap: 3"):
        _read(monkeypatch, ["cloning"], [at("cloning", 1), at("cloning", 3)])
    with pytest.raises(reading.BundleError, match="aren't numbered from 1 without a gap: 2"):
        _read(monkeypatch, ["cloning"], [at("cloning", 2)])
    with pytest.raises(reading.BundleError, match="lines of cloning aren't together"):
        _read(
            monkeypatch,
            ["cloning", "culture"],
            [at("cloning", 1), at("culture", 1), at("cloning", 2)],
        )
    # Each folder's, in the folders' order.
    with pytest.raises(reading.BundleError, match="lines of cloning aren't together"):
        _read(monkeypatch, ["cloning", "culture"], [at("culture", 1), at("cloning", 1)])
    with pytest.raises(reading.BundleError, match=r"which folders\.ndjson hasn't"):
        _read(monkeypatch, ["cloning"], [at("freezer", 1)])
