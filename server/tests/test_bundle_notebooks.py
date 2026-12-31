"""A notebook entry moves with what its document names (ADR 0378): the records its mentions,
record blocks and working tables name are followed as references are, and an import names
them as they are where it arrives."""

import uuid
from pathlib import Path
from typing import Any, cast

import pytest
from api_client import Api, seen
from notebook_order import assert_notebook_order
from org_world import World
from test_bundle_history import BASES, PREP, plasmid, two_bundles
from test_bundle_imports import (
    PUBLIC,
    SOURCE,
    applied,
    bundle_of,
    protein,
    ran,
    retried,
    upload,
    world,
)
from test_notebook_entries import (
    AUTHOR,
    QA,
    REVIEWER,
    checkpoint,
    choose,
    draft_path,
    make,
    prose,
    response,
    save,
)
from test_signatures import ready
from test_states import roles

from iki_server.bundles import members
from iki_server.entities import notebook_references, notebook_search, notebooks, services
from iki_server.entities.models import Entity, NotebookEdit, NotebookRunSnapshot
from iki_server.org.models import Project, ProjectRole
from iki_spec.bundles import proof, reading

pytestmark = pytest.mark.django_db
__all__ = ["world"]

TITLE = "Day 3: transfection of HEK293 with pKD46"
CELLS = "HEK293 passage 12"
REAGENT = "Lipofectamine 3000, lot 2391877"
RESULT = "GFP-positive cells at 48 h: 62% by flow cytometry."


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
    return [(item["entity_id"], item["target"]["title"]) for item in found]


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
    going = {line["hrid"]: line["type"] for line in bundle.records("entities.ndjson")}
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
        for line in reading.read(path, {}, limit=1024**3).records("entries.ndjson")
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


# --- The notebook ledgers ----------------------------------------------------------------------


def started(world: World) -> tuple[Entity, str, dict[str, Any]]:
    """At the source: the entry, made with its plan for the day (its first checkpoint), then
    its result saved and checkpointed when its author went idle. With its URL and draft."""
    author = Api(world.browser("editor"))
    made = make(world, title=TITLE, body=[prose("Seeded HEK293 at 2 x 10^5 cells per well.")])
    url = draft_path(made)
    draft = response(author.get(url + "/draft"))
    draft = response(save(author, url, draft, [*draft["body"], prose(RESULT)]))
    draft = checkpoint(author, url, draft, "idle")
    return Entity.objects.get(pk=made["id"]), url, draft


def ledger(world: World, url: str) -> list[dict[str, Any]]:
    return Api(world.browser("editor")).every(url + "/edits")


@pytest.mark.usefixtures("lab")
def test_an_entry_arrives_with_its_edits_and_the_run_snapshot_it_signed(
    world: World, tmp_path: Path
) -> None:
    there: dict[str, Any] = {}

    def made_there() -> list[Any]:
        weighed = protein(world, "MKADEBY", name="ABL1 weighed")
        run = ran(world, weighed, protein(world, "MKREADIN", name="ABL1 kinase domain"))
        entry, url, draft = started(world)
        author = Api(world.browser("editor"))
        # The plate reader's run, as evidence: pinned as it was when the author signed.
        body = [*draft["body"], {"kind": "entity", "entity_id": str(run.pk)}]
        draft = response(save(author, url, draft, body))
        signing = response(
            author.post(
                url + "/checkpoints",
                {"edit": draft["edit"], "kind": "sign", "reason": "Include the instrument result"},
                headers=seen(draft["revision"]),
            )
        )
        there.update(url=url, run=run.pk, edits=ledger(world, url))
        there["snapshot"] = signing["body"][-1]["run_snapshot"]
        return [Entity.objects.get(pk=entry.pk), weighed]

    path = bundle_of(world, tmp_path, made_there, source=SOURCE)
    bundle = reading.read(path, {}, limit=1024**3)
    assert [line["sha256"] for line in bundle.lines("snapshots.ndjson")] == [there["snapshot"]]
    # Its plan's checkpoint, an autosave, the idle checkpoint, an autosave, and its signing.
    assert [e["kind"] for e in reversed(there["edits"])] == [
        "checkpoint",
        "autosave",
        "idle",
        "autosave",
        "sign",
    ]
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    sections = made["plan"]["sections"]
    assert sections["edits"] == {
        "entries": 1,
        "add": 1,
        "here": 0,
        "left": 0,
        "diverged": 0,
        "edits": 5,
    }
    assert sections["snapshots"] == {"snapshots": 1, "add": 1, "here": 0, "conflicts": 0}
    assert applied(api, made)["state"] == "applied"

    # The same ledger, edit by edit: who, when, what changed, and the revisions it made.
    assert ledger(world, there["url"]) == there["edits"]
    assert NotebookEdit.objects.get(kind="sign").supplied_reason == "Include the instrument result"
    snapshot = NotebookRunSnapshot.objects.get(sha256=there["snapshot"])
    assert notebook_references.run_digest(snapshot.content) == there["snapshot"]
    # The entry's signed revision is pinned to it, as it was there.
    signed = response(Api(world.browser("editor")).get(there["url"] + "/draft"))
    assert signed["body"][-1]["entity_id"] == str(there["run"])
    assert signed["body"][-1]["run_snapshot"] == there["snapshot"]
    # Found by what its document says, as a checkpoint here would have it.
    found = Api(world.browser("editor")).every("/entities", type=notebooks.ENTRY, q="GFP-positive")
    assert [e["hrid"] for e in found] == [Entity.objects.get(type=notebooks.ENTRY).hrid]


@pytest.mark.usefixtures("lab")
def test_a_later_bundle_adds_the_edits_after_those_here(world: World, tmp_path: Path) -> None:
    def first() -> list[Any]:
        entry, url, draft = started(world)
        return [entry, url, draft]

    def then(made: list[Any]) -> None:
        _, url, draft = made
        author = Api(world.browser("editor"))
        body = [*draft["body"], prose("Moved plates to the 37 C incubator for 48 h.")]
        checkpoint(author, url, response(save(author, url, draft, body)))

    one, two = two_bundles(world, tmp_path, first, then)
    api = Api(world.browser("admin"))
    assert applied(api, upload(api, world.project, one))["state"] == "applied"
    entry = Entity.objects.get(type=notebooks.ENTRY)
    url = f"/notebook-entries/{entry.pk}"
    assert len(ledger(world, url)) == 3
    assert_notebook_order()
    made = upload(api, world.project, two)
    edits = made["plan"]["sections"]["edits"]
    assert (edits["add"], edits["edits"]) == (1, 2)
    assert applied(api, made)["state"] == "applied"
    assert [(e["sequence"], e["kind"], e["revision"]) for e in ledger(world, url)] == [
        (5, "checkpoint", 3),
        (4, "autosave", None),
        (3, "idle", 2),
        (2, "autosave", None),
        (1, "checkpoint", 1),
    ]
    assert_notebook_order()


@pytest.mark.parametrize("fail", [False, True], ids=["published", "rolled-back"])
def test_a_later_bundle_changes_searchable_notes_without_a_new_checkpoint(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    from test_notebook_search_notes import lysis_run, matches, nowhere, with_protocols

    with_protocols(world)
    term = "held overnight"

    def first() -> list[Any]:
        entry, url, step = lysis_run(world)
        return [Entity.objects.get(pk=entry["id"]), url, step]

    def later(made: list[Any]) -> None:
        _, url, step = made
        editor = Api(world.browser("editor"))
        before = response(editor.get(url))
        response(
            editor.put(
                f"{url}/steps/{step}",
                {"status": "skipped", "reason": "Lysate held overnight at 4 °C instead."},
                headers=seen(before["revision"]),
            )
        )

    one, two = two_bundles(world, tmp_path, first, later)
    api = Api(world.browser("admin"))
    assert applied(api, upload(api, world.project, one))["state"] == "applied"
    entry = Entity.objects.get(type=notebooks.ENTRY)
    initial = entry.revision
    assert nowhere(api, world, term)
    made = upload(api, world.project, two)
    assert made["plan"]["sections"]["edits"]["edits"] == 0
    calls: list[uuid.UUID] = []
    build = notebook_search.rebuild_many

    def publishing(ids: tuple[uuid.UUID, ...], *, force: bool) -> notebook_search.Rebuild:
        result = build(ids, force=force)
        calls.extend(ids)
        if fail:
            raise RuntimeError("Interrupted after writing the search notes")
        return result

    monkeypatch.setattr(notebook_search, "rebuild_many", publishing)
    done = applied(api, made)
    assert calls == [entry.pk]
    entry.refresh_from_db()
    assert notebook_search.verify(entry.pk)
    if fail:
        for attempt in range(1, 4):
            if attempt > 1:
                done = retried(api, made)
                entry.refresh_from_db()
            assert calls == [entry.pk] * attempt
            assert done["state"] == ("applying" if attempt < 3 else "failed")
            assert entry.revision == initial
            assert notebook_search.verify(entry.pk)
            assert nowhere(api, world, term)
    else:
        assert done["state"] == "applied"
        assert entry.revision == initial + 1
        [match] = matches(api, world, term, {"id": str(entry.pk)})
        assert match["note"] == "skip"


@pytest.mark.usefixtures("lab")
def test_an_entry_edited_on_both_sides_isnt_updated(world: World, tmp_path: Path) -> None:
    def first() -> list[Any]:
        entry, url, draft = started(world)
        return [entry, url, draft]

    def then(made: list[Any]) -> None:
        _, url, draft = made
        author = Api(world.browser("editor"))
        body = [*draft["body"], prose("Moved plates to the 37 C incubator for 48 h.")]
        checkpoint(author, url, response(save(author, url, draft, body)))

    one, two = two_bundles(world, tmp_path, first, then)
    api = Api(world.browser("admin"))
    assert applied(api, upload(api, world.project, one))["state"] == "applied"
    entry = Entity.objects.get(type=notebooks.ENTRY)
    # Here, someone saves a draft the source never saw.
    author = Api(world.browser("editor"))
    url = f"/notebook-entries/{entry.pk}"
    draft = response(author.get(url + "/draft"))
    response(save(author, url, draft, [*draft["body"], prose("Media changed at 24 h.")]))

    made = upload(api, world.project, two)
    assert made["plan"]["applicable"] is False
    assert made["plan"]["sections"]["edits"]["diverged"] == 1
    (said,) = [p for p in made["plan"]["problems"] if "notebook was edited" in p]
    assert said.startswith(f"{entry.hrid}'s notebook was edited both here and where")


@pytest.mark.usefixtures("lab")
def test_a_snapshot_must_be_what_its_hash_says(world: World, tmp_path: Path) -> None:
    reading_a = {"pk": str(uuid.uuid4()), "hrid": "RUN-000412", "status": "succeeded"}
    reading_b = {**reading_a, "status": "failed"}
    digest = notebook_references.run_digest(reading_a)
    real = members.registered

    def with_lines() -> list[members.Member]:
        lines = [
            # Altered after it was hashed.
            {"sha256": notebook_references.run_digest(reading_b)[::-1], "content": reading_b},
            {"sha256": digest, "content": reading_a},
        ]
        return [
            members.Member(m.name, m.line, lambda _: iter(lines), m.plan, m.apply)
            if m.name == "snapshots"
            else m
            for m in real()
        ]

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(members, "registered", with_lines)
        path = bundle_of(world, tmp_path, lambda: [plasmid(world)], source=SOURCE)
    # Here, the same hash names other content: one of the two deployments has it wrong.
    NotebookRunSnapshot.objects.create(sha256=digest, content=reading_b)
    made = upload(Api(world.browser("admin")), world.project, path)
    assert made["plan"]["applicable"] is False
    assert made["plan"]["sections"]["snapshots"] == {
        "snapshots": 2,
        "add": 0,
        "here": 0,
        "conflicts": 1,
    }
    problems = made["plan"]["problems"]
    assert any("isn't what its SHA-256 says" in p for p in problems)
    assert any(f"{digest[:12]} is here already with other content" in p for p in problems)


@pytest.mark.usefixtures("lab")
@pytest.mark.parametrize("member", ["absent", "other entry", "partial", "blank"])
def test_a_notebook_with_content_needs_its_numbered_edits(
    world: World, tmp_path: Path, member: str
) -> None:
    from dataclasses import replace

    from test_bundle_imports import same_people
    from test_signatures import signed

    from iki_spec.bundles import offline

    same_people(world)
    missing: dict[str, str] = {}

    def made_there() -> list[Any]:
        if member == "blank":
            return [
                Entity.objects.get(pk=make(world, title="Unstarted")["id"]),
                Entity.objects.get(pk=make(world, title="Blank", body=[])["id"]),
            ]
        record = entry(world, [prose("Observation")])
        missing.update(id=str(record.pk), label=record.hrid)
        if member == "partial":
            services.update(
                world.users["editor"],
                record,
                {"body": [prose("Second observation")]},
                expected_revision=1,
            )
        assert signed(world, "editor", str(record.pk), "signed", field="review").signature
        record.refresh_from_db()
        return [record, entry(world, [prose("Second")])] if member == "other entry" else [record]

    registered = members.registered()
    edits = next(m for m in registered if m.name == "edits")
    carrying = [m for m in registered if m is not edits]
    if member in ("other entry", "partial"):
        carrying.append(
            replace(
                edits,
                export=lambda c: (
                    line
                    for line in edits.export(c)
                    if line["entity"] != missing["id"]
                    or (member == "partial" and line["sequence"] == 1)
                ),
            )
        )
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(members, "registered", lambda: carrying)
        path = bundle_of(world, tmp_path, made_there, source=SOURCE)
    bundle = reading.read(path, {SOURCE: (PUBLIC,)}, limit=1024**3)
    assert len(list(bundle.lines("edits.ndjson"))) == int(member in ("other entry", "partial"))
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    if member == "blank":
        assert applied(api, made)["state"] == "applied"
        assert Entity.objects.filter(type=notebooks.ENTRY).count() == 2
        return
    checks = offline.verify(bundle)
    assert checks and all(check.valid for check in checks)
    expected = (
        f"{missing['label']}'s notebook content in the bundle is missing some or all of its "
        "edits, so its history is incomplete and nothing was imported. Export it again from Iki."
    )
    assert expected in made["plan"]["problems"]
    assert not made["plan"]["applicable"]
    # A plan confirmed on an older server is checked again before writing.
    with pytest.MonkeyPatch.context() as patched:
        original = members.Planning

        def earlier(**kw: Any) -> members.Planning:
            return original(**{**kw, "notebook_bodies": {}})

        patched.setattr(members, "Planning", earlier)
        older = upload(api, world.project, path)
        assert older["plan"]["applicable"], older["plan"]["problems"]
    stopped = applied(api, older)
    assert expected in stopped["plan"]["problems"]
    assert not Entity.objects.filter(type=notebooks.ENTRY).exists()
