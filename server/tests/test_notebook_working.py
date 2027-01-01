"""Working table preview, write permissions and signed values at record revisions."""

import json
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from api_client import Api, problem, seen
from django.core.management import call_command
from django.db import connection
from org_world import World, build_world
from test_notebook_entries import (
    AUTHOR,
    QA,
    REVIEWER,
    checkpoint,
    choose,
    draft_path,
    make,
    response,
    save,
)
from test_notebook_templates import APPROVER, choose_template, publish_template
from test_signatures import begin, ready, second_factor_provider, signed
from test_spreadsheet_imports import SAMPLE, proteins
from test_states import roles

from iki_plugin_iki__core.models import NotebookEntry
from iki_server.entities import notebook_search, notebooks
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, NotebookSearchDocument, NotebookSearchPassage
from iki_server.org.services import Refused
from iki_server.signatures import services as signing
from iki_spec import units

pytestmark = pytest.mark.django_db


@pytest.fixture
def world() -> World:
    world = build_world()
    roles(world, editor=(AUTHOR, "iki/core.template_manager"), admin=(REVIEWER,), viewer=(QA,))
    ready(world)
    choose(world, "author_signed")
    return world


def blocks(record: str, *, result: float = 0) -> list[dict[str, Any]]:
    return [
        {"kind": "working_values", "working_values": {"reactions": {"value": 12}}},
        {
            "kind": "working_table",
            "working_table": {
                "columns": [
                    {"name": "sample", "label": "Sample"},
                    {"name": "volume", "label": "Volume", "unit": "uL"},
                    {"name": "actual", "label": "Actual", "unit": "ul", "planned": "volume"},
                    {
                        "name": "total",
                        "label": "Total",
                        "unit": "mg",
                        "formula": "sample.concentration * volume * reactions",
                    },
                ],
                "rows": [
                    {
                        "id": str(uuid4()),
                        "cells": {
                            "sample": {"entity_id": record},
                            "volume": 100,
                            "actual": 105,
                            "total": result,
                        },
                    }
                ],
            },
        },
    ]


def test_working_table_preview_remains_available_in_read_only_mode(world: World) -> None:
    api = Api(world.browser("editor"))
    url = draft_path(make(world, title="Working concentrations"))
    initial = response(api.get(url + "/draft"))
    call_command("read_only_mode", "enable", "--reason", "Maintenance", "--operator", "Operator")

    assert response(api.post(url + "/working-tables/preview", {"blocks": []})) == {
        "blocks": [],
        "problems": [],
    }
    problem(save(api, url, initial, []), 409, "deployment_read_only")
    assert response(api.get(url + "/draft")) == initial


def test_a_named_value_still_being_typed_saves_with_its_value_blank(world: World) -> None:
    """A named value with its name typed and its value not yet saves as a draft, its value
    null as the document's schema requires it be given, rather than refusing the save; the
    value typed next saves over it (QC3-011). A value left out altogether is a plain
    problem, never the schema's words."""
    api = Api(world.browser("editor"))
    url = draft_path(make(world, title="Kinase buffer, 50 mL"))
    initial = response(api.get(url + "/draft"))
    named = {"kind": "working_values", "working_values": {"mw": {"value": None}}}
    half = response(save(api, url, initial, [named]))
    assert half["body"][0]["working_values"] == {"mw": {"value": None, "unit": None}}
    whole = response(
        save(
            api,
            url,
            half,
            [{**half["body"][0], "working_values": {"mw": {"value": 41551, "unit": "g/mol"}}}],
        )
    )
    assert whole["body"][0]["working_values"] == {"mw": {"value": 41551, "unit": "g/mol"}}

    missing = save(api, url, whole, [{"kind": "working_values", "working_values": {"mw": {}}}])
    errors = problem(missing, 422, "validation_failed")["errors"]
    assert errors and all("schema" not in error["detail"] for error in errors)


def test_working_values_must_match_and_sign_the_pinned_snapshot(world: World) -> None:
    api = Api(world.browser("editor"))
    protein = proteins(world)["ABL1"]
    sample = make(
        world,
        type_name=SAMPLE,
        protein=protein["id"],
        label="Working sample",
        purity=95,
        concentration=2,
    )
    entry = make(world, title="Working concentrations")
    url = draft_path(entry)
    initial = response(api.get(url + "/draft"))
    document = blocks(sample["id"])
    preview = response(api.post(url + "/working-tables/preview", {"blocks": document}))
    assert preview["problems"] == []
    row = preview["blocks"][1]["working_table"]["rows"][0]
    assert row["cells"]["total"] == 2.4
    assert row["differences"] == {"actual": 5}
    assert response(api.get(url + "/draft")) == initial

    stale = response(save(api, url, initial, preview["blocks"]))
    response(
        api.patch(f"/entities/{sample['id']}", {"values": {"concentration": 3}}, headers=seen(1))
    )
    failed = api.post(
        url + "/checkpoints",
        {"edit": stale["edit"], "kind": "sign"},
        headers=seen(stale["revision"]),
    )
    assert "calculated value is 3.6" in str(problem(failed, 422, "validation_failed"))
    assert response(api.get(url + "/draft")) == stale
    with pytest.raises(Refused, match="Save a notebook checkpoint"):
        begin(world, "editor", entry["id"], "signed", field="review")

    corrected = response(api.post(url + "/working-tables/preview", {"blocks": stale["body"]}))
    edited = response(save(api, url, stale, corrected["blocks"]))
    frozen = checkpoint(api, url, edited, "sign")
    row = frozen["body"][1]["working_table"]["rows"][0]
    assert row["cells"]["total"] == 3.6
    assert row["pins"]["sample"]["entity_revision"] == 2
    assert row["differences"]["actual"] == 5
    assert checkpoint(api, url, frozen, "sign") == frozen
    response(
        api.patch(f"/entities/{sample['id']}", {"values": {"concentration": 4}}, headers=seen(2))
    )
    signature = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert signature is not None
    signed_row = json.loads(signature.content)["values"]["body"][1]["working_table"]["rows"][0]
    assert signed_row == {
        **row,
        "cells": {**row["cells"], "sample": {"record_id": sample["id"]}},
        "pins": {
            "sample": {"record_id": sample["id"], "record_revision": 2, "entry_revision": None}
        },
    }
    assert all(check.ok for check in signing.verify(signature))


def test_working_preview_respects_project_permissions_and_rejects_notebook_fields(
    world: World,
) -> None:
    other = build_world("Private ")
    choose(other, "author_signed")
    private = make(other, title="Private values")
    own = make(world, title="Only local values")
    url = draft_path(own) + "/working-tables/preview"
    viewer = Api(world.browser("viewer"))
    editor = Api(world.browser("editor"))
    problem(viewer.post(url, {"blocks": blocks(private["id"])}), 403, "forbidden")
    for ref in (private["id"], own["id"]):
        answered = response(editor.post(url, {"blocks": blocks(ref)}))
        assert {p["detail"] for p in answered["problems"]} >= {
            "Choose a record this project can use."
        }, answered


@pytest.mark.parametrize("flow", ["research", "regulated_qc"])
def test_starters_create_reusable_library_records(world: World, flow: str) -> None:
    if flow == "regulated_qc":
        ready(world, second_factor_provider())
        roles(world, admin=(REVIEWER, APPROVER))
    choose_template(world, flow)
    api = Api(world.browser("editor"))
    project = str(world.project.pk)
    starters = api.every(f"/projects/{project}/notebook/template-starters")
    assert [starter["id"] for starter in starters] == [
        "dilution_series",
        "pcr_master_mix",
        "sample_normalisation",
    ]
    for starter in starters:
        template = response(
            api.post(
                "/notebook-templates",
                {
                    "project": project,
                    "title": starter["title"],
                    "starter": starter["id"],
                },
            ),
            201,
        )
        template_id = template["id"]
        ref = f"/notebook-templates/{template_id}"
        start = f"{ref}/start-from"
        payload = {"project": project, "title": starter["title"], "section_date": "2026-12-02"}
        assert template["review"] == "recorded"
        assert not template["can_start"]
        assert api.post(start, payload).status_code == 409
        if flow == "research":
            publish_template(world, template_id)
        else:
            signed(world, "editor", template_id, "submitted", field="review")
            assert api.post(start, payload).status_code == 409
            signed(world, "admin", template_id, "approved", field="review")
        published = response(api.get(ref))
        assert published["can_start"]
        assert published["approved_revision"] == published["revision"]
        entry = response(api.post(start, payload), 201)
        assert entry["template_start"] == {
            "entity_id": template_id,
            "entity_revision": published["approved_revision"],
        }
        copied = response(api.get(draft_path(entry) + "/draft"))["body"]
        assert [block["kind"] for block in copied] == [block["kind"] for block in template["body"]]
        source = published["body"][-1]["working_table"]
        assert copied[-1]["working_table"] == source and not source["rows"]
        if published["body"][0]["kind"] == "working_values":
            assert copied[0]["working_values"] == published["body"][0]["working_values"]
        assert copied[-1]["block_id"] != template["body"][-1]["block_id"]


def test_working_units_offer_linear_units_by_what_they_measure(world: World) -> None:
    answer = Api(world.browser("viewer")).get("/notebook-working-units")
    assert answer.status_code == 200, answer.content
    kinds: list[dict[str, Any]] = answer.json()["kinds"]
    by = {kind["label"]: kind["units"] for kind in kinds}
    assert {"code": "uL", "symbol": "μL", "factor": "1/1000000000"} in by["Volume"]
    assert {"code": "mg/mL", "symbol": "mg/mL", "factor": "1000"} in by["Mass concentration"]
    # Exact, so an amount typed in one unit converts to another without rounding.
    assert {"code": "min", "symbol": "min", "factor": "60"} in by["Time"]
    # A temperature is calculated in kelvin: Celsius and Fahrenheit aren't linear.
    assert [unit["code"] for unit in by["Temperature"]] == ["K"]
    for kind in kinds:
        assert kind["units"], kind
        first = units.parse(kind["units"][0]["code"])
        assert all(units.parse(u["code"]).is_commensurable(first) for u in kind["units"])
        for unit in kind["units"]:
            assert Fraction(unit["factor"]) == units.parse(unit["code"]).factor, unit


@pytest.mark.django_db(transaction=True)
def test_signing_checkpoints_racing_a_record_change_pin_the_values_they_calculated(
    world: World,
) -> None:
    """Two signing checkpoints and a change to the sample they read, at once: whatever
    lands, a revision's working values are those of the sample revision it pins, and the
    entry gets one revision for its draft, not two."""
    api = Api(world.browser("editor"))
    protein = proteins(world)["ABL1"]
    sample = make(world, type_name=SAMPLE, protein=protein["id"], label="Race", concentration=2)
    entry = make(world, title="Signed while the sample changed")
    url = draft_path(entry)
    initial = response(api.get(url + "/draft"))
    calculated = response(
        api.post(url + "/working-tables/preview", {"blocks": blocks(sample["id"])})
    )
    saved = response(save(api, url, initial, calculated["blocks"]))
    start = Barrier(3, timeout=10)

    def sign() -> str:
        try:
            start.wait()
            notebooks.checkpoint(
                world.users["editor"],
                Entity.objects.get(pk=entry["id"]),
                "sign",
                revision=saved["revision"],
                edit=saved["edit"],
                reason="",
            )
            return "signed"
        except Exception as error:
            return type(error).__name__
        finally:
            connection.close()

    def change() -> None:
        try:
            record = Entity.objects.get(pk=sample["id"])
            start.wait()
            entities.update(
                world.users["admin"],
                record,
                {"concentration": 3},
                expected_revision=record.revision,
            )
        finally:
            connection.close()

    with ThreadPoolExecutor(3) as pool:
        signs = [pool.submit(sign), pool.submit(sign)]
        changed = pool.submit(change)
        outcomes = [each.result(timeout=60) for each in signs]
        changed.result(timeout=60)

    # One checkpoint makes the revision; the other finds the entry moved on, or each finds
    # the sample's new values and refuses: never a deadlock, nor two revisions.
    assert set(outcomes) <= {"signed", "Stale", "Invalid"}, outcomes
    assert outcomes.count("signed") <= 1, outcomes
    after = Entity.objects.get(pk=entry["id"])
    assert after.revision <= saved["revision"] + 1
    if after.revision == saved["revision"]:
        return
    assert "signed" in outcomes
    body = entities.current_values(NotebookEntry.objects.get(pk=entry["id"]))["body"]
    row = body[1]["working_table"]["rows"][0]
    pin = row["pins"]["sample"]
    # Stored pins keep the document's own spelling; only the API says entity_revision.
    pinned = entities.values_at(Entity.objects.get(pk=sample["id"]), pin["record_revision"])
    concentration = pinned["concentration"]
    amount = concentration["value"] if isinstance(concentration, dict) else concentration
    # Concentration × volume × reactions: 2 or 3 mg/mL × 100 μL × 12, in mg.
    assert row["cells"]["total"] == pytest.approx(float(amount) * 1.2)


def test_working_preview_calculates_every_row_it_can_and_says_where_it_cant(
    world: World,
) -> None:
    """A table being written has rows still to fill in: the preview calculates the rest and
    says where and why, rather than refusing the whole table."""
    api = Api(world.browser("editor"))
    sample = make(
        world,
        type_name=SAMPLE,
        protein=proteins(world)["ABL1"]["id"],
        label="Half filled",
        concentration=2,
    )
    entry = make(world, title="Rows still to fill in")
    url = draft_path(entry) + "/working-tables/preview"
    document = blocks(sample["id"])
    table = document[1]["working_table"]
    unfilled = str(uuid4())
    table["rows"].append({"id": unfilled, "cells": {"sample": {"entity_id": sample["id"]}}})
    answered = response(api.post(url, {"blocks": document}))
    rows = answered["blocks"][1]["working_table"]["rows"]
    assert rows[0]["cells"]["total"] == 2.4
    assert "total" not in rows[1]["cells"]
    assert answered["problems"] == [
        {
            "pointer": f"#/blocks/1/working_table/rows/{unfilled}/total",
            "kind": "needs_input",
            "detail": "Enter a number for Volume.",
        }
    ]
    # A named value of no use in a formula: the tables that need it say so.
    document[0]["working_values"] = {"class": {"value": 1}}
    answered = response(api.post(url, {"blocks": document}))
    assert {p["pointer"] for p in answered["problems"]} >= {"#/blocks/0/working_values/class"}


def test_preview_distinguishes_an_empty_record_field_from_an_empty_row(world: World) -> None:
    api = Api(world.browser("editor"))
    sample = make(
        world,
        type_name=SAMPLE,
        protein=proteins(world)["ABL1"]["id"],
        label="Sample without a concentration",
    )
    url = draft_path(make(world, title="Samples to dilute")) + "/working-tables/preview"
    document = blocks(sample["id"])
    table = document[1]["working_table"]
    missing = table["rows"][0]
    del missing["cells"]["total"]
    empty = str(uuid4())
    table["rows"].append({"id": empty, "cells": {"volume": 100}})
    table["columns"].extend(
        [
            {"name": "broken", "label": "Broken", "formula": "unknown + 1"},
            {"name": "fault", "label": "Fault", "formula": "1 / 0"},
        ]
    )

    preview = response(api.post(url, {"blocks": document}))
    problems = {each["pointer"]: each for each in preview["problems"]}
    path = f"#/blocks/1/working_table/rows/{missing['id']}"
    assert problems[f"{path}/total"] == {
        "pointer": f"{path}/total",
        "kind": "missing_entity_value",
        "detail": "The referenced record has no value for concentration.",
    }
    assert problems[f"#/blocks/1/working_table/rows/{empty}/total"] == {
        "pointer": f"#/blocks/1/working_table/rows/{empty}/total",
        "kind": "needs_input",
        "detail": "Choose a record for Sample.",
    }
    assert problems[f"{path}/broken"]["kind"] == "bad_formula"
    assert problems[f"{path}/fault"]["kind"] == "calculation_fault"
    assert "total" not in preview["blocks"][1]["working_table"]["rows"][0]["cells"]

    table["columns"][-1]["formula"] = "007"
    preview = response(api.post(url, {"blocks": document}))
    assert [(each["pointer"], each["kind"]) for each in preview["problems"]] == [
        ("#/blocks/1/working_table/columns", "bad_formula")
    ]


# Hen egg-white lysozyme (UniProt P00698, its 129 mature residues): 6 Trp, 3 Tyr and 4
# disulfides give 37,970 L/(mol·cm) at 280 nm by Pace et al.'s coefficients (5,500 a Trp,
# 1,490 a Tyr, 125 a cystine; Protein Sci. 4, 2411-2423, 1995), as ExPASy ProtParam reports
# it, and 14,304.94 g/mol: its sequence's 14,313.0 less the disulfides' 8 H. So 2.6543
# mL/(mg·cm), as the lot calculation in test_lots has it.
LYSOZYME_EPSILON = 37970
LYSOZYME_MASS = 14304.94


def a280_blocks(*rows: dict[str, Any]) -> list[dict[str, Any]]:
    """Concentrations from A280 by Beer-Lambert, c = A / (ε·l): in μmol/L from the molar
    coefficient, and in mg/mL from it and the molar mass, and from the mass coefficient."""
    return [
        {
            "kind": "working_values",
            "working_values": {
                "epsilon": {"value": LYSOZYME_EPSILON, "unit": "L/(mol.cm)"},
                "epsilon_mass": {"value": 2.6543, "unit": "mL/(mg.cm)"},
                "mw": {"value": LYSOZYME_MASS, "unit": "g/mol"},
                "path": {"value": 1, "unit": "cm"},
            },
        },
        {
            "kind": "working_table",
            "working_table": {
                "columns": [
                    {"name": "fraction", "label": "Fraction", "type": "text"},
                    {"name": "a280", "label": "A280"},
                    {
                        "name": "molar",
                        "label": "Concentration",
                        "unit": "umol/L",
                        "formula": "a280 / (epsilon * path)",
                    },
                    {
                        "name": "mass",
                        "label": "Concentration",
                        "unit": "mg/mL",
                        "formula": "a280 / (epsilon * path) * mw",
                    },
                    {
                        "name": "by_mass",
                        "label": "Concentration, by mass ε",
                        "unit": "mg/mL",
                        "formula": "a280 / (epsilon_mass * path)",
                    },
                    {"name": "spin", "label": "Spun at", "unit": "[g]"},
                ],
                "rows": list(rows),
            },
        },
    ]


def test_an_a280_concentration_carries_its_units_through_a_working_table(world: World) -> None:
    """QC3-009: ε in L/(mol·cm) or mL/(mg·cm), and a centrifuge's × g, are units a working
    table offers and calculates with."""
    api = Api(world.browser("editor"))
    entry = make(world, title="Lysozyme, Superdex 75 fractions")
    url = draft_path(entry)
    initial = response(api.get(url + "/draft"))
    fraction = {"id": str(uuid4()), "cells": {"fraction": "B7", "a280": 0.53, "spin": 13000}}
    preview = response(api.post(url + "/working-tables/preview", {"blocks": a280_blocks(fraction)}))
    assert preview["problems"] == []
    cells = preview["blocks"][1]["working_table"]["rows"][0]["cells"]
    # 0.53 / 37,970 mol/L is 13.958 μmol/L, and at 14,304.94 g/mol 0.19967 mg/mL.
    assert cells["molar"] == pytest.approx(0.53 / LYSOZYME_EPSILON * 1e6, rel=1e-12)
    assert cells["molar"] == pytest.approx(13.958, abs=5e-4)
    assert cells["mass"] == pytest.approx(0.19967, abs=5e-6)
    assert cells["by_mass"] == pytest.approx(cells["mass"], rel=1e-4)
    assert cells["fraction"] == "B7"
    assert cells["spin"] == 13000

    # Signed as calculated, with the label and the units as written.
    saved = response(save(api, url, initial, preview["blocks"]))
    frozen = checkpoint(api, url, saved, "sign")
    table = frozen["body"][1]["working_table"]
    assert table["rows"][0]["cells"] == cells
    assert [c.get("unit") for c in table["columns"]][2:] == ["umol/L", "mg/mL", "mg/mL", "[g]"]

    # A unitless result can't be said to be in mg/mL: the units have to say so.
    unitless = a280_blocks(fraction)
    unitless[1]["working_table"]["columns"][3]["formula"] = "a280 / 37970 * 14304.94"
    answered = response(api.post(url + "/working-tables/preview", {"blocks": unitless}))
    assert [p["pointer"].rsplit("/", 1)[1] for p in answered["problems"]] == ["mass"]


def test_a_text_column_holds_labels_formulas_cant_use(world: World) -> None:
    """QC3-008: a working table's text column takes a label such as a fraction's name, or a
    record, and a formula naming it is refused, saying why."""
    api = Api(world.browser("editor"))
    entry = make(world, title="Ni-NTA elution fractions")
    url = draft_path(entry)
    initial = response(api.get(url + "/draft"))
    row = {"id": str(uuid4()), "cells": {"fraction": "E2 (250 mM imidazole)", "a280": 1.21}}
    document = a280_blocks(row)
    draft = response(save(api, url, initial, document))
    assert draft["body"][1]["working_table"]["rows"][0]["cells"]["fraction"] == (
        "E2 (250 mM imidazole)"
    )
    assert draft["body"][1]["working_table"]["columns"][0]["type"] == "text"

    def refused(blocks: list[dict[str, Any]]) -> dict[str, str]:
        errors = problem(save(api, url, draft, blocks), 422, "validation_failed")["errors"]
        return {e["pointer"].split("/working_table/", 1)[1]: e["detail"] for e in errors}

    named = json.loads(json.dumps(document))
    named[1]["working_table"]["columns"][2]["formula"] = "fraction / (epsilon * path)"
    assert refused(named) == {
        "columns": "Fraction holds text, which a formula can't calculate with. Use a number "
        "column in Concentration's formula."
    }
    summed = json.loads(json.dumps(document))
    summed[1]["working_table"]["columns"][2]["formula"] = "sum(a280, fraction) / epsilon"
    assert "Fraction holds text" in refused(summed)["columns"]
    for extra in ({"unit": "mL"}, {"formula": "a280 * 2"}, {"planned": "a280"}):
        given = json.loads(json.dumps(document))
        given[1]["working_table"]["columns"][0].update(extra)
        assert refused(given) == {
            "columns": "Fraction holds text: give it no unit, formula or planned column."
        }
    planned = json.loads(json.dumps(document))
    planned[1]["working_table"]["columns"][1]["planned"] = "fraction"
    assert "Choose a number column for the planned value" in refused(planned)["columns"]

    row_id = row["id"]
    for cells, where, said in (
        ({"a280": "1.21"}, "a280", "Enter a number in this column."),
        ({"fraction": 2}, "fraction", "Enter text in this column."),
        ({"fraction": "E2\nE3"}, "fraction", "Use one line of text."),
        ({"fraction": "   "}, "fraction", "Use one line of text."),
    ):
        given = json.loads(json.dumps(document))
        given[1]["working_table"]["rows"][0]["cells"].update(cells)
        assert refused(given) == {f"rows/{row_id}/{where}": said}
    long = json.loads(json.dumps(document))
    long[1]["working_table"]["rows"][0]["cells"]["fraction"] = "E" * 201
    problem(save(api, url, draft, long), 422, "validation_failed")

    # A record's field can still be named: a text column takes records, as labels.
    sample = make(
        world,
        type_name=SAMPLE,
        protein=proteins(world)["ABL1"]["id"],
        label="Pooled E2-E4",
        concentration=2,
    )
    recorded = json.loads(json.dumps(document))
    recorded[1]["working_table"]["rows"][0]["cells"]["fraction"] = {"entity_id": sample["id"]}
    recorded[1]["working_table"]["columns"].append(
        {"name": "stock", "label": "Stock", "unit": "mg/mL", "formula": "fraction.concentration"}
    )
    answered = response(api.post(url + "/working-tables/preview", {"blocks": recorded}))
    assert answered["problems"] == []
    assert answered["blocks"][1]["working_table"]["rows"][0]["cells"]["stock"] == 2


def test_a_text_cell_is_found_by_search_once_checkpointed(world: World) -> None:
    api = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    entry = make(world, title="Size-exclusion run")
    url = draft_path(entry)
    initial = response(api.get(url + "/draft"))
    row = {"id": str(uuid4()), "cells": {"fraction": "Superdex  75 peak B", "a280": 0.53}}
    preview = response(api.post(url + "/working-tables/preview", {"blocks": a280_blocks(row)}))
    draft = response(save(api, url, initial, preview["blocks"]))
    found = reader.every("/entities", q="75 peak b", project=str(world.project.pk))
    assert found == []
    checkpoint(api, url, draft)
    [hit] = reader.every("/entities", q="75 peak b", project=str(world.project.pk))
    [match] = hit["notebook_matches"]
    assert match["block_id"] == draft["body"][1]["block_id"]
    assert match["block_kind"] == "working_table"
    assert match["excerpt"]["match"].casefold() == "75 peak b"
    # Numbers aren't text: a working table's A280 isn't a passage.
    assert reader.every("/entities", q="0.53", project=str(world.project.pk)) == []
    # The projection is what a rebuild reads; one an older layout built is rebuilt, its
    # text cells and notes with it.
    pk = UUID(entry["id"])
    assert notebook_search.verify(pk)
    NotebookSearchPassage.objects.filter(document_id=pk).delete()
    NotebookSearchDocument.objects.filter(entity_id=pk).update(version=3)
    assert notebook_search.awaiting([pk]) == [pk]
    assert not notebook_search.verify(pk)
    notebook_search.rebuild(pk)
    assert notebook_search.verify(pk)
    [hit] = reader.every("/entities", q="75 peak b", project=str(world.project.pk))
    assert hit["notebook_matches"][0]["block_kind"] == "working_table"
