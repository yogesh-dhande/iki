# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A type's review stages composed in the app (ADR 0370), in real browsers. Kinase Atlas
reviews its purity checks under core's Regulated QC. Its Admin adds a statistical review
signed in parallel with the independent review, previews it, and saves it as version 1
with its reason; a purity check made afterwards follows it, and one made before keeps
core's. Moving QA's release before the review, with the keyboard, shows the regulated
flow's problem next to the step, and saving it is refused. Each page passes axe, keeps
its targets 24 pixels at least, fits a phone's width, and holds still once it's shown, in
light and dark."""

import re
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Page, expect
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
from test_browser_collection_rules import big_enough, fits, holds_still
from test_browser_review_assignments import PROCEDURE, PURITY, lab

from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.reviews import pins
from iki_server.reviews.models import Composition

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]


def stages_page(open_as: Any, world: World, scheme: str = "light") -> Page:
    page: Page = open_as(
        "admin", f"/projects/{world.project.slug}/settings/review-stages/{PURITY}/", scheme, "UTC"
    )
    page.get_by_role("region", name="Change the steps").wait_for()
    # The server's check of the steps as they are, previewed.
    page.get_by_text("As Iki will enforce it.").wait_for()
    return page


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_admin_adds_a_parallel_review_that_new_records_follow(
    open_as: Any, world: World, scheme: str
) -> None:
    before = lab(world)
    page = stages_page(open_as, world, scheme)
    current = page.get_by_role("region", name="What new records follow")
    expect(current).to_contain_text(
        "Result review, Regulated QC, version 2 from the iki/core plugin"
    )
    holds_still(page, "Change the steps")
    assert_clean(page)
    fits(page)

    steps = page.get_by_role("region", name="Change the steps")
    review = steps.get_by_role("listitem").filter(has=page.get_by_text("Step 3 of 4"))
    review.get_by_role("button", name="Add a parallel stage to Independently reviewed").click()
    expect(steps.get_by_text("Step 3 of 4: 2 stages in parallel")).to_be_visible()
    second = review.get_by_role("group", name="Stage 2 of 2")
    second.get_by_role("textbox", name=re.compile("^Stage name")).fill("Statistical review")
    preview = steps.get_by_role("region", name="Preview")
    expect(preview.get_by_role("list").last).to_contain_text(
        "is now signed by Review by Reviewer (Review) and Statistical review by Reviewer"
    )
    # Both signatures drawn on the review, as the server will ask for them.
    expect(preview.get_by_role("figure")).to_contain_text("Statistical review")
    big_enough(
        page,
        "Move up: Independently reviewed",
        "Remove stage: Statistical review",
        "Save version 1",
    )
    steps.get_by_role("textbox", name="Reason").fill("SOP-QC-031 rev C adds a statistical review")
    assert_clean(page)
    steps.get_by_role("button", name="Save version 1").click()
    page.get_by_text(
        re.compile(r"^Saved version 1\. New .* records in Kinase Atlas follow it\.")
    ).wait_for()
    versions = page.get_by_role("region", name="Versions")
    expect(versions).to_contain_text("Version 1, saved by Admin")
    expect(versions).to_contain_text("SOP-QC-031 rev C adds a statistical review")
    expect(page.get_by_role("button", name="Save version 2")).to_be_visible()
    composed = Composition.objects.get()
    assert composed.reason == "SOP-QC-031 rev C adds a statistical review"
    assert composed.based_on_id == PROCEDURE
    assert_clean(page)
    fits(page)

    # A purity check made now follows version 1, signed by two reviewers; the one made
    # before keeps core's procedure.
    made = entities.create(world.users["editor"], PURITY, world.project, {"purity": 99.1})
    after = Entity.objects.get(pk=made.entity.pk)
    assert pins.pin_of(after).procedure == composed.procedure_id  # type: ignore[union-attr]
    assert pins.pin_of(before).procedure == PROCEDURE  # type: ignore[union-attr]
    page.goto(f"/entities/{after.hrid}/")
    expect(page.get_by_role("region", name="States")).to_contain_text(
        "Reviewed under Result review, Regulated QC (version 1, changed in Iki)."
    )
    stages = page.get_by_role("region", name="Reviewers").get_by_role("list", name="Review stages")
    expect(stages).to_contain_text("Independently reviewed: Review")
    expect(stages).to_contain_text("Independently reviewed: Statistical review")
    assert_clean(page)
    page.goto(f"/entities/{before.hrid}/")
    expect(page.get_by_role("region", name="States")).to_contain_text(
        "Reviewed under Result review, Regulated QC (version 2)."
    )


def test_moving_qa_before_the_review_shows_why_it_cant_be_saved(open_as: Any, world: World) -> None:
    lab(world)
    page = stages_page(open_as, world)
    steps = page.get_by_role("region", name="Change the steps")
    # With the keyboard: focus stays on the button pressed, as its step moves.
    up = steps.get_by_role("button", name="Move up: QA released")
    up.focus()
    page.keyboard.press("Enter")
    expect(steps.get_by_role("button", name="Move up: QA released")).to_be_focused()
    expect(steps.get_by_role("status")).to_have_text("Moved QA released to step 3 of 4.")
    names = steps.get_by_role("textbox", name="Step name")
    assert names.evaluate_all("(all) => all.map((i) => i.value)") == [
        "Submitted",
        "QA released",
        "Independently reviewed",
    ]
    moved = steps.get_by_role("listitem").filter(has=page.get_by_text("Step 4 of 4"))
    problem = moved.get_by_text(re.compile("^This is a regulated flow"))
    expect(problem).to_be_visible()
    name = moved.get_by_role("textbox", name="Step name")
    expect(name).to_have_attribute("aria-invalid", "true")
    expect(steps.get_by_text(re.compile("problems? to fix before saving"))).to_be_visible()
    assert_clean(page)
    fits(page)

    steps.get_by_role("textbox", name="Reason").fill("QA first, as SOP-QC-040 proposes")
    steps.get_by_role("button", name="Save version 1").click()
    expect(name).to_be_focused()
    assert not Composition.objects.exists()
    # Moving it back isn't enough: QA was no longer kept apart from the reviewer, who signed
    # after it. Saying so again puts it right.
    steps.get_by_role("button", name="Move down: QA released").click()
    released = steps.get_by_role("listitem").filter(has=page.get_by_text("Step 4 of 4"))
    expect(released.get_by_text(re.compile("^This is a regulated flow"))).to_be_visible()
    released.get_by_role("checkbox", name="Whoever signed Independently reviewed").check()
    expect(steps.get_by_text("As Iki will enforce it.")).to_be_visible()
    expect(page.get_by_text(re.compile("^This is a regulated flow"))).to_have_count(0)
    # Chromium and WebKit log the refusal the test expects as a failed load: that, and
    # nothing else, is left out of the errors assert_clean looks for.
    PAGE_ERRORS[page][:] = [e for e in PAGE_ERRORS[page] if "status of 409" not in e]
    assert_clean(page)
