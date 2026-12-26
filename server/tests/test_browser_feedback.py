# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""What a page says late (a confirmation, a form's problems, a list that answers after the
card it's in is drawn) never moves a control that's being pressed, in real browsers.

Each test presses a control where it was when it could first be pressed, has the late
content come while the press is on, and lets go once it's in: the click lands on what was
pressed, and the click-stability check (conftest.py) finds the press and its release on the
same element. By role, never by label (Firefox; see test_browser.py)."""

import json
import re
from typing import Any, cast
from urllib.parse import urlsplit

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, Request, Route, expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.accounts.models import User
from iki_server.entities.models import Entity
from iki_server.org.models import Project, ProjectMembership, ProjectRole

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

#: Two frames: whatever the late content moves has been laid out and painted.
FRAMES = "() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))"


def settled(page: Page, reading: set[Request]) -> None:
    """Waits till no read is in flight for two frames running."""
    quiet = 0
    for _ in range(200):
        page.evaluate(FRAMES)
        quiet = quiet + 1 if not reading else 0
        if quiet == 2:
            return
    raise AssertionError(f"Still reading: {[r.url for r in reading]}")


def press(page: Page, target: Any) -> None:
    """Puts the pointer down at the middle of `target`, where it is now, once it's scrolled
    into the window as a person would have it (the Overview's Requests card is its last, so
    below the fold at the default 1280x720)."""
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    assert box, "it isn't drawn"
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()


TAKEN = "A project in Structural Biology is called Kinase Atlas already."


def refuse(route: Route) -> None:
    """Answers New project as the API does when the name's taken."""
    route.fulfill(
        status=422,
        content_type="application/problem+json",
        body=json.dumps(
            {
                "type": "about:blank",
                "title": "Validation failed",
                "status": 422,
                "code": "validation_failed",
                "detail": "Check the highlighted fields.",
                "errors": [{"pointer": "#/name", "detail": TAKEN}],
            }
        ),
    )


def creating(request: Request) -> bool:
    return request.method == "POST" and request.url.endswith("/api/v1/projects")


def test_a_forms_problem_comes_without_moving_whats_pressed(open_as: Any) -> None:
    """New project's answer, a problem with its name, comes as the person presses Cancel:
    the alert at the top of the form and the name's error wait for the press to end, so it
    ends on Cancel. Staying instead, they're told, and focus is on the name."""
    page: Page = open_as("team_member", "/projects/new/")
    page.get_by_role("heading", name="New project", level=1).wait_for()
    held: list[Route] = []
    page.route(
        "**/api/v1/projects",
        lambda route: held.append(route) if creating(route.request) else route.fallback(),
    )
    name = page.get_by_role("textbox", name="Project name")
    name.fill("Kinase Atlas")
    # Sent by its key: the pointer's free for Cancel while the answer comes.
    with page.expect_request(creating):
        name.press("Enter")
    press(page, page.get_by_role("link", name="Cancel"))
    with page.expect_response(lambda r: creating(r.request)):
        refuse(held[0])
    # The answer's in: the name is invalid, though what it says waits for the press.
    page.wait_for_function(
        "id => document.getElementById(id)?.getAttribute('aria-invalid') === 'true'",
        arg=name.get_attribute("id"),
    )
    page.evaluate(FRAMES)
    page.mouse.up()
    page.wait_for_url(re.compile(r"/projects/$"))
    page.get_by_role("heading", name="Projects", level=1).wait_for()

    page.go_back()
    page.get_by_role("heading", name="New project", level=1).wait_for()
    page.unroute("**/api/v1/projects")
    page.route(
        "**/api/v1/projects",
        lambda route: refuse(route) if creating(route.request) else route.fallback(),
    )
    name.fill("Kinase Atlas")
    page.get_by_role("button", name="Create project").click()
    page.get_by_role("alert").get_by_text("Check the highlighted fields.").wait_for()
    page.get_by_text(TAKEN).wait_for()
    page.wait_for_function("id => document.activeElement?.id === id", arg=name.get_attribute("id"))
    # Not assert_clean: Chromium and WebKit log the 422 this test answers with.


def test_a_confirmation_comes_without_moving_whats_pressed(open_as: Any, world: World) -> None:
    """My work's Take answers as the person presses Assigned to me: its confirmation is said
    at the foot of the page, not above the tabs, so the press ends on the tab."""
    from iki_server.entities import services as entities
    from iki_server.org import permissions
    from iki_server.org.models import LabRoleGrant

    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=world.users["editor"]),
        role="acme/protein.analyst",
        granted_by=world.users["admin"],
    )
    permissions.forget(world.users["editor"])
    hrid, other = (
        cast(
            "Entity",
            entities.create(
                world.users["admin"], "acme/protein.Sample", world.project, {"label": label}
            ).entity,
        ).hrid
        for label in ("Lot 9", "Lot 10")
    )

    page: Page = open_as("editor", "/work/?open=true")
    page.get_by_role("list", name="Open work").wait_for()
    held: list[Route] = []
    page.route("**/api/v1/entities/*/take", lambda route: held.append(route))
    take = page.get_by_role("button", name=f"Take {hrid} as Analyst")
    with page.expect_request("**/api/v1/entities/*/take"):
        take.click()
    tab = page.get_by_role("navigation", name="Show").get_by_role("link", name="Assigned to me")
    press(page, tab)
    # Take is answered, then what it changed is read again, then it's said: once every read
    # that follows the answer is in, the confirmation has come (or, held, would have).
    reading: set[Request] = set()
    page.on("request", lambda r: reading.add(r) if "/api/v1/events" not in r.url else None)
    # In lambdas: Playwright can't wrap a builtin method (set.discard) as a handler.
    page.on("requestfinished", lambda r: reading.discard(r))
    page.on("requestfailed", lambda r: reading.discard(r))
    with page.expect_response("**/api/v1/entities/*/take"):
        held[0].continue_()
    page.get_by_role("list", name="Open work").get_by_role("link", name=hrid, exact=True).wait_for(
        state="detached"
    )
    settled(page, reading)
    page.mouse.up()
    page.wait_for_url(re.compile(r"/work/$"))
    page.get_by_role("list", name="Your work").get_by_role("link", name=hrid, exact=True).wait_for()
    assert_clean(page)

    # Said where it moves nothing: after the page, at the foot of the window.
    page.unroute("**/api/v1/entities/*/take")
    page.goto("/work/?open=true")
    page.get_by_role("list", name="Open work").wait_for()
    tab_before = tab.bounding_box()
    page.get_by_role("button", name=f"Take {other} as Analyst").click()
    said = page.get_by_role("status").filter(has_text=f"{other} is yours, as Analyst.")
    said.wait_for()
    assert tab.bounding_box() == tab_before
    viewport = page.viewport_size
    box = said.bounding_box()
    assert viewport and box and box["y"] + box["height"] <= viewport["height"]
    assert_clean(page)


def test_the_requests_shortcut_holds_still_as_the_latest_requests_come(
    open_as: Any, world: World
) -> None:
    """A core's Requests card draws its shortcut to the requests sent to it, then its latest
    requests answer: they come below it, so a press on the shortcut as they come ends on it,
    and opens them. (Firefox lost this click when they came above it.)"""
    from iki_server.entities import requests
    from iki_server.entities import services as entities

    core = Project.objects.create(team=world.team, name="Protein Core", description="Assays")
    tech = User.objects.create_user("tech@example.com", "Tech")
    world.users["tech"] = tech
    ProjectMembership.objects.create(project=core, user=tech, role=ProjectRole.EDITOR)
    requests.set_intake(
        core,
        types=["acme/protein.AssayRequest"],
        from_registry=True,
        sources=[],
        by=world.users["admin"],
    )
    editor = world.users["editor"]
    sent = entities.create(
        editor, "acme/protein.AssayRequest", world.project, {"title": "Purity of the kinases"}
    )
    request = Entity.objects.get(pk=sent.entity.pk)
    requests.submit(editor, request, core, expected_revision=request.revision)

    page: Page = open_as("tech", f"/projects/{core.slug}/")
    heading = page.get_by_role("heading", name="Requests", exact=True)
    heading.wait_for()
    card = page.locator("section", has=heading)
    card.get_by_role("list", name="Latest requests").wait_for()

    def latest(request: Request) -> bool:
        if request.method != "POST" or not request.url.endswith("/api/v1/entities/search"):
            return False
        body = request.post_data_json or {}
        return bool(body.get("sort")) and (body.get("where") or {}).get("field") == "sent_to"

    held: list[Route] = []
    page.route(
        "**/api/v1/entities/search",
        lambda route: held.append(route) if latest(route.request) else route.fallback(),
    )
    with page.expect_request(latest):
        page.reload()
    shortcut = card.get_by_role("link", name="Requests sent to Protein Core")
    shortcut.wait_for()
    assert card.get_by_role("list", name="Latest requests").count() == 0
    press(page, shortcut)
    with page.expect_response(lambda r: latest(r.request)):
        for route in held:
            route.continue_()
    card.get_by_role("list", name="Latest requests").get_by_role(
        "link", name=request.hrid
    ).wait_for()
    page.evaluate(FRAMES)
    page.mouse.up()
    page.wait_for_url(re.compile(r"/requests/\?side=received$"))
    tabs = page.get_by_role("navigation", name="Project")
    tab = tabs.get_by_role("link", name=re.compile(r"^Requests\b"))
    tab.wait_for()
    assert tab.get_attribute("aria-current") == "page"
    page.get_by_role("table", name="1 assay request", exact=True).get_by_role(
        "link", name=request.hrid
    ).wait_for()
    assert_clean(page)


def test_make_token_holds_still_as_the_workers_come(open_as: Any, world: World) -> None:
    """Compute → Workers draws its token form at once, and lists its workers when they
    answer: below the form, so a press on Make token as four workers come ends on it, and
    makes the token. (Above it, they moved Make token 214.6 px down under the press, which
    ended on the card and made none.)"""
    from test_workers import LOCAL, ROOMY

    from iki_server.runs import workers
    from iki_server.runs.models import RegistrationToken

    registration, _ = workers.create_registration(
        label="GPU pool (us-east-1)",
        tier="backend",
        by=None,
        auto_approve=True,
    )
    for n in range(4):
        workers.register(
            registration, name=f"gpu-pool-{n}", version="0.1.0", capacity=ROOMY, plugins=LOCAL
        )

    def listing(request: Request) -> bool:
        url = urlsplit(request.url)
        # Not the read of those waiting for approval, which the tokens' rows show.
        return (
            request.method == "GET"
            and url.path == "/api/v1/compute/workers"
            and "admission=" not in url.query
        )

    page: Page = open_as("compute_admin", "/admin/compute/workers/")
    # Tall enough that Make token is in the window unscrolled: a browser's scroll anchoring
    # then can't keep it in place for the workers, as it would below the fold.
    page.set_viewport_size({"width": 1280, "height": 1400})
    listed = page.get_by_role("region", name="Workers")
    listed.get_by_role("rowheader", name=re.compile("^gpu-pool-3")).wait_for()
    held: list[Route] = []
    page.route(
        re.compile(r"/api/v1/compute/workers(\?|$)"),
        lambda route: held.append(route) if listing(route.request) else route.fallback(),
    )
    with page.expect_request(listing):
        page.reload()
    tokens = page.get_by_role("region", name="Registration tokens")
    # Its tokens answer too, below the button: let them, so only the workers come late.
    tokens.get_by_role("rowheader", name=re.compile("^GPU pool")).wait_for()
    listed.get_by_text("Loading workers…").wait_for()
    tokens.get_by_role("textbox", name="What it’s for").fill("Lab 3 HPLC PCs")
    tokens.get_by_role("checkbox", name="Structural Biology", exact=True).check()
    make = tokens.get_by_role("button", name="Make token")
    press(page, make)
    assert page.evaluate("window.scrollY") == 0
    pressed = make.bounding_box()
    with page.expect_response(lambda r: listing(r.request)):
        held[0].continue_()
    page.unroute(re.compile(r"/api/v1/compute/workers(\?|$)"))
    listed.get_by_role("rowheader", name=re.compile("^gpu-pool-3")).wait_for()
    page.evaluate(FRAMES)
    assert make.bounding_box() == pressed, f"Make token at {pressed}, then {make.bounding_box()}."
    page.mouse.up()
    tokens.get_by_text("Copy the token now.").wait_for()
    assert RegistrationToken.objects.filter(label="Lab 3 HPLC PCs").exists()
    assert_clean(page)


#: Where an element is on the page, not in the window: Chromium and Firefox scroll to keep
#: what's in view still when something above it changes size (scroll anchoring); WebKit
#: doesn't, so there a press lands somewhere else. Measured this way, a move shows in each.
ON_THE_PAGE = "el => el.getBoundingClientRect().top + window.scrollY"


#: The record page's parts above the entry, and the Signatures card's, with their heights:
#: what moved, when something did.
PARTS = """() => [...document.querySelectorAll('.record-main > *, #signatures > *')].map(
  (el) => `${el.className || el.tagName}: ${Math.round(el.getBoundingClientRect().height)}`
)"""


def tops(*targets: Locator) -> list[float]:
    return [round(cast(float, target.evaluate(ON_THE_PAGE)), 1) for target in targets]


@pytest.mark.parametrize("width", [1440, 390])
def test_an_entrys_saves_move_nothing_below_what_says_them(
    open_as: Any, world: World, width: int
) -> None:
    """Writing in an entry its author signs: the Signatures card's note, the editor's status
    and revision, and its note on what a checkpoint makes each keep room for everything they
    say. So typing, each save's answer and a checkpoint move neither the Sign button nor the
    result table below them, and a press on Submit results as a save answers submits. (Each
    save moved the table 55 px in WebKit, and a press there ended on its help text.)"""
    from test_browser_comments import dismiss_notices
    from test_browser_notebook import document, entry, notebook

    from iki_server.entities.models import Entity

    notebook(world)
    table = {
        "kind": "table",
        "table": {
            "type": "acme/protein.Sample",
            "columns": [{"field": "label"}, {"field": "purity"}],
            "rows": [{"id": "6f1d1c5e-3c1b-4d0e-9a59-2f0b4b6e7a10", "cells": [None, None]}],
        },
    }
    written = entry(world, "ABL1 kinase domain, nickel eluate", [table])
    page: Page = open_as("editor", f"/entities/{written.hrid}/")
    page.set_viewport_size({"width": width, "height": 900})
    doc = document(page, written.title)
    status = doc.locator(".nb-bar").get_by_role("status")
    expect(status).to_have_text("All saved.")
    results = doc.get_by_role("group", name="Result table · Sample")
    sign = page.get_by_role("region", name="Signatures").get_by_role(
        "button", name=re.compile("^Sign: ")
    )
    submit = results.get_by_role("button", name="Submit results")
    reading: set[Request] = set()
    page.on("request", lambda r: reading.add(r) if "/api/v1/events" not in r.url else None)
    page.on("requestfinished", lambda r: reading.discard(r))
    page.on("requestfailed", lambda r: reading.discard(r))
    settled(page, reading)
    drawn = tops(sign.first, results)
    parts = page.evaluate(PARTS)

    def saving(request: Request) -> bool:
        return request.method == "PUT" and urlsplit(request.url).path.endswith("/draft")

    held: list[Route] = []
    page.route(
        "**/api/v1/notebook-entries/*/draft*",
        lambda route: held.append(route) if saving(route.request) else route.fallback(),
    )
    seen: dict[str, list[float]] = {}

    def type_in(column: str, value: str, n: int) -> None:
        with page.expect_request(saving):
            results.get_by_role("textbox", name=f"{column}, row 1").fill(value)
        expect(status).to_have_text("Saving…")
        page.evaluate(FRAMES)
        seen[f"typed {n}"] = tops(sign.first, results)

    def answered(n: int) -> None:
        with page.expect_response(lambda r: saving(r.request)):
            held.pop().continue_()
        expect(status).to_have_text(re.compile("^Saved at "))
        settled(page, reading)
        seen[f"saved {n}"] = tops(sign.first, results)

    type_in("Label", "ABL1-E2", 0)
    answered(0)
    doc.locator(".nb-bar").get_by_role("button", name="Checkpoint now").click()
    expect(doc.locator(".nb-revision").first).to_have_text("Revision 2")
    settled(page, reading)
    seen["checkpointed"] = tops(sign.first, results)
    # Its confirmation is said at the foot of the window, over what scrolls under it.
    dismiss_notices(page, "Saved revision 2.")
    type_in("Purity", "0.811", 1)
    # The save answers under a press on Submit results.
    press(page, submit)
    pressed = submit.bounding_box()
    answered(1)
    page.unroute("**/api/v1/notebook-entries/*/draft*")
    moved = {when: at for when, at in seen.items() if at != drawn}
    assert not moved, (
        f"The Sign button and the table were at {drawn}; then {moved}. "
        f"Above them, first: {parts}; last: {page.evaluate(PARTS)}"
    )
    assert submit.bounding_box() == pressed, f"{pressed}, then {submit.bounding_box()}"
    page.mouse.up()
    expect(results).to_contain_text("All 1 row submitted.")
    assert Entity.objects.filter(type="acme/protein.Sample").count() == 1


def test_a_records_history_buttons_come_without_moving_the_discussion(
    open_as: Any, world: World
) -> None:
    """Each value's history button comes with the record's overview, after the rest of the
    page: its room is kept till then, so the Discussion below holds still, and a press on its
    button as the overview answers opens it. (WebKit's press ended on the section once.)"""
    from test_browser_comments import discussion, lysozyme

    record = lysozyme(world)
    page: Page = open_as("editor", "/")
    page.set_viewport_size({"width": 390, "height": 844})
    held: list[Route] = []
    page.route("**/api/v1/entities/*/overview", lambda route: held.append(route))
    with page.expect_request("**/api/v1/entities/*/overview"):
        page.goto(f"/entities/{record.hrid}/")
    region = discussion(page)
    start = region.get_by_role("button", name="Start a discussion")
    values = page.get_by_role("region", name="Values")
    expect(values.locator(".history-button")).to_have_count(0)
    press(page, start)
    pressed = start.bounding_box()
    drawn = tops(start)
    with page.expect_response("**/api/v1/entities/*/overview"):
        held[0].continue_()
    expect(values.locator(".history-button").first).to_be_visible()
    page.evaluate(FRAMES)
    assert tops(start) == drawn
    assert start.bounding_box() == pressed, f"{pressed}, then {start.bounding_box()}"
    page.mouse.up()
    expect(region.get_by_role("textbox", name="Your comment")).to_be_focused()
    assert_clean(page)
