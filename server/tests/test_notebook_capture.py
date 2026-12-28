"""Notebook result tables use typed creates, immutable provenance and signed evidence."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from api_client import Api, problem, seen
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
from test_signatures import begin, offered, ready, signed
from test_spreadsheet_imports import PLASMID, SAMPLE, proteins
from test_states import roles

from iki_server.audit.models import AuditEvent
from iki_server.entities import notebook_capture, services
from iki_server.entities.models import Entity, NotebookCaptureRow, ProjectLink
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.signatures import services as signing

pytestmark = pytest.mark.django_db


@pytest.fixture
def world() -> World:
    found = build_world()
    roles(found, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    ready(found)
    choose(found, "author_signed")
    return found


def row(*cells: Any) -> dict[str, Any]:
    return {"id": str(uuid4()), "cells": list(cells)}


def table(*rows: dict[str, Any], step_id: str | None = None) -> dict[str, Any]:
    return {
        "type": SAMPLE,
        "step_id": step_id,
        "columns": [
            {"field": "concentration", "unit": "ug/mL"},
            {"field": "label"},
            {"field": "protein"},
            {"field": "purity"},
            {"field": "tags"},
        ],
        "rows": list(rows),
    }


def submit(api: Api, url: str, draft: dict[str, Any], key: str) -> Any:
    return api.post(
        url + "/submit",
        {"edit": draft["edit"]},
        headers={**seen(draft["revision"]), "Idempotency-Key": key},
    )


def test_table_checks_cells_and_resumes_only_failed_rows(world: World) -> None:
    proteins(world)
    api = Api(world.browser("editor"))
    entry = make(
        world,
        title="Purified protein",
        body=[{"kind": "step", "instruction": "Measure concentration", "required": False}],
    )
    url = draft_path(entry)
    before = response(api.get(url + "/draft"))
    step = before["body"][0]
    good = row(1250, "A1", "ABL1", 98.5, ["kinase", "screen"])
    bad = row("3 mM", "A2", "EGFR", 120, None)
    binding = table(good, bad, step_id=step["block_id"])
    checked = response(api.post(url + "/result-tables/check", {"table": binding}))
    assert [(r["id"], r["status"]) for r in checked["rows"]] == [
        (good["id"], "ready"),
        (bad["id"], "invalid"),
    ]
    problems = {p["column"]: p["detail"] for p in checked["rows"][1]["problems"]}
    assert "convert to mg/mL" in problems[0]
    assert "100" in problems[3]
    assert response(api.get(url + "/draft")) == before
    assert not Entity.objects.filter(type=SAMPLE).exists()

    draft = response(save(api, url, before, [step, {"kind": "table", "table": binding}]))
    block_id = draft["body"][1]["block_id"]
    target = f"{url}/result-tables/{block_id}"
    key = str(uuid4())
    partial = response(submit(api, target, draft, key))
    assert not partial["complete"]
    first = partial["rows"][0]["entity"]
    result = Entity.objects.get(pk=first["id"])
    values = services.current_values(services.specific(result))
    assert values["concentration"] == pytest.approx(1.25)
    assert values["tags"] == ["kinase", "screen"]
    assert partial["rows"][1]["status"] == "invalid"
    assert response(submit(api, target, draft, key)) == response(api.get(target))
    assert [r["status"] for r in response(api.get(target))["rows"]] == ["submitted", "pending"]

    bad["cells"][0], bad["cells"][3] = "2.1 mg/mL", 96
    draft = response(
        save(
            api,
            url,
            draft,
            [
                step,
                {
                    "kind": "table",
                    "block_id": block_id,
                    "table": binding,
                },
            ],
        )
    )
    problem(submit(api, target, draft, key), 422, "idempotency_key_reused")
    key = str(uuid4())
    done = response(submit(api, target, draft, key))
    assert done["complete"]
    assert [r["status"] for r in done["rows"]] == ["submitted", "submitted"]
    assert done["rows"][0]["entity"] == first
    # A lost response to an already completed request can be replayed after a checkpoint.
    checkpoint(api, url, draft)
    assert response(submit(api, target, draft, key))["rows"] == done["rows"]
    assert Entity.objects.filter(type=SAMPLE).count() == 2
    assert NotebookCaptureRow.objects.count() == 2
    event = AuditEvent.objects.get(action="notebook.results_submitted", target_id=entry["id"])
    assert event.data["submission"] == done["submission_id"]
    source = response(api.get(f"/entities/{result.pk}/notebook-source"))
    assert (source["entry_id"], source["block_id"], source["row_id"], source["source_edit"]) == (
        entry["id"],
        block_id,
        good["id"],
        first["source_edit"],
    )
    recorded = response(api.get(f"{url}/edits/{source['source_edit']}"))["body"][1]
    assert recorded["table"]["rows"][0] == good


def test_signing_requires_capture_and_binds_original_revisions(world: World) -> None:
    api = Api(world.browser("editor"))
    cells = row(1250, "A1", None, 98.5, None)
    result_table = table(cells)
    entry = make(world, title="Result witnessed", body=[{"kind": "table", "table": result_table}])
    url = draft_path(entry)
    draft = response(api.get(url + "/draft"))
    block_id = draft["body"][0]["block_id"]
    with pytest.raises(Refused, match="Submit every result table"):
        begin(world, "editor", entry["id"], "signed", field="review")
    captured = response(submit(api, f"{url}/result-tables/{block_id}", draft, str(uuid4())))
    result = captured["rows"][0]["entity"]
    assert result["revision"] == 1
    ref = f"/entities/{result['id']}"
    response(
        api.patch(
            ref, {"values": {"concentration": {"value": 2, "unit": "mg/mL"}}}, headers=seen(1)
        )
    )
    cells["cells"][0] = 999
    changed = [{"kind": "table", "block_id": block_id, "table": result_table}]
    problem(save(api, url, draft, changed), 409, "refused")
    problem(
        api.patch(f"/entities/{entry['id']}", {"values": {"body": changed}}, headers=seen(1)),
        409,
        "refused",
    )
    problem(save(api, url, draft, []), 409, "refused")
    choices = offered(world, "editor", entry["id"])
    shown = choices["signed"]["evidence"][0]["entities"]
    assert [(r["id"], r["revision"]) for r in shown] == [(result["id"], 1)]
    signature = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert signature is not None
    pinned = json.loads(signature.document)["evidence"]["notebook_results"]["records"]
    assert [(r["id"], r["revision"]) for r in pinned] == [(result["id"], 1)]
    assert all(check.ok for check in signing.verify(signature))


def test_table_checks_duplicate_fields_rows_and_registry_identities(world: World) -> None:
    api = Api(world.browser("editor"))
    entry = make(world, title="Replicates")
    url = draft_path(entry)
    repeated = table(row(1, "A1", None, 98, None), row(2, "A1", None, 98, None))
    checked = response(api.post(url + "/result-tables/check", {"table": repeated}))
    assert checked["rows"][1]["problems"][0]["column"] == 1
    assert "row 1" in checked["rows"][1]["problems"][0]["detail"]
    repeated["rows"][1]["id"] = repeated["rows"][0]["id"]
    assert api.post(url + "/result-tables/check", {"table": repeated}).status_code == 422
    repeated["rows"].pop()
    repeated["columns"][0] = {"field": "label"}
    assert api.post(url + "/result-tables/check", {"table": repeated}).status_code == 422

    bases = "ACGTACGTGGCC"
    plasmids = {
        "type": PLASMID,
        "columns": [{"field": "name"}, {"field": "bases"}],
        "rows": [row("first", bases), row("second", bases.lower())],
    }
    checked = response(api.post(url + "/result-tables/check", {"table": plasmids}))
    assert checked["rows"][0]["status"] == "ready"
    assert "same identity as row 1" in checked["rows"][1]["problems"][0]["detail"]
    draft = response(api.get(url + "/draft"))
    stored = response(save(api, url, draft, [{"kind": "table", "table": plasmids}]))
    block = stored["body"][0]["block_id"]
    result = response(submit(api, f"{url}/result-tables/{block}", stored, str(uuid4())))
    assert result["rows"][0]["entity"]["entry_revision"] == 1
    assert Entity.objects.filter(type=PLASMID, owner_project=world.project).count() == 1


def test_result_permissions_follow_the_entry_and_result_types(world: World) -> None:
    api = Api(world.browser("editor"))
    entry = make(
        world,
        title="Project evidence",
        body=[{"kind": "table", "table": table(row(1, "A1", None, 98, None))}],
    )
    url = draft_path(entry)
    draft = response(api.get(url + "/draft"))
    block = draft["body"][0]["block_id"]
    path = f"{url}/result-tables/{block}"
    key = str(uuid4())
    viewer = Api(world.browser("viewer"))
    response(viewer.get(path))
    assert submit(viewer, path, draft, key).status_code == 403
    denied = viewer.post(url + "/result-tables/check", {"table": draft["body"][0]["table"]})
    assert denied.status_code == 403
    captured = response(submit(api, path, draft, key))
    result = Entity.objects.get(pk=captured["rows"][0]["entity"]["id"])
    other = Project.objects.create(team=world.team, name="Other assay team")
    ProjectMembership.objects.create(
        project=other,
        user=world.users["outsider"],
        role=ProjectRole.EDITOR,
    )
    ProjectLink.objects.create(entity=result, project=other, linked_by=world.users["admin"])
    outsider = Api(world.browser("outsider"))
    response(outsider.get(f"/entities/{result.pk}"))
    assert outsider.get(f"/entities/{result.pk}/notebook-source").status_code == 404
    assert outsider.get(path).status_code == 404


@pytest.mark.django_db(transaction=True)
def test_simultaneous_submissions_of_the_same_table_make_one_result(world: World) -> None:
    api = Api(world.browser("editor"))
    entry = make(
        world,
        title="Simultaneous submission",
        body=[{"kind": "table", "table": table(row(1000, "A1", None, 99, None))}],
    )
    draft = response(api.get(draft_path(entry) + "/draft"))
    block_id = UUID(draft["body"][0]["block_id"])
    start = Barrier(2)

    def submit_once() -> str:
        try:
            entity = Entity.objects.get(pk=entry["id"])
            start.wait(timeout=10)
            result = notebook_capture.submit(
                world.users["editor"],
                entity,
                block_id,
                revision=draft["revision"],
                edit=draft["edit"],
                reason="",
            )
            assert result["complete"]
            return str(result["rows"][0]["entity"]["id"])
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(submit_once)
        second = pool.submit(submit_once)
        assert first.result(timeout=30) == second.result(timeout=30)
    assert Entity.objects.filter(type=SAMPLE).count() == 1
    assert (
        AuditEvent.objects.filter(
            action="notebook.results_submitted", target_id=entry["id"]
        ).count()
        == 1
    )


def test_draft_distinguishes_a_refused_boolean_cell_from_zero(world: World) -> None:
    api = Api(world.browser("editor"))
    cells = row(False, "A1", None, 98, None)
    entry = make(world, title="Zero concentration", body=[{"kind": "table", "table": table(cells)}])
    url = draft_path(entry)
    draft = response(api.get(url + "/draft"))
    block = draft["body"][0]
    assert block["table"]["rows"][0]["cells"][0] is False
    before = response(api.post(url + "/result-tables/check", {"table": block["table"]}))
    assert "truth value" in before["rows"][0]["problems"][0]["detail"]

    block["table"]["rows"][0]["cells"][0] = 0
    corrected = response(save(api, url, draft, [block]))
    assert corrected["edit"] == draft["edit"] + 1
    assert type(corrected["body"][0]["table"]["rows"][0]["cells"][0]) is int
    edit = response(api.get(f"{url}/edits/{corrected['edit']}"))
    assert edit["changes"] == [{"block_id": block["block_id"], "kind": "edited"}]
    saved = checkpoint(api, url, corrected)
    assert type(saved["body"][0]["table"]["rows"][0]["cells"][0]) is int


@pytest.mark.parametrize("value", [10**500, "1e309 ug/mL"])
def test_out_of_range_measurement_is_a_cell_problem(world: World, value: int | str) -> None:
    api = Api(world.browser("editor"))
    entry = make(world, title="Instrument reading")
    rows = table(row(value, "A1", None, 98, None))
    checked = response(api.post(draft_path(entry) + "/result-tables/check", {"table": rows}))
    issue = checked["rows"][0]["problems"][0]
    assert issue["column"] == 0
    assert "finite number" in issue["detail"]


def test_an_empty_result_table_keeps_its_column_binding(world: World) -> None:
    api = Api(world.browser("editor"))
    binding = table()
    entry = make(world, title="Result layout", body=[{"kind": "table", "table": binding}])
    url = draft_path(entry)
    draft = response(api.get(url + "/draft"))
    stored = draft["body"][0]
    assert stored["table"] == {
        **binding,
        "columns": [
            {"field": column["field"], "unit": column.get("unit")} for column in binding["columns"]
        ],
        "decimal": None,
    }
    status = response(api.get(f"{url}/result-tables/{stored['block_id']}"))
    assert status["rows"] == [] and status["submission_id"] is None


def test_a_tables_numbers_read_as_its_decimal_mark_says(world: World) -> None:
    """QC3-010: typed cells read as an import's do. 0.811 reads one way; 1,234 reads two
    until the table says its decimal mark, which is kept with it and fixed once a row is
    submitted, as its columns are."""
    proteins(world)
    api = Api(world.browser("editor"))
    entry = make(world, title="ABL1 kinase domain, nickel eluate")
    url = draft_path(entry)
    one_way = row(0.811, "E1", "ABL1", "0.811", None)
    two_ways = row("1,234", "E2", "ABL1", "12.345", None)
    binding = table(one_way, two_ways)
    checked = response(api.post(url + "/result-tables/check", {"table": binding}))
    assert [r["status"] for r in checked["rows"]] == ["ready", "invalid"]
    problems = checked["rows"][1]["problems"]
    assert [(p["column"], p["kind"]) for p in problems] == [(0, "ambiguous"), (3, "ambiguous")]
    assert "1\xa0234 with a decimal point, and 1.234 with a decimal comma" in problems[0]["detail"]
    assert "say which decimal mark the numbers have" in problems[0]["detail"]
    # With a decimal comma, 12.345 is twelve thousand, more than a purity can be.
    comma = {**binding, "decimal": "comma"}
    checked = response(api.post(url + "/result-tables/check", {"table": comma}))
    [too_pure] = checked["rows"][1]["problems"]
    assert (too_pure["column"], too_pure["kind"]) == (3, None)
    assert "at most 100" in too_pure["detail"]
    point = {**binding, "decimal": "point"}
    checked = response(api.post(url + "/result-tables/check", {"table": point}))
    assert [r["status"] for r in checked["rows"]] == ["ready", "ready"]

    before = response(api.get(url + "/draft"))
    draft = response(save(api, url, before, [{"kind": "table", "table": point}]))
    assert draft["body"][0]["table"]["decimal"] == "point"
    block_id = draft["body"][0]["block_id"]
    done = response(submit(api, f"{url}/result-tables/{block_id}", draft, str(uuid4())))
    assert done["complete"]
    made = [Entity.objects.get(pk=r["entity"]["id"]) for r in done["rows"]]
    values = [services.current_values(services.specific(r)) for r in made]
    # In μg/mL, kept in mg/mL.
    assert [v["concentration"] for v in values] == [pytest.approx(0.000811), pytest.approx(1.234)]
    assert [v["purity"] for v in values] == [pytest.approx(0.811), pytest.approx(12.345)]
    changed = {**draft["body"][0], "table": {**draft["body"][0]["table"], "decimal": "comma"}}
    with pytest.raises(Refused, match="decimal mark"):
        notebook_capture.protect_submitted(
            Entity.objects.get(pk=entry["id"]), draft["body"], [changed]
        )
    problem(save(api, url, draft, [changed]), 409, "refused")
