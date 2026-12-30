# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Count API requests from fresh, signed-in browser page loads."""

import re
import sys
from collections import Counter
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from org_world import World
from playwright.sync_api import Browser, Locator, Page, Request, Route
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    browser,
    playwright,
    server,
    session_cookie,
    world,
)
from test_browser_notebook import entry, notebook
from test_notebook_entries import fixture_file

from iki_server.entities import folders
from iki_server.entities import services as entities
from iki_server.entities.models import Entity, ProjectLink
from iki_server.runs import catalog
from iki_server.runs import services as runs

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

# Observe the real stream's ready event and the order in which the page calls fetch.
# HTTP response headers alone don't say when the browser received the ready event.
WATCH_RUN_READS = r"""
(() => {
  const run = "/api/v1" + location.pathname.replace(/\/$/, "");
  const reads = { beforeReady: 0, afterReady: 0 };
  window.__runPageReads = reads;
  let ready = false;
  const Stream = window.EventSource;
  window.EventSource = class extends Stream {
    constructor(url, options) {
      super(url, options);
      if (new URL(url, location.href).pathname === run + "/events") {
        this.addEventListener("ready", () => { ready = true; }, { once: true });
      }
    }
  };
  const fetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const path = new URL(input instanceof Request ? input.url : input, location.href).pathname;
    if (path === run + "/page") {
      if (ready) reads.afterReady++;
      else reads.beforeReady++;
    }
    return fetch(input, init);
  };
})();
"""


def measured(page: Page, path: str, contents: Locator, project_link: Locator) -> Counter[str]:
    asked: Counter[str] = Counter()

    def sent(request: Request) -> None:
        url = urlsplit(request.url)
        if url.path.startswith("/api/v1/"):
            asked[f"{request.method} {url.path}" + (f"?{url.query}" if url.query else "")] += 1

    page.on("request", sent)
    with page.expect_request("**/api/v1/events"):
        page.goto(path)
        contents.wait_for()
        project_link.wait_for()
    return asked


def project_lookup(asked: Counter[str], slug: str) -> int:
    """A cold page can resolve its web address once before reading the project by ID."""
    reads = asked[f"GET /api/v1/projects?slug={slug}"]
    assert reads <= 1, asked
    return reads


def run_catch_up(page: Page, asked: Counter[str], hrid: str) -> int:
    reads = page.wait_for_function(
        "() => window.__runPageReads.afterReady > 0 && window.__runPageReads"
    ).json_value()
    request = f"GET /api/v1/runs/{hrid}/page"
    started = reads["beforeReady"] + reads["afterReady"]
    if asked[request] < started:
        page.wait_for_event("request", predicate=lambda _: asked[request] >= started)
    # ADR 0336 allows the slow stream's fallback read and one catch-up. A normal
    # load still has one read, and every other URL is counted in full.
    return int(reads["beforeReady"] == 1 and reads["afterReady"] == 1)


def test_requests_on_fresh_page_loads(browser: Browser, server: Server, world: World) -> None:
    user = world.users["admin"]
    type_name = "acme/protein.Protein"
    protein = entities.create(
        user, type_name, world.project, {"sequence": "MKVL", "name": "ABL1"}
    ).entity
    action = catalog.action("acme/protein.compute_properties")
    assert action is not None
    (run,) = runs.launch_each(user, action, world.project, "protein", [protein.pk], {}, {})
    record = Entity.objects.get(pk=protein.pk)
    folder = folders.create(user, world.project, "Assays", None, 0)
    folders.change_placements(user, world.project, [record.pk], None, folder.pk)
    ProjectLink.objects.create(entity=record, project=world.archived, linked_by=user)
    # An entry that mentions the protein in its text and shows it as a record block.
    notebook(world)
    written = entry(
        world,
        "ABL1 thermal shift",
        [
            {
                "kind": "prose",
                "prose": [{"text": "Melted "}, {"text": "@", "mention": str(record.pk)}],
            },
            {"kind": "record", "record_id": str(record.pk)},
        ],
    )
    # An entry with a file block, named values and a working table that names the protein.
    plate = fixture_file(world, "text/plain", "e")
    working = entry(
        world,
        "ABL1 dilution series",
        [
            {"kind": "file", "file": str(plate.pk), "caption": "Plate 1"},
            {"kind": "working_values", "working_values": {"reactions": {"value": 12}}},
            {
                "kind": "working_table",
                "working_table": {
                    "columns": [
                        {"name": "protein", "label": "Protein"},
                        {"name": "volume", "label": "Volume", "unit": "uL"},
                    ],
                    "rows": [
                        {
                            "id": str(uuid4()),
                            "cells": {"protein": {"record_id": str(record.pk)}, "volume": 10},
                        }
                    ],
                },
            },
        ],
    )
    # An inspection copy of the protein, written and ready (ADR 0343).
    from iki_server.bundles import inspection
    from iki_server.bundles.models import ExportState

    copy = inspection.start(
        user,
        world.project,
        kind="copy",
        entities=[inspection.Pick(str(record.pk))],
        linked=False,
        reason="Internal QA",
    )
    copy.state = ExportState.READY
    copy.sha256 = "a" * 64
    copy.size = 9120
    copy.inspection_result = {"entities": 1, "copies": 1, "withheld": 0, "omissions": {}}
    copy.inspection = {
        **(copy.inspection or {}),
        "copies": [{"entity": str(record.pk), "revision": record.revision, "entry_revision": None}],
    }
    copy.save()
    cookie = session_cookie(user)
    project = f"/projects/{world.project.slug}/"
    # A record's page reads its discussion's threads (ADR 0362), to say how many there are:
    # one request more than without it. The rest of the discussion, and its stream, wait
    # until it's opened. A project's pages read its count for their tabs, beside its header,
    # which counts nothing (ADR 0176).
    for name, path, budget in (
        ("record", f"/entities/{record.hrid}/?project={world.project.slug}", 9),
        ("entry", f"/entities/{written.hrid}/", 14),
        ("working entry", f"/entities/{working.hrid}/", 19),
        ("project", project, 9),
        # The records list takes the installed types from the catalogue every page shares,
        # which a page opened again revalidates rather than receives (ADR 0438).
        ("records list", project + "entities/", 10),
        ("run", f"/runs/{run.hrid}/", 7),
        ("notebook", project + "notebook/", 9),
        # Protocols reads whether the project has chosen how they're approved, to say so.
        ("protocols", project + "notebook/protocols/", 10),
        ("templates", project + "notebook/templates/", 9),
        ("inspection", project + "inspection/", 9),
        ("inspection export", project + f"inspection/{copy.pk}/", 8),
    ):
        with browser.new_context(base_url=server.url) as context:
            context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
            page = context.new_page()
            main = page.get_by_role("main")
            contents = {
                "record": main.get_by_role("region", name="Details").get_by_role(
                    "link", name=world.archived.name, exact=True
                ),
                # Its record block, once its references are read.
                "entry": main.get_by_role("group", name="Record, run or file").get_by_role(
                    "link", name=record.hrid
                ),
                # Its file block, once what came of the file is read.
                "working entry": main.get_by_role("group", name="File").get_by_text(
                    "No records imported, no runs."
                ),
                "project": main.get_by_role("list", name="Recent changes"),
                "records list": main.get_by_role("link", name=record.hrid, exact=True),
                "run": main.get_by_role("region", name="Inputs").get_by_role(
                    "link", name=record.hrid, exact=True
                ),
                "notebook": main.get_by_role("table", name="Entries").get_by_text(written.title),
                "protocols": main.get_by_text("No protocols yet.", exact=True),
                "templates": main.get_by_text("No templates yet.", exact=True),
                "inspection": main.get_by_role(
                    "table", name="Your inspection exports, newest first"
                ).get_by_role("link", name=re.compile(record.hrid)),
                "inspection export": main.get_by_role("region", name="What it holds").get_by_role(
                    "link", name=f"{record.hrid}, revision {record.revision}"
                ),
            }
            project_link = page.get_by_role("navigation", name="Main").get_by_role(
                "link", name=world.project.name, exact=True
            )
            if name == "run":
                page.add_init_script(WATCH_RUN_READS)
            asked = measured(page, path, contents[name], project_link)
            if name == "record":
                page.get_by_role("list", name="In folder", exact=True).get_by_role(
                    "link", name="Assays"
                ).wait_for()
            if name in ("record", "entry", "working entry"):
                # Its discussion, once its threads are read: none yet.
                main.get_by_role("button", name="Start a discussion").wait_for()
            catch_up = run_catch_up(page, asked, run.hrid) if name == "run" else 0
            sys.stdout.write(f"\n{name}: {asked.total()} API requests\n")
            for request, count in sorted(asked.items()):
                sys.stdout.write(f"  {count} × {request}\n")
            assert asked.total() <= budget + catch_up + project_lookup(asked, world.project.slug), (
                name,
                asked,
            )
            run_page = f"GET /api/v1/runs/{run.hrid}/page"
            # Its notebook blocks' buttons share the discussion's read of its threads.
            threads = [r for r in asked if "/comment-threads" in r]
            assert len(threads) == (name in ("record", "entry", "working entry")), asked
            assert not any("/comment-events" in r for r in asked), asked
            assert all(
                count == 1 + (catch_up if request == run_page else 0)
                for request, count in asked.items()
            ), (name, asked)
            if name == "entry":
                # Its mentions and record block are read once, for the saved draft; nothing
                # is searched until someone types @.
                assert sum("/references" in request for request in asked) == 1, asked
                assert not any("/search" in request for request in asked), asked
            if name == "working entry":
                # Opening it calculates nothing, and its units are read once.
                assert not any("/working-tables/preview" in request for request in asked), asked
                assert sum("/notebook-working-units" in request for request in asked) == 1, asked
            if name == "record":
                assert not any("/folders" in request for request in asked), asked
                assert not any("/revisions" in request for request in asked), asked
                assert not any("/graph?" in request for request in asked), asked


def test_the_record_list_asks_for_its_first_page_beside_its_projects_reads(
    browser: Browser, server: Server, world: World
) -> None:
    """Its first page waits only on the project and the installed types: the project's
    header and its tab's own reads go beside it, not before it. Held unanswered, they
    don't keep it from being asked for."""
    user = world.users["admin"]
    made = entities.create(
        user, "acme/protein.Protein", world.project, {"sequence": "MKVL", "name": "ABL1"}
    )
    record = Entity.objects.get(pk=made.entity.pk)
    reads = re.compile(r"/api/v1/projects/[^/?]+/(page|entities-page)(\?|$)")
    with browser.new_context(base_url=server.url) as context:
        context.add_cookies(
            [{"name": "iki_session", "value": session_cookie(user), "url": server.url}]
        )
        page = context.new_page()
        held: list[Route] = []
        page.route(reads, held.append)
        with page.expect_request("**/api/v1/entities/search", timeout=15_000):
            page.goto(f"/projects/{world.project.slug}/entities/")
        for route in held:
            route.continue_()
        page.unroute(reads)
        page.get_by_role("main").get_by_role("link", name=record.hrid, exact=True).wait_for()


def test_requests_on_fresh_template_edition_loads(
    browser: Browser, server: Server, world: World
) -> None:
    """A template's page reads it and then its editions, once each, and is shown with both;
    comparing two editions reads the later one, the editions and the earlier one, once each
    (ADR 0335). Neither reads an edition's revisions."""
    from test_browser_notebook_template_editions import grant, transfer
    from test_notebook_templates import MANAGER, choose_template
    from test_signatures import signed

    from iki_server.entities import notebook_templates

    notebook(world)
    choose_template(world)
    grant(world, "admin", MANAGER)
    first = transfer(world, "admin")
    signed(world, "admin", str(first.pk), "signed", field="review")
    first.refresh_from_db()
    made = notebook_templates.new_draft(
        world.users["admin"],
        first,
        first.revision,
        {"body": [{"kind": "prompt", "prompt_label": "Blocking buffer and time"}]},
    )
    second = Entity.objects.get(pk=made.entity.pk)
    signed(world, "admin", str(second.pk), "signed", field="review")
    cookie = session_cookie(world.users["admin"])
    templates = f"/projects/{world.project.slug}/notebook/templates/"
    for name, path, budget in (
        # What every project page reads, then the edition and its editions; comparing
        # reads the earlier edition too.
        ("template", f"{templates}{second.hrid}/", 11),
        ("compare", f"{templates}{second.hrid}/compare/?from={first.hrid}", 12),
    ):
        with browser.new_context(base_url=server.url) as context:
            context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
            page = context.new_page()
            main = page.get_by_role("main")
            contents = {
                "template": main.get_by_role("table", name="Editions").get_by_role(
                    "link", name="Edition 1", exact=True
                ),
                "compare": main.get_by_role("list", name="Differences, block by block"),
            }
            tab = page.get_by_role("navigation", name="Notebook").get_by_role(
                "link", name="Templates"
            )
            asked = measured(page, path, contents[name], tab)
            sys.stdout.write(f"\n{name}: {asked.total()} API requests\n")
            for request, count in sorted(asked.items()):
                sys.stdout.write(f"  {count} × {request}\n")
            assert asked.total() <= budget + project_lookup(asked, world.project.slug), (
                name,
                asked,
            )
            assert all(count == 1 for count in asked.values()), (name, asked)
            assert sum("/editions" in request for request in asked) == 1, asked
            assert not any("/revisions" in request for request in asked), asked


def test_requests_on_fresh_retired_template_loads(
    browser: Browser, server: Server, world: World
) -> None:
    """The library's Retired templates read the list once; a retired template's page reads
    it and then its editions, once each, and says why it was retired with no other read: its
    retirement comes with it (ADR 0335)."""
    from test_browser_notebook_template_editions import RETIRED_WHY, grant, kinase_assay
    from test_notebook_templates import MANAGER, choose_template

    from iki_server.entities import states

    notebook(world)
    choose_template(world)
    grant(world, "admin", MANAGER)
    _, retired = kinase_assay(world, "admin")
    retired.refresh_from_db()
    states.set_state(
        world.users["admin"],
        retired,
        "availability",
        "retired",
        expected_revision=retired.revision,
        reason=RETIRED_WHY,
    )
    cookie = session_cookie(world.users["admin"])
    templates = f"/projects/{world.project.slug}/notebook/templates/"
    for name, path, budget in (
        # What every project page reads, then the list.
        ("retired", f"{templates}?show=retired", 10),
        # What every project page reads, then the edition and its editions.
        ("template", f"{templates}{retired.hrid}/", 11),
    ):
        with browser.new_context(base_url=server.url) as context:
            context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
            page = context.new_page()
            main = page.get_by_role("main")
            contents = {
                "retired": main.get_by_role("row", name=re.compile("Kinase activity assay")),
                "template": main.get_by_text(f"Reason: {RETIRED_WHY}"),
            }
            tab = page.get_by_role("navigation", name="Notebook").get_by_role(
                "link", name="Templates"
            )
            asked = measured(page, path, contents[name], tab)
            sys.stdout.write(f"\n{name}: {asked.total()} API requests\n")
            for request, count in sorted(asked.items()):
                sys.stdout.write(f"  {count} × {request}\n")
            assert asked.total() <= budget + project_lookup(asked, world.project.slug), (
                name,
                asked,
            )
            assert all(count == 1 for count in asked.values()), (name, asked)
            assert sum("/notebook-templates" in request for request in asked) == (
                1 if name == "retired" else 2
            ), asked
            assert not any("/revisions" in request for request in asked), asked


def test_requests_on_a_fresh_compute_workers_load(
    browser: Browser, server: Server, world: World
) -> None:
    """Compute → Workers reads its tokens, the list, the machines waiting, the cap and the
    collection rules waiting for approval once each, and is shown with all of them."""
    from test_browser_compute_workers import FINGERPRINT, machine

    from iki_server.runs.models import WorkerAdmission

    machine(world, "pr12", FINGERPRINT, WorkerAdmission.PENDING)
    cookie = session_cookie(world.users["compute_admin"])
    with browser.new_context(base_url=server.url) as context:
        context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
        page = context.new_page()
        contents = page.get_by_role("region", name="Workers").get_by_role("row", name="pr12")
        tab = page.get_by_role("navigation", name="Compute").get_by_role("link", name="Workers")
        asked = measured(page, "/admin/compute/workers/", contents, tab)
        sys.stdout.write(f"\ncompute workers: {asked.total()} API requests\n")
        for request, count in sorted(asked.items()):
            sys.stdout.write(f"  {count} × {request}\n")
        assert asked.total() <= 8, asked
        assert all(count == 1 for count in asked.values()), asked
        assert sum(r.startswith("GET /api/v1/compute/workers") for r in asked) == 2, asked
        assert sum(r.startswith("GET /api/v1/compute/collection-rules") for r in asked) == 1


def test_requests_on_a_fresh_backup_health_load(
    browser: Browser, server: Server, world: World
) -> None:
    """Admin → Backup health reads the report once, with what every page reads, and is
    shown with every check (ADR 0366)."""
    cookie = session_cookie(world.users["org_admin"])
    with browser.new_context(base_url=server.url) as context:
        context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
        page = context.new_page()
        contents = page.get_by_role("table", name="Checks").get_by_role(
            "row", name="Last verified restore drill"
        )
        link = page.get_by_role("navigation", name="Admin").get_by_role(
            "link", name="Backup health"
        )
        asked = measured(page, "/admin/backup-health/", contents, link)
        sys.stdout.write(f"\nbackup health: {asked.total()} API requests\n")
        for request, count in sorted(asked.items()):
            sys.stdout.write(f"  {count} × {request}\n")
        assert asked.total() <= 3, asked
        assert all(count == 1 for count in asked.values()), asked
        assert asked["GET /api/v1/backup-health"] == 1, asked


def test_requests_on_a_fresh_collection_rules_load(
    browser: Browser, server: Server, world: World
) -> None:
    """A project's collection rules read the project's page and its rules, once each; a
    rule's page reads the rule and each of its sections' first page, once each, before it's
    shown. Neither reads the collectors, which only the editor needs."""
    from test_browser_collection_rules import collector, rule

    made = rule(world, collector(world))
    cookie = session_cookie(world.users["admin"])
    base = f"/projects/{world.project.slug}/files/collection/"
    with browser.new_context(base_url=server.url) as context:
        context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
        page = context.new_page()
        tab = page.get_by_role("navigation", name="Files").get_by_role(
            "link", name="Collection rules"
        )
        row = page.get_by_role("region", name="Collection rules").get_by_role(
            "row", name="Plate reader 12"
        )
        asked = measured(page, base, row, tab)
        sys.stdout.write(f"\ncollection rules: {asked.total()} API requests\n")
        for request, count in sorted(asked.items()):
            sys.stdout.write(f"  {count} × {request}\n")
        assert all(count == 1 for count in asked.values()), asked
        rules = [r for r in asked if "/collection-rules" in r]
        assert rules == [f"GET /api/v1/projects/{world.project.pk}/collection-rules?limit=100"]
        assert not any("/collection-workers" in r for r in asked), asked
        assert asked.total() <= 8 + project_lookup(asked, world.project.slug), asked

        page = context.new_page()
        editions = page.get_by_role("region", name="Editions").get_by_text("Current")
        asked = measured(page, f"{base}{made.pk}/", editions, tab)
        sys.stdout.write(f"\ncollection rule: {asked.total()} API requests\n")
        for request, count in sorted(asked.items()):
            sys.stdout.write(f"  {count} × {request}\n")
        assert all(count == 1 for count in asked.values()), asked
        sections = sorted(r.split("?")[0].rsplit("/", 1)[-1] for r in asked if str(made.pk) in r)
        assert sections == sorted(["files", "flags", "preview", "versions", str(made.pk)]), asked
        assert not any("/collection-workers" in r for r in asked), asked
        assert asked.total() <= 13 + project_lookup(asked, world.project.slug), asked


def test_requests_on_fresh_review_list_loads(
    browser: Browser, server: Server, world: World
) -> None:
    """My work's reviews read the reviewer's reviews once, and the Admin's reviews that need
    someone else once, with the projects and types their rows name; nothing per row."""
    from test_browser_review_assignments import lab, name
    from test_signatures import signed

    from iki_server.org import permissions
    from iki_server.org import services as org

    record = lab(world)
    name(world, record, "reviewed", "runner")
    signed(world, "editor", str(record.pk), "submitted", field="review")
    other = lab_record(world)
    name(world, other, "reviewed", "viewer")
    org.set_lab_roles(
        world.project.memberships.get(user=world.users["viewer"]), set(), by=world.users["admin"]
    )
    permissions.forget(world.users["viewer"])
    for who, path, row, budget in (
        ("runner", "/work/reviews/", record.hrid, 9),
        ("admin", "/work/substitutes/", other.hrid, 9),
    ):
        with browser.new_context(base_url=server.url) as context:
            cookie = session_cookie(world.users[who])
            context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
            page = context.new_page()
            contents = page.get_by_role("main").get_by_role("link", name=re.compile(row))
            tab = page.get_by_role("navigation", name="Show").get_by_role("link", name="Reviews")
            asked = measured(page, path, contents, tab)
            sys.stdout.write(f"\n{path}: {asked.total()} API requests\n")
            for request, count in sorted(asked.items()):
                sys.stdout.write(f"  {count} × {request}\n")
            # The stream's `ready` reads My work again (events.ts): its reviews too, as they
            # may have changed while the stream opened. Everything else is read once.
            listed = next(r for r in asked if "review-assignments" in r)
            assert asked[listed] <= 2, asked
            assert all(count == 1 for r, count in asked.items() if r != listed), asked
            assert sum("review-assignments" in r for r in asked) == 1, asked
            # Nothing read per row: the sidebar's counts are the only records read.
            assert not any("/entities/" in r and "/entities/counts" not in r for r in asked), asked
            assert asked.total() <= budget, asked


def test_requests_on_fresh_review_stages_loads(
    browser: Browser, server: Server, world: World
) -> None:
    """A type's review stages (ADR 0370) read the stages once, the lab roles once, and
    check the steps as they are once, for the preview, before they're shown; a reader who
    can't change them reads the flow drawn instead of checking anything. The deployment's
    default reads the same."""
    from test_browser_review_assignments import PURITY, lab

    lab(world)
    project = f"/projects/{world.project.slug}/settings/review-stages/{PURITY}/"
    for who, path, shown, budget in (
        ("admin", project, "As Iki will enforce it.", 10),
        ("viewer", project, "Only Kinase Atlas’s Admins change how its records are reviewed.", 10),
        ("org_admin", f"/admin/review-procedures/stages/{PURITY}/", "No review is chosen", 7),
    ):
        with browser.new_context(base_url=server.url) as context:
            cookie = session_cookie(world.users[who])
            context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
            page = context.new_page()
            contents = page.get_by_role("main").get_by_text(shown, exact=False).first
            heading = page.get_by_role("heading", level=1)
            asked = measured(page, path, contents, heading)
            sys.stdout.write(f"\n{who} {path}: {asked.total()} API requests\n")
            for request, count in sorted(asked.items()):
                sys.stdout.write(f"  {count} × {request}\n")
            assert all(count == 1 for count in asked.values()), asked
            assert sum("/review-compositions/" in r for r in asked) == (
                2 if who == "admin" else 1
            ), asked
            assert asked.total() <= budget + project_lookup(asked, world.project.slug), asked


def lab_record(world: World) -> Any:
    """Another of Editor's purity checks, in the lab `lab` set up."""
    from iki_server.entities import services as entities

    made = entities.create(
        world.users["editor"], "acme/protein.PurityCheck", world.project, {"purity": 97.1}
    )
    return Entity.objects.get(pk=made.entity.pk)


def test_requests_on_fresh_team_page_loads(browser: Browser, server: Server, world: World) -> None:
    """The list of teams reads the teams once, with each one's Team Admins and size: nothing
    per team. A team's page reads the team, its projects and its roster once each, and
    previews nothing until someone adds or removes."""
    from iki_server.org import services as org
    from iki_server.org.models import TeamRole

    admin = world.users["admin"]
    org.add_team_member(world.team, admin, by=world.users["org_admin"])
    org.set_team_role(world.team, admin, TeamRole.ADMIN, by=world.users["org_admin"])
    cookie = session_cookie(admin)
    team = f"/teams/{world.team.slug}/"
    for name, path, budget in (("teams", "/teams/", 7), ("team", team, 10)):
        with browser.new_context(base_url=server.url) as context:
            context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
            page = context.new_page()
            main = page.get_by_role("main")
            contents = {
                "teams": main.get_by_role("list", name="Teams").get_by_text("Team Admin: Admin"),
                "team": main.get_by_role("list", name="Members").get_by_role(
                    "button", name=f"Remove Team Member from {world.team.name}"
                ),
            }
            project_link = page.get_by_role("navigation", name="Main").get_by_role(
                "link", name=world.project.name, exact=True
            )
            asked = measured(page, path, contents[name], project_link)
            if name == "team":
                main.get_by_role("link", name=world.project.name, exact=True).wait_for()
            sys.stdout.write(f"\n{name}: {asked.total()} API requests\n")
            for request, count in sorted(asked.items()):
                sys.stdout.write(f"  {count} × {request}\n")
            assert all(count == 1 for count in asked.values()), (name, asked)
            assert sum(r.startswith("GET /api/v1/teams") for r in asked) == (
                1 if name == "teams" else 3
            ), asked
            assert not any("/preview" in r for r in asked), asked
            assert asked.total() <= budget, (name, asked)
