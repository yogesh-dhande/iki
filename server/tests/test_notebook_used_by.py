"""An entry lists the later entries that used what it made (ADR 0335, 62aj): the records its
result tables submitted, and records made from them one step down their lineage, as other
entries mention, show, name in a working table, draw on or make records from them."""

from typing import Any
from uuid import uuid4

import pytest
from api_client import Api, problem
from org_world import World, build_world
from test_notebook_entries import AUTHOR, QA, REVIEWER, choose, draft_path, make, response
from test_signatures import ready
from test_spreadsheet_imports import SAMPLE, proteins
from test_states import roles

from iki_server.entities.models import NotebookCapture, NotebookCaptureRow

pytestmark = pytest.mark.django_db


@pytest.fixture
def world() -> World:
    world = build_world()
    roles(world, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    ready(world)
    choose(world, "author_signed")
    return world


def captured(entry: dict[str, Any], *records: dict[str, Any]) -> None:
    """As a result table in `entry` submitting each record: its capture rows."""
    capture = NotebookCapture.objects.create(
        entity_id=entry["id"], block_id=uuid4(), key=uuid4(), completed_at=None
    )
    for record in records:
        NotebookCaptureRow.objects.create(
            capture=capture, row_id=uuid4(), edit=1, record_id=record["id"], revision=1
        )


def mention(record: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "prose", "prose": [{"text": "Used "}, {"text": "@", "mention": record["id"]}]}


def working(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "working_table",
        "working_table": {
            "columns": [{"name": "sample", "label": "Sample"}, {"name": "volume", "label": "µL"}],
            "rows": [{"id": str(uuid4()), "cells": {"sample": {"record_id": record["id"]}}}],
        },
    }


def test_an_entry_lists_the_entries_that_used_what_it_made(world: World) -> None:
    api = Api(world.browser("editor"))
    made = proteins(world)
    protein = made["ABL1"]
    lysate = make(world, type_name=SAMPLE, protein=protein["id"], label="ABL1 lysate")
    other = make(world, type_name=SAMPLE, protein=made["EGFR"]["id"], label="Spare")
    # It mentions what it made itself: that isn't a later entry using it.
    expression = make(world, title="ABL1 expression", body=[mention(protein)])
    captured(expression, protein)

    mentioning = make(world, title="Kinase assay", body=[mention(protein)])
    showing = make(
        world, title="Thermal shift", body=[{"kind": "record", "record_id": lysate["id"]}]
    )
    tabling = make(world, title="Dilution series", body=[working(lysate)])
    making = make(world, title="Lysate preparation")
    captured(making, lysate)
    unrelated = make(world, title="Unrelated", body=[mention(other)])

    used = api.every(draft_path(expression) + "/used-by")
    by = {row["hrid"]: row for row in used}
    assert set(by) == {
        mentioning["hrid"],
        showing["hrid"],
        tabling["hrid"],
        making["hrid"],
    }
    assert unrelated["hrid"] not in by and expression["hrid"] not in by
    # The lysate was made from the protein: each entry that used it used the protein.
    for row in by.values():
        assert row["used"] == [
            {"id": protein["id"], "hrid": protein["hrid"], "title": protein["title"]}
        ]
        assert row["used_count"] == 1
    assert by[mentioning["hrid"]]["title"] == "Kinase assay"

    # The entry's Overview carries the first of them; another record's carries none.
    overview = response(api.get(f"/entities/{expression['id']}/overview"))
    assert {row["hrid"] for row in overview["used_by"]["items"]} == set(by)
    assert response(api.get(f"/entities/{protein['id']}/overview"))["used_by"] is None

    # Nothing made, nothing listed; an entry that used it can list nothing in turn.
    assert api.every(draft_path(mentioning) + "/used-by") == []


def test_used_by_reads_only_what_the_caller_can_open(world: World) -> None:
    protein = proteins(world)["ABL1"]
    expression = make(world, title="ABL1 expression")
    captured(expression, protein)
    shown = make(world, title="Follow-up", body=[mention(protein)])
    # An entry in a project the editor can't read used it too: it's never listed to them.
    elsewhere = build_world("Private ")
    choose(elsewhere, "author_signed")
    hidden = make(elsewhere, title="Private follow-up")
    captured(hidden, make(world, type_name=SAMPLE, protein=protein["id"], label="Aliquot"))

    api = Api(world.browser("editor"))
    assert [row["hrid"] for row in api.every(draft_path(expression) + "/used-by")] == [
        shown["hrid"]
    ]
    # Whoever can't read the entry can't ask what used it.
    problem(
        Api(elsewhere.browser("editor")).get(draft_path(expression) + "/used-by"), 404, "not_found"
    )
