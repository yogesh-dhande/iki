"""Bulk imports (ADR 0056): creates from a file, checked a chunk at a time and resumable,
then written all at once, or not at all."""

import contextlib
import dataclasses
import hashlib
import json
from typing import Any

import pytest
import requests
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from org_world import World
from test_api_entities import api_as, create
from test_files import run_tasks
from test_run_imports import IMPORT, importing, origin, stored
from test_run_results import output
from test_runs import launch, world
from test_workers import WorkerClient, keep_connection, worker

from iki_server.entities import services
from iki_server.entities.models import Entity, ProjectLink, Revision
from iki_server.entities.values import shape
from iki_server.files import scan_state
from iki_server.files import services as files
from iki_server.files import storage as file_storage
from iki_server.files.models import Blob, Upload
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.runs import imports
from iki_server.runs.models import (
    ActionRun,
    ExternalOrigin,
    ImportPhase,
    Job,
    JobState,
    RunImport,
)
from iki_server.tasks.models import TaskRecord
from iki_server.webhooks.models import Delivery

pytestmark = pytest.mark.django_db

__all__ = ["keep_connection", "world"]  # the fixtures, used here too

KINASES = ["MKVLEICAAA", "MKVLEICCCC", "MKVLEICDDD", "MKVLEICEEE"]


@pytest.fixture(autouse=True)
def storage(s3: Any) -> Any:
    return s3


def protein(sequence: str, name: str, file_id: str, **values: Any) -> dict[str, Any]:
    return {
        "type": "acme/protein.Protein",
        "values": {"name": name, "sequence": sequence, **values},
        "origin": origin(file_id, name),
    }


def upload(pod: WorkerClient, job: dict[str, Any], data: bytes) -> str:
    """Uploads the creates file as iki-worker does, and returns its file's ID."""
    started = pod.report(
        job,
        "uploads",
        name="creates.ndjson",
        media_type="application/x-ndjson",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    assert started.status_code == 201, started.content
    made: dict[str, Any] = started.json()
    offset = 0
    for part in made["parts"]:
        chunk = data[offset : offset + part["size"]]
        offset += part["size"]
        requests.put(part["url"], data=chunk, timeout=30).raise_for_status()
    if made["parts"]:
        made = pod.report(job, f"uploads/{made['id']}/complete").json()
    for _ in range(5):
        if made["state"] == "ready":
            break
        run_tasks()
        made = pod.report(job, f"uploads/{made['id']}/complete").json()
    assert made["state"] == "ready", made
    return str(made["file"])


def lines(*items: Any) -> bytes:
    return b"".join((i if isinstance(i, bytes) else json.dumps(i).encode()) + b"\n" for i in items)


def started(
    world: World,
    make: Any,
    software: list[dict[str, str]] | None = None,
    *,
    reason: str = "",
    **extra: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """An import run whose command wrote ``make(file_id)``'s lines to a creates file.
    Returns the run and the worker's answer. ``software``: what its action lists."""
    file_id = stored(world)
    run = launch(
        api_as(world, "editor"), world.project, {}, IMPORT, params={"file": file_id}, reason=reason
    )
    assert run.status_code == 201, run.content
    if software is not None:
        kept = ActionRun.objects.get(pk=run.json()["id"])
        kept.spec["software"] = software
        kept.save(update_fields=["spec"])
    pod = worker(world)
    job = pod.lease().json()
    data = make(file_id)
    answer = pod.report(
        job, "complete", output=output(creates_file=upload(pod, job, data), **extra)
    )
    assert answer.status_code == 200, answer.content
    return run.json(), answer.json()


def finished(world: World, run: dict[str, Any]) -> dict[str, Any]:
    """The run, once the task runner has nothing left to do."""
    for _ in range(100):
        if not run_tasks():
            break
    return seen(world, run)


def seen(world: World, run: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = api_as(world, "editor").get(f"/runs/{run['id']}").json()
    return body


def test_a_run_imports_its_creates_from_a_file(world: World) -> None:
    run, answer = started(
        world,
        lambda f: lines(*(protein(s, f"K{n}", f) for n, s in enumerate(KINASES))),
        metrics={"records": 4},
    )
    assert answer["run_status"] == "running"
    job = Job.objects.get(run_id=run["id"])
    assert job.state == JobState.COMMITTING
    assert job.lease_token is None
    # Nobody sees any of it before it's all written.
    assert not Entity.objects.filter(type="acme/protein.Protein").exists()

    body = finished(world, run)
    assert body["status"] == "succeeded", body
    assert body["metrics"] == {"records": 4}
    assert [e["kind"] for e in body["effects"]] == ["created"] * 4
    made = list(
        Entity.objects.filter(type="acme/protein.Protein", owner_project__isnull=False).order_by(
            "hrid"
        )
    )
    assert [e.hrid for e in made] == [e["hrid"] for e in body["effects"]]
    hrids = [int(e.hrid.split("-")[1]) for e in made]
    assert hrids == sorted(hrids)
    assert len(set(hrids)) == 4

    # Each is as an entity made one at a time is: its values, revision and history, its
    # project, and where it came from.
    first = api_as(world, "editor").get(f"/entities/{made[0].hrid}").json()
    assert first["values"]["sequence"] == KINASES[0]
    assert first["values"]["name"] == "K0"
    assert first["revision"] == 1
    revision = Revision.objects.get(entity=made[0])
    assert (revision.kind, revision.via, revision.user) == (
        "created",
        "run",
        world.users["editor"],
    )
    # The sequence is its registry entry's (ADR 0115), in the entry's own first revision.
    assert sorted(revision.changed_fields) == ["name"]
    entry = Revision.objects.get(entity__entities=made[0])
    assert entry.changed_fields == ["sequence"]
    assert revision.project_id == entry.project_id == world.project.pk
    # Its entry's values name the run, as a create's do.
    provenance = api_as(world, "editor").get(f"/entities/{made[0].pk}/provenance").json()
    assert provenance["sequence"]["entry"] is True
    assert provenance["sequence"]["run"]["hrid"] == run["hrid"]
    assert ProjectLink.objects.filter(entity=made[0], project=world.project).exists()
    found = ExternalOrigin.objects.get(entity=made[0])
    assert (found.source, found.identifier, found.revision) == ("FASTA file", "K0", 1)
    history = api_as(world, "editor").get(f"/entities/{made[0].hrid}/revisions").json()
    assert history["items"][0]["number"] == 1
    assert Job.objects.get(pk=job.pk).progress == 1.0
    imported = RunImport.objects.get(run_id=run["id"])
    assert (imported.phase, imported.created, imported.reused) == (ImportPhase.ENDED, 4, 0)
    # Its staged lines are gone once it's written.
    assert imported.cleared
    assert not _staged_tables()


@pytest.mark.parametrize("long", [False, True])
def test_importing_a_large_file_is_a_long_task(
    world: World, monkeypatch: pytest.MonkeyPatch, long: bool
) -> None:
    given = lines(protein("MKTAYIAK", "One", ""))
    monkeypatch.setattr(imports, "LARGE_FILE", len(given) + (0 if long else 1))
    started(world, lambda file_id: given)
    assert RunImport.objects.get().size == len(given)
    task = TaskRecord.objects.get(task_path__endswith="import_creates")
    assert task.long_running is long


def test_a_worker_import_refuses_a_reserved_tube_barcode_atomically(world: World) -> None:
    type_name = "acme/protein.Tube"
    file_id = stored(world)
    run = importing(world, file_id).json()
    # The fixture importer normally creates proteins. Declare Tube before its worker leases it.
    stored_run = ActionRun.objects.get(pk=run["id"])
    stored_run.spec.setdefault("creates", []).append(
        {"type": type_name, "cardinality": "many", "derived_from": []}
    )
    stored_run.save(update_fields=["spec"])
    pod = worker(world)
    job = pod.lease().json()
    data = lines(
        *(
            {"type": type_name, "values": {"barcode": code}, "origin": origin(file_id, code)}
            for code in ("VENDOR-01", "iKi:reserved")
        )
    )
    answer = pod.report(job, "complete", output=output(creates_file=upload(pod, job, data)))
    assert answer.json()["run_status"] == "running", answer.content
    body = finished(world, run)
    assert body["status"] == "failed", body
    assert body["error"]["code"] == "invalid_output"
    (error,) = body["error"]["errors"]
    assert error["pointer"] == "#/creates_file/2/values/barcode"
    assert "cannot start with IKI:" in error["detail"]
    assert not Entity.objects.filter(type=type_name).exists()


def test_its_lines_take_every_kind_of_value_a_create_does(world: World) -> None:
    editor = api_as(world, "editor")
    source = create(
        editor, world.project, {"name": "S", "sequence": "MKKK"}, "acme/protein.Protein"
    ).json()
    run, _ = started(
        world,
        lambda f: lines(
            protein(
                KINASES[0],
                "ABL1",
                f,
                host="Homo sapiens",
                source=source["id"],
                temperature_optimum={"value": 310.15, "unit": "K"},
                uniprot_ids=["P00519", "Q59FK4"],
                summary="A tyrosine kinase.",
            )
        ),
    )
    body = finished(world, run)
    assert body["status"] == "succeeded", body
    (effect,) = body["effects"]
    values = editor.get(f"/entities/{effect['hrid']}").json()["values"]
    assert values["host"] == "Homo sapiens"
    assert values["source"] == source["entry"]["id"]  # its registry entry (ADR 0115)
    assert values["temperature_optimum"] == pytest.approx(37.0)
    assert values["uniprot_ids"] == ["P00519", "Q59FK4"]
    assert values["summary"] == "A tyrosine kinase."


def test_duplicates_are_reused_as_one_at_a_time(world: World) -> None:
    editor = api_as(world, "editor")
    existing = create(
        editor, world.project, {"name": "Old", "sequence": KINASES[1]}, "acme/protein.Protein"
    ).json()
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A", f),
            protein(KINASES[1], "B", f),
            protein(KINASES[0], "A again", f),
            protein(KINASES[2], "C", f),
        ),
    )
    body = finished(world, run)
    assert body["status"] == "succeeded", body
    kinds = {e["hrid"]: e["kind"] for e in body["effects"]}
    assert kinds[existing["hrid"]] == "reused"
    assert sorted(kinds.values()) == ["created", "created", "reused"]
    assert (
        Entity.objects.filter(type="acme/protein.Protein", owner_project__isnull=False).count() == 3
    )
    imported = RunImport.objects.get(run_id=run["id"])
    assert (imported.created, imported.reused, imported.registered) == (2, 1, 2)
    # Each line's origin is kept, the one that found its record again too (ADR 0154).
    by = {
        o.identifier: (o.entity_id, o.revision)
        for o in ExternalOrigin.objects.filter(run_id=run["id"])
    }
    assert sorted(by) == ["A", "A again", "B", "C"]
    assert by["A again"] == (by["A"][0], None)
    assert (by["A"][1], by["B"][1], by["C"][1]) == (1, None, 1)


@pytest.mark.parametrize("order", ["bispecific first", "multimer first"])
def test_one_new_identity_is_one_type_whichever_line_comes_first(world: World, order: str) -> None:
    """A bispecific and a lab's generic multimer of the same parts and copies are one
    molecule (ADR 0161), whichever type registers it (ADR 0165): two lines that register
    it as both are refused at the second, as two creates one after the other would be, and
    nothing is written. Emicizumab's chains (KEGG DRUG D10821): two heavy chains, and the
    light chain both arms share, twice."""
    editor = api_as(world, "editor")
    heavy, other_heavy, light = (
        create(editor, world.project, {"sequence": s}, "acme/protein.Protein").json()
        for s in (KINASES[0], KINASES[1], KINASES[2])
    )
    parts = [
        {"part": heavy["id"], "copies": 1, "role": "heavy"},
        {"part": other_heavy["id"], "copies": 1, "role": "heavy"},
        {"part": light["id"], "copies": 2, "role": "light"},
    ]

    def complex_(type_name: str, name: str, file_id: str) -> dict[str, Any]:
        return {
            "type": f"acme/protein.{type_name}",
            "values": {"name": name, "components": parts},
            "origin": origin(file_id, name),
        }

    first, second = (
        ("Bispecific", "Multimer") if order == "bispecific first" else ("Multimer", "Bispecific")
    )
    run, _ = started(
        world,
        lambda f: lines(complex_(first, "E1", f), complex_(second, "E2", f)),
    )
    body = finished(world, run)
    assert body["status"] == "failed", body
    assert body["error"]["errors"] == [
        {
            "pointer": "#/creates_file/2/type",
            "detail": f"Line 1 registers this as a acme/protein.{first}, the same molecule: "
            "register it as one.",
        }
    ]
    assert not Entity.objects.filter(type__in=[f"acme/protein.{t}" for t in (first, second)])


def entry_of(sequence: str) -> Entity:
    """The registry entry of a protein's identity (ADR 0115)."""
    (found,) = [
        e
        for e in Entity.objects.filter(type="acme/protein.Protein", registry__isnull=False)
        if services.current_values(services.specific(e))["sequence"] == sequence
    ]
    return found


def facts(entry: Entity) -> dict[str, Any]:
    values = services.current_values(services.specific(entry))
    return {n: values[n] for n in ("ec_number", "hazard")}


def test_every_line_of_an_identity_fills_what_its_entry_hasnt_got(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fact a later line of the same identity gives is kept, as a second registration's
    would be, whether this import registers the identity or it's registered already."""
    monkeypatch.setattr(imports, "BATCH_LINES", 1)
    editor = api_as(world, "editor")
    create(editor, world.project, {"name": "Old", "sequence": KINASES[1]}, "acme/protein.Protein")
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A", f),
            protein(KINASES[1], "B", f),
            protein(KINASES[0], "A again", f, ec_number="2.7.10.2"),
            protein(KINASES[1], "B again", f, hazard="bsl1"),
            # The same as the earlier line: nothing to fill, nor refuse.
            protein(KINASES[0], "A once more", f, ec_number="2.7.10.2", hazard="none"),
        ),
    )
    body = finished(world, run)
    assert body["status"] == "succeeded", body
    new, old = entry_of(KINASES[0]), entry_of(KINASES[1])
    assert facts(new) == {"ec_number": "2.7.10.2", "hazard": "none"}
    assert facts(old) == {"ec_number": None, "hazard": "bsl1"}
    # Each fill is a revision of the entry, by the run.
    filled = Revision.objects.filter(entity=new).order_by("number")
    assert [(r.number, sorted(r.changed_fields), r.via) for r in filled] == [
        (1, ["sequence"], "run"),
        (2, ["ec_number", "hazard"], "run"),
    ]
    # Each names the run, on the entry registered already too.
    for entry, numbers in ((new, [1, 2]), (old, [2])):
        told = editor.get(f"/entries/{entry.pk}/revisions").json()["items"]
        by = {r["number"]: r["run"] and r["run"]["hrid"] for r in told}
        assert [by[n] for n in numbers] == [run["hrid"]] * len(numbers)


def test_inline_and_file_creates_share_one_effect_with_each_entry_revision(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(imports, "FILL_BATCH", 1)
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A", f, ec_number="2.7.10.2"),
            protein(KINASES[0], "A", f, hazard="none"),
            protein(KINASES[1], "B", f),
        ),
        creates=[{"type": "acme/protein.Protein", "values": {"sequence": KINASES[0]}}],
    )
    body = finished(world, run)
    assert body["status"] == "succeeded", body
    effects = ActionRun.objects.get(pk=run["id"]).effects.order_by("id")
    assert list(effects.values_list("entry_id", "entry_revisions")) == [
        (entry_of(KINASES[0]).pk, [1, 2, 3]),
        (entry_of(KINASES[1]).pk, [1]),
    ]


def test_lines_of_an_identity_that_give_a_fact_two_values_fail_the_import(
    world: World,
) -> None:
    editor = api_as(world, "editor")
    create(
        editor,
        world.project,
        {"name": "Old", "sequence": KINASES[1], "ec_number": "1.1.1.1"},
        "acme/protein.Protein",
    )
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A", f, ec_number="2.7.10.2"),
            protein(KINASES[1], "B", f),
            protein(KINASES[0], "A again", f, ec_number="2.7.11.1"),
            protein(KINASES[1], "B again", f, ec_number="2.7.11.1"),
            protein(KINASES[2], "C", f),
            protein(KINASES[2], "C again", f, hazard="bsl2"),
            protein(KINASES[2], "C once more", f, hazard="bsl3"),
        ),
    )
    body = finished(world, run)
    assert body["status"] == "failed", body
    assert body["error"]["code"] == "invalid_output"
    a, b, c = body["error"]["errors"]
    assert a["pointer"] == "#/creates_file/3/values/ec_number"
    assert "another value than line 1 does" in a["detail"]
    assert b["pointer"] == "#/creates_file/4/values/ec_number"
    assert "only its registry's registrars change it" in b["detail"]
    assert c["pointer"] == "#/creates_file/7/values/hazard"
    assert "another value than line 6 does" in c["detail"]
    # Nothing was written: no entry but the one there was, which has what it had.
    assert Entity.objects.filter(type="acme/protein.Protein", registry__isnull=False).count() == 1
    assert facts(entry_of(KINASES[1])) == {"ec_number": "1.1.1.1", "hazard": None}


def _refresh_queries(world: World, count: int) -> int:
    """Imports `count` proteins with facts, then the same file again: how many queries the
    second import takes, from its check to its commit."""
    letters = "ACDEFGHIKLMNPQRSTVWY"
    sequences = [f"MKV{letters[n // 20]}{letters[n % 20]}LEIC" for n in range(count)]

    def make(f: str) -> bytes:
        return lines(
            *(
                protein(s, f"K{n}", f, ec_number="2.7.10.2", hazard="bsl1")
                for n, s in enumerate(sequences)
            )
        )

    first, _ = started(world, make)
    assert finished(world, first)["status"] == "succeeded"
    again, _ = started(world, make)
    with CaptureQueriesContext(connection) as queries:
        body = finished(world, again)
    assert body["status"] == "succeeded", body
    assert RunImport.objects.get(run_id=again["id"]).reused == count
    return len(queries)


def test_refreshing_registered_identities_takes_as_many_queries_however_many_there_are(
    world: World,
) -> None:
    """Lines that give their entries only what they have are found in SQL: not compared, nor
    locked, one by one, while the import holds the registry's lock on the type."""
    few = _refresh_queries(world, 5)
    many = _refresh_queries(world, 40)
    assert many == few


def test_a_project_that_keeps_its_entities_has_none_reused_or_referred_to(world: World) -> None:
    """ADR 0067: to an import elsewhere, its entities are as if the person couldn't read them."""
    editor = api_as(world, "editor")
    cro = Project.objects.create(team=world.team, name="Oncology CRO", allow_sharing=False)
    ProjectMembership.objects.create(
        project=cro, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    theirs = create(
        editor, cro, {"name": "Old", "sequence": KINASES[1]}, "acme/protein.Protein"
    ).json()
    run, _ = started(world, lambda f: lines(protein(KINASES[1], "B", f)))
    body = finished(world, run)
    assert body["status"] == "succeeded", body
    assert [e["kind"] for e in body["effects"]] == ["created"]
    assert not ProjectLink.objects.filter(entity_id=theirs["id"], project=world.project).exists()
    # Nor may a line refer to one.
    dna = create(editor, cro, {"bases": "ACGT"}).json()
    run, _ = started(world, lambda f: lines(protein(KINASES[2], "C", f, encoded_by=dna["id"])))
    body = finished(world, run)
    assert body["status"] == "failed", body
    assert body["error"]["errors"] == [
        {
            "pointer": "#/creates_file/1/values/encoded_by",
            "detail": "refers to an entity in Oncology CRO, which doesn't allow sharing its "
            "entities with other projects.",
        }
    ]


#: The first 60 bases of pUC19 (GenBank L09137.2), as a circle of its own.
PUC19_START = "TCGCGCGTTTCGGTGATGACGGTGAAAACCTCTGACACATGCAGCTCCCGGAGACGGTCA"


def plasmid(bases: str, name: str, file_id: str, *features: tuple[int, int]) -> dict[str, Any]:
    return {
        "type": "acme/dna.Plasmid",
        "values": {
            "name": name,
            "bases": bases,
            "topology": "circular",
            "features": [
                {"type": "misc_feature", "start": a, "end": b, "strand": "forward"}
                for a, b in features
            ],
        },
        "origin": origin(file_id, name),
    }


def test_an_out_of_bounds_feature_refuses_the_whole_import(world: World) -> None:
    def content(file_id: str) -> bytes:
        good = plasmid("AAGTCC", "Accepted on its own", file_id, (1, 6))
        bad = plasmid("AAGTCG", "Invalid annotation", file_id, (1, 7))
        bad["values"]["features"][0]["name"] = "Outside site"
        return lines(good, bad)

    run, _ = started(world, content)
    body = finished(world, run)
    assert body["status"] == "failed", body
    errors = body["error"]["errors"]
    assert len(errors) == 1
    assert errors[0]["pointer"] == "#/creates_file/2/values/features"
    assert "Outside site" in errors[0]["detail"]
    assert "1 through 6" in errors[0]["detail"]
    assert not Entity.objects.filter(type="acme/dna.Plasmid").exists()


def test_lines_of_an_entry_spelled_otherwise_are_placed_along_it(world: World) -> None:
    """ADR 0138, as a create makes a record: a line giving a plasmid registered elsewhere
    from another origin has its features placed along the entry's bases, and its record's
    first revision keeps the bases it gave."""
    editor = api_as(world, "editor")
    elsewhere = Project.objects.create(team=world.team, name="Plasmids")
    ProjectMembership.objects.create(
        project=elsewhere, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    for bases in ("AAGTCC", PUC19_START, "GATTACA"):
        made = create(
            editor, elsewhere, {"bases": bases, "topology": "circular"}, "acme/dna.Plasmid"
        )
        assert made.status_code == 201, made.content
    # AAGTCC from its third base, GTCCAA: its bases 1 and 2 (GT) are the entry's 3 and 4.
    small = "AAGTCC"[2:] + "AAGTCC"[:2]
    # pUC19's from its 41st base: its 21..30 is the entry's 1..10, its 15..25 lies across
    # the entry's origin (55..60, 1..5), and its 55..5 across its own, the entry's 35..45.
    turn = 40
    large = PUC19_START[turn:] + PUC19_START[:turn]
    given = [(21, 30), (15, 25), (55, 5)]
    run, _ = started(
        world,
        lambda f: lines(
            plasmid(small, "Small", f, (1, 2)),
            plasmid(large, "pUC19 start", f, *given),
            # Spelled as its entry is: as given. And a new one, registered by its line.
            plasmid("GATTACA", "As registered", f, (6, 2)),
            plasmid("GATTACAGATTACAT", "New", f, (13, 2)),
        ),
    )
    body = finished(world, run)
    assert body["status"] == "succeeded", body

    records = {}
    for effect in body["effects"]:
        assert effect["kind"] == "created"
        values = editor.get(f"/entities/{effect['entity']}").json()["values"]
        records[values["name"]] = {
            "bases": values["bases"],
            "features": values["features"],
            "first": Revision.objects.get(entity_id=effect["entity"], number=1).submitted,
        }
    assert len(records) == 4

    def record(name: str) -> dict[str, Any]:
        found: dict[str, Any] = records[name]
        return found

    def placed(start: int, end: int, length: int) -> tuple[int, int]:
        # Base n of the line's rotation is the entry's base (n - 1 + turn) mod length + 1.
        return ((start - 1 + turn) % length + 1, (end - 1 + turn) % length + 1)

    def read(bases: str, start: int, end: int) -> str:
        return bases[start - 1 : end] if start <= end else bases[start - 1 :] + bases[:end]

    small_record = record("Small")
    assert small_record["bases"] == "AAGTCC"
    assert small_record["features"] == [
        {"type": "misc_feature", "start": 3, "end": 4, "strand": "forward"}
    ]
    assert read("AAGTCC", 3, 4) == read(small, 1, 2) == "GT"
    assert small_record["first"] == {"bases": small}

    large_record = record("pUC19 start")
    assert large_record["bases"] == PUC19_START
    found = [(f["start"], f["end"]) for f in large_record["features"]]
    assert found == [placed(a, b, len(PUC19_START)) for a, b in given]
    assert found == [(1, 10), (55, 5), (35, 45)]
    for (a, b), (c, d) in zip(given, found, strict=True):
        assert read(large, a, b) == read(PUC19_START, c, d)
    assert large_record["first"] == {"bases": large}
    # A part across the entry's origin is two, as INSDC writes it.
    assert large_record["features"][1]["parts"] == [
        {"start": 55, "end": 60, "strand": "forward"},
        {"start": 1, "end": 5, "strand": "forward"},
    ]
    for name, bases in (("As registered", "GATTACA"), ("New", "GATTACAGATTACAT")):
        assert record(name)["bases"] == bases
        assert record(name)["first"] is None
    assert [(f["start"], f["end"]) for f in record("As registered")["features"]] == [(6, 2)]
    assert [(f["start"], f["end"]) for f in record("New")["features"]] == [(13, 2)]


def test_a_line_that_doesnt_fit_fails_the_run_and_writes_nothing(world: World) -> None:
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A", f),
            b"",
            b"{not json",
            protein("not a protein!", "B", f),
            {"type": "acme/dna.DNASequence", "values": {"name": "X", "bases": "ACGT"}},
            {
                "type": "acme/protein.Protein",
                "values": {"name": "C", "sequence": "MKK"},
                "extra": 1,
            },
            protein(KINASES[1], "D", f, structure="0193a0b4-0000-7000-8000-000000000000"),
        ),
    )
    body = finished(world, run)
    assert body["status"] == "failed"
    assert body["error"]["code"] == "invalid_output"
    problems = {e["pointer"]: e["detail"] for e in body["error"]["errors"]}
    assert set(problems) == {
        "#/creates_file/3",
        "#/creates_file/4/values/sequence",
        "#/creates_file/5/type",
        "#/creates_file/6/extra",
        "#/creates_file/7/values/structure",
    }
    assert problems["#/creates_file/3"].startswith("The line isn't JSON")
    assert (
        "doesn't declare that it creates acme/dna.DNASequence" in problems["#/creates_file/5/type"]
    )
    assert not Entity.objects.filter(type="acme/protein.Protein").exists()
    assert RunImport.objects.get(run_id=run["id"]).phase == ImportPhase.ENDED
    assert not _staged_tables()


def test_two_lines_with_one_unique_value_fail_the_import(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(imports, "BATCH_LINES", 1)
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A", f, lims_id="LIMS-1"),
            protein(KINASES[1], "B", f, lims_id="LIMS-1"),
        ),
    )
    body = finished(world, run)
    assert body["status"] == "failed"
    assert body["error"]["errors"] == [
        {
            "pointer": "#/creates_file/2/values/lims_id",
            "detail": "Line 1 has the same lims_id: each record comes once in a file.",
        }
    ]
    assert not Entity.objects.filter(type="acme/protein.Protein").exists()


def test_lines_repeating_an_inherited_match_field_name_both_lines(world: World) -> None:
    file_id = stored(world)
    run = importing(world, file_id).json()
    stored_run = ActionRun.objects.get(pk=run["id"])
    stored_run.spec["creates"] = [
        {
            "type": "acme/protein.Tube",
            "cardinality": "many",
            "match_on": "barcode",
            "derived_from": [],
        }
    ]
    stored_run.save(update_fields=["spec"])
    pod = worker(world)
    job = pod.lease().json()
    data = lines(
        *(
            {"type": type_name, "values": {"barcode": "VENDOR-01"}}
            for type_name in ("acme/protein.Tube", "acme/protein.RetainTube")
        )
    )
    answer = pod.report(job, "complete", output=output(creates_file=upload(pod, job, data)))
    assert answer.json()["run_status"] == "running", answer.content
    body = finished(world, run)
    assert body["status"] == "failed", body
    (error,) = body["error"]["errors"]
    assert error["pointer"] == "#/creates_file/2/values/barcode"
    assert "Line 1" in error["detail"]
    assert not Entity.objects.filter(
        type__in=["acme/protein.Tube", "acme/protein.RetainTube"]
    ).exists()


def test_two_external_ids_in_a_file_cannot_resolve_to_one_existing_record(world: World) -> None:
    old = services.create(
        world.users["editor"],
        "acme/protein.Protein",
        world.project,
        {"sequence": KINASES[0], "lims_id": "LIMS-1"},
    ).entity
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "Match", f, lims_id="LIMS-1"),
            protein(KINASES[0], "Other record", f, lims_id="LIMS-2"),
        ),
    )
    body = finished(world, run)
    assert body["status"] == "failed", body
    (error,) = body["error"]["errors"]
    assert error["pointer"] == "#/creates_file/2/values/lims_id"
    assert "#/creates_file/1" in error["detail"]
    assert Entity.objects.get(pk=old.pk).revision == 1
    assert body["effects"] == []


@pytest.mark.parametrize("second_id", ["LIMS-1", "LIMS-2"])
def test_an_external_record_occurs_once_across_inline_and_file(
    world: World, second_id: str
) -> None:
    inline = {
        "type": "acme/protein.Protein",
        "values": {"sequence": KINASES[0], "lims_id": "LIMS-1", "name": "Inline"},
    }
    run, _ = started(
        world,
        lambda f: lines(protein(KINASES[0], "In file", f, lims_id=second_id)),
        creates=[inline],
    )
    body = finished(world, run)
    assert body["status"] == "failed", body
    assert body["error"]["code"] == "invalid_output"
    (error,) = body["error"]["errors"]
    assert error["pointer"].startswith("#/creates_file/1")
    assert "#/creates/0" in error["detail"]
    assert not Entity.objects.filter(type=inline["type"]).exists()
    assert body["effects"] == []


@pytest.mark.parametrize("defaulted", [False, True], ids=["file-supplies-key", "file-omits-key"])
def test_one_external_key_preserves_both_registrations(
    world: World, defaulted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    type_name = "acme/protein.Protein"
    inline = {
        "type": type_name,
        "values": {"sequence": KINASES[0], **({"lims_id": "LIMS-1"} if defaulted else {})},
        "origin": {"source": "catalog", "id": "inline"},
    }
    if defaulted:
        form = shape(type_name)
        assert not form.current_fields["lims_id"].has_default
        fields = form.part_of("lims_id").fields
        monkeypatch.setitem(
            fields,
            "lims_id",
            dataclasses.replace(fields["lims_id"], default="LIMS-1", has_default=True),
        )
        # Rebuild validation's snapshot with the test default and restore it on teardown.
        monkeypatch.delitem(vars(form), "current_fields")
        assert form.current_fields["lims_id"].default == "LIMS-1"
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "File", f, **({} if defaulted else {"lims_id": "LIMS-1"}))
        ),
        creates=[inline],
    )
    body = finished(world, run)
    assert body["status"] == "succeeded", body
    (effect,) = body["effects"]
    assert effect["kind"] == "created"
    record = Entity.objects.get(pk=effect["entity"])
    assert (
        api_as(world, "editor").get(f"/entities/{record.hrid}").json()["values"]["lims_id"]
        == "LIMS-1"
    )
    assert set(
        ExternalOrigin.objects.filter(entity=record).values_list("identifier", flat=True)
    ) == {"inline", "File"}
    imported = RunImport.objects.get(run_id=run["id"])
    assert (imported.created, imported.updated, imported.reused, imported.registered) == (
        1,
        0,
        0,
        1,
    )


def test_lines_that_match_entities_update_them(world: World) -> None:
    from test_webhooks import make

    first, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A", f, lims_id="LIMS-1"),
            protein(KINASES[1], "B", f, lims_id="LIMS-2"),
        ),
    )
    assert finished(world, first)["status"] == "succeeded"
    make(world, "https://lims.example.com/hooks", ["entity.updated", "entity.imported"])
    second, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A2", f, lims_id="LIMS-1"),  # changed
            protein(KINASES[1], "B", f, lims_id="LIMS-2"),  # the same
            protein(KINASES[2], "C", f, lims_id="LIMS-3"),  # new
        ),
    )
    body = finished(world, second)
    assert body["status"] == "succeeded", body
    imported = RunImport.objects.get(run_id=second["id"])
    assert (imported.created, imported.updated, imported.reused) == (1, 1, 1)
    assert (
        Entity.objects.filter(type="acme/protein.Protein", owner_project__isnull=False).count() == 3
    )
    api = api_as(world, "editor")
    (one,) = api.get(
        "/entities/lookup", type="acme/protein.Protein", field="lims_id", value="LIMS-1"
    ).json()["items"]
    assert (one["values"]["name"], one["revision"]) == ("A2", 2)
    origins = api.every(f"/entities/{one['hrid']}/origins")
    assert [(o["run"]["id"], o["revision"]) for o in origins] == [
        (second["id"], 2),
        (first["id"], 1),
    ]
    effects = {e["hrid"]: e["kind"] for e in seen(world, second)["effects"]}
    assert sorted(effects.values()) == ["created", "reused", "updated"]
    # One event for the import, none for each entity it changed.
    events = list(Delivery.objects.exclude(event="ping").values_list("event", flat=True))
    assert events == ["entity.imported"]


def test_each_line_keeps_how_it_was_made_and_who_says_so(world: World) -> None:
    """ADR 0106, through both ways a creates file is written: new entities in SQL, and
    lines that match one by one."""
    software = [{"name": "Fold", "version": "2"}, {"name": "Relax", "version": "1"}]
    predicted = {"kind": "computational", "software": [{"name": "AlphaFold", "version": "2.3.2"}]}

    def first_lines(f: str) -> bytes:
        a = protein(KINASES[0], "A", f, lims_id="LIMS-1")
        a["origin"]["made"] = predicted
        return lines(
            {**a, "made_with": ["fold"]},
            protein(KINASES[1], "B", f),
            protein(KINASES[1], "B again", f),  # found again: kept once, for its first line
        )

    first, _ = started(world, first_lines, software)
    assert finished(world, first)["status"] == "succeeded"
    api = api_as(world, "editor")

    a, b = (e["hrid"] for e in seen(world, first)["effects"])

    def making(hrid: str) -> list[tuple[str, str, str, str]]:
        return [
            (m["by"], m["kind"], m["software"], m["run"]["id"])
            for m in api.every(f"/entities/{hrid}/makings")
        ]

    run = first["id"]
    assert making(a) == [
        ("iki", "computational", "Fold", run),
        ("source", "computational", "AlphaFold", run),
    ]
    assert making(b) == [
        ("iki", "computational", "Fold", run),
        ("iki", "computational", "Relax", run),
    ]

    # A line that matches LIMS-1 is written one by one: kept once, not again in SQL.
    def matching(f: str) -> bytes:
        a = protein(KINASES[0], "A2", f, lims_id="LIMS-1")
        a["origin"]["made"] = {"kind": "experimental", "method": "X-RAY DIFFRACTION"}
        return lines({**a, "made_with": ["Relax"]})

    second, _ = started(world, matching, software)
    assert finished(world, second)["status"] == "succeeded"
    # Iki's records first, then each source's word.
    assert making(a) == [
        ("iki", "computational", "Fold", run),
        ("iki", "computational", "Relax", second["id"]),
        ("source", "computational", "AlphaFold", run),
        ("source", "experimental", "", second["id"]),
    ]


def test_lines_claim_the_same_entities_without_a_record(world: World) -> None:
    from iki_server.entities import services

    editor = world.users["editor"]
    before = services.create(
        editor, "acme/protein.Protein", world.project, {"sequence": KINASES[0]}
    ).entity
    taken = services.create(
        editor, "acme/protein.Protein", world.project, {"sequence": KINASES[1], "lims_id": "LIMS-9"}
    ).entity
    clash, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A", f, lims_id="LIMS-1"),
            protein(KINASES[1], "B", f, lims_id="LIMS-2"),
            protein(KINASES[2], "C", f, lims_id="LIMS-3"),
            protein(KINASES[2], "C2", f, lims_id="LIMS-4"),
        ),
    )
    body = finished(world, clash)
    assert body["status"] == "failed"
    problems = {e["pointer"]: e["detail"] for e in body["error"]["errors"]}
    hrid = Entity.objects.get(pk=taken.pk).hrid
    assert problems == {
        "#/creates_file/2/values/lims_id": f"It has the same sequence as {hrid}, whose "
        "lims_id is LIMS-9 already: they'd be one entity, which can't be two records.",
        "#/creates_file/4/values/lims_id": "It has the same sequence as line 3: they'd be one "
        "entity, which can't be two records.",
    }
    run, _ = started(world, lambda f: lines(protein(KINASES[0], "A", f, lims_id="LIMS-1")))
    assert finished(world, run)["status"] == "succeeded"
    (effect,) = seen(world, run)["effects"]
    claimed = Entity.objects.get(pk=before.pk)
    assert (effect["hrid"], effect["kind"]) == (claimed.hrid, "updated")
    (one,) = (
        api_as(world, "editor")
        .get("/entities/lookup", type="acme/protein.Protein", field="lims_id", value="LIMS-1")
        .json()["items"]
    )
    assert one["hrid"] == claimed.hrid


def test_a_reference_to_a_later_file_line_is_still_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(imports, "BATCH_LINES", 1)
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "A", f, organism={"$create": "taxon:9606"}),
            HUMAN,
        ),
    )
    body = finished(world, run)
    assert body["status"] == "failed"
    assert "#/creates_file/2/key" in {e["pointer"] for e in body["error"]["errors"]}
    assert not Entity.objects.filter(type="acme/protein.Protein").exists()


def test_a_creates_files_lines_cant_refer_to_one_another(world: World) -> None:
    run, _ = started(
        world,
        lambda f: lines(
            {**protein(KINASES[0], "A", f), "key": "a"},
            {
                "type": "acme/protein.ProteinStructure",
                "values": {"method": "predicted", "chains": [{"$create": "a"}]},
            },
        ),
    )
    body = finished(world, run)
    assert body["status"] == "failed"
    problems = {e["pointer"]: e["detail"] for e in body["error"]["errors"]}
    refused = (
        "A creates file's lines can't refer to one another: give the creates they refer to in "
        "`creates`, with a `key`, and refer to them with `$create`."
    )
    assert problems["#/creates_file/1/key"] == refused
    assert not Entity.objects.filter(type="acme/protein.Protein").exists()


HUMAN = {
    "type": "iki/core.Organism",
    "key": "taxon:9606",
    "values": {"taxon_id": 9606, "scientific_name": "Homo sapiens"},
    "fills": ["scientific_name"],
}


def test_a_creates_files_lines_refer_to_the_creates_written_before_them(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A million sequences from a few organisms (ADR 0140): the organisms go in `creates`,
    and each line refers to its own by key."""
    monkeypatch.setattr(imports, "BATCH_LINES", 1)
    mouse = {"type": "iki/core.Organism", "key": "taxon:10090", "values": {"taxon_id": 10090}}
    run, _ = started(
        world,
        lambda f: lines(
            *(
                protein(s, f"K{n}", f, organism={"$create": "taxon:9606"})
                for n, s in enumerate(KINASES[:3])
            ),
            protein(KINASES[3], "K3", f, organism={"$create": "taxon:10090"}),
        ),
        creates=[HUMAN, mouse],
    )
    body = finished(world, run)
    assert body["status"] == "succeeded", body.get("error")
    editor = api_as(world, "editor")
    organisms = editor.get("/entities", type="iki/core.Organism").json()["items"]
    entries = {o["values"]["taxon_id"]: o["entry"]["id"] for o in organisms}
    assert sorted(entries) == [9606, 10090]
    found = {
        e["values"]["name"]: e["values"]["organism"]
        for e in editor.get("/entities", type="acme/protein.Protein").json()["items"]
    }
    # A reference to an organism holds its registry entry (ADR 0115).
    assert found == {
        "K0": entries[9606],
        "K1": entries[9606],
        "K2": entries[9606],
        "K3": entries[10090],
    }
    assert not _staged_tables()


def test_a_line_refers_only_to_a_keyed_create(world: World) -> None:
    run, _ = started(
        world,
        lambda f: lines(protein(KINASES[0], "A", f, organism={"$create": "taxon:1"})),
        creates=[HUMAN],
    )
    body = finished(world, run)
    assert body["status"] == "failed"
    problems = {e["pointer"]: e["detail"] for e in body["error"]["errors"]}
    assert set(problems) == {"#/creates_file/1/values/organism"}, problems
    # Nothing was written: not even the organism the lines could have referred to.
    assert not Entity.objects.filter(
        type__in=["acme/protein.Protein", "iki/core.Organism"]
    ).exists()


def test_a_line_refers_to_a_registered_entry_by_its_identity(world: World) -> None:
    """ADR 0324: lines refer to an organism registered before the run by its taxon, and
    one the registry hasn't got fails the import, naming it, with nothing written."""
    from iki_server.entities import services

    human = services.create(
        world.users["editor"], "iki/core.Organism", world.project, {"taxon_id": 9606}
    ).entity
    by_taxon = {"$entry": {"type": "iki/core.Organism", "values": {"taxon_id": 9606}}}
    run, _ = started(
        world,
        lambda f: lines(
            *(protein(s, f"K{n}", f, organism=by_taxon) for n, s in enumerate(KINASES[:2]))
        ),
    )
    body = finished(world, run)
    assert body["status"] == "succeeded", body.get("error")
    found = {
        e["values"]["organism"]
        for e in api_as(world, "editor")
        .get("/entities", type="acme/protein.Protein")
        .json()["items"]
    }
    assert found == {str(Entity.objects.get(pk=human.pk).entry_id)}
    mouse = {"$entry": {"type": "iki/core.Organism", "values": {"taxon_id": 10090}}}
    run, _ = started(world, lambda f: lines(protein(KINASES[3], "K3", f, organism=mouse)))
    body = finished(world, run)
    assert body["status"] == "failed"
    problems = {e["pointer"]: e["detail"] for e in body["error"]["errors"]}
    assert problems == {
        "#/creates_file/1/values/organism": "It refers to the iki/core.Organism with taxon id "
        "10090, which isn't registered: register it first."
    }


def _staged_tables() -> list[Any]:
    """Lines still staged: none, once an import has ended and been cleared."""
    from iki_server.runs.models import ImportLine

    return list(ImportLine.objects.values_list("line", flat=True))


def test_twenty_batches_share_the_chunks_lookups(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.runs.models import ImportLine

    organisms = [
        services.create(
            world.users["editor"], "iki/core.Organism", world.project, {"taxon_id": 9606 + i}
        ).entity
        for i in range(20)
    ]
    run, _ = started(
        world,
        lambda f: lines(
            *(
                protein("MKVLEIC" + letter, f"K{i}", f, organism=str(organism.pk))
                for i, (letter, organism) in enumerate(
                    zip("ACDEFGHIKLMNPQRSTVWY", organisms, strict=True)
                )
            )
        ),
    )

    def stage(batch_size: int) -> tuple[int, list[tuple[Any, ...]]]:
        monkeypatch.setattr(imports, "BATCH_LINES", batch_size)
        with transaction.atomic():
            imported = RunImport.objects.get(run_id=run["id"])
            with (
                contextlib.closing(imports.Reader.of(imported.file, 0)) as reader,
                CaptureQueriesContext(connection) as queries,
            ):
                imports._check_chunk(imported, imported.run, reader)
            assert imported.staged == imported.lines == 20, imported.errors
            lookups = sum(q["sql"].startswith("SELECT") for q in queries)
            # Everything except the new UUID assigned on each attempt.
            rows: list[tuple[Any, ...]] = list(
                ImportLine.objects.order_by("line").values_list(
                    "line",
                    "type",
                    "identity_hash",
                    "parts",
                    "changed",
                    "origin",
                    "parents",
                    "made_with",
                    "date_rules",
                )
            )
            transaction.set_rollback(True)
        return lookups, rows

    assert stage(1) == stage(20)


def test_a_late_error_undoes_the_chunks_copies_and_keeps_problem_order(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(imports, "BATCH_BYTES", 1)
    run, _ = started(
        world,
        lambda f: lines(
            protein(KINASES[0], "Good", f),
            b"",
            plasmid("AAGTCG", "Bad annotation", f, (1, 7)),
            protein("not a protein!", "Bad sequence", f),
        ),
    )
    imported = RunImport.objects.get(run_id=run["id"])
    copied: list[int] = []
    original = imports._copy

    def copy(batch: RunImport, rows: list[tuple[Any, ...]]) -> None:
        original(batch, rows)
        copied.extend(_staged_tables())

    monkeypatch.setattr(imports, "_copy", copy)
    with contextlib.closing(imports.Reader.of(imported.file, 0)) as reader:
        imports._check_chunk(imported, imported.run, reader)
    assert copied == [1]
    assert imported.lines == 4 and imported.staged == 0 and not _staged_tables()
    # Field errors precede rule errors, even when their lines come later.
    assert [e["pointer"] for e in imported.errors] == [
        "#/creates_file/4/values/sequence",
        "#/creates_file/3/values/features",
    ]


def test_an_import_goes_on_from_where_it_was_interrupted(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(imports, "CHUNK_LINES", 3)
    sequences = [f"MKVLEIC{chr(65 + n)}{chr(65 + m)}" for n in range(5) for m in range(4)]
    run, _ = started(world, lambda f: lines(*(protein(s, s, f) for s in sequences)))
    imported = RunImport.objects.get(run_id=run["id"])
    # Its runner stops after two chunks…
    calls = {"n": 0}
    real = imports._check_chunk

    def stops(*args: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("The pod was evicted.")
        real(*args)

    monkeypatch.setattr(imports, "_check_chunk", stops)
    with pytest.raises(RuntimeError):
        imports._advance(imported.pk)
    imported.refresh_from_db()
    assert (imported.lines, imported.staged) == (6, 6)
    monkeypatch.setattr(imports, "_check_chunk", real)
    # …and the next goes on from the third line, not the first.
    body = finished(world, run)
    assert body["status"] == "succeeded", body
    assert len(body["effects"]) == 20
    assert (
        Entity.objects.filter(type="acme/protein.Protein", owner_project__isnull=False).count()
        == 20
    )


@pytest.mark.parametrize("infected", [False, True])
def test_a_staged_import_waits_for_its_first_scan(
    world: World, monkeypatch: pytest.MonkeyPatch, infected: bool
) -> None:
    # A pre-upgrade worker could upload a creates file and stage lines with no scan record.
    read_scan = scan_state.status_for

    def previous_worker(source: Blob | Upload) -> scan_state.ScanStatus:
        return scan_state.ScanStatus(state="clean") if source.size else read_scan(source)

    with monkeypatch.context() as old:
        old.setattr(scan_state, "status_for", previous_worker)
        run, _ = started(world, lambda f: lines(*(protein(s, s, f) for s in KINASES)))
        imported = RunImport.objects.get(run_id=run["id"])
        old.setattr(imports, "CHUNK_LINES", 1)
        old.setattr(imports, "STEP_FOR", 0)
        assert imports._advance(imported.pk) is False
    blob = imported.file.blob
    assert scan_state.status_for(blob).state == "pending"
    run_tasks()
    imported.refresh_from_db()
    assert (imported.staged, imported.failures) == (1, 0)
    assert "being scanned" in imported.job.progress_message
    assert not Entity.objects.filter(type="acme/protein.Protein").exists()

    # Even if the queue exhausts its attempts during an outage, housekeeping
    # recovers the same staged import and preserves its failure budget.
    retry = TaskRecord.objects.get(args=[str(imported.pk)], status="READY")
    assert retry.run_after > timezone.now()
    retry.delete()
    RunImport.objects.filter(pk=imported.pk).update(
        updated_at=timezone.now() - imports.STALLED_AFTER
    )
    assert imports.recover() == 1
    imported.refresh_from_db()
    assert imported.failures == 0

    if infected:
        scan_state.record_result(
            blob, state="infected", scanner="test", signature_version="1", reason="Test-Finding"
        )
    else:
        assert files.scan_source(blob).state == "clean"
    body = finished(world, run)
    if infected:
        assert body["status"] == "failed" and "quarantined" in body["error"]["message"]
        assert not body["effects"]
    else:
        assert body["status"] == "succeeded", body
        assert len(body["effects"]) == len(KINASES)


class WorkerStopped(BaseException):
    """Leave the lease behind without passing through the exception handler."""


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("stage", ["_check_chunk", "_insert"])
def test_three_stops_without_progress_end_the_import(
    world: World, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    from iki_server.audit.models import AuditEvent
    from iki_server.tasks.runner import Runner

    run, _ = started(world, lambda f: lines(protein(KINASES[0], "A", f)))
    imported = RunImport.objects.get(run_id=run["id"])
    attempts = 0
    work = getattr(imports, stage)

    def stopped(*args: Any) -> None:
        nonlocal attempts
        attempts += 1
        work(*args)
        raise WorkerStopped

    monkeypatch.setattr(imports, stage, stopped)
    for number in (1, 2, 3):
        with pytest.raises(WorkerStopped):
            run_tasks()
        imported.refresh_from_db()
        assert imported.failures == number
        assert imported.staged == (0 if stage == "_check_chunk" else 1)
        assert not Entity.objects.filter(type="acme/protein.Protein").exists()
        task = TaskRecord.objects.get(args=[str(imported.pk)], status="RUNNING")
        TaskRecord.objects.filter(pk=task.pk).update(lease_expires_at=timezone.now())
        assert Runner.recover_expired() == 1
        if number == 2:
            # This time the task disappears. Housekeeping has to enqueue a new one.
            task.delete()
            RunImport.objects.filter(pk=imported.pk).update(
                updated_at=timezone.now() - imports.STALLED_AFTER
            )
            assert imports.recover() == 1
        else:
            TaskRecord.objects.filter(pk=task.pk).update(run_after=timezone.now())
        imported.refresh_from_db()
        assert imported.failures == number

    body = finished(world, run)
    assert attempts == 3
    assert body["status"] == "failed"
    assert body["error"]["message"] == (
        "Iki stopped importing these records: its worker stopped three times without saving "
        "any progress. Try a smaller file, or ask whoever runs Iki to check the worker's memory."
    )
    assert not body["effects"] and not _staged_tables()
    # A duplicate delivery cannot charge a fourth attempt or record another stop.
    imports.step(str(imported.pk))
    event = AuditEvent.objects.get(action="run.import_stopped", target_id=run["id"])
    assert event.data["starts_without_progress"] == 3


@pytest.mark.django_db(transaction=True)
def test_a_duplicate_delivery_between_start_and_work_costs_no_attempt(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    run, _ = started(world, lambda f: lines(protein(KINASES[0], "A", f)))
    imported = RunImport.objects.get(run_id=run["id"])
    save = RunImport.save
    deliveries: list[str] = []

    def duplicate() -> str:
        try:
            return imports.step(str(imported.pk))
        finally:
            connection.close()

    def deliver() -> None:
        # The start has committed, so the row lock alone cannot exclude this worker.
        with ThreadPoolExecutor(max_workers=1) as pool:
            deliveries.append(pool.submit(duplicate).result(timeout=15))

    def after_start(self: RunImport, *args: Any, **kwargs: Any) -> None:
        save(self, *args, **kwargs)
        if self.failures == 1 and self.phase == ImportPhase.CHECKING and not self.lines:
            transaction.on_commit(deliver)

    monkeypatch.setattr(RunImport, "save", after_start)
    assert finished(world, run)["status"] == "succeeded"
    assert deliveries == ["busy"]
    imported.refresh_from_db()
    assert imported.failures == 0 and imported.created == 1


def test_a_committed_chunk_resets_the_stop_count(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _ = started(world, lambda f: lines(*(protein(s, s, f) for s in KINASES)))
    imported = RunImport.objects.get(run_id=run["id"])
    monkeypatch.setattr(imports, "CHUNK_LINES", 1)

    def stopped(*args: Any) -> None:
        raise WorkerStopped

    for staged in (1, 2):
        with monkeypatch.context() as crash:
            crash.setattr(imports, "_check_chunk", stopped)
            for _ in range(2):
                with pytest.raises(WorkerStopped):
                    imports.step(str(imported.pk))
        with monkeypatch.context() as single:
            single.setattr(imports, "STEP_FOR", 0)
            assert imports.step(str(imported.pk)) == "continues"
        imported.refresh_from_db()
        assert (imported.staged, imported.failures) == (staged, 0)
    assert finished(world, run)["status"] == "succeeded"


@pytest.mark.parametrize("after_insert", [False, True])
def test_an_import_that_keeps_failing_gives_up(
    world: World, monkeypatch: pytest.MonkeyPatch, after_insert: bool
) -> None:
    run, _ = started(world, lambda f: lines(protein(KINASES[0], "A", f)))

    insert = imports._insert

    def broken(*args: Any) -> None:
        if after_insert:
            insert(*args)
            assert Entity.objects.filter(type="acme/protein.Protein").exists()
        raise RuntimeError("The store is down.")

    monkeypatch.setattr(imports, "_insert" if after_insert else "_check_chunk", broken)
    imported = RunImport.objects.get(run_id=run["id"])
    for _ in range(imports.MAX_FAILURES):
        _step_once(imported)
    body = seen(world, run)
    assert body["status"] == "failed"
    assert body["error"]["code"] == "import_failed"
    assert body["error"]["message"] == (
        "Iki couldn't save the records this run made, so none were added: The store is down."
    )
    assert not body["effects"]
    assert not Entity.objects.filter(type="acme/protein.Protein").exists()


def _step_once(imported: RunImport) -> None:
    from iki_server.tasks.backend import Retry

    with contextlib.suppress(Retry):
        imports.step(str(imported.pk))


def test_cancelling_an_import_writes_nothing(world: World) -> None:
    run, _ = started(world, lambda f: lines(protein(KINASES[0], "A", f)))
    cancelled = api_as(world, "editor").post(f"/runs/{run['id']}/cancel", {})
    assert cancelled.status_code == 200, cancelled.content
    body = finished(world, run)
    assert body["status"] == "cancelled"
    assert not Entity.objects.filter(type="acme/protein.Protein").exists()
    assert not _staged_tables()


def test_an_import_checks_again_when_a_plugin_changes_before_its_written(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _ = started(world, lambda f: lines(protein(KINASES[0], "A", f)))
    imported = RunImport.objects.get(run_id=run["id"])
    imported.schema = "0" * 64  # As if checked against other plugins.
    imported.save()
    body = finished(world, run)
    assert body["status"] == "succeeded", body
    assert len(body["effects"]) == 1


def test_webhooks_hear_of_an_import_once(world: World) -> None:
    from test_webhooks import make

    make(world, "https://lims.example.com/hooks", ["entity.created", "entity.imported"])
    run, _ = started(world, lambda f: lines(*(protein(s, s, f) for s in KINASES)))
    finished(world, run)
    events = list(Delivery.objects.values_list("event", flat=True))
    assert events.count("entity.imported") == 1
    assert "entity.created" not in events


def test_a_creates_file_must_be_the_runs_own_upload(world: World) -> None:
    file_id = stored(world)
    made = launch(api_as(world, "editor"), world.project, {}, IMPORT, params={"file": file_id})
    pod = worker(world)
    job = pod.lease().json()
    answer = pod.report(job, "complete", output=output(creates_file=file_id)).json()
    assert answer["run_status"] == "failed"
    assert answer["errors"] == [
        {
            "pointer": "#/creates_file",
            "detail": "Give a file this run uploaded, once it's ready.",
        }
    ]
    assert ActionRun.objects.get(pk=made.json()["id"]).status == "failed"


def test_a_line_is_plainly_a_create_only_when_the_schema_says_so() -> None:
    from iki_spec import schemas

    file_id = "0193a0b4-0000-7000-8000-000000000000"
    cases: list[Any] = [
        protein(KINASES[0], "A", file_id),
        {"type": "acme/protein.Protein", "values": {}},
        {"type": "acme/protein.Protein", "values": {}, "derived_from": ["a", "a"]},
        {"type": "acme/protein.Protein", "values": {}, "derived_from": "a"},
        {"type": "acme/protein.Protein", "values": []},
        {"type": "Protein", "values": {}},
        {"type": "acme/protein.Protein"},
        {"type": "acme/protein.Protein", "values": {}, "origin": None},
        {"type": "acme/protein.Protein", "values": {}, "origin": {"source": "x"}},
        {"type": "acme/protein.Protein", "values": {}, "origin": {"source": "", "id": "x"}},
        {"type": "acme/protein.Protein", "values": {}, "origin": {"source": "s" * 101, "id": "x"}},
        {
            "type": "acme/protein.Protein",
            "values": {},
            "origin": {"source": "s", "id": "x", "url": "http://a"},
        },
        {
            "type": "acme/protein.Protein",
            "values": {},
            "origin": {"source": "s", "id": "x", "sha256": "A" * 64},
        },
        {
            "type": "acme/protein.Protein",
            "values": {},
            "origin": {"source": "s", "id": "x", "file": 1},
        },
        {
            "type": "acme/protein.Protein",
            "values": {},
            "origin": {"source": "s", "id": "x", "more": 1},
        },
        {
            "type": "acme/protein.Protein",
            "values": {},
            "origin": {
                "source": "s",
                "id": "x",
                "url": "https://a",
                "version": "1",
                "retrieved_at": "2026-11-11T00:00:00Z",
            },
        },
        [],
        "x",
    ]
    for case in cases:
        if imports._plainly_a_create(case):
            assert not schemas.check("run-output", case, part="create"), case


def test_the_last_line_can_fill_the_limit_without_a_newline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from io import BytesIO

    assert imports.MAX_LINE == 32 * 1024**2
    monkeypatch.setattr(imports, "MAX_LINE", 4)
    monkeypatch.setattr(imports, "READ_BLOCK", 3)
    # Four bytes of UTF-8 across two blocks.
    data = "a\nµµ".encode()
    monkeypatch.setattr(file_storage, "open_object", lambda *_: BytesIO(data))
    with contextlib.closing(imports.Reader("rows", "", len(data), 0)) as reader:
        assert list(reader.lines()) == [(1, b"a"), (2, "µµ".encode())]
        assert reader.offset == len(data)


@pytest.mark.parametrize("ending", [b"\n", b""])
@pytest.mark.parametrize("block", [64, 512, 4096])
def test_an_oversized_line_is_refused_before_parsing(
    world: World, monkeypatch: pytest.MonkeyPatch, ending: bytes, block: int
) -> None:
    monkeypatch.setattr(imports, "MAX_LINE", 512)
    monkeypatch.setattr(imports, "READ_BLOCK", block)
    monkeypatch.setattr(imports, "CHUNK_LINES", 1)

    def data(file_id: str) -> bytes:
        # Accept exactly the limit. The blank line still counts after resuming.
        first = json.dumps(protein(KINASES[0], "A", file_id)).encode().ljust(512)
        assert len(first) == 512
        # Invalid JSON would give a different problem if the parser saw it.
        return first + b"\n\n" + b"!" * 513 + ending

    run, _ = started(world, data)
    body = finished(world, run)
    assert body["status"] == "failed"
    assert body["error"]["errors"] == [
        {
            "pointer": "#/creates_file/3",
            "detail": "Line 3 is over the 32 MiB limit for one line. "
            "Attach large data to the run as a file instead.",
        }
    ]
    assert not Entity.objects.filter(type="acme/protein.Protein").exists()
    assert not _staged_tables()


def test_lines_split_across_reads_and_chunks_arrive_whole(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(imports, "READ_BLOCK", 7)
    monkeypatch.setattr(imports, "CHUNK_LINES", 2)
    sequences = [f"MKVLEIC{chr(65 + n)}" for n in range(9)]
    run, _ = started(
        world,
        # The last line has no newline: it counts all the same.
        lambda f: lines(*(protein(s, s, f) for s in sequences)).removesuffix(b"\n"),
    )
    body = finished(world, run)
    assert body["status"] == "succeeded", body
    names = [
        api_as(world, "editor").get(f"/entities/{e['hrid']}").json()["values"]["name"]
        for e in body["effects"]
    ]
    assert names == sequences
    imported = RunImport.objects.get(run_id=run["id"])
    assert (imported.lines, imported.offset) == (9, imported.size)


@pytest.mark.parametrize("batch_size", [1, 2])
def test_a_record_too_large_to_store_reports_its_file_line_only(
    world: World, monkeypatch: pytest.MonkeyPatch, batch_size: int
) -> None:
    from structlog.testing import capture_logs

    monkeypatch.setattr(imports, "BATCH_LINES", batch_size)
    marker = "LAB-PRIVATE-SAMPLE"
    run, _ = started(
        world,
        lambda f: lines(protein(KINASES[0], "First", f), b"", protein(KINASES[1], marker, f)),
    )
    # Exercise a real COPY with PostgreSQL's size error at a small threshold.
    # The third file line can land first or second in a COPY.
    with connection.cursor() as cursor:
        cursor.execute("""
            CREATE FUNCTION pg_temp.limit_parts() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF NEW.line = 3 THEN
                RAISE EXCEPTION 'total size of jsonb object elements exceeds'
                    ' the maximum of 268435455 bytes'
                    USING ERRCODE = '54000', DETAIL = NEW.parts::text;
              END IF;
              RETURN NEW;
            END $$
        """)
        cursor.execute("""
            CREATE TRIGGER limit_parts BEFORE INSERT ON iki_import_line
            FOR EACH ROW EXECUTE FUNCTION pg_temp.limit_parts()
        """)
    with capture_logs() as logs:
        body = finished(world, run)
    imported = RunImport.objects.get(run_id=run["id"])
    task = TaskRecord.objects.get(task_path__endswith="import_creates")
    assert marker not in str((logs, task.errors, body, imported.job.error, imported.errors))
    assert body["status"] == "failed"
    assert task.attempts == 1 and not task.errors
    assert body["error"]["errors"] == [
        {
            "pointer": "#/creates_file/3",
            "detail": "Line 3's record is too large to store (over 256 MiB once expanded).",
        }
    ]
    assert not body["effects"] and not _staged_tables()


def test_an_import_retry_keeps_database_errors_out_of_history(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from django.db import OperationalError
    from structlog.testing import capture_logs

    marker = "LAB-PRIVATE-RETRY"
    run, _ = started(world, lambda f: lines(protein(KINASES[0], marker, f)))

    def unavailable(*args: Any) -> None:
        raise OperationalError(marker)

    monkeypatch.setattr(imports, "_insert", unavailable)
    task = TaskRecord.objects.get(task_path__endswith="import_creates")
    with capture_logs() as logs:
        for _ in range(imports.MAX_FAILURES):
            TaskRecord.objects.filter(pk=task.pk).update(run_after=timezone.now())
            run_tasks()
    task.refresh_from_db()
    body = seen(world, run)
    assert body["status"] == "failed"
    assert marker not in str(
        (logs, task.errors, body, RunImport.objects.get(run_id=run["id"]).job.error)
    )
    assert task.errors and any(record["event"] == "task_will_retry" for record in logs)
    assert "database" in body["error"]["message"]


def test_a_file_match_uses_the_current_policy_and_the_launchers_reason(world: World) -> None:
    from iki_server.org.services import set_project_regulated

    def line(name: str) -> Any:
        return lambda f: lines(protein(KINASES[0], name, f, lims_id="LIMS-1"))

    first, _ = started(world, line("A"))
    assert finished(world, first)["status"] == "succeeded"
    change, _ = started(world, line("B"))
    set_project_regulated(world.project, True, by=world.users["admin"], reason="Release testing")
    failed = finished(world, change)
    assert failed["status"] == "failed" and "saved value" in str(failed), failed
    entity = Entity.objects.get(type="acme/protein.Protein", owner_project=world.project)
    assert entity.revision == 1
    reason = "Corrected the LIMS name"
    retry, _ = started(world, line("B"), reason=reason)
    assert finished(world, retry)["status"] == "succeeded"
    assert entity.revisions.get(number=2).reason == reason
