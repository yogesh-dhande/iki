"""A type's fields from a field group (ADR 0313) are its own: columns of its table, kept in
its history, held to the group's rules, and named on its page with the group they came from.

The fixture's purity check includes the lab's Chromatography run group, its column indexed.
"""

from typing import Any

import pytest
from api_client import problem
from org_world import World
from test_api_entities import api_as
from test_review_pins import PURITY, chosen, made, purity
from test_runs import world

from iki_server.entities import registry
from iki_server.entities.models import Revision

pytestmark = pytest.mark.django_db

__all__ = ["world"]  # a fixture, from test_runs

GROUP = "acme/protein.Chromatography"


def test_a_type_says_which_group_each_field_came_from(world: World) -> None:
    found = api_as(world, "viewer").get(f"/entity-types/{PURITY}").json()
    fields = {f["name"]: f for f in found["fields"]}
    assert [f["name"] for f in found["fields"]][:3] == ["column", "run_on", "purity"]
    assert fields["column"]["group"] == GROUP
    assert fields["column"]["group_label"] == "Chromatography run"
    assert fields["purity"]["group"] is None and fields["purity"]["group_label"] is None
    assert registry.effective(PURITY).includes == {GROUP: 1}


def test_a_groups_field_is_a_column_of_the_types_table(world: World) -> None:
    columns = {f.column for f in registry.model(PURITY)._meta.concrete_fields}
    assert {"column", "run_on"} <= columns
    indexed = {tuple(index.fields) for index in registry.model(PURITY)._meta.indexes} | {
        (f.name,)
        for f in registry.model(PURITY)._meta.concrete_fields
        if getattr(f, "db_index", False)
    }
    assert ("column",) in indexed


def test_a_record_keeps_its_groups_values_and_rules(world: World) -> None:
    chosen(world, "research")
    refused = purity(world, column="Superdex 200 Increase 10/300 GL, SN 1042")
    assert "Say when the column was run." in str(problem(refused, 422, "validation_failed"))
    body: dict[str, Any] = made(
        world, column="Superdex 200 Increase 10/300 GL, SN 1042", run_on="2026-11-26"
    )
    assert body["values"]["run_on"] == "2026-11-26"
    first = Revision.objects.get(entity_id=body["id"], number=1)
    assert {"column", "run_on", "purity"} <= set(first.changed_fields)
