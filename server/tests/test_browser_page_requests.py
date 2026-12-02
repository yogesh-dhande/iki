# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Count API requests from fresh, signed-in browser page loads."""

import re
import sys
import time
from collections import Counter
from urllib.parse import urlsplit

import pytest
from org_world import World
from playwright.sync_api import Browser, Page, Request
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

from iki_server.entities import folders
from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.runs import catalog
from iki_server.runs import services as runs

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]


def measured(page: Page, path: str, heading: str) -> Counter[str]:
    asked: Counter[str] = Counter()
    pending: set[Request] = set()
    last_activity = time.monotonic()

    def sent(request: Request) -> None:
        nonlocal last_activity
        url = urlsplit(request.url)
        if url.path.startswith("/api/v1/"):
            asked[f"{request.method} {url.path}" + (f"?{url.query}" if url.query else "")] += 1
            last_activity = time.monotonic()
            if request.resource_type != "eventsource":
                pending.add(request)

    def done(request: Request) -> None:
        nonlocal last_activity
        if request in pending:
            pending.remove(request)
            last_activity = time.monotonic()

    page.on("request", sent)
    page.on("requestfinished", done)
    page.on("requestfailed", done)
    page.goto(path)
    page.get_by_role("heading", level=1, name=re.compile(heading, re.I)).wait_for()
    deadline = time.monotonic() + 15
    while pending or time.monotonic() - last_activity < 0.5:
        assert time.monotonic() < deadline, [request.url for request in pending]
        page.wait_for_timeout(50)
    return asked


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
    cookie = session_cookie(user)
    project = f"/projects/{world.project.slug}/"
    for name, path, heading, budget in (
        ("record", f"/entities/{record.hrid}/?project={world.project.slug}", "ABL1", 8),
        ("entry", f"/entities/{written.hrid}/", written.title, 13),
        ("project", project, world.project.name, 8),
        ("records list", project + "entities/", world.project.name, 8),
        ("run", f"/runs/{run.hrid}/", run.hrid, 7),
        ("notebook", project + "notebook/", world.project.name, 8),
        ("protocols", project + "notebook/protocols/", world.project.name, 8),
        ("templates", project + "notebook/templates/", world.project.name, 8),
    ):
        with browser.new_context(base_url=server.url) as context:
            context.add_cookies([{"name": "iki_session", "value": cookie, "url": server.url}])
            page = context.new_page()
            asked = measured(page, path, heading)
            sys.stdout.write(f"\n{name}: {asked.total()} API requests\n")
            for request, count in sorted(asked.items()):
                sys.stdout.write(f"  {count} × {request}\n")
            assert asked.total() <= budget, (name, asked)
            assert all(count == 1 for count in asked.values()), (name, asked)
            if name == "entry":
                # Its mentions and record block are read once, for the saved draft; nothing
                # is searched until someone types @.
                assert sum("/references" in request for request in asked) == 1, asked
                assert not any("/search" in request for request in asked), asked
            if name == "record":
                assert page.get_by_role("link", name="Assays", exact=True).is_visible()
                assert not any("/folders" in request for request in asked), asked
                assert not any("/revisions" in request for request in asked), asked
                assert not any("/graph?" in request for request in asked), asked
