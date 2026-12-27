"""A bundle says what its values mean (ADR 0415): each quantity's unit by its path, at every
depth, in ``bundle.json``, a signature's content and an import's check; and ``types.ndjson``,
a line per type, which reads a record's values with their labels and units from the bundle
alone."""

import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest
from first_party_dependencies import FIRST_PARTY, PLUGINS

from iki_server.bundles import declarations
from iki_server.bundles.imports import _Planner
from iki_server.entities import registry
from iki_server.signatures import proof
from iki_spec import schemas
from iki_spec.model import EntityType, quantity_units
from iki_spec.validate import load_plugin


def first_party(plugin: str, name: str) -> EntityType:
    loaded = load_plugin(PLUGINS / plugin, dependencies=FIRST_PARTY[PLUGINS / plugin])
    assert loaded.plugin is not None, loaded.problems
    return next(t for t in loaded.plugin.types.values() if t.name == name)


def described(t: EntityType) -> dict[str, Any]:
    line = declarations.describe(t, [(t.qualified_name, t.fields)])
    assert schemas.check("bundle", line, part="typeDescription") == []
    return line


def test_a_plates_well_concentrations_are_bound_to_their_unit() -> None:
    """A plate keeps each well's concentration in mol/L, in a list of rows (ADR 0137): its
    unit is named at the cell's path, as the bundle, the signed content and the reader name
    it, beside the unit each was entered in (ADR 0316)."""
    plate = first_party("plate_assays", "AssayPlate")
    assert quantity_units(plate.fields) == {"assignments[].concentration": "mol/L"}
    line = described(plate)
    fields = {f["path"]: f for f in line["tables"][0]["fields"]}
    assert fields["assignments[].concentration"] == {
        "path": "assignments[].concentration",
        "kind": "quantity",
        "label": "Concentration",
        "unit": "mol/L",
        "entered_in": ["nmol/L", "umol/L", "mmol/L", "mol/L"],
    }
    assert fields["assignments[]"] == {"path": "assignments[]", "kind": "row"}
    assert fields["size"]["values"] == [
        {"code": "plate_96", "label": "96-well plate"},
        {"code": "plate_384", "label": "384-well plate"},
    ]
    # A well dosed at 2 nmol/L, kept as 2e-9 mol/L: read with only the line.
    values = {
        "size": "plate_96",
        "assignments": [
            {"well": "A1", "replicate": 1, "concentration": 2e-9, "concentration_unit": "nmol/L"}
        ],
    }
    shown = {s.path: s for s in declarations.shown(line, values)}
    assert shown["size"].means == "96-well plate"
    dose = shown["assignments[0].concentration"]
    assert (dose.label, dose.value, dose.unit) == ("Well assignments: Concentration", 2e-9, "mol/L")
    assert shown["assignments[0].concentration_unit"].value == "nmol/L"
    # What a signature binds names the cell's unit too.
    content = proof.content(
        record="r",
        type_name=plate.qualified_name,
        revision=1,
        entry=None,
        values={**values, "name": "Reference plate", "procedure": None},
        units=quantity_units(plate.fields),
        files={},
    )
    assert content["units"] == {"assignments[].concentration": "mol/L"}
    # A plate with no assignments signs no unit for them.
    empty = proof.content(
        record="r",
        type_name=plate.qualified_name,
        revision=1,
        entry=None,
        values={"name": "Blank", "assignments": []},
        units=quantity_units(plate.fields),
        files={},
    )
    assert empty["units"] == {}


def test_a_structures_resolution_by_method_is_bound_to_angstrom() -> None:
    structure = first_party("protein", "ProteinStructure")
    units = quantity_units(structure.fields)
    assert units["resolutions[].resolution"] == "Ao"
    line = described(structure)
    values = {"resolutions": [{"method": "xray", "resolution": 1.8}, {"method": "neutron"}]}
    shown = {s.path: s for s in declarations.shown(line, values)}
    xray = shown["resolutions[0].resolution"]
    assert (xray.label, xray.value, xray.unit) == ("Resolution by method: Resolution", 1.8, "Ao")
    assert shown["resolutions[0].method"].means == "X-ray"
    assert shown["resolutions[1].method"].means == "Neutron"


def test_what_migrations_did_reads_through_each_units_path() -> None:
    """A rename renames every path in the field; a conversion of a list of quantities
    converts its items' unit, ``name[]`` (ADR 0148)."""
    signed = {
        "values": {"masses": [1.5, None], "wells": [{"dose": 2.0}]},
        "units": {"masses[]": "g", "wells[].dose": "mol/L"},
    }
    at: dict[str, Any] = {"plugin": "acme/protein", "at": "2026-12-26"}
    grams = {"field": "masses", "from_unit": "g", "to_unit": "mg", "scale": 1e3, "offset": 0.0}
    changes = [
        {**at, "kind": "rename", "from": "wells", "to": "assignments"},
        {**at, "kind": "convert", **grams},
    ]
    now = proof.migrated(signed, changes)
    assert now["values"] == {"masses": [1500.0, None], "assignments": [{"dose": 2.0}]}
    assert now["units"] == {"masses[]": "mg", "assignments[].dose": "mol/L"}
    # From a unit the list wasn't signed in, it doesn't follow.
    wrong = {**changes[1], "from_unit": "kg"}
    with pytest.raises(proof.Unexplained, match="`masses` was signed in g"):
        proof.migrated(signed, [wrong])


@pytest.mark.django_db
def test_an_import_compares_every_units_path_both_ways() -> None:
    lot = registry.types()["acme/protein.Lot"]
    here = quantity_units(lot.fields)
    assert here == {"concentration": "mg/mL", "inputs[].volume": "mL"}

    def problems(units: dict[str, str]) -> list[str]:
        plugin = {
            "name": "acme/protein",
            "version": "0.1.0",
            "sha": "",
            "extensions": {},
            "types": {lot.qualified_name: {"schema_version": lot.schema_version, "units": units}},
        }
        planner = _Planner(made=None, bundle=SimpleNamespace(manifest={"plugins": [plugin]}))  # type: ignore[arg-type]
        planner._types()
        return planner.problems

    assert problems(here) == []
    assert problems({"concentration": "mg/mL", "inputs[].volume": "uL"}) == [
        "acme/protein.Lot's inputs[].volume is in uL in the bundle and mL here: the values "
        "would be read wrong."
    ]
    assert problems({"concentration": "mg/mL"}) == [
        "acme/protein.Lot's inputs[].volume is in no unit in the bundle and mL here: the "
        "values would be read wrong."
    ]


@pytest.mark.django_db
def test_an_import_says_how_to_bring_an_older_bundle_to_its_schema_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Importing runs no plugin migrations: a bundle whose type is at an earlier schema
    version than here is exported again once its source runs the release here."""
    lot = registry.types()["acme/protein.Lot"]
    later = dataclasses.replace(lot, schema_version=lot.schema_version + 1)
    types = {**registry.types(), lot.qualified_name: later}
    monkeypatch.setattr(registry, "types", lambda: types)
    release = registry.plugins()["acme/protein"].version
    plugin = {
        "name": "acme/protein",
        "version": "0.0.9",
        "sha": "",
        "extensions": {},
        "types": {
            lot.qualified_name: {
                "schema_version": lot.schema_version,
                "units": quantity_units(lot.fields),
            }
        },
    }
    planner = _Planner(made=None, bundle=SimpleNamespace(manifest={"plugins": [plugin]}))  # type: ignore[arg-type]
    planner._types()
    assert planner.problems == [
        f"acme/protein.Lot is at schema version {later.schema_version} here, and "
        f"{lot.schema_version} in the bundle. Upgrade the deployment the bundle is from to "
        f"acme/protein {release}, as here, which has schema version {later.schema_version}, "
        "then export the bundle again."
    ]
