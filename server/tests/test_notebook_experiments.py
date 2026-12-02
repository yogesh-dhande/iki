"""Notebook evidence and a domain-specific subtype use the core entry and revision path."""

import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from typing import cast

import pytest
from api_client import Api
from django.core.exceptions import PermissionDenied
from django.db import connection
from first_party_dependencies import PLUGINS, build_order
from org_world import World, build_world
from test_notebook_entries import (
    AUTHOR,
    QA,
    REVIEWER,
    checkpoint,
    choose,
    draft_path,
    fixture_file,
    make,
    prose,
    response,
    section,
)
from test_plugin_migrations import database, django, iki, made, migrate, sync
from test_signatures import begin, ready, signed
from test_signatures import evidence as authenticated
from test_states import roles

from iki_server.amounts import services as amounts
from iki_server.amounts.models import Amount, Movement
from iki_server.entities import notebooks, services
from iki_server.entities.models import Entity
from iki_server.graph.models import Edge
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.signatures.models import Status
from iki_server.signatures.services import finish, verify

__all__ = ["database"]


def test_notebook_draws_and_domain_subtypes(tmp_path: Path, database: str) -> None:
    plugin = tmp_path / "bench"
    (plugin / "types").mkdir(parents=True)
    (plugin / "plugin.yaml").write_text(
        "apiVersion: iki/v1\n"
        "kind: Plugin\n"
        "name: acme/bench\n"
        "version: 0.1.0\n"
        "title: Bench records\n"
        "iki: '>=0.1'\n"
    )
    (plugin / "types" / "instrument_notebook.yaml").write_text(
        "apiVersion: iki/v1\n"
        "kind: EntityType\n"
        "name: InstrumentNotebook\n"
        "extends: iki/core.NotebookEntry\n"
        "label: Instrument notebook\n"
        "schema_version: 1\n"
        "hrid: {prefix: ACIN}\n"
        "fields:\n"
        "  instrument_code: {type: string, max_length: 20, required: true}\n"
    )
    made(plugin, cwd=tmp_path)
    build = tmp_path / "build"
    plugins = build_order(PLUGINS / "lots", PLUGINS / "protein")
    built = iki("plugin", "build", *plugins, plugin, "--output", build, cwd=tmp_path)
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(build, database)
    sync(build, database)
    checked = django(
        build,
        database,
        "-c",
        "import django; django.setup(); from test_notebook_experiments import exercise; exercise()",
    )
    assert checked.returncode == 0, checked.stdout + checked.stderr


def exercise() -> None:
    world = build_world()
    ready(world)
    roles(world, editor=(AUTHOR,), admin=(REVIEWER, "iki/lots.qa"), viewer=(QA,))
    choose(world, "research")
    author = Api(world.browser("editor"))
    reviewer = Api(world.browser("admin"))
    editor = world.users["editor"]
    made_result = services.create(
        editor,
        "iki/protein.Protein",
        world.project,
        {"name": "Synthetic result", "sequence": "GSAG"},
    ).entity
    result = cast("Entity", made_result)
    attachment = fixture_file(world, "text/plain", "a")
    made_lot = services.create(
        editor,
        "iki/lots.GenericLot",
        world.project,
        {
            "of": str(result.pk),
            "unit": "mg",
            "source": "bought",
            "certificates": [str(attachment.pk)],
        },
        amount={"value": "2", "unit": "mg"},
    ).entity
    lot = cast("Entity", made_lot)
    experiment = make(
        world,
        title="Synthetic experiment",
        entry_kind="experiment",
        eln_id="ELN-42",
        eln_url="https://eln.example.org/records/42",
        eln_revision="entry-v3",
        protocol_id="SOP-7",
        protocol_revision="2",
        body=[
            section("Observations"),
            prose("Synthetic observations"),
            {"kind": "mention", "record_id": str(lot.pk)},
            {"kind": "file", "file": str(attachment.pk), "caption": "Readings"},
            {"kind": "record", "record_id": str(result.pk)},
        ],
    )
    target = Entity.objects.get(pk=experiment["id"])
    draw = amounts.Given(Decimal("0.25"), "mg")
    with pytest.raises(amounts.Wrong, match="quarantined"):
        amounts.draw(editor, lot, draw, used_in=target)
    assert not Movement.objects.filter(used_in=target).exists()
    signed(world, "admin", str(lot.pk), "released", field="disposition")
    lot.refresh_from_db()
    concurrent_draws(world, result)
    denied_draws(world, lot, draw)

    url = draft_path(experiment)
    checkpoint(author, url, response(author.get(url + "/draft")), "sign")
    pending = begin(world, "admin", str(target.pk), "witnessed", field="review")
    movement = amounts.draw(editor, lot, draw, used_in=target)
    assert finish(pending, authenticated(world, "admin")).status == Status.FAILED
    checkpoint(author, url, response(author.get(url + "/draft")), "sign")
    signature = signed(world, "admin", str(target.pk), "witnessed", field="review").signature
    assert signature is not None and all(check.ok for check in verify(signature))
    content = json.loads(signature.content)
    values = content["values"]
    assert (values["eln_id"], values["eln_revision"]) == ("ELN-42", "entry-v3")
    assert (values["protocol_id"], values["protocol_revision"]) == ("SOP-7", "2")
    assert content["files"] == {str(attachment.pk): attachment.sha256}
    assert values["body"][2]["record_id"] == str(lot.pk)
    assert values["body"][4]["record_revision"] == result.revision
    (receipt,) = values["material_draws"]
    assert receipt["record"] == str(lot.pk) and receipt["movement"] == str(movement.pk)
    assert Decimal(receipt["amount"]) == Decimal("0.25")
    target.refresh_from_db()
    with pytest.raises(amounts.Wrong, match="lock"):
        amounts.draw(editor, lot, draw, used_in=target)
    assert Movement.objects.filter(used_in=target).count() == 1
    assert Amount.objects.get(entity=lot).value == Decimal("1.75")

    subtype = make(
        world,
        type_name="acme/bench.InstrumentNotebook",
        title="Inspection log",
        instrument_code="instrument-1",
        body=[prose("Inspection complete.")],
    )
    assert subtype["hrid"].startswith("ACIN-")
    listed = reviewer.every(f"/projects/{world.project.pk}/notebook/entries")
    assert any(row["id"] == subtype["id"] and row["entry_kind"] == "note" for row in listed)
    signature = signed(world, "admin", subtype["id"], "witnessed", field="review").signature
    assert signature is not None
    assert json.loads(signature.content)["values"]["instrument_code"] == "instrument-1"


def denied_draws(world: World, lot: Entity, given: amounts.Given) -> None:
    """Both ends need access, and private source IDs cannot be copied into another project."""
    other = Project.objects.create(team=world.other_team, name="Private experiment")
    visitor = world.users["outsider"]
    editor = world.users["editor"]
    ProjectMembership.objects.create(user=visitor, project=other, role=ProjectRole.EDITOR)
    # Until its Admin chooses how they're signed, the project can't create experiments.
    with pytest.raises(Refused, match="has no review procedure in Private experiment"):
        services.create(
            visitor, notebooks.ENTRY, other, {"title": "Private run", "entry_kind": "experiment"}
        )
    admin = world.users["admin"]
    ProjectMembership.objects.create(user=admin, project=other, role=ProjectRole.ADMIN)
    choose(world, "research", other)
    target = Entity.objects.get(
        pk=services.create(
            visitor, notebooks.ENTRY, other, {"title": "Private run", "entry_kind": "experiment"}
        ).entity.pk
    )
    with pytest.raises(PermissionDenied):
        amounts.draw(visitor, lot, given, used_in=target)
    with pytest.raises(PermissionDenied):
        amounts.draw(editor, lot, given, used_in=target)
    # This operator can now edit both projects, but the source project's sharing policy
    # still applies to an experiment receipt that everyone in the destination could read.
    ProjectMembership.objects.create(user=editor, project=other, role=ProjectRole.EDITOR)
    world.project.allow_sharing = False
    world.project.save(update_fields=["allow_sharing"])
    with pytest.raises(PermissionDenied):
        amounts.draw(editor, lot, given, used_in=target)
    target.refresh_from_db()
    assert target.revision == 1
    assert not Movement.objects.filter(used_in=target).exists()
    assert not Edge.objects.filter(node=target, on=lot, kind="used").exists()
    assert Amount.objects.get(entity=lot).value == 2


def concurrent_draws(world: World, sample: Entity) -> None:
    """Two independent lots can reach one experiment without losing a receipt."""
    operator = world.users["admin"]
    target = Entity.objects.get(
        pk=services.create(
            operator,
            notebooks.ENTRY,
            world.project,
            {"title": "Simultaneous draws", "entry_kind": "experiment"},
        ).entity.pk
    )
    lots = [
        Entity.objects.get(
            pk=services.create(
                operator,
                "iki/lots.GenericLot",
                world.project,
                {"of": str(sample.pk), "unit": "mg", "source": "bought"},
                amount={"value": 1, "unit": "mg"},
            ).entity.pk
        )
        for _ in range(2)
    ]
    start = Barrier(2, timeout=10)

    def withdraw(lot: Entity) -> str:
        try:
            start.wait()
            movement = amounts.draw(
                operator,
                lot,
                amounts.Given(Decimal("0.125"), "mg"),
                purpose="qa_sampling",
                used_in=target,
            )
            return str(movement.pk)
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        movements = set(pool.map(withdraw, lots))
    target.refresh_from_db()
    receipts = services.current_values_of([target])[target.pk]["material_draws"]
    assert target.revision == 3
    assert {receipt["movement"] for receipt in receipts} == movements
    assert {receipt["record"] for receipt in receipts} == {str(lot.pk) for lot in lots}
    assert [Amount.objects.get(entity=lot).value for lot in lots] == [Decimal("0.875")] * 2
