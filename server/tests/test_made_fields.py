"""The fields a capability makes (ADR 0314) are the type's own, and say what made them."""

import pytest
from org_world import World
from test_api_entities import api_as
from test_runs import world

from iki_server.entities import registry

pytestmark = pytest.mark.django_db

__all__ = ["world"]  # a fixture, from test_runs


def fields(world: World, name: str) -> dict[str, dict[str, object]]:
    found = api_as(world, "viewer").get(f"/entity-types/{name}").json()
    return {f["name"]: f for f in found["fields"]}


def test_a_result_has_the_request_reference_its_capability_makes(world: World) -> None:
    result = fields(world, "acme/protein.AssayResult")
    request = result["request"]
    assert request["made_by"] == "service.result"
    assert (request["type"], request["required"], request["immutable"]) == ("ref", True, True)
    assert request["to"] == ["acme/protein.AssayRequest"]
    assert result["purity"]["made_by"] is None
    # Its column is the reference its results are found by.
    columns = {f.column for f in registry.model("acme/protein.AssayResult")._meta.concrete_fields}
    assert "request_id" in columns


def test_a_reviewed_types_review_fields_say_its_review_made_them(world: World) -> None:
    purity = fields(world, "acme/protein.PurityCheck")
    assert {purity[n]["made_by"] for n in ("review", "review_procedure", "review_flow")} == {
        "review"
    }
