"""A notebook entry moves with what its document names (ADR 0378): the records its mentions,
record blocks and working tables name are followed as references are, and an import names
them as they are where it arrives."""

import uuid
from pathlib import Path
from typing import Any, cast

import pytest
from api_client import Api
from org_world import World
from test_bundle_history import BASES, PREP, plasmid
from test_bundle_imports import SOURCE, applied, bundle_of, upload, world
from test_notebook_entries import (
    AUTHOR,
    QA,
    REVIEWER,
    choose,
)
from test_signatures import ready
from test_states import roles

from iki_server.bundles import reading
from iki_server.entities import notebook_references, notebooks, services
from iki_server.entities.models import Entity
from iki_server.org.models import Project, ProjectRole
from iki_server.signatures import proof

pytestmark = pytest.mark.django_db
__all__ = ["world"]

TITLE = "Day 3: transfection of HEK293 with pKD46"
CELLS = "HEK293 passage 12"
REAGENT = "Lipofectamine 3000, lot 2391877"


@pytest.fixture
def lab(world: World) -> World:
    """The world, where notebook entries are reviewed as an author signs them."""
    roles(world, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    ready(world)
    choose(world, "author_signed")
    return world


def batch(world: World, name: str, project: Project | None = None) -> Entity:
    made = services.create(
        world.users["editor"], "acme/protein.Batch", project or world.project, {"name": name}
    ).entity
    return cast("Entity", made)


def core(world: World, name: str) -> Project:
    """Another project of the lab's, whose editor is the entry's author too, and which the
    project's admin, who exports it, can read."""
    project = Project.objects.create(team=world.project.team, name=name)
    project.memberships.create(user=world.users["editor"], role=ProjectRole.EDITOR)
    project.memberships.create(user=world.users["admin"], role=ProjectRole.VIEWER)
    return project


def said(*parts: str | Entity) -> dict[str, Any]:
    """A text block: its text, with a mention of each record given."""
    spans = [
        {"text": part} if isinstance(part, str) else {"text": "@", "mention": str(part.pk)}
        for part in parts
    ]
    return {"kind": "prose", "prose": spans}


def table(*rows: tuple[Entity, float]) -> dict[str, Any]:
    """A working table of the cells seeded and the volume of each."""
    return {
        "kind": "working_table",
        "working_table": {
            "columns": [
                {"name": "cells", "label": "Cells"},
                {"name": "volume", "label": "Volume", "unit": "uL"},
            ],
            "rows": [
                {"id": str(uuid.uuid4()), "cells": {"cells": {"record_id": str(r.pk)}, "volume": v}}
                for r, v in rows
            ],
        },
    }


def entry(world: World, body: list[dict[str, Any]]) -> Entity:
    made = services.create(
        world.users["editor"], notebooks.ENTRY, world.project, {"title": TITLE, "body": body}
    ).entity
    return cast("Entity", made)


def references(world: World, entry_id: uuid.UUID) -> list[tuple[str, str]]:
    """What the entry's document names here, as its readers see it: each target's ID and
    title, in reading order."""
    found = Api(world.browser("editor")).every(f"/notebook-entries/{entry_id}/references")
    return [(item["record_id"], item["target"]["title"]) for item in found]


@pytest.mark.usefixtures("lab")
def test_an_entry_brings_the_records_its_document_names(world: World, tmp_path: Path) -> None:
    # Here, and where the bundle is from: the transfection reagent, in the reagents core.
    reagent = batch(world, REAGENT, core(world, "Reagents Core"))

    def made_there() -> list[Any]:
        prep, cells = plasmid(world), batch(world, CELLS)
        # Opti-MEM was named once, then taken out: only the entry's history names it.
        medium = batch(world, "Opti-MEM, lot 2412339", core(world, "Media Core"))
        made = entry(
            world,
            [
                said("Transfected ", cells, " with ", prep, " using ", medium, "."),
                table((cells, 2.0)),
            ],
        )
        services.update(
            world.users["editor"],
            made,
            {
                "body": [
                    said("Transfected ", cells, " with ", prep, " using ", reagent, "."),
                    table((cells, 2.0)),
                ]
            },
            expected_revision=1,
        )
        return [Entity.objects.get(pk=made.pk)]

    path = bundle_of(world, tmp_path, made_there, source=SOURCE)
    bundle = reading.read(path, {}, limit=1024**3)
    going = {line["hrid"]: line["type"] for line in bundle.lines("entities.ndjson")}
    assert sorted(going.values()) == ["acme/dna.Plasmid", "acme/protein.Batch", notebooks.ENTRY]
    outside = {line["id"]: line["why"] for line in bundle.lines("outside.ndjson")}
    assert outside[str(reagent.pk)] == "another-project"
    (medium,) = [i for i, why in outside.items() if why == "history"]

    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    # The reagent is here; the medium only an earlier revision named needn't be.
    assert made["plan"]["applicable"], made["plan"]["problems"]
    shown = {o["id"]: o["here"] for o in made["plan"]["outside"]["first"]}
    assert shown == {str(reagent.pk): True, medium: False}
    assert applied(api, made)["state"] == "applied"

    imported = Entity.objects.get(type=notebooks.ENTRY, owner_project=world.project)
    prep = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    cells = Entity.objects.get(type="acme/protein.Batch", owner_project=world.project)
    # A batch is titled by its HRID.
    assert references(world, imported.pk) == [
        (str(cells.pk), cells.hrid),
        (str(prep.pk), PREP),
        (str(reagent.pk), reagent.hrid),
        (str(cells.pk), cells.hrid),
    ]


@pytest.mark.usefixtures("lab")
def test_a_registry_entry_a_document_names_is_named_as_it_is_here(
    world: World, tmp_path: Path
) -> None:
    def made_there() -> list[Any]:
        prep = plasmid(world)
        assert prep.entry_id is not None
        pkd46 = Entity.objects.get(pk=prep.entry_id)
        return [entry(world, [said("Transfected HEK293 with ", pkd46, " (registry entry).")])]

    path = bundle_of(world, tmp_path, made_there, source=SOURCE)
    # Meanwhile, here, the plasmid core registered the same plasmid: the import's record of
    # it is a record of that entry, which has its own ID.
    services.create(
        world.users["editor"],
        "acme/dna.Plasmid",
        core(world, "Plasmid Core"),
        {"name": "pKD46", "bases": BASES},
    )
    here = Entity.objects.get(type="acme/dna.Plasmid", registry__isnull=False)
    (there,) = (
        line["id"]
        for line in reading.read(path, {}, limit=1024**3).lines("entries.ndjson")
        if line["type"] == "acme/dna.Plasmid"
    )
    assert there != str(here.pk)

    api = Api(world.browser("admin"))
    assert applied(api, upload(api, world.project, path))["state"] == "applied"
    imported = Entity.objects.get(type=notebooks.ENTRY, owner_project=world.project)
    assert [i for i, _ in references(world, imported.pk)] == [str(here.pk)]
    # Every revision of it names the entry as it is here, so no reader finds a dangling one.
    (old,) = (
        span["mention"]
        for block in notebook_references.body_at(imported, 1)
        for span in block["prose"]
        if span.get("mention")
    )
    assert old == str(here.pk)


def test_a_signature_reads_a_document_through_the_ids_an_import_gave_it() -> None:
    old, new = str(uuid.uuid4()), str(uuid.uuid4())
    pin = {"record_id": old, "record_revision": 2, "entry_revision": 1}
    signed = {
        "values": {
            "body": [
                {"kind": "prose", "prose": [{"text": "Seeded "}, {"text": "@", "mention": old}]},
                {"kind": "record", "record_id": old, "record_revision": 2},
                {
                    "kind": "working_table",
                    "working_table": {
                        "columns": [{"name": "cells", "label": "Cells"}],
                        "rows": [
                            {
                                "id": "r1",
                                "cells": {"cells": {"record_id": old}},
                                "pins": {"cells": pin},
                            }
                        ],
                    },
                },
                {"kind": "file", "file_records": [pin]},
            ]
        }
    }
    change = {"kind": "ids", "here": "Institute", "fields": {}, "cells": {}}
    read = proof.migrated(signed, [{**change, "documents": {"body": {old: new}}}])
    body = read["values"]["body"]
    assert body[0]["prose"][1]["mention"] == new
    assert body[1]["record_id"] == new
    (row,) = body[2]["working_table"]["rows"]
    assert row["cells"]["cells"]["record_id"] == new
    assert row["pins"]["cells"]["record_id"] == new
    assert body[3]["file_records"][0]["record_id"] == new
    assert "`body` naming people and registry entries" in proof.described(
        [{**change, "documents": {"body": {old: new}}}]
    )
