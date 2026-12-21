"""The promotion check reads deployed fields and bounds the work for a large type (ADR 0181)."""

import json
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from org_world import build_world
from test_api_entities import api_as, create

from iki_server.entities import registry
from iki_server.entities.models import Entity
from iki_server.plugins import preflight_records
from iki_spec.model import Field, Plugin

pytestmark = pytest.mark.django_db
PROTEIN = "acme/protein.Protein"
SAMPLE = "acme/protein.Sample"


def test_sample_joins_old_parent_extension_and_entry_and_preserves_list_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world()
    api = api_as(world)
    protein = create(
        api,
        world.project,
        {"sequence": "MKV", "name": "Reference", "hazard": "bsl1", "predicted_by": "model 2"},
        PROTEIN,
    )
    assert protein.status_code == 201, protein.content
    entry = protein.json()["entry"]["id"]
    sample = create(
        api,
        world.project,
        {
            "label": "S-2",
            "additions": [
                {"material": entry, "amount": 2.5, "added_on": "2026-01-10"},
                {"material": entry, "amount": 1.0},
            ],
        },
        SAMPLE,
    )
    assert sample.status_code == 201, sample.content
    deployed = registry.plugins()
    rows, more = preflight_records.records(PROTEIN, deployed, 1)
    assert not more
    (record,) = rows
    assert record.id == protein.json()["id"] and record.entry == entry
    assert record.project == str(world.project.pk) and record.registry == str(
        world.project.registry_id
    )
    assert {n: record.values[n] for n in ("name", "sequence", "hazard", "predicted_by")} == {
        "name": "Reference",
        "sequence": "MKV",
        "hazard": "bsl1",
        "predicted_by": "model 2",
    }
    with CaptureQueriesContext(connection) as queries:
        rows, more = preflight_records.records(SAMPLE, deployed, 5, fields={"additions"})
    assert not more and rows[0].values == {"additions": sample.json()["values"]["additions"]}
    assert len(queries) == 2  # one bounded key lookup and one read of the list's rows
    assert all(q["sql"].startswith("SELECT") for q in queries)
    by_ref = preflight_records.referenced({entry, rows[0].id, "legacy accession"}, deployed)
    assert "legacy accession" not in by_ref
    assert by_ref[entry]["id"] == entry and by_ref[entry]["hazard"] == "bsl1"
    assert "predicted_by" not in by_ref[entry]  # project-local fields aren't on the entry
    assert by_ref[rows[0].id]["additions"][0]["added_on"] == "2026-01-10T00:00:00Z"
    # The other side of a rule can change in the same promotion. An entry is
    # unread if its own fields will change; an unrelated project field can change
    # without changing what the reference holds.
    plugin = deployed["acme/protein"]
    old_type = plugin.types[PROTEIN]

    def changing(kind: str, field: Field) -> dict[str, Plugin]:
        original = plugin.types[kind]
        changed = replace(original, fields={**original.fields, field.name: field})
        return {**deployed, plugin.name: replace(plugin, types={**plugin.types, kind: changed})}

    targets = {entry, record.id}
    expected = preflight_records.referenced(targets, deployed)
    hazard = old_type.fields["hazard"]
    metadata = replace(hazard, required=True, values=("bsl1",), label="Safety level")
    assert preflight_records.referenced(targets, deployed, changing(PROTEIN, metadata)) == expected

    new_default = replace(hazard, required=True, has_default=True, default="none")
    assert preflight_records.referenced(targets, deployed, changing(PROTEIN, new_default)) == {}
    unit_change = replace(old_type.fields["temperature_optimum"], unit="K")
    assert preflight_records.referenced(targets, deployed, changing(PROTEIN, unit_change)) == {
        entry: expected[entry]
    }

    # A project record can be another rule's target. A normalized list has no
    # scalar column to read when a proposed version gives that field a scalar type.
    scalar = Field("additions", "string")
    assert preflight_records.referenced({rows[0].id}, deployed, changing(SAMPLE, scalar)) == {}
    # A long list must not exhaust the preview or be checked as if its partial value
    # were complete. Referenced records are subject to the same limit.
    monkeypatch.setattr(preflight_records, "LIST_ROWS", 1)
    assert preflight_records.records(SAMPLE, deployed, 5, fields={"additions"}) == ([], True)
    assert preflight_records.referenced({rows[0].id}, deployed) == {}


def nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from nodes(child)


def test_first_page_reads_only_a_page_when_the_type_sorts_last() -> None:
    world = build_world()
    # Preflight needs only the base columns for a new required field. In HRID
    # order every other type comes before Sample. Walking past them to find
    # the first sample would be expensive even if the page returns few rows.
    types = [
        ("acme/protein.AssayRequest", "ARQ", 1200),
        ("acme/protein.Freezer", "FRZ", 1200),
        ("acme/protein.PurityCheck", "PUC", 1200),
        (SAMPLE, "SMP", 400),
    ]
    Entity.objects.bulk_create(
        [
            Entity(type=name, hrid=f"{prefix}-{i:06d}", owner_project=world.project)
            for name, prefix, count in types
            for i in range(count)
        ]
    )
    limit = 10
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE iki_entity")
    with CaptureQueriesContext(connection) as queries:
        rows, more = preflight_records.records(SAMPLE, registry.plugins(), limit, fields=set())
    assert len(rows) == limit and more and all(r.values == {} for r in rows)
    assert len(queries) == 1
    with connection.cursor() as cursor:
        cursor.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + queries[0]["sql"])
        (plan,) = cursor.fetchone()
    if isinstance(plan, str):
        plan = json.loads(plan)
    reads = [n for n in nodes(plan[0]["Plan"]) if n.get("Relation Name") == "iki_entity"]
    visited = sum(
        (node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"]
        for node in reads
    )
    # The extra row tells preflight that the sample is incomplete.
    assert visited == limit + 1, reads
