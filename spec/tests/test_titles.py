"""Display titles, as pages and pickers show them."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from iki_spec.model import Field, with_entered_units
from iki_spec.titles import fields_in, render, value_label, value_labels

FIELDS = {
    "name": Field(name="name", type="string"),
    "code": Field(name="code", type="string"),
    "gc": Field(name="gc", type="quantity", unit="%"),
    "length": Field(name="length", type="quantity", unit="{bp}"),
    "circular": Field(name="circular", type="bool"),
    "count": Field(name="count", type="int"),
}


@pytest.mark.parametrize(
    ("template", "values", "title"),
    [
        ("{{ name or hrid }}", {"name": "pUC19"}, "pUC19"),
        ("{{ name or hrid }}", {"name": None}, "DNA-000042"),
        ("{{ name or hrid }}", {"name": "  "}, "DNA-000042"),
        ("{{ name or code or 'untitled' }}", {"code": "X1"}, "X1"),
        ("{{ name or 'untitled' }}", {}, "untitled"),
        ("{{ name }} ({{ hrid }})", {"name": "pUC19"}, "pUC19 (DNA-000042)"),
        ("{{ name }} ({{ code }})", {}, "()"),
        ("{{ name }}", {}, "DNA-000042"),
        ("GC {{ gc }}", {"gc": 52.5}, "GC 52.5 %"),
        ("{{ length }}", {"length": 2686.0}, "2686 bp"),
        ("{{ circular }}", {"circular": False}, "No"),
        ("{{ count }}", {"count": 0}, "0"),
        ("{{ missing or hrid }}", {}, "DNA-000042"),
        (None, {"name": "pUC19"}, "DNA-000042"),
    ],
)
def test_titles(template: str | None, values: dict[str, object], title: str) -> None:
    assert render(template, values, "DNA-000042", FIELDS) == title


def test_title_fields_include_fallbacks_and_exclude_literal_text() -> None:
    template = "GC {{ name or code or 'length' }} ({{ hrid }})"
    assert fields_in(template) == {"name", "code"}
    assert fields_in(None) == set()


def test_a_quantity_is_called_by_the_unit_it_was_entered_in() -> None:
    """ADR 0316: a title says 25 nmol/L as it was entered, not 2.5e-08 mol/L."""
    fields = with_entered_units(
        {"dose": Field(name="dose", type="quantity", unit="mol/L", units=("nmol/L", "mol/L"))}
    )
    assert render("{{ dose }}", {"dose": 2.5e-8, "dose_unit": "nmol/L"}, "X", fields) == (
        "25 nmol/L"
    )
    assert render("{{ dose }}", {"dose": 0.5, "dose_unit": "mol/L"}, "X", fields) == "0.5 mol/L"


@pytest.mark.parametrize(
    ("field", "value", "reads"),
    [
        # As its type labels it.
        (
            Field(
                name="outcome",
                type="enum",
                values=("pass", "oos"),
                value_labels={"oos": "Out of specification"},
            ),
            "oos",
            "Out of specification",
        ),
        # A name, with underscores as spaces and a capital first.
        (Field(name="outcome", type="enum", values=("pass", "oos")), "pass", "Pass"),
        (
            Field(name="result", type="enum", values=("conforms", "does_not_conform")),
            "does_not_conform",
            "Does not conform",
        ),
        # A unit, as people write it.
        (Field(name="unit", type="enum", format="ucum", values=("uL", "ug/mL")), "ug/mL", "μg/mL"),
        # Anything else as it's written: an abbreviation, a symbol or a mixed-case name.
        (Field(name="endpoint", type="enum", values=("IC50", "EC50")), "IC50", "IC50"),
        (
            Field(name="purpose", type="enum", values=("siRNA-strand", "primer")),
            "siRNA-strand",
            "siRNA-strand",
        ),
        (Field(name="strategy", type="enum", values=("auto", "L-INS-i")), "L-INS-i", "L-INS-i"),
    ],
)
def test_an_enums_values_read_as_people_say_them(field: Field, value: str, reads: str) -> None:
    assert value_label(field, value) == reads


def test_every_value_of_an_enum_or_a_list_of_them_has_its_reading() -> None:
    item = Field(
        name="marker", type="enum", values=("neomycin_g418", "ura3"), value_labels={"ura3": "URA3"}
    )
    markers = Field(name="markers", type="list", items=item)
    assert value_labels(markers) == {"neomycin_g418": "Neomycin g418", "ura3": "URA3"}
    assert value_labels(Field(name="name", type="string")) == {}


def test_a_title_says_an_enums_value_as_people_read_it() -> None:
    fields = {
        "kind": Field(
            name="kind",
            type="enum",
            values=("str_authentication", "mycoplasma"),
            value_labels={"str_authentication": "STR authentication"},
        ),
        "result": Field(name="result", type="enum", values=("conforms", "does_not_conform")),
    }
    title = render(
        "{{ kind }} · {{ result }}",
        {"kind": "str_authentication", "result": "does_not_conform"},
        "CCK-1",
        fields,
    )
    assert title == "STR authentication · Does not conform"


# --- Iki's own types -----------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[2]
#: The fields a record is called by, nearest first: what a lab writes on its label.
CALLED_BY = ("name", "lot_number")
#: A display's title, as a template of its values or in the older spelling.
TITLED = {"title_template", "title"}


def _types() -> dict[str, dict[str, Any]]:
    """Iki's own entity types, core's and its plugins', by qualified name."""
    out: dict[str, dict[str, Any]] = {}
    sources = [("iki/core", ROOT / "spec" / "src" / "iki_spec" / "core" / "types")]
    sources += [(f"iki/{p.name}", p / "types") for p in sorted((ROOT / "plugins").iterdir())]
    for plugin, directory in sources:
        for file in sorted(directory.glob("*.yaml")):
            for body in yaml.safe_load_all(file.read_text(encoding="utf-8")):
                if body and body.get("kind") == "EntityType":
                    out[f"{plugin}.{body['name']}"] = {**body, "plugin": plugin}
    return out


def _lineage(name: str, types: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    while name in types:
        body = types[name]
        out.append(body)
        parent = body.get("extends")
        if not parent:
            break
        name = parent if "." in parent else f"{body['plugin']}.{parent}"
    return out


def test_iki_s_own_types_are_called_by_their_names() -> None:
    # A record stored with a name, or a lot with its number, is called by it in lists,
    # pickers and headings: an HRID alone tells a batch of aspirin from one of aspirin
    # sodium only to whoever opens both.
    types = _types()
    uncalled = []
    for name, body in types.items():
        lineage = _lineage(name, types)
        fields = {f for b in lineage for f in b.get("fields") or {}}
        displays = [b.get("display") or {} for b in lineage]
        title = next(
            (d.get("title_template") or d["title"] for d in displays if d.keys() & TITLED), None
        )
        called = next((f for f in CALLED_BY if f in fields), None)
        if called and not body.get("abstract") and (title is None or called not in title):
            uncalled.append(f"{name}: {title!r} without {called}")
    assert uncalled == []
