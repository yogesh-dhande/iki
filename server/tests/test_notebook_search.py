"""Section matches point to numbered notebook evidence and obey the caller's access."""

from typing import Any

import pytest
from api_client import Api
from django.db import connection
from org_world import World
from test_notebook_entries import (
    checkpoint,
    draft_path,
    make,
    prose,
    response,
    save,
    section,
    world,
)

from iki_server.entities import access, search
from iki_server.entities.models import NotebookSearchDocument
from iki_server.org.models import ProjectMembership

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


def test_unindexed_snapshots_use_the_same_literal_passages_and_anchors(world: World) -> None:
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
    for results in section_results(api, world, term):
        [found] = results
        assert found["notebook_matches"] == indexed["notebook_matches"]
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
    entry = make(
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
    for indexed in (True, False):
        if not indexed:
            NotebookSearchDocument.objects.filter(entity_id=entry["id"]).delete()
        assert section_results(api, world, file.name) == [[], [], [], []]
        [group] = response(api.get("/search", q=file.name, kind="entities"))["groups"]
        assert group["total"] == 0
        [found] = section_results(api, world, term)[1]
        assert found["notebook_matches"][0]["excerpt"]["match"] == term
        assert file.name not in str(found["notebook_matches"])


def test_bounded_search_restores_jit_after_the_page() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('jit', 'on', true)")
        with search.time_limit(pages=False):
            cursor.execute("SHOW jit")
            assert cursor.fetchone() == ("off",)
        cursor.execute("SHOW jit")
        assert cursor.fetchone() == ("on",)
