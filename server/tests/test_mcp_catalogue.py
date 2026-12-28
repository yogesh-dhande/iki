"""MCP tools by area, and their retirement (ADR 0398): every tool has an area, a client
lists the default areas and those its address names, and a tool goes only after its
deprecation has lasted through an LTS line."""

from __future__ import annotations

import re

import pytest

from iki_server.mcp import catalogue, tools
from iki_server.mcp.catalogue import Deprecation, Entry
from iki_spec import migration_api, releases


async def test_every_tool_has_a_row_and_an_area() -> None:
    server = tools.build()
    await server.check()
    names = {tool.name for tool in await server.every_tool()}
    assert names == {n for n, e in catalogue.entries().items() if not _gone(e)}
    assert {e.area for e in catalogue.entries().values()} == set(catalogue.areas())


async def test_a_tool_without_a_row_or_a_row_without_a_tool_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = tools.build()
    rows = dict(catalogue.entries())
    del rows["whoami"]
    rows["get_me"] = Entry("get_me", "entities")
    monkeypatch.setattr(catalogue, "entries", lambda: rows)
    with pytest.raises(RuntimeError) as refused:
        await server.check()
    assert "whoami has no row in catalogue.json" in str(refused.value)
    assert "get_me is in catalogue.json but isn't a tool: a tool goes only after" in str(
        refused.value
    )


async def test_the_default_areas_keep_the_catalogue_small() -> None:
    every = await tools.build().every_tool()
    default = [t for t in every if catalogue.entries()[t.name].area in catalogue.defaults()]
    assert catalogue.defaults() == {"entities", "runs"}
    # VS Code, for one, refuses more than 128 tools in a request.
    assert len(default) <= 60 < len(every)
    assert "list_tool_areas" in {t.name for t in default}


def test_an_address_lists_the_default_areas_and_those_it_names() -> None:
    assert catalogue.parse([]) == {"entities", "runs"}
    assert catalogue.parse(["notebooks, review", "runs"]) == {
        "entities",
        "runs",
        "notebooks",
        "review",
    }
    assert catalogue.parse(["all"]) == set(catalogue.areas())
    with pytest.raises(ValueError, match=r"no tool area notebook, sample\. Its areas are entities"):
        catalogue.parse(["notebook,sample"])
    assert catalogue.query({"entities", "runs"}) == ""
    assert catalogue.query({"review", "entities", "notebooks"}) == "?areas=notebooks,review"
    assert catalogue.query(catalogue.areas()) == "?areas=all"


def test_a_deprecated_tool_goes_in_the_lts_line_after_the_one_that_ships_it() -> None:
    problem = catalogue.removal_problem
    lines = ["1.0", "2.0", "3.0"]
    assert problem(None, lines) == "it isn't deprecated: deprecate it first"
    assert problem(Deprecation("1.2", "x"), lines) == ("its row doesn't say the release it goes in")
    assert problem(Deprecation("1.2", "x", "1.2.3"), lines) == (
        "it goes in a release after 1.2, which deprecated it"
    )
    assert problem(Deprecation("0.3", "x", "0.5"), []) == (
        "no LTS line includes its deprecation in 0.3 yet"
    )
    assert problem(Deprecation("0.3", "x", "1.4"), ["1.0"]) == (
        "the LTS line 1.0 keeps it, and no later LTS line has started"
    )
    # Deprecated in 1.0, the line 1.0 keeps it: it can go in 2.0.
    assert problem(Deprecation("1.0", "x", "1.6"), lines) == (
        "the LTS line 1.0 keeps it: it goes in 2.0 at the earliest"
    )
    assert problem(Deprecation("1.0", "x", "2.0"), lines) is None
    # Deprecated in 1.2, after the line 1.0 started, the line 2.0 is the first to ship it.
    assert problem(Deprecation("1.2", "x", "2.1"), lines) == (
        "the LTS line 2.0 keeps it: it goes in 3.0 at the earliest"
    )
    assert problem(Deprecation("1.2", "x", "3.0.1"), lines) is None
    # A tool still here may plan a release the lines started so far don't rule out.
    assert problem(Deprecation("1.2", "x", "3.0"), ["1.0"], planned=True) is None
    assert problem(Deprecation("1.0", "x", "1.0"), ["1.0"], planned=True) == (
        "it goes in a release after 1.0, which deprecated it"
    )
    assert problem(Deprecation("1.0", "x", "1.5"), lines, planned=True) == (
        "the LTS line 1.0 keeps it: it goes in 2.0 at the earliest"
    )


async def test_each_tool_goes_only_after_its_deprecation_lasted_an_lts_line() -> None:
    """A tool that's gone was deprecated, with its replacement, through an LTS line, and
    one still here hasn't reached its removal release. From the first LTS line on,
    catalogue.json never loses a row (ADR 0398)."""
    lines = migration_api.lts_lines(migration_api.anchors())
    here = releases.release(releases.iki())[:2]
    have = {tool.name for tool in await tools.build().every_tool()}
    for entry in catalogue.entries().values():
        deprecation = entry.deprecation
        if entry.name not in have:
            assert catalogue.removal_problem(deprecation, lines) is None, entry.name
            assert deprecation is not None
            assert releases.release(str(deprecation.removed))[:2] <= here, entry.name
        if deprecation is None:
            continue
        assert releases.release(deprecation.since)[:2] <= here, entry.name
        if re.fullmatch(r"[a-z_]+", deprecation.use):
            assert deprecation.use in have, f"{entry.name}: use {deprecation.use}, a tool"
        if entry.name in have and deprecation.removed is not None:
            planned = catalogue.removal_problem(deprecation, lines, planned=True)
            assert planned is None, f"{entry.name}: {planned}"
            assert releases.release(deprecation.removed)[:2] > here, (
                f"{entry.name} goes in {deprecation.removed}: remove it"
            )


async def test_a_deprecated_tool_carries_its_notice() -> None:
    entry = Entry("old_search", "entities", Deprecation("1.2", "search_entities", "3.0"))
    [listing] = [t for t in await tools.build().every_tool() if t.name == "search_entities"]
    marked = catalogue.mark(listing.model_copy(update={"name": "old_search"}), entry)
    assert marked.meta == {
        "org.ikisci/area": "entities",
        "org.ikisci/deprecation": {
            "deprecated_in": "1.2",
            "use": "search_entities",
            "removed_in": "3.0",
            "kept_until": "the end of the first LTS line that includes its deprecation",
        },
    }
    assert str(marked.description).startswith(
        "Deprecated in Iki 1.2: use search_entities instead. old_search stays until the end "
        "of the first LTS line that includes its deprecation.\n\nEntities the person can read"
    )
    assert catalogue.mark(listing, catalogue.entries()["search_entities"]).meta == {
        "org.ikisci/area": "entities"
    }


def _gone(entry: Entry) -> bool:
    deprecation = entry.deprecation
    if deprecation is None or deprecation.removed is None:
        return False
    return releases.release(deprecation.removed)[:2] <= releases.release(releases.iki())[:2]
