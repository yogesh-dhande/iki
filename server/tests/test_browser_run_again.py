# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Running an action again on the same inputs from the run form, in real browsers (ADR 0057):
by default Start asks Iki to reuse an identical run that succeeded, and the box under the
reason asks it to run anyway. The box is reached and checked from the keyboard, says what
reuse means, and the form passes axe with it checked, in both themes and on a phone.

Whether Iki then reuses a run is tested with the run API (`test_run_reuse`): the browser
tests' plugins aren't built from a lockfile, so nothing here is ever reused. What's tested is
what the form sends, and that each Start makes a run of its own."""

import re
from typing import Any, cast

import pytest
from org_world import World
from playwright.sync_api import Page, expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.runs.models import ActionRun

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

ACTION = "acme/protein.compute_properties"
AGAIN = "Run even if an identical run succeeded"
HELP = "Otherwise Iki reuses that run’s results, and runs nothing."


def start(page: Page) -> tuple[dict[str, Any], str]:
    """Presses Start, and returns what it sent and the run it made, once the run's page says
    it started."""
    with page.expect_request(
        lambda r: r.method == "POST" and r.url.endswith(f"/api/v1/actions/{ACTION}/runs")
    ) as sent:
        page.get_by_role("button", name="Start run").click()
    page.wait_for_url(re.compile(r"/runs/RUN-\d+/$"))
    hrid = page.url.rstrip("/").rsplit("/", 1)[-1]
    expect(page.get_by_text(f"Started {hrid}.")).to_be_visible()
    body = sent.value.post_data_json
    assert isinstance(body, dict)
    return cast("dict[str, Any]", body), hrid


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_start_runs_again_when_asked_even_if_an_identical_run_succeeded(
    open_as: Any, world: World, color_scheme: str
) -> None:
    protein = cast(
        "Entity",
        entities.create(
            world.users["editor"],
            "acme/protein.Protein",
            world.project,
            {"name": "ABL1 kinase domain", "sequence": "MKVLAAGIVGLLLA"},
        ).entity,
    )
    form = f"/projects/{world.project.slug}/runs/new/?entities={protein.hrid}&action={ACTION}"
    page = open_as("editor", form, color_scheme)
    again = page.get_by_role("checkbox", name=AGAIN)
    expect(again).not_to_be_checked()
    expect(again).to_have_accessible_description(HELP)
    assert_clean(page)
    sent, first = start(page)
    assert sent["reuse"] is True

    # The same inputs again, asked from the keyboard to run anyway.
    page.goto(form)
    again = page.get_by_role("checkbox", name=AGAIN)
    again.focus()
    page.keyboard.press("Space")
    expect(again).to_be_checked()
    assert_clean(page)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth <= 1")
    assert_clean(page)
    sent, second = start(page)
    assert sent["reuse"] is False

    # A run of its own, not the first one's results.
    assert second != first
    made = ActionRun.objects.get(hrid=second)
    assert made.reused_from_id is None
    assert made.inputs.get().entity_id == protein.pk
