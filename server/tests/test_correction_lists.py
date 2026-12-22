"""A regulated list of observations survives REST and run output round trips (ADR 0392)."""

from pathlib import Path

import pytest
from api_client import problem
from django.db import transaction
from iki_test_plugins import run_output
from org_world import build_world
from test_api_entities import api_as, create, patch
from test_plugin_migrations import build, database, django, made, migrate, plugins, sync
from test_registries import registrar
from test_review_pins import chosen
from test_runs import launch
from test_signatures import ready, second_factor_provider

from iki_server.entities import corrections, states
from iki_server.entities.models import Entity, RevisionKind
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.runs import results
from iki_server.runs.models import ActionRun

__all__ = ["database", "plugins"]


def test_additions_round_trip_on_a_reviewed_type(plugins: Path, database: str) -> None:
    (plugins / "protein/types/series.yaml").write_text(
        """apiVersion: iki/v1
kind: EntityType
name: ReadingSeries
label_plural: Reading series
schema_version: 2
hrid: { prefix: RDS }
identity: [code]
review: { opens: true }
fields:
  code: { type: string, max_length: 30, required: true, immutable: true }
  aliases:
    type: list
    registry: fact
    items: { type: string, max_length: 40, pattern: "^[A-Za-z]+$" }
  old_names: { type: list, removed: true, items: { type: string, max_length: 40 } }
  raw: { type: json }
  readings:
    type: list
    max_items: 20
    items:
      type: row
      fields:
        note: { type: string, max_length: 100 }
        peak: { type: float }
        volume: { type: quantity, unit: mL, units: [uL, mL] }
        taken: { type: date }
        sample: { type: ref, to: acme/dna.DNASequence }
"""
    )
    (plugins / "protein/actions/add_reading.yaml").write_text(
        """apiVersion: iki/v1
kind: Action
name: add_reading
inputs: { series: { type: ReadingSeries } }
effects: { updates: { series: { appends: [readings] } } }
runs_on: { tier: backend, environment: protein-tools }
command: [python, ./scripts/properties.py]
"""
    )
    made("dna", "--no-input", cwd=plugins)
    made("protein", "--with", "dna", "--no-input", cwd=plugins)
    app = build(plugins, "dna", "protein")
    migrate(app, database)
    sync(app, database)
    test = django(
        app,
        database,
        "-c",
        "import django; django.setup(); from test_correction_lists import exercise; exercise()",
    )
    assert test.returncode == 0, test.stdout + test.stderr


def exercise() -> None:
    world = build_world()
    ready(world, second_factor_provider())
    kind = "acme/protein.ReadingSeries"
    chosen(world, "regulated_qc", type_name=kind, project=False, reason="Site-wide policy.")
    api = api_as(world)
    sample = create(api, world.project, {"bases": "ACTG"}).json()["id"]
    reading = {
        "sample": sample,
        "peak": 2.75,
        "volume": {"value": 250, "unit": "uL"},
        "taken": "2026-01-02",
    }
    result = create(api, world.project, {"code": "SEC", "readings": [reading], "raw": [1]}, kind)
    assert result.status_code == 201, result.content
    ref = result.json()["id"]
    path = f"/entities/{ref}"
    first = api.get(path)
    [row] = first.json()["values"]["readings"]
    assert row == {
        **reading,
        "sample": str(Entity.objects.get(pk=sample).entry_id),
        "volume": pytest.approx(0.25),
        "volume_unit": "uL",
        "note": None,
    }, row

    def edit(values: dict[str, object]) -> None:
        answer = patch(api, ref, {"values": values}, api.get(path)["ETag"])
        assert answer.status_code == 200, answer.content

    edit({"readings": [row, {**reading, "peak": 3.5, "volume": {"value": 1.5, "unit": "mL"}}]})
    before = api.get(path)
    saved = before.json()["values"]["readings"]
    assert saved[0] == row
    changed = [{**row, "volume_unit": "mL"}, saved[1]]
    problem(
        patch(
            api, ref, {"values": {"readings": changed}, "reason": "Change units"}, before["ETag"]
        ),
        422,
        "validation_failed",
    )
    # JSON arrays are opaque, even when the change looks like a list addition.
    problem(patch(api, ref, {"values": {"raw": [1, 2]}}, before["ETag"]), 422, "validation_failed")

    def start() -> ActionRun:
        response = launch(api, world.project, {"series": ref}, "acme/protein.add_reading")
        assert response.status_code == 201, response.content
        return ActionRun.objects.get(pk=response.json()["id"])

    run, stale = start(), start()

    def write(action: ActionRun, peak: float) -> None:
        update = {"entity": ref, "values": {"readings": [*saved, {**reading, "peak": peak}]}}
        with transaction.atomic():
            results.commit(
                ActionRun.objects.select_for_update().get(pk=action.pk),
                run_output({"updates": {"series": [update]}}),
            )

    write(run, 4.5)
    with pytest.raises(results.InvalidOutput) as refused:
        write(stale, 5.5)
    assert "may only add items" in str(refused.value.errors)
    assert api.get(path).json()["values"]["readings"] == [*saved, {**row, "peak": 4.5}]

    # Filling a shared fact commits on the registry entry. Only its registrar
    # may then extend it, with a reason shared by all its holders.
    other = Project.objects.create(team=world.team, name="Receiving")
    ProjectMembership.objects.create(
        project=other, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    holder = create(api, other, {"code": "SEC"}, kind)
    assert holder.status_code == 201, holder.content
    assert holder.json()["entry"]["id"] == first.json()["entry"]["id"]
    edit({"aliases": ["Primary"]})
    curator = registrar(world)
    entry = f"/entries/{first.json()['hrid']}"
    patch_entry = curator.patch(
        entry,
        {
            "values": {"aliases": ["Primary", "Reference"]},
            "reason": "Add the label used at receiving.",
        },
        headers={"If-Match": curator.get(entry)["ETag"]},
    )
    assert patch_entry.status_code == 200, patch_entry.content
    for target in (path, f"/entities/{holder.json()['id']}"):
        assert api.get(target).json()["values"]["aliases"] == ["Primary", "Reference"]

    # A field retired since the earlier revision cannot be treated as an
    # appendable list by an old writer.
    record = Entity.objects.get(pk=ref)
    with pytest.raises(states.CorrectionReason, match="saved value"):
        corrections.check(
            [record],
            RevisionKind.EDITED,
            {record.pk: {"old_names": ["A"]}},
            {"old_names": ["A", "B"]},
        )
