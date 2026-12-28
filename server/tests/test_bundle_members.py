"""A bundle's optional members (ADR 0378): written, read, planned and applied for every member
that registers, while a bundle without one still imports.

The member here is the tests' own, bench notes on records, so the mechanism is proved
without a member Iki doesn't have. Its line schema is added to ``bundle/v2`` for the test.
"""

import contextlib
import copy
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.core.management import call_command
from django.db import connection
from org_world import World
from test_bundle_imports import applied, bundle_of, protein, upload, world

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.audit.models import Agent, AuditEvent
from iki_server.bundles import export, members
from iki_server.core import identity
from iki_server.entities.models import Entity
from iki_spec import schemas
from iki_spec.bundles import reading

pytestmark = pytest.mark.django_db
__all__ = ["world"]

#: The note's line, as a member's ``$def`` in ``bundle/v2``.
NOTE = {
    "type": "object",
    "required": ["entity", "author", "agent", "text"],
    "properties": {
        "entity": {"$ref": "#/$defs/uuid"},
        "author": {"$ref": "#/$defs/uuid"},
        "agent": {"anyOf": [{"$ref": "#/$defs/uuid"}, {"type": "null"}]},
        "text": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}


@dataclass
class BenchNotes:
    """A member of the tests' own: a note on a record, by someone who isn't its author."""

    #: What to write for each record, by its ID: who, through which agent, and the note.
    written: dict[uuid.UUID, tuple[User, Agent | None, str]] = field(default_factory=dict)
    exported_whole: list[bool] = field(default_factory=list)
    #: What applying wrote: each note's record, who and what it's by here, and its text.
    applied: list[dict[str, Any]] = field(default_factory=list)

    def export(self, context: members.Exporting) -> Iterator[dict[str, Any]]:
        self.exported_whole.append(context.whole_project)
        for entity in sorted(context.entities):
            if entity not in self.written:
                continue
            author, agent, text = self.written[entity]
            context.people.add(author.pk)
            if agent is not None:
                context.agents.add(agent.pk)
            yield {
                "entity": str(entity),
                "author": str(author.pk),
                "agent": str(agent.pk) if agent else None,
                "text": text,
            }

    def plan(self, context: members.Planning) -> dict[str, Any]:
        add = held = 0
        for line in context.lines():
            fate = context.fate(line["entity"])
            action = "add" if fate in ("new", "update") else "leave"
            add, held = (add + 1, held) if action == "add" else (add, held + 1)
            context.decisions[line["entity"]] = {"label": line["text"][:40], "action": action}
        return {"add": add, "leave": held}

    def apply(self, context: members.Applying) -> dict[str, int]:
        for line in context.lines():
            if context.decisions[line["entity"]]["action"] != "add":
                continue
            self.applied.append(
                {
                    "entity_here": Entity.objects.filter(pk=line["entity"]).exists(),
                    "in_transaction": connection.in_atomic_block,
                    "author": context.user(line["author"]),
                    "agent": context.agent(line["agent"]),
                    "text": line["text"],
                }
            )
        return {"added": len(self.applied)}

    @contextlib.contextmanager
    def registered(self) -> Iterator[members.Member]:
        """The member registered, and its line schema in ``bundle/v2``, until the block ends."""
        extended = copy.deepcopy(schemas.load("bundle"))
        extended["$defs"]["benchNote"] = NOTE
        extended["properties"]["counts"]["properties"]["notes"] = {"$ref": "#/$defs/count"}
        load = schemas.load
        member = members.Member(
            name="notes", line="benchNote", export=self.export, plan=self.plan, apply=self.apply
        )
        before = members.registered()
        schemas.load = lambda name, version=None: extended if name == "bundle" else load(name)
        _forget_schemas()
        members.register(member)
        try:
            yield member
        finally:
            members._registered[:] = before
            schemas.load = load
            _forget_schemas()


def _forget_schemas() -> None:
    schemas.registry.cache_clear()
    schemas._validator.cache_clear()


@pytest.fixture
def notes() -> BenchNotes:
    return BenchNotes()


def technician() -> tuple[User, Agent]:
    """Someone at the source who notes things on records they didn't make, through their
    notebook's sync."""
    person = User.objects.create_user("priya.raman@lab-a.example", "Priya Raman")
    info = audit.AgentInfo(client_id="bench-notebook-sync", client_name="Bench notebook sync")
    agent = Agent.objects.create(
        key=info.key(), client_id=info.client_id, client_name=info.client_name
    )
    return person, agent


def test_a_members_lines_go_with_the_people_and_agents_they_name(
    world: World, notes: BenchNotes, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def made_there() -> list[Any]:
        prep = protein(world, "MKTAYIAKQRQISFVKSHFSRQ", name="pKD46 lambda Red recombinase")
        priya, sync = technician()
        notes.written[prep.pk] = (priya, sync, "Lot number missing from the plasmid prep label")
        return [prep]

    with notes.registered():
        path = bundle_of(world, tmp_path, made_there)
        bundle = reading.read(path, {}, limit=1024**3)
        assert bundle.manifest["counts"]["notes"] == 1
        assert "notes.ndjson" in {m["path"] for m in bundle.manifest["members"]}
        (line,) = bundle.lines("notes.ndjson")
        assert line["text"] == "Lot number missing from the plasmid prep label"
        people = {p["id"]: p["email"] for p in bundle.lines("people.ndjson")}
        assert people[line["author"]] == "priya.raman@lab-a.example"
        (agent,) = bundle.lines("agents.ndjson")
        assert agent["id"] == line["agent"] and agent["client_name"] == "Bench notebook sync"
        assert notes.exported_whole == [False]

        call_command("verify_bundle", str(path))
        said = capsys.readouterr().out
        # After every member Iki has, which this bundle has none of.
        assert "Also: entries 1, runs 0, signatures 0, " in said and ", notes 1.\n" in said

        api = Api(world.browser("admin"))
        made = upload(api, world.project, path)
        assert made["state"] == "planned", made
        assert made["plan"]["sections"]["notes"] == {"add": 1, "leave": 0}
        assert made["plan"]["applicable"] is True
        done = applied(api, made)
        assert done["state"] == "applied", done

    (note,) = notes.applied
    # Written in the import's transaction, after the records it's about.
    assert note["entity_here"] and note["in_transaction"]
    assert note["text"] == "Lot number missing from the plasmid prep label"
    # Nobody here has her email: she's a placeholder, as every unmatched author is.
    assert note["author"].imported_identity["email"] == "priya.raman@lab-a.example"
    assert note["author"].imported_from == identity.label() and not note["author"].is_active
    assert note["agent"].client_name == "Bench notebook sync"
    imported = AuditEvent.objects.get(action="bundle.imported")
    assert imported.data["notes"] == {"added": 1}


def test_a_member_is_told_when_the_whole_project_goes(
    world: World, notes: BenchNotes, tmp_path: Path
) -> None:
    passage = protein(world, "MDDDIAALVVDNGSGMCKAGFAGDD", name="HEK293 passage 12 actin")
    priya, _ = technician()
    notes.written[passage.pk] = (priya, None, "Mycoplasma test due before passage 15")
    with notes.registered():
        export.write(
            world.project,
            None,
            tmp_path / "project.tar.gz",
            by=world.users["admin"],
            reason="Moving to the institute's Iki",
            selection="The whole project",
        )
    assert notes.exported_whole == [True]


def test_a_bundle_without_a_member_reads_plans_and_applies(
    world: World, notes: BenchNotes, tmp_path: Path
) -> None:
    # Made before the member existed.
    path = bundle_of(world, tmp_path, lambda: [protein(world, "MSKGEELFTGVVPILVELDGDV")])
    with notes.registered():
        bundle = reading.read(path, {}, limit=1024**3)
        assert "notes" not in bundle.manifest["counts"]
        assert list(bundle.lines("notes.ndjson")) == []
        api = Api(world.browser("admin"))
        made = upload(api, world.project, path)
        assert made["plan"]["sections"]["notes"] == {"add": 0, "leave": 0}
        assert made["plan"]["applicable"] is True
        assert applied(api, made)["state"] == "applied"
    assert notes.applied == []
    assert AuditEvent.objects.get(action="bundle.imported").data["notes"] == {"added": 0}


def test_a_members_name_is_its_own() -> None:
    def nothing(_: Any) -> Any:
        return {}

    for taken in ("entities", "people"):
        with pytest.raises(ValueError, match=f"named {taken} already"):
            members.register(members.Member(taken, "entity", nothing, nothing, nothing))


def test_every_member_has_its_line_schema_and_count() -> None:
    bundle = schemas.load("bundle")
    readme = (Path(__file__).parents[2] / "spec" / "README.md").read_text()
    for member in members.registered():
        assert member.line in bundle["$defs"], member.name
        assert member.name in bundle["properties"]["counts"]["properties"], member.name
        assert member.path in readme, member.name


def test_importing_folders_first_keeps_the_declared_order(monkeypatch: pytest.MonkeyPatch) -> None:
    declared = members.registered()
    pair = [m for m in declared if m.name in {"folders", "folder-placements"}]
    assert [m.name for m in pair] == ["folders", "folder-placements"]
    monkeypatch.setattr(members, "_registered", pair + [m for m in declared if m not in pair])
    result = members.registered()
    assert result[0].name == "audit"
    assert result == declared
