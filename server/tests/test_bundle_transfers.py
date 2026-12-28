"""What a bundle keeps of a record's revisions and a run's provenance, through an import and
on to the next deployment (ADR 0096, ADR 0138, ADR 0148): the identity a record was first
given, the entry it moved from, its fields in their names now, the registry entry revisions
a run read, the image it ran in, and where it ran first."""

import contextlib
import tarfile
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from org_world import World
from test_bundle_imports import (
    PUBLIC,
    SOURCE,
    _UndoError,
    applied,
    bundle_of,
    made_at,
    protein,
    ran,
    reading_runs,
    same_people,
    upload,
    world,
)
from test_registries import registrar

from iki_server.bundles import export
from iki_server.bundles.models import ImportedEvent
from iki_server.entities import comments, entries, services
from iki_server.entities.history import FieldNames
from iki_server.entities.models import CommentAnchor, Entity, Revision
from iki_server.entities.values import shape
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.plugins.models import HistoryChange
from iki_server.runs import services as runs
from iki_server.runs.models import ActionRun, RunInput
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db

__all__ = ["world"]

PROTEIN = "acme/protein.Protein"
#: Lab B, where Lab A's work was imported before it moved on.
RELAY = "Lab B"
IMAGE = "registry.example.org/structural/python@sha256:" + "b" * 64


def imported(world: World, path: Path) -> dict[str, Any]:
    api = Api(world.browser("admin"))
    made = upload(api, world.project, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    done: dict[str, Any] = applied(api, made)
    assert done["state"] == "applied", done
    return done


def revisions(path: Path, record: str) -> dict[int, dict[str, Any]]:
    """A record's revision lines in a bundle, by number."""
    lines = reading.read(path, {}, limit=1024**3).lines("entity-history.ndjson")
    return {r["revision"]["number"]: r["revision"] for r in lines if r["record"] == record}


def members(path: Path) -> bytes:
    with tarfile.open(path) as tar:
        return b"".join(
            found.read()
            for m in tar.getmembers()
            if m.isfile() and (found := tar.extractfile(m)) is not None
        )


def test_a_run_keeps_the_entry_revisions_it_read_and_the_image_it_ran_in(
    world: World, tmp_path: Path
) -> None:
    kept: dict[str, Any] = {}

    def elsewhere() -> list[Any]:
        read = protein(world, "MKTAYIAKQRQISFVKSHFSRQ", name="ABL1 SH3")
        made = protein(world, "MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQ", name="ABL1 SH3, extended")
        run = ran(world, made, read, hrid="RUN-009201", entry_revision=1)
        ActionRun.objects.filter(pk=run.pk).update(
            environment_image=IMAGE, environment_image_pull_secret="structural-registry-pull"
        )
        run.jobs.update(secrets=["UNIPROT_TOKEN"], worker_labels=["gpu", "a100"], log_size=70000)
        entry = Revision.objects.get(entity_id=read.entry_id, number=1)
        kept.update(entry=str(read.entry_id), revision=str(entry.pk))
        return [made, read]

    path = bundle_of(world, tmp_path, elsewhere, source=SOURCE)
    (line,) = reading_runs(path)
    assert line["environment_image"] == IMAGE
    (given,) = line["inputs"]
    assert given["entry"] == {"id": kept["entry"], "revision": 1, "revision_id": kept["revision"]}
    (attempt,) = line["attempts"]
    assert attempt["secrets"] == ["UNIPROT_TOKEN"]
    assert attempt["worker_labels"] == ["gpu", "a100"]
    # More than its log: past the limit its worker's bytes were counted, not kept.
    assert attempt["log_size"] == 70000 > len(attempt["log"])
    assert (attempt["resumed_from"], attempt["resumes"]) == (None, None)
    # The secret the image was pulled with stays where it ran.
    assert b"structural-registry-pull" not in members(path)

    same_people(world)
    imported(world, path)
    run = ActionRun.objects.get(pk=line["id"])
    assert (run.environment_image, run.environment_image_pull_secret) == (IMAGE, "")
    assert RunInput.objects.get(run=run).entry_revision == 1
    assert "unpinned" not in run.imported
    job = run.jobs.get()
    assert (job.secrets, job.worker_labels, job.log_size) == (
        ["UNIPROT_TOKEN"],
        ["gpu", "a100"],
        70000,
    )


def test_a_run_that_read_an_entry_revision_no_history_here_holds_isnt_reproduced(
    world: World, tmp_path: Path
) -> None:
    sequence = "MGSSHHHHHHSSGLVPRGSHMASMTGGQQMGRGS"

    def elsewhere() -> list[Any]:
        read = protein(world, sequence, name="His-tagged construct")
        made = protein(world, sequence + "KLAAALEHHHHHH", name="His-tagged, both ends")
        ran(world, made, read, hrid="RUN-009202", entry_revision=1)
        return [made, read]

    path = bundle_of(world, tmp_path, elsewhere, source=SOURCE)
    (line,) = reading_runs(path)
    # The same construct is registered here already, through another project: the record
    # comes as a record of that entry, whose history is this deployment's, not Lab A's.
    admin = world.users["admin"]
    other = Project.objects.create(team=world.team, name="Expression constructs")
    ProjectMembership.objects.create(project=other, user=admin, role=ProjectRole.ADMIN)
    here: Any = services.create(admin, PROTEIN, other, {"sequence": sequence}).entity
    same_people(world)
    imported(world, path)
    run = ActionRun.objects.get(pk=line["id"])
    read = RunInput.objects.get(run=run)
    assert Entity.objects.get(pk=read.entity_id).entry_id == here.entry_id
    assert read.entry_revision is None
    assert [u["name"] for u in run.imported["unpinned"]] == ["protein"]
    with pytest.raises(Refused, match="can't be reproduced exactly here"):
        runs.reproduce(admin, run, reason="Check the construct's properties")


def test_a_revision_keeps_what_was_submitted_and_the_entry_its_record_moved_from(
    world: World, tmp_path: Path
) -> None:
    admin = world.users["admin"]
    other = Project.objects.create(team=world.team, name="Kinase constructs")
    ProjectMembership.objects.create(project=other, user=admin, role=ProjectRole.ADMIN)
    wrong = "MKKGHHHHHHGSAVTLEQ"
    # The mistyped entry is registered here too, through another project's record of it.
    mistyped: Any = services.create(admin, PROTEIN, other, {"sequence": wrong}).entity
    kept: dict[str, Any] = {}

    def elsewhere() -> list[Any]:
        registrar(world, "admin")
        # Typed in lower case: the same entry, its identity kept as given.
        record = protein(world, wrong.lower(), name="SH2 construct")
        assert record.entry_id == mistyped.entry_id
        right: Any = services.create(
            admin, PROTEIN, other, {"sequence": "MKKGHHHHHHGSAVTLEQQ"}
        ).entity
        old = Entity.objects.get(pk=mistyped.entry_id)
        entries.supersede(
            admin,
            old,
            Entity.objects.get(pk=right.entry_id),
            expected_revision=old.revision,
            reason="The sequencing run shows a final glutamine",
        )
        record = Entity.objects.get(pk=record.pk)
        entries.move(
            admin, record, expected_revision=record.revision, reason="To the sequenced entry"
        )
        kept["record"] = str(record.pk)
        return [Entity.objects.get(pk=record.pk)]

    path = bundle_of(world, tmp_path, elsewhere, source=SOURCE)
    lines = revisions(path, kept["record"])
    assert lines[1]["submitted"] == {"sequence": wrong.lower()}
    moved = max(lines)
    assert lines[moved]["moved_from"] == str(mistyped.entry_id)

    same_people(world)
    imported(world, path)
    first = Revision.objects.get(entity_id=kept["record"], number=1)
    assert first.submitted == {"sequence": wrong.lower()}
    last = Revision.objects.get(entity_id=kept["record"], number=moved)
    assert last.moved_from_id == mistyped.entry_id


def test_a_revision_is_read_in_its_fields_names_now(world: World, tmp_path: Path) -> None:
    admin = world.users["admin"]
    part = next(p.name for p in shape(PROTEIN).parts if not p.entry and "name" in p.fields)
    rename = {
        "plugin": "acme/protein",
        "kind": "rename",
        "part": part,
        "name": "name",
        "to": "title",
    }
    kept: dict[str, Any] = {}

    def elsewhere() -> list[Any]:
        record = protein(world, "MSDNGPQNQRNAPRITFGGP", name="N protein")
        services.update(admin, record, {"name": "N protein, full length"}, expected_revision=1)
        # A migration of the plugin's renamed the field since the revision was written.
        HistoryChange.objects.create(**rename)
        kept["record"] = str(record.pk)
        return [Entity.objects.get(pk=record.pk)]

    path = bundle_of(world, tmp_path, elsewhere, source=SOURCE)
    line = revisions(path, kept["record"])[2]
    # As it was written, with its name now beside it.
    assert (line["changed_fields"], line["renamed"]) == (["name"], {"name": "title"})

    # The same migration ran here: the type's schema is the source's.
    HistoryChange.objects.create(**rename)
    same_people(world)
    imported(world, path)
    second = Revision.objects.get(entity_id=kept["record"], number=2)
    assert second.changed_fields == ["title"]
    assert FieldNames.for_type(PROTEIN).changed(second) == ["title"]


def test_a_run_keeps_where_it_ran_first_through_two_moves(
    world: World, tmp_path: Path, settings: Any
) -> None:
    settings.IKI_BUNDLE_TRUSTED_KEYS = {**settings.IKI_BUNDLE_TRUSTED_KEYS, RELAY: (PUBLIC,)}
    admin = world.users["admin"]
    other = Project.objects.create(team=world.team, name="Kinase screens")
    ProjectMembership.objects.create(project=other, user=admin, role=ProjectRole.ADMIN)

    def at_lab_a() -> list[Any]:
        read = services.create(admin, PROTEIN, other, {"sequence": "MSGPRAGFYRQELNKTVWEV"}).entity
        made = protein(world, "MSGPRAGFYRQELNKTVWEVPERYQNLSPVGSGAYG", name="p38 alpha")
        ran(world, made, read, hrid="RUN-009301")
        comments.open_thread(
            Revision.objects.get(entity=made, number=1),
            admin,
            anchor=CommentAnchor.ENTITY,
            block_id=None,
            row_id=None,
            body="Is this the construct with the T106M mutation?",
        )
        return [made]

    first = bundle_of(world, tmp_path, at_lab_a, source=SOURCE)
    (line,) = reading_runs(first)
    made = line["effects"][0]["entity"]
    same_people(world)
    second = tmp_path / "from-lab-b.tar.gz"
    kept: dict[str, Any] = {}
    with contextlib.suppress(_UndoError), transaction.atomic(), made_at(RELAY):
        # Lab B has a run of that HRID: the one it imports is renumbered there.
        own = protein(world, "MKLABBOWNWORK", name="Lab B's own")
        ran(world, own, own, hrid="RUN-009301")
        imported(world, first)
        kept["hrid"] = ActionRun.objects.get(pk=line["id"]).hrid
        export.write(
            world.project,
            [Entity.objects.get(pk=made)],
            second,
            by=admin,
            reason="The p38 work moves to the screening site",
            selection="p38 alpha",
        )
        raise _UndoError
    assert kept["hrid"] != "RUN-009301"

    (relayed,) = reading_runs(second)
    assert relayed["hrid"] == kept["hrid"]
    origin = relayed["origin"]
    assert (origin["deployment"], origin["hrid"], origin["through"]) == (SOURCE, "RUN-009301", [])
    assert [i["name"] for i in origin["inputs"]] == ["protein"]
    assert [r["input"] for r in origin["lineage"]] == ["protein"]

    # And here a run has the HRID it had at Lab B.
    own = protein(world, "MKLABCOWNWORK", name="Our own")
    ran(world, own, own, hrid=kept["hrid"])
    done = imported(world, second)
    run = ActionRun.objects.get(pk=line["id"])
    assert run.hrid != kept["hrid"]
    facts = run.imported
    assert (facts["from"], facts["hrid"]) == (SOURCE, "RUN-009301")
    relay_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"https://{RELAY}.example.org/"))
    assert facts["through"] == [
        {"deployment": RELAY, "deployment_id": relay_id, "hrid": kept["hrid"]}
    ]
    assert [i["name"] for i in facts["inputs"]] == ["protein"]
    assert [r["input"] for r in facts["lineage"]] == ["protein"]
    shown = Api(world.browser("admin")).get(f"/runs/{run.hrid}").json()["imported"]
    assert (shown["deployment"], shown["hrid"]) == (SOURCE, "RUN-009301")
    assert [i["name"] for i in shown["inputs_elsewhere"]] == ["protein"]

    # The events Lab A recorded come as Lab B kept them, naming Lab A by label and ID.
    call_command("verify_imported_history", done["id"])
    event = ImportedEvent.objects.filter(bundle_import_id=done["id"], origin=SOURCE).first()
    assert event is not None and event.origin_id
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute(
            "ALTER TABLE iki_bundle_imported_event DISABLE TRIGGER iki_history_no_change"
        )
        cursor.execute(
            "UPDATE iki_bundle_imported_event SET origin_id = %s WHERE id = %s",
            [relay_id, event.pk],
        )
        cursor.execute("ALTER TABLE iki_bundle_imported_event ENABLE TRIGGER iki_history_no_change")
    with pytest.raises(CommandError, match="fields aren't what the line says"):
        call_command("verify_imported_history", done["id"])
