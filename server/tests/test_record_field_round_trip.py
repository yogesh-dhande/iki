"""The same field cases travel through records, sheet edits and spreadsheet imports."""

import json
from typing import Any

import pytest
from api_client import Api
from org_world import World, build_world
from record_field_cases import CELLS, DECIMAL, OTHER, SCALARS, TYPE, declarations, resolve
from scan_fixtures import clean_blob
from test_sheet_edits import checked, save, to_save
from test_spreadsheet_imports import committed, previewed, started
from workbook_files import csv_text

from iki_server.files.models import File
from iki_server.org.models import LabRoleGrant
from iki_spec import schemas
from iki_spec.model import FIELD_TYPES

pytestmark = pytest.mark.django_db


@pytest.fixture
def world() -> World:
    return build_world()


def test_every_supported_field_kind_has_a_value_to_round_trip() -> None:
    spec = schemas.load("field")["$defs"]
    assert set(spec["typed"]["properties"]["type"]["enum"]) == {*FIELD_TYPES, "state"}
    assert {*SCALARS, *OTHER, "list"} == {*FIELD_TYPES, "state"}
    fields = declarations()
    assert fields["rows"]["items"]["type"] == spec["row"]["properties"]["type"]["const"]
    cell_forbidden = spec["cell"]["properties"]["type"]["not"]["enum"]
    assert set(CELLS) == {*FIELD_TYPES, "state"} - set(cell_forbidden)
    item_forbidden = spec["item"]["else"]["properties"]["type"]["not"]["enum"]
    # The manifest validator also refuses state changes on individual list items.
    assert set(SCALARS) == {*FIELD_TYPES, "state"} - {*item_forbidden, "state"}


def answered(response: Any, code: int = 200) -> Any:
    assert response.status_code == code, response.content
    return response.json()


def create(api: Api, world: World, values: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return dict(
        answered(
            api.post(
                "/entities",
                {"type": TYPE, "project": str(world.project.pk), "values": values, **extra},
            ),
            201,
        )
    )


@pytest.fixture
def reference_values(world: World) -> dict[str, str]:
    target = create(Api(world.browser("editor")), world, {"name": "Reference"})
    file = File.objects.create(
        blob=clean_blob(sha256="a" * 64, size=10, storage_uri="s3://iki/reference"),
        name="reference.txt",
        media_type="text/plain",
        project=world.project,
    )
    person = world.users["viewer"]
    return {
        "$ref": target["id"],
        "$hrid": target["hrid"],
        "$file": str(file.pk),
        "$person": str(person.pk),
        "$email": person.email,
    }


def direct_values(context: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    given: dict[str, Any] = {"name": "Measured", "entered": {"value": 1.25, "unit": "mg"}}
    expected: dict[str, Any] = {"name": "Measured", "entered": 1250.0, "entered_unit": "mg"}
    row_in, row_out = {}, {}
    for kind, case in SCALARS.items():
        value, read = resolve(case.given, context), resolve(case.read, context)
        given[f"value_{kind}"], expected[f"value_{kind}"] = value, read
        given[f"list_{kind}"], expected[f"list_{kind}"] = [value], [read]
    for kind, case in CELLS.items():
        row_in[f"cell_{kind}"] = resolve(case.given, context)
        row_out[f"cell_{kind}"] = resolve(case.read, context)
    for kind, case in OTHER.items():
        if case.given is not None:
            given[f"value_{kind}"] = case.given
        expected[f"value_{kind}"] = case.read
    given["rows"], expected["rows"] = [row_in], [row_out]
    return given, expected


def same_values(found: dict[str, Any], expected: dict[str, Any]) -> None:
    assert found.keys() == expected.keys(), (
        found.keys() - expected.keys(),
        expected.keys() - found.keys(),
    )
    for field, value in expected.items():
        # Compare canonical JSON bytes so numeric and boolean types cannot compare equal.
        assert (
            json.dumps(found[field], sort_keys=True).encode()
            == json.dumps(value, sort_keys=True).encode()
        ), field


def same_after_rename(
    api: Api, path: str, previous: dict[str, Any], expected: dict[str, Any]
) -> None:
    after = answered(api.get(path))
    revision = after["revision"]
    assert revision == previous["revision"] + 1
    same_values(after["values"], {**expected, "name": "Renamed"})
    history = answered(api.get(f"{path}/revisions"))["items"]
    assert history[0]["number"] == revision
    assert history[0]["changed_fields"] == ["name"]
    before = answered(api.get(f"{path}/revisions/{previous['revision']}"))
    same_values(before["values"], expected)
    detail = answered(api.get(f"{path}/revisions/{revision}"))
    assert detail["changes"] == {"name": {"before": expected["name"], "after": "Renamed"}}
    same_values(detail["values"], after["values"])


def test_an_api_save_preserves_every_unchanged_value(
    world: World, reference_values: dict[str, str]
) -> None:
    api = Api(world.browser("editor"))
    given, expected = direct_values(reference_values)
    made = create(api, world, given, amount={"value": DECIMAL, "unit": "uL"})
    path = f"/entities/{made['id']}"
    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=world.users["editor"]),
        role="acme/protein.qa",
    )
    first = api.get(path)
    answered(
        api.post(
            f"{path}/states/value_state", {"state": "checked"}, headers={"If-Match": first["ETag"]}
        )
    )
    before = api.get(path)
    previous = answered(before)
    expected["value_state"] = "checked"
    key = previous["values"]["rows"][0]["key"]
    assert key
    expected["rows"][0]["key"] = key
    same_values(previous["values"], expected)
    assert previous["amount"]["value"] == DECIMAL
    assert previous["amount"]["unit"] == "uL"
    # A client may send the values back when saving; reuse those it is allowed to write.
    put = {k: previous["values"][k] for k in given if k != "name"}
    put["entered"] = {"value": 1.25, "unit": previous["values"]["entered_unit"]}
    answered(
        api.patch(
            path, {"values": {**put, "name": "Renamed"}}, headers={"If-Match": before["ETag"]}
        )
    )
    same_after_rename(api, path, previous, expected)
    assert answered(api.get(path))["amount"] == previous["amount"]


def sheet_values(context: dict[str, str]) -> dict[str, str]:
    out = {"name": "From a sheet", "entered": "1.25 mg"}
    for kind, case in SCALARS.items():
        if case.cell is not None:
            out[f"value_{kind}"] = str(resolve(case.cell, context))
            out[f"list_{kind}"] = out[f"value_{kind}"]
    return out


def test_spreadsheet_import_reads_each_kind_of_cell(
    world: World, reference_values: dict[str, str], s3: Any
) -> None:
    api = Api(world.browser("editor"))
    values = sheet_values(reference_values)
    document = csv_text([list(values), list(values.values())]).encode()
    imported = started(world, document, TYPE, name="measurements.csv")
    assert imported["state"] == "mapping", imported
    assert {column["field"] for column in imported["columns"]} == set(values)
    finished = committed(world, previewed(world, imported))
    assert finished["state"] == "imported", finished
    (record,) = api.every("/entities", type=TYPE, run=finished["run"]["id"])
    expected = direct_values(reference_values)[1]
    for field in values.keys() - {"name"}:
        same_values({field: record["values"][field]}, {field: expected[field]})
    assert record["values"]["entered_unit"] == "mg"
    assert record["values"]["value_state"] == "new"
    path = f"/entities/{record['id']}"
    current = api.get(path)
    answered(
        api.patch(path, {"values": {"name": "Renamed"}}, headers={"If-Match": current["ETag"]})
    )
    same_after_rename(api, path, record, record["values"])


def test_a_records_table_save_preserves_every_unchanged_value(
    world: World, reference_values: dict[str, str]
) -> None:
    api = Api(world.browser("editor"))
    values = sheet_values(reference_values)
    (new,) = checked(world, [{"key": "new", "cells": values, "amount": DECIMAL}], type=TYPE)
    assert not new["problems"], new
    answered(save(world, to_save([new]), type=TYPE))
    (from_sheet,) = [
        record
        for record in api.every("/entities", type=TYPE)
        if record["values"]["name"] == values["name"]
    ]
    given, expected = direct_values(reference_values)
    for field in values.keys() - {"name"}:
        same_values({field: from_sheet["values"][field]}, {field: expected[field]})
    assert from_sheet["values"]["entered_unit"] == "mg"
    assert from_sheet["amount"]["value"] == DECIMAL

    made = create(api, world, given)
    path = f"/entities/{made['id']}"
    previous = answered(api.get(path))
    expected["rows"][0]["key"] = previous["values"]["rows"][0]["key"]
    same_values(previous["values"], expected)
    (edit,) = checked(
        world,
        [
            {
                "key": "edit",
                "entity": made["id"],
                "revision": previous["revision"],
                "cells": {"name": "Renamed"},
            }
        ],
        type=TYPE,
    )
    assert not edit["problems"], edit
    answered(save(world, to_save([edit]), type=TYPE))
    same_after_rename(api, path, previous, expected)
