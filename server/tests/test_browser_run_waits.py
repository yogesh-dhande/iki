# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A queued run that no worker is big enough for, in real browsers. A protein's properties
run asks for 64 GiB of memory, and the deployment's backend workers have 32 GiB at most:
its page says so, and who can give them more. The page passes axe in both themes and fits
a phone's width."""

from typing import Any

import pytest
from org_world import World
from playwright.sync_api import expect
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

from iki_server.entities import services as entities
from iki_server.runs import catalog, workers
from iki_server.runs import services as runs
from iki_server.runs.models import Job, Worker

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

NO_SIDEWAYS_SCROLL = "document.documentElement.scrollWidth - window.innerWidth <= 1"
GI = 1024**3


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_run_no_worker_is_big_enough_for_says_why(
    open_as: Any, world: World, color_scheme: str
) -> None:
    editor = world.users["editor"]
    token, _ = workers.create_registration(
        label="Backend pool", tier="backend", by=world.users["compute_admin"]
    )
    for name, memory in (("iki-worker-7c9f-1", 32 * GI), ("iki-worker-7c9f-2", 16 * GI)):
        Worker.objects.create(
            name=name,
            tier="backend",
            registration=token,
            version="0.9.2",
            capacity={"cpu": 4, "memory": memory, "scratch_disk": 20 * GI},
        )
    action = catalog.action("acme/protein.compute_properties")
    assert action is not None
    abl1 = entities.create(
        editor, "acme/protein.Protein", world.project, {"sequence": "MLEICLKLVG", "name": "ABL1"}
    ).entity
    run = runs.launch(editor, action, world.project, {"protein": [abl1.pk]}, {})
    Job.objects.filter(run=run).update(resources={"cpu": 1, "memory": 64 * GI})

    page = open_as("editor", f"/runs/{run.hrid}/", color_scheme)
    note = page.get_by_role("status").filter(has_text="Waiting to start")
    expect(note).to_have_text(
        "Waiting to start: No backend worker has 64 GiB of memory; the largest has 32 GiB. "
        "A Compute admin can give the backend workers more."
    )
    assert_clean(page)
    for width, height in [(390, 844), (1440, 900)]:
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate(NO_SIDEWAYS_SCROLL)
