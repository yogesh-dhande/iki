"""What an entry says beside its document is searchable (ADR 0363, amended 2026-12-06): a
protocol step's deviation or skip, an amendment's reason and a review's return reason, each
shown only to whoever may read what shows it, and opened where it shows. A whole ID typed
names its record first in every list that finds records by text."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest
from api_client import Api, seen
from django.core.management import CommandError
from org_world import World, build_world
from test_notebook_entries import (
    AUTHOR,
    QA,
    REVIEWER,
    checkpoint,
    choose,
    draft_path,
    make,
    prose,
    response,
    save,
)
from test_notebook_protocols import (
    APPROVER,
    PUBLISHER,
    approve,
    protocol,
    publish,
    run_url,
    start_with,
)
from test_signatures import ready, second_factor_provider, signed
from test_states import roles

from iki_server.entities import access, notebook_search, protocols, search
from iki_server.entities.models import NotebookSearchDocument, NotebookSearchNote
from iki_server.org.models import ProjectMembership
from iki_server.reviews import choices

pytestmark = pytest.mark.django_db


@pytest.fixture
def entries_world() -> World:
    """As the notebook's own tests: an author, a reviewer and QA."""
    world = build_world()
    roles(world, editor=(AUTHOR,), admin=(REVIEWER,), viewer=(QA,))
    ready(world)
    choose(world, "author_signed")
    return world


@pytest.fixture
def protocols_world() -> World:
    return with_protocols(build_world())


def with_protocols(world: World) -> World:
    """A lab with approved methods to start notebook runs from."""
    roles(world, editor=(AUTHOR,), admin=(APPROVER, PUBLISHER), viewer=(PUBLISHER,))
    ready(world)
    choose(world, "author_signed")
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure="iki/core.notebook_protocol_review@1",
        flow="approval",
        binding={"author": AUTHOR, "approver": APPROVER},
    )
    return world


def results(api: Api, world: World, term: str) -> list[list[dict[str, Any]]]:
    """Each list that finds entries by what they say: the records list, its search, the
    project's notebook and search everything."""
    project = str(world.project.pk)
    return [
        api.every("/entities", q=term, project=project),
        response(api.post("/entities/search", {"q": term, "project": project}))["items"],
        api.every(f"/projects/{project}/notebook/entries", q=term),
        response(api.get("/search", q=term, kind="entities"))["groups"][0]["results"],
    ]


def matches(api: Api, world: World, term: str, entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The entry's matches for `term`: the same in every list."""
    found: list[list[dict[str, Any]]] = []
    for each in results(api, world, term):
        [hit] = [r for r in each if r["id"] == entry["id"]]
        found.append(hit["notebook_matches"])
    assert all(m == found[0] for m in found), term
    return found[0]


def nowhere(api: Api, world: World, term: str) -> bool:
    return results(api, world, term) == [[], [], [], []]


def hidden(api: Api, term: str) -> bool:
    """Found nowhere by someone who has left the project, whose notebook they can't open."""
    return [
        api.every("/entities", q=term),
        response(api.post("/entities/search", {"q": term}))["items"],
        response(api.get("/search", q=term, kind="entities"))["groups"][0]["results"],
    ] == [[], [], []]


# --- Protocol steps ----------------------------------------------------------------------


def lysis_run(world: World) -> tuple[dict[str, Any], str, str]:
    """An entry run from a published lysis method: its run's address and the first step's
    published ID."""
    _, ref = protocol(world, "3")
    approve(world, ref)
    response(publish(world, ref))
    entry = response(start_with(world, ref, title="His6-PRK expression, lysis"), 201)
    url = run_url(entry)
    run = response(Api(world.browser("editor")).get(url))
    return entry, url, run["steps"][0]["block_id"]


def test_a_deviation_is_found_on_its_step_and_follows_its_outcome(
    protocols_world: World,
) -> None:
    world = protocols_world
    editor = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    entry, url, published_step = lysis_run(world)
    before = response(editor.get(url))
    entry_step = before["steps"][0]["entry_block_id"]
    deviation = {
        "status": "done_with_deviation",
        "performed": "Lysed with an Avestin EmulsiFlex-C3 at 15,000 psi, three passes.",
        "reason": "Sonicator FAC-1182 was out of service.",
    }
    changed = response(
        editor.put(f"{url}/steps/{published_step}", deviation, headers=seen(before["revision"]))
    )

    [done] = matches(reader, world, "emulsiflex", entry)
    assert done == {
        "revision": changed["revision"],
        "block_id": entry_step,
        "excerpt": {
            "before": "Lysed with an Avestin ",
            "match": "EmulsiFlex",
            "after": "-C3 at 15,000 psi, three passes.",
        },
        "block_kind": "step",
        "section": "Setup",
        "row_id": None,
        "field": None,
        "unit": None,
        "result": None,
        "note": "deviation",
    }
    [why] = matches(reader, world, "out of service", entry)
    assert (why["note"], why["block_id"], why["excerpt"]["match"]) == (
        "deviation",
        entry_step,
        "out of service",
    )
    # The revision it opens at shows the outcome on its step.
    at = response(editor.get(f"{url}?revision={done['revision']}"))
    [shown] = [s for s in at["steps"] if s["entry_block_id"] == entry_step]
    assert shown["performed"] == deviation["performed"]
    assert notebook_search.verify(UUID(entry["id"]))

    # Skipped instead: what it said before is no longer found, and the skip's reason is.
    skipped = response(
        editor.put(
            f"{url}/steps/{published_step}",
            {"status": "skipped", "reason": "Pellet was lost in the centrifuge."},
            headers=seen(changed["revision"]),
        )
    )
    assert nowhere(reader, world, "EmulsiFlex")
    [skip] = matches(reader, world, "pellet was lost", entry)
    assert (skip["note"], skip["block_id"], skip["revision"]) == (
        "skip",
        entry_step,
        skipped["revision"],
    )
    assert notebook_search.verify(UUID(entry["id"]))

    # Done as published: nothing of it is a note.
    response(
        editor.put(
            f"{url}/steps/{published_step}",
            {"status": "done", "reason": ""},
            headers=seen(skipped["revision"]),
        )
    )
    assert nowhere(reader, world, "pellet was lost")
    assert not NotebookSearchNote.objects.filter(document_id=entry["id"]).exists()

    # Only for whoever may read the entry.
    ProjectMembership.objects.filter(project=world.project, user=world.users["viewer"]).delete()
    response(
        editor.put(
            f"{url}/steps/{published_step}",
            deviation,
            headers=seen(response(editor.get(url))["revision"]),
        )
    )
    assert hidden(reader, "EmulsiFlex")
    assert matches(editor, world, "EmulsiFlex", entry)


# --- Amendments ----------------------------------------------------------------------------


def test_an_amendment_reason_shows_only_to_readers_of_the_entry_it_amends(
    entries_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_notebook_amendments import release

    world = entries_world
    source, proof = release(world)
    editor = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    reason = "The working table used the 1:10 dilution where the method says 1:20."
    addendum = response(
        editor.post(
            draft_path(source) + "/amendments",
            {"title": "Addendum: dilution", "reason": reason, "body": [prose("Recalculated.")]},
            headers=seen(proof.revision + 1),
        ),
        201,
    )
    # Checkpointed: the addendum has a numbered document, and its note.
    url = draft_path(addendum)
    checkpoint(editor, url, response(editor.get(url + "/draft")))
    current = response(editor.get(f"/entities/{addendum['id']}"))["revision"]
    [match] = matches(reader, world, "working table used", addendum)
    assert match == {
        "revision": current,
        "block_id": None,
        "excerpt": {
            "before": "The ",
            "match": "working table used",
            "after": " the 1:10 dilution where the method says 1:20.",
        },
        "block_kind": None,
        "section": None,
        "row_id": None,
        "field": None,
        "unit": None,
        "result": None,
        "note": "amendment",
    }
    assert notebook_search.verify(UUID(addendum["id"]))

    # A reader who can't open the entry it amends: its reason is neither a match nor an
    # excerpt, though the addendum's own text still is.
    actual = access.visible
    monkeypatch.setattr(access, "visible", lambda user: actual(user).exclude(pk=source["id"]))
    assert nowhere(reader, world, "working table used")
    [own] = matches(reader, world, "Recalculated", addendum)
    assert own["note"] is None
    assert reason not in str(own)


# --- Returns for correction --------------------------------------------------------------


def test_each_return_reason_is_found_at_the_revision_that_returned_it(
    entries_world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = entries_world
    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    author = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    entry = make(world, title="IL-6 ELISA, plate 3", protocol_id="SOP-7", protocol_revision="2")
    url = draft_path(entry)
    saved = response(save(author, url, response(author.get(url + "/draft")), [prose("1.92")]))
    checkpoint(author, url, saved, "submit")
    signed(world, "editor", entry["id"], "submitted", field="review")
    first = "Fraction 2 was included in the pool; repeat without it."
    returned = signed(world, "admin", entry["id"], "recorded", field="review", reason=first)
    assert returned.signature is not None
    returned_at = response(author.get(f"/entities/{entry['id']}"))["revision"]

    [match] = matches(reader, world, "fraction 2 was included", entry)
    assert (match["note"], match["block_id"], match["revision"]) == ("return", None, returned_at)
    assert match["excerpt"]["match"] == "Fraction 2 was included"
    # The revision it opens at gives that reason.
    assert response(reader.get(f"/entities/{entry['id']}/revisions/{returned_at}"))["reason"] == (
        first
    )

    # Corrected, with an edit reason, and returned again: each return is found where it was
    # made, and an edit's reason isn't a return's.
    draft = response(author.get(url + "/draft"))
    fix = "Pooled fractions 3 to 5 only"
    again = response(save(author, url, draft, [prose("1.88, wrong plate map")], reason=fix))
    author.post(
        url + "/checkpoints",
        {"edit": again["edit"], "kind": "submit", "reason": fix},
        headers=seen(again["revision"]),
    )
    signed(world, "editor", entry["id"], "submitted", field="review")
    signed(world, "admin", entry["id"], "recorded", field="review", reason="Wrong plate map")
    second_at = response(author.get(f"/entities/{entry['id']}"))["revision"]
    assert nowhere(reader, world, "fractions 3 to 5")
    [match] = matches(reader, world, "fraction 2 was included", entry)
    assert match["revision"] == returned_at
    match = next(m for m in matches(reader, world, "wrong plate map", entry) if m["note"])
    assert (match["note"], match["revision"]) == ("return", second_at)
    assert notebook_search.verify(UUID(entry["id"]))

    # Force the wide lookup. An older document must not suppress a readable
    # return reason, even when both sources have the same matching text.
    monkeypatch.setattr(search, "_LINK_LIMIT", 0)
    NotebookSearchDocument.objects.filter(entity_id=entry["id"]).update(sequence=0)
    assert nowhere(reader, world, "1.88")
    [match] = matches(reader, world, "wrong plate map", entry)
    assert match["note"] == "return"

    ProjectMembership.objects.filter(project=world.project, user=world.users["viewer"]).delete()
    assert hidden(reader, "wrong plate map")
    assert matches(author, world, "wrong plate map", entry)


# --- The operator's backfill and verify ----------------------------------------------------


def test_backfill_rebuilds_and_verify_checks_the_notes(protocols_world: World) -> None:
    from test_notebook_search_backfill import run

    world = protocols_world
    editor = Api(world.browser("editor"))
    reader = Api(world.browser("viewer"))
    entry, url, published_step = lysis_run(world)
    before = response(editor.get(url))
    response(
        editor.put(
            f"{url}/steps/{published_step}",
            {"status": "skipped", "reason": "Lysate held overnight at 4 °C instead."},
            headers=seen(before["revision"]),
        )
    )
    # As an earlier layout built it, without notes.
    NotebookSearchNote.objects.filter(document_id=entry["id"]).delete()
    NotebookSearchDocument.objects.filter(entity_id=entry["id"]).update(version=2)
    assert nowhere(reader, world, "held overnight")
    assert not notebook_search.verify(UUID(entry["id"]))
    with pytest.raises(CommandError, match="1 entries differ"):
        run("--verify")
    assert notebook_search.awaiting([UUID(entry["id"])]) == [UUID(entry["id"])]

    run()
    [match] = matches(reader, world, "held overnight", entry)
    assert match["note"] == "skip"
    assert notebook_search.verify(UUID(entry["id"]))
    assert notebook_search.awaiting([UUID(entry["id"])]) == []


# --- A whole ID names its record first ----------------------------------------------------


def test_a_whole_id_names_its_record_first_on_the_first_page_only(entries_world: World) -> None:
    """Newer entries that mention an ID don't push the record it names off the first page,
    whatever the list's order, and it isn't listed again on the next."""
    world = entries_world
    api = Api(world.browser("viewer"))
    protocol = make(world, title="Ni-NTA purification of His6-PRK", body=[prose("Bind, wash.")])
    hrid = protocol["hrid"]
    mentions = [
        make(world, title=f"Purification run {n}", body=[prose(f"Followed {hrid} as written.")])
        for n in range(3)
    ]
    project = str(world.project.pk)
    lists: dict[str, Callable[[dict[str, str]], Any]] = {
        "records": lambda cursor: api.get(
            "/entities", q=hrid.lower(), project=project, limit=2, **cursor
        ),
        "search": lambda cursor: api.post(
            "/entities/search",
            {
                "q": hrid,
                "project": project,
                "limit": 2,
                "sort": {"field": "updated_at", "descending": True},
                **cursor,
            },
        ),
        "notebook": lambda cursor: api.get(
            f"/projects/{project}/notebook/entries", q=hrid, limit=2, **cursor
        ),
    }
    for name, read in lists.items():
        page = response(read({}))
        assert page["items"][0]["id"] == protocol["id"], name
        assert len(page["items"]) == 2, name
        seen_ids = [e["id"] for e in page["items"]]
        while page["next_cursor"]:
            page = response(read({"cursor": page["next_cursor"]}))
            seen_ids += [e["id"] for e in page["items"]]
        assert sorted(seen_ids) == sorted([protocol["id"], *(m["id"] for m in mentions)]), name

    # The start of an ID names none whole: the list's own order, the latest changed first.
    prefix = response(
        api.post(
            "/entities/search",
            {
                "q": hrid[:-1],
                "project": project,
                "sort": {"field": "updated_at", "descending": True},
            },
        )
    )
    assert prefix["items"][0]["id"] == mentions[-1]["id"]


def test_a_batch_keeps_notes_and_captured_rows_with_their_entries(protocols_world: World) -> None:
    from test_notebook_amendments import release
    from test_notebook_search_backfill import captured

    from iki_server.entities.models import NotebookEdit, NotebookSearchPassage, NotebookSearchValue

    world = protocols_world
    editor = Api(world.browser("editor"))
    _, ref = protocol(world)
    approve(world, ref)
    response(publish(world, ref))
    for outcome in (
        {"status": "skipped", "reason": "No pellet"},
        {"status": "done_with_deviation", "performed": "Two passes", "reason": "High yield"},
    ):
        url = run_url(response(start_with(world, ref, title=outcome["reason"]), 201))
        run = response(editor.get(url))
        step = run["steps"][0]["block_id"]
        response(editor.put(f"{url}/steps/{step}", outcome, headers=seen(run["revision"])))

    roles(world, admin=(REVIEWER,), viewer=(QA,))
    for label in ("A", "B"):
        captured(world, f"Plate {label}", f"Retain {label}")
    source, proof = release(world)
    amendment = response(
        editor.post(
            draft_path(source) + "/amendments",
            {"title": "Addendum", "reason": "Wrong dilution", "body": [prose("Recalculated")]},
            headers=seen(proof.revision + 1),
        ),
        201,
    )
    url = draft_path(amendment)
    checkpoint(editor, url, response(editor.get(url + "/draft")))

    ready(world, second_factor_provider())
    choose(world, "regulated_qc")
    entry = make(world, title="ELISA", protocol_id="SOP-7", protocol_revision="2")
    url = draft_path(entry)
    draft = response(save(editor, url, response(editor.get(url + "/draft")), [prose("1.92")]))
    checkpoint(editor, url, draft, "submit")
    signed(world, "editor", entry["id"], "submitted", field="review")
    signed(world, "admin", entry["id"], "recorded", field="review", reason="Repeat assay")

    def projection() -> list[list[dict[str, Any]]]:
        return [
            [dict(row) for row in model.objects.order_by("pk").values()]
            for model in (
                NotebookSearchDocument,
                NotebookSearchPassage,
                NotebookSearchNote,
                NotebookSearchValue,
            )
        ]

    expected = projection()
    assert {row["kind"] for row in expected[2]} == {"deviation", "skip", "amendment", "return"}
    assert len({row["document_id"] for row in expected[3]}) == 2
    edits = [
        NotebookEdit.objects.get(entity_id=doc.entity_id, sequence=doc.sequence)
        for doc in NotebookSearchDocument.objects.order_by("-pk")
    ]
    NotebookSearchDocument.objects.all().delete()
    notebook_search.index(edits)
    assert projection() == expected
