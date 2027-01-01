"""Section matches point to numbered notebook evidence and obey the caller's access."""

import datetime as dt
from collections.abc import Iterator
from typing import Any, cast
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from api_client import Api, seen
from django.db import connection
from django.http import StreamingHttpResponse
from django.utils import timezone
from org_world import World
from test_notebook_entries import (
    checkpoint,
    choose,
    draft_path,
    make,
    prose,
    response,
    save,
    section,
    world,
)

from iki_server.entities import access, notebook_search, notebooks, search
from iki_server.entities.models import Entity, NotebookSearchDocument, ProjectLink
from iki_server.org.models import Project, ProjectMembership, ProjectRole

__all__ = ["world"]
pytestmark = pytest.mark.django_db


def section_results(api: Api, world: World, term: str) -> list[list[dict[str, Any]]]:
    project = str(world.project.pk)
    return [
        api.every("/entities", q=term, project=project),
        response(api.post("/entities/search", {"q": term, "project": project}))["items"],
        api.every(f"/projects/{project}/notebook/entries", q=term),
        response(api.get("/search", q=term, kind="entities"))["groups"][0]["results"],
    ]


def test_idle_checkpoint_makes_text_searchable_at_commit(world: World) -> None:
    editor = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    entry = make(world, title="Instrument notebook", body=[prose("Old calibration")])
    url = draft_path(entry)
    path = f"/entities/{entry['id']}/revisions/"
    initial = response(editor.get(url + "/draft"))
    block_id = initial["body"][0]["block_id"]
    [old] = section_results(reader, world, "old calibration")[0]
    assert old["notebook_matches"][0]["revision"] == entry["revision"]

    draft = response(
        save(
            editor,
            url,
            initial,
            [
                {
                    "kind": "prose",
                    "block_id": block_id,
                    "prose": [
                        {"text": "Before "},
                        {"text": "Calibrated", "marks": ["bold"]},
                        {"text": "\n detector after"},
                    ],
                },
            ],
        )
    )
    assert draft["pending"]
    assert section_results(reader, world, "calibrated detector") == [[], [], [], []]
    assert NotebookSearchDocument.objects.get(entity_id=entry["id"]).revision == entry["revision"]

    published = checkpoint(editor, url, draft, kind="idle")
    expected = {
        "revision": published["revision"],
        "block_id": block_id,
        "excerpt": {"before": "Before ", "match": "Calibrated detector", "after": " after"},
        "block_kind": "prose",
        "section": None,
        "row_id": None,
        "field": None,
        "unit": None,
        "result": None,
        "note": None,
    }
    for results in section_results(reader, world, "CALIBRATED   detector"):
        [found] = results
        assert found["id"] == entry["id"]
        assert found["notebook_matches"] == [expected]
    assert section_results(reader, world, "old calibration") == [[], [], [], []]

    historical = response(reader.get(path + str(entry["revision"])))
    assert historical["values"]["body"][0]["block_id"] == block_id
    assert historical["values"]["body"][0]["prose"][0]["text"] == "Old calibration"
    reopened = response(reader.get(path + str(expected["revision"])))
    assert reopened["values"]["body"][0]["block_id"] == block_id


def test_a_match_names_its_block_and_the_section_it_is_in(world: World) -> None:
    """Where a passage is, as the entry has it at the revision it was found in: its block's
    kind, and the heading of the section that block is in."""
    reader = Api(world.browser("viewer"))
    entry = make(
        world,
        title="HEK293 transfection, pIKI-12",
        body=[
            prose("Plasmid maxiprep from the glycerol stock"),
            section("Day 1:   transfection"),
            prose("Seeded 2e5 HEK293 cells per well in DMEM."),
            section("Day 2"),
            prose("Medium changed after 6 h; cells looked healthy"),
        ],
    )
    places = {
        "glycerol stock": ("prose", None),
        "transfection": ("section", "Day 1: transfection"),
        "HEK293 cells": ("prose", "Day 1: transfection"),
        "looked healthy": ("prose", "Day 2"),
    }
    for term, (kind, heading) in places.items():
        for results in section_results(reader, world, term):
            found = [r for r in results if r["id"] == entry["id"]]
            [match] = found[0]["notebook_matches"]
            assert (match["block_kind"], match["section"]) == (kind, heading), term
            assert match["revision"] == entry["revision"]

    # A reader who loses the entry loses its places with its passages.
    ProjectMembership.objects.filter(project=world.project, user=world.users["viewer"]).delete()
    for term in places:
        assert response(reader.post("/entities/search", {"q": term}))["items"] == [], term
        [group] = response(reader.get("/search", q=term, kind="entities"))["groups"]
        assert group["results"] == [], term


def test_a_passage_stands_for_each_mention_without_naming_it(world: World) -> None:
    """A mention's span holds "@": its passage holds an object replacement character, which
    the app shows as a record mention, and never the mentioned record's name."""
    reader = Api(world.browser("viewer"))
    template = make(world, title="pET28-sfGFP template")
    aliquot = make(world, title="PURExpress kit aliquot")
    entry = make(
        world,
        title="Cell-free sfGFP expression",
        body=[
            {
                "kind": "prose",
                "prose": [
                    {"text": "Template: "},
                    {"text": "@", "mention": template["id"]},
                    {"text": " and aliquot "},
                    {"text": "@", "mention": aliquot["id"]},
                    {"text": " thawed on ice; a@b.org kept @ 4 °C."},
                ],
            }
        ],
    )
    for results in section_results(reader, world, "and aliquot"):
        [found] = [r for r in results if r["id"] == entry["id"]]
        [match] = found["notebook_matches"]
        assert match["excerpt"] == {
            "before": "Template: \ufffc ",
            "match": "and aliquot",
            "after": " \ufffc thawed on ice; a@b.org kept @ 4 °C.",
        }
    # Nor is a mentioned record's name its text.
    for term in ("sfGFP template", "kit aliquot"):
        for results in section_results(reader, world, term):
            assert entry["id"] not in {r["id"] for r in results}, term


def test_search_reads_only_indexed_passages(world: World) -> None:
    from django.test.utils import CaptureQueriesContext

    api = Api(world.browser("editor"))
    item = make(
        world,
        title="Calibration record",
        body=[section("Obscure heading"), prose(r"notes measure 100%_\ exactly")],
    )
    term = "100%_\\"
    [indexed] = section_results(api, world, term)[1]
    assert indexed["notebook_matches"][0]["excerpt"]["match"] == term
    assert section_results(api, world, "heading notes") == [[], [], [], []]

    NotebookSearchDocument.objects.filter(entity_id=item["id"]).delete()
    with CaptureQueriesContext(connection) as queries:
        assert section_results(api, world, term) == [[], [], [], []]
    for query in queries:
        assert "iki_notebook_search_passages(" not in query["sql"]
        assert "iki_notebook_search_state" not in query["sql"]
    assert section_results(api, world, "heading notes") == [[], [], [], []]


def test_reopened_saved_view_searches_as_its_reader(world: World) -> None:
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    project = str(world.project.pk)
    entry = make(world, title="Bench record", body=[prose("A repeatable observation")])
    saved = response(
        editor.post(
            "/saved-searches",
            {
                "project": project,
                "name": "Bench observations",
                "query": {"q": "repeatable observation"},
                "shared": True,
            },
        ),
        201,
    )
    view = response(viewer.get(f"/saved-searches/{saved['id']}"))
    searched = response(
        viewer.post("/entities/search", {**view["query"], "project": view["project"]})
    )
    [result] = searched["items"]
    assert result["id"] == entry["id"]
    assert result["notebook_matches"][0]["revision"] == entry["revision"]

    # The saved query kept no preview or result IDs to re-expose after a new revision.
    url = draft_path(entry)
    draft = response(editor.get(url + "/draft"))
    updated = response(save(editor, url, draft, [prose("Superseding text")]))
    checkpoint(editor, url, updated)
    assert (
        response(viewer.post("/entities/search", {**view["query"], "project": project}))["items"]
        == []
    )


def test_revoked_entry_access_removes_matches_totals_and_historical_links(world: World) -> None:
    viewer = Api(world.browser("viewer"))
    phrase = "A private later observation"
    entry = make(world, title="Bench record", body=[prose(phrase)])
    [group] = response(viewer.get("/search", q=phrase, kind="entities"))["groups"]
    assert group["total"] == 1
    [found] = group["results"]
    number = found["notebook_matches"][0]["revision"]
    revision_path = f"/entities/{entry['id']}/revisions/{number}"
    assert response(viewer.get(revision_path))["number"] == number

    ProjectMembership.objects.filter(project=world.project, user=world.users["viewer"]).delete()
    [group] = response(viewer.get("/search", q=phrase, kind="entities"))["groups"]
    assert group["total"] == 0 and group["results"] == []
    assert response(viewer.post("/entities/search", {"q": phrase}))["items"] == []
    assert viewer.get(revision_path).status_code == 404


def test_file_name_requires_read_access_even_with_a_visible_block(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_notebook_entries import fixture_file

    file = fixture_file(world, "text/plain", "c")
    api = Api(world.browser("viewer"))
    make(
        world,
        title="Bench notes",
        body=[{"kind": "file", "file": str(file.pk), "caption": "Public detector trace"}],
    )
    file_path = f"/files/{file.pk}"
    assert response(api.get(file_path))["name"] == file.name
    [visible] = section_results(api, world, file.name)[1]
    assert visible["notebook_matches"][0]["excerpt"]["match"] == file.name
    actual = access.readable_files
    monkeypatch.setattr(access, "readable_files", lambda user: actual(user).exclude(pk=file.pk))
    assert api.get(file_path).status_code == 404
    term = "Public detector trace"
    assert section_results(api, world, file.name) == [[], [], [], []]
    [group] = response(api.get("/search", q=file.name, kind="entities"))["groups"]
    assert group["total"] == 0
    [found] = section_results(api, world, term)[1]
    [match] = found["notebook_matches"]
    assert match["excerpt"]["match"] == term
    # Its place says it's a file block, and nothing of the file it can't read.
    assert (match["block_kind"], match["section"]) == ("file", None)
    assert file.name not in str(found["notebook_matches"])


def test_bounded_search_uses_the_connections_jit_setting() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('jit', 'on', true)")
        with search.time_limit(pages=False):
            cursor.execute("SHOW jit")
            assert cursor.fetchone() == ("on",)
        cursor.execute("SHOW jit")
        assert cursor.fetchone() == ("on",)


# --- Captured result values (ADR 0363) ------------------------------------------------------

SAMPLE = "acme/protein.Sample"
LOT = "acme/protein.Lot"
ANTIBODY = "acme/protein.PrimaryAntibody"
BATCH = "acme/protein.Batch"


def cells(*values: Any) -> dict[str, Any]:
    return {"id": str(uuid4()), "cells": list(values)}


def samples(*rows: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": SAMPLE,
        "columns": [
            {"field": "label"},
            {"field": "purity"},
            {"field": "concentration", "unit": "ug/mL"},
            {"field": "notes"},
            {"field": "due_on"},
        ],
        "rows": list(rows),
    }


def submit_table(api: Api, url: str, draft: dict[str, Any], block_id: str) -> dict[str, Any]:
    return response(
        api.post(
            f"{url}/result-tables/{block_id}/submit",
            {"edit": draft["edit"]},
            headers=seen(draft["revision"]),
        )
    )


def entry_results(api: Api, world: World, term: str) -> list[list[dict[str, Any]]]:
    """Each consumer's notebook entries for the term, leaving out results found by title."""
    return [
        [item for item in results if item.get("type", notebooks.ENTRY) == notebooks.ENTRY]
        for results in section_results(api, world, term)
    ]


def value_matches(api: Api, world: World, term: str) -> list[list[Any]]:
    """Each consumer's matches, by entry, for the term."""
    return [
        [(item["id"], item["notebook_matches"]) for item in results]
        for results in entry_results(api, world, term)
    ]


def values_found(api: Api, world: World, term: str) -> list[list[Any]]:
    """Each consumer's notebook matches for the term, whichever entries carry them.

    A number can also find an entry by its HRID (``NB-000088`` contains 88), and HRIDs
    are drawn from a sequence that rolled-back tests don't return, so which entry has
    which number depends on the tests run before it.
    """
    return [
        [match for item in results for match in item["notebook_matches"]]
        for results in entry_results(api, world, term)
    ]


def only_match(api: Api, world: World, term: str) -> dict[str, Any]:
    found = entry_results(api, world, term)
    [[first], *_] = found
    for results in found:
        assert [r["id"] for r in results] == [first["id"]]
        assert [r["notebook_matches"] for r in results] == [first["notebook_matches"]]
    [match] = first["notebook_matches"]
    return cast("dict[str, Any]", match)


def test_captured_values_follow_capture_and_checkpoint_order_at_their_pins(world: World) -> None:
    editor = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    entry = make(world, title="Kinase prep notebook", body=[prose("Purification day")])
    url = draft_path(entry)
    initial = response(editor.get(url + "/draft"))
    good = cells("Calibrant A7", 98.5, 1250, "Buffer  exchanged into PBS overnight", "2026-12-01")
    failed = cells("Calibrant B2", 120, 10, "Rejected aliquot remark", None)
    blocks = [*initial["body"], {"kind": "table", "table": samples(good, failed)}]
    draft = response(save(editor, url, initial, blocks))
    block_id = draft["body"][1]["block_id"]
    submitted = submit_table(editor, url, draft, block_id)
    assert [r["status"] for r in submitted["rows"]] == ["submitted", "invalid"]
    result = submitted["rows"][0]["entity"]

    # The capture committed against an autosave: no numbered document includes it yet.
    assert value_matches(reader, world, "Calibrant A7") == [[], [], [], []]
    published = checkpoint(editor, url, response(editor.get(url + "/draft")))
    pin = {
        "id": result["id"],
        "hrid": result["hrid"],
        "type": SAMPLE,
        "revision": 1,
        "entry_revision": None,
    }
    anchor = {
        "revision": published["revision"],
        "block_id": block_id,
        "row_id": good["id"],
        "block_kind": "table",
        "section": None,
        "note": None,
    }
    expected = {
        "calibrant a7": ("label", {"before": "", "match": "Calibrant A7", "after": ""}, None),
        "98.50": ("purity", {"before": "", "match": "98.5", "after": ""}, None),
        "1.25": ("concentration", {"before": "", "match": "1.25", "after": " mg/mL"}, "mg/mL"),
        "2026-12-01": ("due_on", {"before": "", "match": "2026-12-01", "after": ""}, None),
        "exchanged into": (
            "notes",
            {"before": "Buffer ", "match": "exchanged into", "after": " PBS overnight"},
            None,
        ),
    }
    for term, (field, excerpt, unit) in expected.items():
        assert only_match(reader, world, term) == {
            **anchor,
            "field": field,
            "excerpt": excerpt,
            "unit": unit,
            "result": pin,
        }, term
    # Failed rows and raw cells contribute nothing, even inside the checkpointed table.
    for term in ("Calibrant B2", "Rejected aliquot", "120"):
        assert values_found(reader, world, term) == [[], [], [], []], term

    # Correcting the result later leaves the captured value and its pin alone.
    response(editor.patch(f"/entities/{result['id']}", {"values": {"purity": 91}}, headers=seen(1)))
    assert only_match(reader, world, "98.5")["result"]["revision"] == 1
    assert values_found(reader, world, "91") == [[], [], [], []]
    opened = response(reader.get(f"/entities/{result['id']}/revisions/1"))
    assert opened["values"]["purity"] == 98.5

    # A table captured into an already numbered document is searchable as the capture
    # commits, without another checkpoint.
    draft = response(editor.get(url + "/draft"))
    later = cells("Calibrant C3", 97, 800, None, None)
    draft = response(
        save(editor, url, draft, [*draft["body"], {"kind": "table", "table": samples(later)}])
    )
    numbered = checkpoint(editor, url, draft)
    draft = response(editor.get(url + "/draft"))
    assert not draft["pending"]
    second = draft["body"][2]["block_id"]
    assert value_matches(reader, world, "Calibrant C3") == [[], [], [], []]
    submit_table(editor, url, draft, second)
    match = only_match(reader, world, "Calibrant C3")
    assert (match["revision"], match["block_id"], match["row_id"]) == (
        numbered["revision"],
        second,
        later["id"],
    )
    # Matches come in document order: the first table's value, then the second's.
    [[(_, both)], *_] = value_matches(reader, world, "Calibrant")
    assert [m["row_id"] for m in both] == [good["id"], later["id"]]


def test_short_text_matches_whole_values_and_scalars_match_canonically(world: World) -> None:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Plate map")
    url = draft_path(entry)
    draft = response(editor.get(url + "/draft"))
    first, tenth = cells("A1", 50, 1, None, None), cells("A10", 0.00125, 2, None, None)
    draft = response(save(editor, url, draft, [{"kind": "table", "table": samples(first, tenth)}]))
    submit_table(editor, url, draft, draft["body"][0]["block_id"])
    checkpoint(editor, url, response(editor.get(url + "/draft")))
    # Search everything starts at three characters; the other searches take short text.
    for results in entry_results(editor, world, "a1")[:3]:
        [found] = results
        assert [m["row_id"] for m in found["notebook_matches"]] == [first["id"]]
    assert only_match(editor, world, "1.25e-3")["row_id"] == tenth["id"]
    assert only_match(editor, world, "+50.0")["field"] == "purity"


def test_short_phrases_read_sections_only_within_a_scope(world: World) -> None:
    """Two letters have no trigram: a project's search reads its own sections for them,
    and a search of every project finds whole captured values, titles and IDs instead."""
    reader = Api(world.browser("viewer"))
    entry = make(world, title="Buffer prep", body=[prose("Adjusted pH to 7.4 with NaOH")])
    for results in entry_results(reader, world, "ph")[:3]:
        [found] = results
        [match] = found["notebook_matches"]
        assert (found["id"], match["excerpt"]["match"]) == (entry["id"], "pH")
    unscoped = response(reader.post("/entities/search", {"q": "ph", "type": notebooks.ENTRY}))
    assert unscoped["items"] == []


def test_scalar_values_render_and_match_by_canonical_value() -> None:
    from iki_server.entities.notebook_search import render, terms
    from iki_server.entities.values import shape

    batch, lot = shape(BATCH).fields(), shape(LOT).fields()
    assert render(batch["purity"], 12.5, {}) == (True, "12.5", "12.5", None)
    assert render(batch["purity"], 1e-9, {}) == (True, "1e-09", "0.000000001", None)
    assert render(batch["shelf_life_days"], 30, {}) == (True, "30", "30", None)
    assert render(batch["stored"], False, {}) == (True, "No", "false", None)
    assert render(batch["made_on"], dt.date(2026, 3, 1), {}) == (
        True,
        "2026-03-01",
        "2026-03-01",
        None,
    )
    moment = dt.datetime(2026, 3, 1, 1, 30, tzinfo=dt.timezone(dt.timedelta(hours=-8)))
    assert render(batch["starts_at"], moment, {}) == (
        True,
        "2026-03-01T09:30:00Z",
        "2026-03-01T09:30:00Z",
        None,
    )
    assert render(batch["result"], "pass", {}) == (False, "Pass", "pass", None)
    assert render(batch["plate"], "  PL\n 7 ", {}) == (False, "PL 7", "pl 7", None)
    assert (render(batch["plate"], "x" * 201, {}) or ())[2:3] == (None,)
    # A quantity reads in the unit it was entered in, as the record shows it (ADR 0316).
    entered = {"concentration_unit": "ug/mL"}
    assert render(lot["concentration"], 1.25, entered) == (True, "1250", "1250", "ug/mL")
    assert render(lot["concentration"], 1.25, {"concentration_unit": "mg/mL"}) == (
        True,
        "1.25",
        "1.25",
        "mg/mL",
    )

    assert terms("12.50") == ["12.5"]
    assert terms("1.25E1") == ["12.5"]
    assert terms("-0.0") == ["0"]
    assert terms("YES") == ["true"]
    assert terms("false") == ["false"]
    assert terms("2026-03-01") == ["2026-03-01"]
    assert terms("2026-03-01T01:30:00-08:00") == ["2026-03-01T09:30:00Z"]
    assert terms("2026-03-01 09:30:00") == ["2026-03-01T09:30:00Z"]
    assert terms("2026-02-30") == []
    assert terms("12.5 mg") == []
    assert terms("nan") == []


def shared_capture(world: World) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Shared assay notebook", body=[prose("Plate reader run")])
    url = draft_path(entry)
    draft = response(editor.get(url + "/draft"))
    row = cells("Calibrant K9", 88, 500, "Kept for the stability study", None)
    draft = response(
        save(editor, url, draft, [*draft["body"], {"kind": "table", "table": samples(row)}])
    )
    captured = submit_table(editor, url, draft, draft["body"][1]["block_id"])
    checkpoint(editor, url, response(editor.get(url + "/draft")))
    return entry, row, captured["rows"][0]["entity"]


def test_result_access_token_scope_and_revocation_govern_value_matches(world: World) -> None:
    from test_oauth import bearer, signed_in_token

    entry, row, result = shared_capture(world)
    elsewhere = Project.objects.create(team=world.team, name="Stability")
    ProjectMembership.objects.create(
        project=elsewhere, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    ProjectLink.objects.create(entity_id=entry["id"], project=elsewhere)

    def found(token: str, term: str) -> tuple[list[str], int]:
        searched = bearer(token, "POST", "/entities/search", {"q": term})
        assert searched.status_code == 200, searched.content
        everything = bearer(token, "GET", "/search?" + urlencode({"q": term, "kind": "entities"}))
        [group] = everything.json()["groups"]
        return [item["id"] for item in searched.json()["items"]], group["total"]

    _, everywhere = signed_in_token(world, scope="read")
    _, held = signed_in_token(world, scope="read", projects=[elsewhere])
    assert found(everywhere["access_token"], "stability study") == ([entry["id"]], 1)
    # Held to the project the entry was shared into, the token reads the entry and its
    # prose, but not the result, which belongs to the entry's own project.
    assert found(held["access_token"], "Plate reader run") == ([entry["id"]], 1)
    assert found(held["access_token"], "stability study") == ([], 0)
    searched = bearer(held["access_token"], "POST", "/entities/search", {"q": "Plate reader"})
    assert all(m["result"] is None for m in searched.json()["items"][0]["notebook_matches"])
    revision = bearer(held["access_token"], "GET", f"/entities/{result['id']}/revisions/1")
    assert revision.status_code == 404

    # Losing the result loses its values everywhere, with the prose still found.
    reader = Api(world.browser("viewer"))
    assert only_match(reader, world, "stability study")["row_id"] == row["id"]
    Entity.objects.filter(pk=result["id"]).update(purged_at=timezone.now())
    assert value_matches(reader, world, "stability study") == [[], [], [], []]
    assert values_found(reader, world, "88") == [[], [], [], []]
    [group] = response(reader.get("/search", q="stability study", kind="entities"))["groups"]
    assert group["total"] == 0
    assert only_match(reader, world, "Plate reader run")["block_id"]
    Entity.objects.filter(pk=result["id"]).update(purged_at=None)

    ProjectMembership.objects.filter(project=world.project, user=world.users["viewer"]).delete()
    assert response(reader.post("/entities/search", {"q": "stability study"}))["items"] == []
    [group] = response(reader.get("/search", q="stability study", kind="entities"))["groups"]
    assert group["total"] == 0


def test_saved_views_and_search_downloads_rerun_value_access(world: World) -> None:
    entry, _, result = shared_capture(world)
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    project = str(world.project.pk)
    saved = response(
        editor.post(
            "/saved-searches",
            {
                "project": project,
                "name": "Stability calibrants",
                "query": {"q": "stability study"},
                "shared": True,
            },
        ),
        201,
    )
    view = response(viewer.get(f"/saved-searches/{saved['id']}"))

    def rerun() -> tuple[list[str], str]:
        searched = response(viewer.post("/entities/search", {**view["query"], "project": project}))
        download = viewer.get("/entities/search.csv", q="stability study", project=project)
        assert download.status_code == 200
        streamed = cast("StreamingHttpResponse", download)
        text = b"".join(cast("Iterator[bytes]", streamed.streaming_content)).decode()
        return [item["id"] for item in searched["items"]], text

    ids, text = rerun()
    assert ids == [entry["id"]] and entry["hrid"] in text
    Entity.objects.filter(pk=result["id"]).update(purged_at=timezone.now())
    ids, text = rerun()
    assert ids == [] and entry["hrid"] not in text


def antibody_capture(world: World) -> tuple[dict[str, Any], dict[str, Any]]:
    editor = Api(world.browser("editor"))
    entry = make(world, title="Antibody intake")
    url = draft_path(entry)
    draft = response(editor.get(url + "/draft"))
    row = cells("Abcam", "ab1791", "AB_302613", "rabbit", "LIMS-7781")
    table = {
        "type": ANTIBODY,
        "columns": [
            {"field": "vendor"},
            {"field": "catalog_number"},
            {"field": "rrid"},
            {"field": "host"},
            {"field": "lims_id"},
        ],
        "rows": [row],
    }
    draft = response(save(editor, url, draft, [{"kind": "table", "table": table}]))
    captured = submit_table(editor, url, draft, draft["body"][0]["block_id"])
    checkpoint(editor, url, response(editor.get(url + "/draft")))
    return entry, captured["rows"][0]["entity"]


def test_registry_values_keep_their_entry_pin_and_need_the_entry(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_registries import registrar

    from iki_server.entities.models import Entity

    _, result = antibody_capture(world)
    reader = Api(world.browser("viewer"))
    match = only_match(reader, world, "AB_302613")
    pinned = match["result"]["entry_revision"]
    assert match["field"] == "rrid" and pinned is not None
    assert only_match(reader, world, "Rabbit")["field"] == "host"

    # A registrar corrects the registry fact after capture. The value stays at its entry
    # pin, and opening the pin reads it as captured.
    record = Entity.objects.get(pk=result["id"])
    curator = registrar(world)
    entry_path = f"/entries/{record.entry_id}"
    read = curator.get(entry_path)
    changed = curator.patch(
        entry_path,
        {"values": {"rrid": "AB_999999"}, "reason": "Vendor corrected the RRID"},
        headers={"If-Match": read["ETag"]},
    )
    assert changed.status_code == 200, changed.content
    assert only_match(reader, world, "AB_302613")["result"]["entry_revision"] == pinned
    assert value_matches(reader, world, "AB_999999") == [[], [], [], []]
    path = f"/entities/{result['id']}/revisions/{result['revision']}"
    assert response(reader.get(path, entry_revision=pinned))["values"]["rrid"] == "AB_302613"
    assert reader.get(path, entry_revision=pinned + 99).status_code == 404

    # Without the entry, its registry fields contribute nothing; the record's own still do.
    actual = access.readable
    entry_id = record.entry_id
    assert entry_id is not None
    monkeypatch.setattr(access, "readable", lambda user: actual(user).exclude(pk=entry_id))
    assert value_matches(reader, world, "AB_302613") == [[], [], [], []]
    assert value_matches(reader, world, "Rabbit") == [[], [], [], []]
    assert only_match(reader, world, "LIMS-7781")["field"] == "lims_id"


def test_purged_results_take_their_captured_values_with_them(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from django.utils import timezone

    from iki_server.entities import registry
    from iki_server.entities.models import NotebookSearchValue
    from iki_server.plugins import purge, sync
    from iki_server.plugins.models import PluginPurge

    _, _, result = shared_capture(world)
    reader = Api(world.browser("viewer"))
    assert only_match(reader, world, "Calibrant K9")
    plugins = ("acme/dna", "acme/protein", "acme/prediction")
    lockfile = {
        "plugins": [
            {
                "name": name,
                "state": "detached" if name == "acme/protein" else "active",
                "version": "1.0.0",
                "sha": "a" * 40,
            }
            for name in plugins
        ]
    }
    monkeypatch.setattr(registry, "installed", lambda: lockfile)
    sync._states()
    # The search index goes with the records: it isn't among what refers to them, so
    # rebuilding it doesn't change the report someone confirms.
    assert NotebookSearchValue.objects.filter(entity__type__startswith="acme/protein.").exists()
    assert not [r for r in purge.report("acme/protein")["references"] if "search" in r["what"]]
    scheduled = purge.request(
        world.users["org_admin"],
        "acme/protein",
        "Retired",
        "acme/protein",
        shown=purge.digest(purge.report("acme/protein")),
    )
    PluginPurge.objects.filter(pk=scheduled.pk).update(run_after=timezone.now())
    while purge.tombstone_due():
        pass
    assert not NotebookSearchValue.objects.filter(entity_id=result["id"]).exists()
    assert value_matches(reader, world, "Calibrant K9") == [[], [], [], []]
    assert only_match(reader, world, "Plate reader run")


@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize("window", [1, 2, 64])
def test_entries_checked_in_order_fill_a_page_and_the_rest_follow_the_window(
    world: World, descending: bool, window: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from django.test.utils import CaptureQueriesContext

    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    monkeypatch.setattr(search, "_HIT_BATCH", 2)
    monkeypatch.setattr(search, "_DOCUMENT_WINDOW", window)
    private = Project.objects.create(team=world.team, name="Private digests")
    ProjectMembership.objects.create(
        project=private, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    ProjectMembership.objects.create(
        project=private, user=world.users["admin"], role=ProjectRole.ADMIN
    )
    choose(world, "author_signed", private)
    # Matching, plain and hidden entries interleaved, so a window can end
    # on any of them and a hidden hit sits between two visible ones.
    for kind in ("match", "plain", "hidden", "match", "plain", "plain", "match", "match"):
        make(
            world,
            project=private if kind == "hidden" else None,
            title=f"Digest {kind}",
            body=[prose("Trypsin digest" if kind != "plain" else "Buffer exchange")],
        )
    reader = world.users["viewer"]
    viewer = Api(world.browser("viewer"))
    records = search.queryset(reader, search.Search(q="Trypsin", type=notebooks.ENTRY))
    sign = "-" if descending else ""
    expected = [str(pk) for pk in records.order_by(sign + "pk").values_list("pk", flat=True)]
    assert len(expected) == 4

    query: dict[str, Any] = {
        "q": "Trypsin",
        "type": notebooks.ENTRY,
        "sort": [sign + "created_at"],
        "limit": 1,
    }
    found: list[str] = []
    cursor = None
    while True:
        with CaptureQueriesContext(connection) as ran:
            page = response(viewer.post("/entities/search", query | {"cursor": cursor}))
        reads = [q["sql"] for q in ran if q["sql"].startswith("SELECT checked.id")]
        # The next entries are read by key first. Only a full window that
        # leaves the page short reads the hits beyond it.
        assert 1 <= len(reads) <= 2
        assert "scope(entity_id) AS MATERIALIZED" in reads[0]
        found += [row["id"] for row in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert found == expected

    (group,) = response(viewer.get("/search", q="Trypsin", kind="entities"))["groups"]
    assert (group["total"], group["more_than_total"]) == (4, False)


def test_a_hidden_notebook_hit_never_fills_a_page_or_counts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    monkeypatch.setattr(search, "_HIT_BATCH", 2)
    private = Project.objects.create(team=world.team, name="Private notes")
    ProjectMembership.objects.create(
        project=private, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    ProjectMembership.objects.create(
        project=private, user=world.users["admin"], role=ProjectRole.ADMIN
    )
    choose(world, "author_signed", private)
    viewer = Api(world.browser("viewer"))
    for index in range(3):
        make(world, project=private, title=f"Dilution {index}", body=[prose("Dilution")])
    visible = [
        make(world, title=f"Dilution visible {index}", body=[prose("Dilution")])["id"]
        for index in range(3)
    ]
    make(world, project=private, title="Dilution after", body=[prose("Dilution")])
    query = {"q": "Dilution", "type": notebooks.ENTRY, "limit": 2}
    first = response(viewer.post("/entities/search", query))
    assert [row["id"] for row in first["items"]] == visible[:2]
    assert first["next_cursor"]
    last = response(viewer.post("/entities/search", query | {"cursor": first["next_cursor"]}))
    assert [row["id"] for row in last["items"]] == visible[2:]
    assert last["next_cursor"] is None
    (group,) = response(viewer.get("/search", q="Dilution", kind="entities"))["groups"]
    assert group["total"] == 3


def test_text_pages_recheck_shares_and_still_apply_the_filter(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    private = Project.objects.create(team=world.team, name="Private notes")
    ProjectMembership.objects.create(
        project=private, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    ProjectMembership.objects.create(
        project=private, user=world.users["admin"], role=ProjectRole.ADMIN
    )
    choose(world, "author_signed", private)
    notes = [
        make(world, project=private, title=f"Inositol {index}", body=[prose("Inositol")])
        for index in range(4)
    ]
    viewer = Api(world.browser("viewer"))
    for i in (0, 1, 3):
        ProjectLink.objects.create(entity_id=notes[i]["id"], project=world.project)
    # Even when the page contains a shared record, its excerpt must be
    # readable in the requested project at the time we prepare the page.
    reader = world.users["viewer"]
    shared = Entity.objects.get(pk=notes[1]["id"])
    assert notebook_search.previews(reader, "Inositol", [shared], project=world.project.pk)
    assert not notebook_search.previews(reader, "Inositol", [shared], project=private.pk)
    # All four match the text. A link can keep a key in consideration, but
    # the normal access and filter query must still exclude the fourth note.
    query = {
        "q": "Inositol",
        "type": notebooks.ENTRY,
        "where": {"field": "hrid", "op": "in", "value": [n["hrid"] for n in notes[:3]]},
        "limit": 1,
    }
    first = response(viewer.post("/entities/search", query))
    assert [row["id"] for row in first["items"]] == [notes[0]["id"]]
    assert first["next_cursor"]
    next_page = query | {"cursor": first["next_cursor"]}
    before = response(viewer.post("/entities/search", next_page))
    assert [row["id"] for row in before["items"]] == [notes[1]["id"]]
    assert before["next_cursor"] is None

    ProjectLink.objects.filter(entity_id=notes[1]["id"], project=world.project).delete()
    ProjectLink.objects.create(entity_id=notes[2]["id"], project=world.project)
    assert not notebook_search.previews(reader, "Inositol", [shared])
    after = response(viewer.post("/entities/search", next_page))
    assert [row["id"] for row in after["items"]] == [notes[2]["id"]]
    assert after["next_cursor"] is None

    # Even a shared title hit passing the filter still needs the normal
    # visibility check. Withhold it there, leaving the project link intact.
    Entity.objects.filter(pk=notes[0]["id"]).update(purged_at=timezone.now())
    denied = response(viewer.post("/entities/search", query))
    assert [row["id"] for row in denied["items"]] == [notes[2]["id"]]
    assert denied["next_cursor"] is None


@pytest.mark.parametrize("descending", [False, True])
def test_name_and_document_pages_split_a_tie_without_losing_a_hit(
    world: World, descending: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_search import made

    from iki_server.entities.models import Entity

    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    monkeypatch.setattr(search, "_HIT_BATCH", 2)
    monkeypatch.setattr(search, "_NAME_WINDOW", 2)
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    both = make(world, title="Lactase experiment", body=[prose("Lactase")])
    body = make(world, title="Results", body=[prose("Lactase")])
    title = make(world, title="Lactase follow-up", body=[prose("Results")])
    protein = made(
        editor, world.project, {"name": "Lactase", "sequence": "MKVLA"}, "acme/protein.Protein"
    )
    # Notebook HRIDs are unique. Give the registry record the middle
    # entry's HRID to force a tie across sources at the page boundary.
    Entity.objects.filter(pk=protein["id"]).update(hrid=body["hrid"])
    for project in (None, world.project.pk):
        query: dict[str, Any] = {"q": "Lactase", "limit": 2}
        if project:
            query["project"] = str(project)
        for field in ("hrid", "created_at"):
            query["sort"] = [("-" if descending else "") + field]
            # The unpaged predicate is the original search over all sources.
            records = search.queryset(
                world.users["viewer"], search.Search(q="Lactase", project=project)
            )
            sign = "-" if descending else ""
            order = [sign + "hrid", sign + "pk"] if field == "hrid" else [sign + "pk"]
            expected = [str(pk) for pk in records.order_by(*order).values_list("pk", flat=True)]
            assert set(expected) == {row["id"] for row in (both, body, title, protein)}
            if field == "hrid":
                assert set(expected[1:3]) == {body["id"], protein["id"]}
            first = response(viewer.post("/entities/search", query))
            assert [row["id"] for row in first["items"]] == expected[:2]
            assert first["next_cursor"]
            last = response(
                viewer.post("/entities/search", query | {"cursor": first["next_cursor"]})
            )
            assert [row["id"] for row in last["items"]] == expected[2:]
            assert last["next_cursor"] is None


@pytest.mark.parametrize("descending", [False, True])
def test_first_name_past_a_full_window_follows_filtered_hits_once(
    world: World, descending: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from django.test.utils import CaptureQueriesContext

    from iki_server.entities.models import Entity

    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    monkeypatch.setattr(search, "_NAME_WINDOW", 3)
    # Title only, so a hit lost by the window can't be rescued by its body.
    notes = [make(world, title=f"Bromelain {n}") for n in range(8)]
    if descending:
        notes.reverse()
    anchor, *notes = notes
    ids = [note["id"] for note in notes]
    sign = "-" if descending else ""
    # Check physical adjacency. Even a non-matching key occupies a window slot.
    ordered = Entity.objects.order_by(sign + "hrid", sign + "pk")
    keys = [str(key) for key in ordered.values_list("pk", flat=True)]
    start = keys.index(anchor["id"]) + 1
    assert keys[start : start + 7] == ids

    reader = Api(world.browser("viewer"))
    query: dict[str, Any] = {
        "q": "Bromelain",
        "limit": 2,
        "sort": [("-" if descending else "") + ("hrid")],
    }
    # All seven remaining keys are visible name hits. Filter out 4 and 5.
    query["where"] = {
        "field": "hrid",
        "op": "in",
        "value": [anchor["hrid"], *(notes[i]["hrid"] for i in (0, 1, 2, 5, 6))],
    }
    # Start after a real hit so unrelated fixture keys ahead of these
    # notes in either direction cannot change where the window ends.
    opening = response(reader.post("/entities/search", query | {"limit": 1}))
    assert [item["id"] for item in opening["items"]] == [anchor["id"]]
    assert opening["next_cursor"]

    def page(cursor: str | None) -> tuple[list[str], str | None]:
        with CaptureQueriesContext(connection) as calls:
            answer = response(reader.post("/entities/search", query | {"cursor": cursor}))
        (statement,) = (
            call["sql"]
            for call in calls.captured_queries
            if "first_keys AS MATERIALIZED" in call["sql"]
        )
        # The final fetch must use the bounded page keys. IN (subquery)
        # let a plan change rescan them for every preceding HRID.
        assert '"iki_entity"."id" = ANY((ARRAY(' in statement.split("WITH first_keys")[0]
        return [row["id"] for row in answer["items"]], answer["next_cursor"]

    # The first cursor is inside [1, 2, 3]. The next window [3, 4, 5]
    # contributes only 3. Key 6 must start the tail and 7 is the look-ahead.
    first, cursor = page(opening["next_cursor"])
    assert first == ids[:2] and cursor
    middle, cursor = page(cursor)
    assert middle == [ids[2], ids[5]] and cursor
    last, cursor = page(cursor)
    assert last == ids[6:] and cursor is None
