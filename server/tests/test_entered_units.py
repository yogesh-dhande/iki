"""A quantity keeps the unit it was entered in (ADR 0316): a lot's concentration is kept in
mg/mL, and reads back, is signed and is exported in the unit someone entered it in."""

from dataclasses import replace
from typing import Any

import jsonschema
import pytest
from api_client import problem
from org_world import World
from test_api_entities import api_as, create, patch
from test_runs import world

from iki_server.entities import registry, schema
from iki_server.entities.models import Entity
from iki_server.notifications.declared import _Shown
from iki_server.plugins.preflight_types import Record
from iki_server.plugins.preflight_values import field_findings
from iki_server.signatures import services
from iki_spec.bundles import proof
from iki_spec.model import with_entered_units

__all__ = ["world"]

LOT = "acme/protein.Lot"

pytestmark = pytest.mark.django_db


def lot(world: World, **values: Any) -> dict[str, Any]:
    made = create(api_as(world, "editor"), world.project, {"label": "LOT 7", **values}, LOT)
    assert made.status_code == 201, made.content
    body: dict[str, Any] = made.json()
    return body


def errors(body: dict[str, Any]) -> dict[str, str]:
    return {e["pointer"].removeprefix("#/values/"): e["detail"] for e in body["errors"]}


def test_a_value_reads_back_in_the_unit_it_was_entered_in(world: World) -> None:
    made = lot(world, concentration={"value": 2.5, "unit": "ug/mL"})
    # Kept in mg/mL, so searches and rules compare like with like, beside what was entered.
    assert made["values"]["concentration"] == pytest.approx(0.0025)
    assert made["values"]["concentration_unit"] == "ug/mL"
    # A bare number is in the field's own unit.
    plain = lot(world, concentration=1.2)
    assert plain["values"]["concentration_unit"] == "mg/mL"
    # Cleared, it has no unit either.
    assert lot(world)["values"].get("concentration_unit") is None


def test_only_the_units_it_lists_are_taken(world: World) -> None:
    api = api_as(world, "editor")
    body = problem(
        create(
            api,
            world.project,
            {"label": "LOT 8", "concentration": {"value": 40, "unit": "ng/mL"}},
            LOT,
        ),
        422,
        "validation_failed",
    )
    assert errors(body) == {"concentration": "is entered in μg/mL, mg/mL or g/L, not ng/mL."}
    body = problem(
        create(api, world.project, {"label": "LOT 8", "concentration_unit": "ug/mL"}, LOT),
        422,
        "validation_failed",
    )
    assert "is set with `concentration`" in errors(body)["concentration_unit"]


def test_entering_it_in_another_unit_changes_the_record_and_what_was_signed(
    world: World,
) -> None:
    made = lot(world, concentration={"value": 2.5, "unit": "ug/mL"})
    entity = Entity.objects.get(pk=made["id"])
    signed = services.canonical_content(entity, 1, None)
    assert '"concentration_unit":"ug/mL"' in signed
    changed = patch(
        api_as(world, "editor"),
        made["id"],
        {"values": {"concentration": {"value": 0.0025, "unit": "mg/mL"}}},
        '"1"',
    )
    assert changed.status_code == 200, changed.content
    after = changed.json()["values"]
    # The same concentration, now as it was entered the second time.
    assert after["concentration"] == pytest.approx(made["values"]["concentration"])
    assert after["concentration_unit"] == "mg/mL"
    entity.refresh_from_db()
    assert entity.revision == 2
    resigned = services.canonical_content(entity, 2, None)
    assert '"concentration_unit":"mg/mL"' in resigned
    # Only the unit changed, and the digest a signature covers changes with it.
    assert proof.sha256(signed) != proof.sha256(resigned)


def test_a_row_keeps_the_unit_each_of_its_values_was_entered_in(world: World) -> None:
    api = api_as(world, "editor")
    protein = create(api, world.project, {"sequence": "MKV"}, "acme/protein.Protein").json()
    made = lot(
        world,
        inputs=[
            {"protein": protein["id"], "volume": {"value": 250, "unit": "uL"}},
            {"protein": protein["id"], "volume": 1.5},
        ],
    )
    rows = made["values"]["inputs"]
    assert [(r["volume"], r["volume_unit"]) for r in rows] == [
        (pytest.approx(0.25), "uL"),
        (pytest.approx(1.5), "mL"),
    ]
    body = problem(
        create(
            api,
            world.project,
            {"label": "LOT 9", "inputs": [{"protein": protein["id"], "volume_unit": "uL"}]},
            LOT,
        ),
        422,
        "validation_failed",
    )
    assert "is set with `volume`" in errors(body)["inputs/0/volume_unit"]


def test_its_type_says_which_field_keeps_the_unit_and_which_units_it_takes(
    world: World,
) -> None:
    described = api_as(world, "viewer").get(f"/entity-types/{LOT}").json()
    fields = {f["name"]: f for f in described["fields"]}
    concentration = fields["concentration"]
    assert concentration["entered_unit_field"] == "concentration_unit"
    assert [u["code"] for u in concentration["input_units"]] == ["ug/mL", "mg/mL", "g/L"]
    made = fields["concentration_unit"]
    assert (made["made_by"], made["computed"], made["format"]) == (
        "quantity.units",
        True,
        "ucum",
    )
    assert made["value_labels"] == {"ug/mL": "μg/mL", "mg/mL": "mg/mL", "g/L": "g/L"}


def test_narrowing_its_units_reports_each_record_holding_one_it_no_longer_lists(
    world: World,
) -> None:
    current = registry.types()[LOT].fields
    entered = [
        lot(world, concentration={"value": v, "unit": u}) for v, u in [(5, "ug/mL"), (1, "g/L")]
    ]
    rows = [
        Record(r["id"], r["hrid"], str(world.project.pk), None, None, r["values"]) for r in entered
    ]
    narrowed = with_entered_units(
        {
            n: f
            for n, f in {
                **current,
                "concentration": replace(current["concentration"], units=("mg/mL", "g/L")),
            }.items()
            if n != "concentration_unit"
        }
    )
    report, _ = field_findings(current, narrowed, rows)
    found = {(item.kind, item.subject): item for item in report}
    stranded = found["enum", "concentration_unit"]
    assert stranded.blocking and stranded.examples == [entered[0]["hrid"]]


def test_a_notification_says_it_in_the_unit_it_was_entered_in(world: World) -> None:
    made = lot(world, concentration={"value": 2.5, "unit": "ug/mL"})
    shown = object.__new__(_Shown)  # what it says, without a notification to send
    shown.values = made["values"]
    field = registry.types()[LOT].fields["concentration"]
    assert shown.value(field, made["values"]["concentration"], {}) == "2.5 μg/mL"


def test_its_json_schema_says_which_units_it_takes(world: World) -> None:
    properties = schema.for_type(LOT)["properties"]
    concentration, _ = properties["concentration"]["anyOf"]  # it may be empty
    concentration, entered = concentration["anyOf"]
    assert entered["properties"]["unit"]["enum"] == concentration["x-iki-units"]
    assert concentration["x-iki-units"] == ["ug/mL", "mg/mL", "g/L"]
    assert concentration["x-iki-entered-unit-field"] == "concentration_unit"
    validator = jsonschema.Draft202012Validator(properties["concentration"])
    assert validator.is_valid({"value": 4, "unit": "ug/mL"})
    assert not validator.is_valid({"value": 4, "unit": "kg/L"})
    measured = registry.types()[LOT].fields["concentration"]
    computed = schema.field_schema(replace(measured, computed=True))
    assert computed["readOnly"]
    check = jsonschema.Draft202012Validator(computed)
    assert check.is_valid(4)
    assert not check.is_valid({"value": 4, "unit": "ug/mL"})
    made = properties["concentration_unit"]
    assert made["readOnly"] and made["anyOf"][0]["x-iki-format"] == "ucum"
