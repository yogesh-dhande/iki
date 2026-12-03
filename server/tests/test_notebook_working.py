"""Working table preview, write permissions and signed values at record revisions."""

import json
from typing import Any
from uuid import uuid4

import pytest
from api_client import Api, problem, seen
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
                            "sample": {"record_id": record},
                            "volume": 100,
                            "actual": 105,
                            "total": result,
                        },
                    }
                ],
            },
        },
    ]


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
    assert row["pins"]["sample"]["record_revision"] == 2
    assert row["differences"]["actual"] == 5
    assert checkpoint(api, url, frozen, "sign") == frozen
    response(
        api.patch(f"/entities/{sample['id']}", {"values": {"concentration": 4}}, headers=seen(2))
    )
    signature = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert signature is not None
    signed_row = json.loads(signature.content)["values"]["body"][1]["working_table"]["rows"][0]
    assert signed_row == row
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
        reply = editor.post(url, {"blocks": blocks(ref)})
        assert "Choose a record this project can use" in str(
            problem(reply, 422, "validation_failed")
        )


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
            "record_id": template_id,
            "record_revision": published["approved_revision"],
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
    kinds: list[dict[str, Any]] = answer.json()
    by = {kind["label"]: kind["units"] for kind in kinds}
    assert {"code": "uL", "symbol": "μL"} in by["Volume"]
    assert {"code": "mg/mL", "symbol": "mg/mL"} in by["Mass concentration"]
    # A temperature is calculated in kelvin: Celsius and Fahrenheit aren't linear.
    assert [unit["code"] for unit in by["Temperature"]] == ["K"]
    for kind in kinds:
        assert kind["units"], kind
        first = units.parse(kind["units"][0]["code"])
        assert all(units.parse(u["code"]).is_commensurable(first) for u in kind["units"])
