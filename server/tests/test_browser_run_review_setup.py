# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A run whose results its project has no review procedure for, in real browsers (ADR 0042):
the run form says so above Start, which is unavailable and says why, and offers Starters to
whoever can choose one. If setup changes after the form read it, Start's refusal shows in the
same notice, and focus moves to it. Each step passes axe, in every engine.

The test plugins have no action that creates a record reviewed under its project's choice, so
the server's answers here are the ones `test_output_reviews` checks it gives, for the samples
an action imports: what the page does with them is what's tested."""

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Page, Route, expect
from scan_fixtures import clean_blob
from test_browser import (  # noqa: F401 - fixtures
    PAGE_ERRORS,
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.files.models import File

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

IMPORT = "acme/protein.import_samples"
REVIEW = re.compile(rf"/api/v1/actions/{re.escape(IMPORT)}/output-review\?")
LAUNCH = re.compile(rf"/api/v1/actions/{re.escape(IMPORT)}/runs$")
HEADING = "This run can’t start until its results have a review procedure."


def blocker(world: World) -> dict[str, str]:
    return {
        "type": "acme/protein.Sample",
        "detail": f"Sample has no review procedure in {world.project.name}. A project Admin "
        "chooses one in Project settings → Starters.",
    }


def answering(blockers: list[dict[str, str]]) -> Callable[[Route], None]:
    def answer(route: Route) -> None:
        route.fulfill(json={"blockers": blockers})

    return answer


def form(page: Page) -> None:
    page.get_by_role("heading", level=2, name="Run an action").wait_for()
    expect(page.get_by_text("It creates samples.", exact=True)).to_be_visible()


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_run_its_project_cant_review_the_results_of_cant_start(
    open_as: Any, world: World, color_scheme: str
) -> None:
    path = f"/projects/{world.project.slug}/runs/new/?action={IMPORT}"
    detail = blocker(world)["detail"]

    # An Admin is told why, and offered Starters.
    page: Page = open_as("admin", "/", color_scheme)
    page.route(REVIEW, answering([blocker(world)]))
    page.goto(path)
    form(page)
    notice = page.get_by_role("region", name=HEADING)
    expect(notice).to_contain_text(detail)
    start = page.get_by_role("button", name="Start run")
    expect(start).to_have_attribute("aria-disabled", "true")
    expect(start).to_have_accessible_description(f"{HEADING} {detail}")
    assert_clean(page)
    notice.get_by_role("link", name="Open Starters").click()
    page.wait_for_url(re.compile(rf"/projects/{world.project.slug}/settings/starters/$"))
    page.context.close()

    # An Editor, who can't change the project's setup, is told who can.
    page = open_as("editor", "/", color_scheme)
    page.route(REVIEW, answering([blocker(world)]))
    page.goto(path)
    form(page)
    notice = page.get_by_role("region", name=HEADING)
    expect(notice).to_contain_text("Ask a project Admin to choose a review procedure.")
    expect(notice.get_by_role("link")).to_have_count(0)
    assert_clean(page)
    page.context.close()


def test_starts_refusal_for_review_setup_shows_in_the_notice(open_as: Any, world: World) -> None:
    """Setup changed after the form read it: Start's 409 says what it needs, in the same
    notice, and focus goes there."""
    launched: list[str] = []

    def refuse(route: Route) -> None:
        launched.append(route.request.method)
        route.fulfill(
            status=409,
            content_type="application/problem+json",
            body=json.dumps(
                {
                    "type": "about:blank",
                    "title": "Conflict",
                    "status": 409,
                    "code": "output_review_unready",
                    "detail": blocker(world)["detail"],
                    "output_review_blockers": [blocker(world)],
                }
            ),
        )

    plate = b"label,lot\nS-001,L-2026-118\n"
    blob = clean_blob(
        sha256=hashlib.sha256(plate).hexdigest(), size=len(plate), storage_uri="s3://iki/plate.csv"
    )
    csv = File.objects.create(
        blob=blob, name="plate-118.csv", media_type="text/csv", project=world.project
    )
    page: Page = open_as("admin", "/")
    page.route(REVIEW, answering([]))
    page.route(LAUNCH, refuse)
    page.goto(
        f"/projects/{world.project.slug}/runs/new/?action={IMPORT}&file={csv.pk}&fileParam=file"
    )
    form(page)
    start = page.get_by_role("button", name="Start run")
    expect(start).not_to_have_attribute("aria-disabled", "true")
    start.click()

    notice = page.get_by_role("region", name=HEADING)
    expect(notice).to_be_focused()
    expect(notice).to_contain_text(blocker(world)["detail"])
    # Said once: in the notice, not again in the form's alert.
    expect(page.get_by_role("alert")).to_have_count(0)
    expect(start).to_have_attribute("aria-disabled", "true")
    assert launched == ["POST"]
    PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 409" not in e]
    assert_clean(page)
    page.context.close()
