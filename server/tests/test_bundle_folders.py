"""A project's folders move in its bundle (ADR 0378), with the records placed in them: into a
project that has a folder of the same path already, they merge into it."""

import contextlib
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.db import transaction
from org_world import World
from test_bundle_history import plasmid
from test_bundle_imports import SOURCE, applied, bundle_of, made_at, upload, world
from test_bundle_notebooks import CELLS, batch

from iki_server.bundles import export
from iki_server.bundles.models import BundleImport
from iki_server.entities import folders
from iki_server.entities.models import Entity, Folder
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db
__all__ = ["world"]


class _UndoError(Exception):
    pass


def filed(world: World) -> list[Any]:
    """At the source: the prep filed under Cloning / pKD46, the cells under Cell culture /
    HEK293."""
    editor, project = world.users["editor"], world.project
    prep, cells = plasmid(world), batch(world, CELLS)
    cloning = folders.create(editor, project, "Cloning", None, 0)
    culture = folders.create(editor, project, "Cell culture", None, 1)
    pkd46 = folders.create(editor, project, "pKD46", cloning.pk, 0)
    hek293 = folders.create(editor, project, "HEK293", culture.pk, 0)
    folders.change_placements(editor, project, [prep.pk], None, pkd46.pk)
    folders.change_placements(editor, project, [cells.pk], None, hek293.pk)
    return [prep, cells]


def tree(world: World) -> dict[str, tuple[int, list[str]]]:
    """Each folder of the project by its path, with its position and the titles of the
    records in it, as its readers see them."""
    found = Folder.objects.filter(project=world.project)
    paths = folders.paths(f.pk for f in found)
    out = {}
    for f in found:
        records = folders.records(world.users["editor"], world.project, f)
        names = sorted(str(r.hrid) for r in records)
        out[" / ".join(c["name"] for c in paths[f.pk])] = (f.position, names)
    return out


def test_a_whole_projects_folders_arrive_with_their_records(world: World, tmp_path: Path) -> None:
    path = tmp_path / "project.tar.gz"
    # Made at Lab A, then undone, as if made there.
    with contextlib.suppress(_UndoError), transaction.atomic(), made_at(SOURCE):
        filed(world)
        ids = set(Folder.objects.filter(project=world.project).values_list("pk", flat=True))
        export.write(
            world.project,
            None,
            path,
            by=world.users["admin"],
            reason="Moving the recombineering work to the institute's Iki",
            selection="The whole project",
        )
        raise _UndoError
    bundle = reading.read(path, {}, limit=1024**3)
    lines = list(bundle.lines("folders.ndjson"))
    assert bundle.manifest["counts"]["folders"] == 4
    # Each folder after its parent.
    assert [line["name"] for line in lines] == ["Cloning", "Cell culture", "pKD46", "HEK293"]
    # What was done to them is in the project's audit events, which go with it.
    events = [e for e in bundle.lines("audit.ndjson") if e["action"].startswith("folder.")]
    assert [e["action"] for e in events].count("folder.created") == 4
    assert [e["action"] for e in events].count("folder.entity_added") == 2

    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["sections"]["folders"] == {"folders": 4, "same": 0, "create": 4}
    assert made["plan"]["sections"]["folder-placements"] == {"placements": 2}
    assert applied(api, made)["state"] == "applied"
    prep = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    cells = Entity.objects.get(type="acme/protein.Batch", owner_project=world.project)
    assert tree(world) == {
        "Cloning": (0, []),
        "Cell culture": (1, []),
        "Cloning / pKD46": (0, [prep.hrid]),
        "Cell culture / HEK293": (0, [cells.hrid]),
    }
    # They keep their IDs, which are free here.
    assert set(Folder.objects.values_list("pk", flat=True)) == ids


def test_records_picked_bring_the_folders_that_hold_them(world: World, tmp_path: Path) -> None:
    def the_prep() -> list[Any]:
        return filed(world)[:1]

    bundle = reading.read(bundle_of(world, tmp_path, the_prep, source=SOURCE), {}, limit=1024**3)
    lines = list(bundle.lines("folders.ndjson"))
    assert [line["name"] for line in lines] == ["Cloning", "pKD46"]
    (placed,) = bundle.lines("folder-placements.ndjson")
    assert (placed["folder"], placed["ordinal"]) == (lines[1]["id"], 1)
    created = {
        e["target"]["label"]
        for e in bundle.lines("audit.ndjson")
        if e["action"] == "folder.created"
    }
    assert created == {"Cloning", "pKD46"}


def test_a_folder_whose_path_is_here_is_merged_into(world: World, tmp_path: Path) -> None:
    path = bundle_of(world, tmp_path, lambda: filed(world), source=SOURCE)
    # Here, the project files its own cloning work already.
    editor = world.users["editor"]
    cloning = folders.create(editor, world.project, "Cloning", None, 0)
    gibson = folders.create(editor, world.project, "Gibson assembly", cloning.pk, 0)
    ours = batch(world, "pUC19 Gibson assembly, colony 4")
    folders.change_placements(editor, world.project, [ours.pk], None, gibson.pk)

    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["sections"]["folders"] == {"folders": 4, "same": 1, "create": 3}
    assert made["plan"]["sections"]["folder-placements"] == {"placements": 2}
    plan = BundleImport.objects.get(pk=made["id"]).plan
    decided = {d["label"]: d for d in plan["members"]["folders"].values()}
    assert (decided["Cloning"]["action"], decided["Cloning"]["folder"]) == ("same", str(cloning.pk))
    assert applied(api, made)["state"] == "applied"
    prep = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    cells = Entity.objects.exclude(pk=ours.pk).get(
        type="acme/protein.Batch", owner_project=world.project
    )
    # One Cloning; what the bundle brings comes after what's here, in the bundle's order.
    assert tree(world) == {
        "Cloning": (0, []),
        "Cell culture": (1, []),
        "Cloning / Gibson assembly": (0, [ours.hrid]),
        "Cloning / pKD46": (1, [prep.hrid]),
        "Cell culture / HEK293": (0, [cells.hrid]),
    }
