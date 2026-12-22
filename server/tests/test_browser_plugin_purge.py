# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Scheduling the purge of a detached plugin that has signed records (ADR 0092), in each
browser, light and dark, by keyboard: the page says how many are signed or locked, the
form isn't taken until the box about them is ticked, and it stays ticked when something
else is refused. When a record is signed after the page was opened, the page shows what
changed and asks for the confirmation again."""

import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from iki_test_plugins import ensure_built
from org_world import World
from playwright.sync_api import Page, expect
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    NO_SIDEWAYS_SCROLL,
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    serving,
    world,
)
from test_signatures import LOT, ready, signed
from test_states import ANALYST, QA, REVIEWER

from iki_server.entities import services as entities
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant
from iki_server.plugins import purge
from iki_server.plugins.models import PluginState

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

PLUGIN = "acme/protein"
BOX = (
    "I understand that this deletes signed or locked records, and that Iki can’t check their "
    "signatures afterwards."
)
TICK_IT = "Tick the box to confirm that this deletes signed or locked records."
#: Where screenshots go, when a run asks for them.
SHOTS = os.environ.get("IKI_PURGE_SCREENSHOTS")


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Server]:
    """The browser tests' server, its lockfile detaching the protein plugin."""
    plugins = tmp_path_factory.mktemp("detached") / "plugins"
    shutil.copytree(ensure_built(), plugins)
    lock = {
        "plugins": [
            {"name": PLUGIN, "state": "detached", "version": "1.0.0", "sha": "a" * 40},
        ]
    }
    (plugins / "iki_installed_plugins" / "lock.json").write_text(json.dumps(lock))
    with (
        django_db_blocker.unblock(),
        serving(tmp_path_factory, _s3_endpoint, _s3_bucket, plugins) as running,
    ):
        yield running


def shot(page: Page, name: str) -> None:
    # Not in WebKit: Playwright adds an inline style there to take one, which the CSP refuses.
    engine = page.context.browser.browser_type.name if page.context.browser else ""
    if SHOTS and engine != "webkit":
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(SHOTS) / f"{name}-{engine}.png"), full_page=True)


def lots(world: World, *labels: str) -> list[str]:
    """Lots, and people to sign for them. The plugin is detached only in the server's
    process, so they can be made and signed for in this one."""
    PluginState.objects.create(name=PLUGIN, state="detached", version="1.0.0", sha="a" * 40)
    ready(world)
    # Granted here, not through the API: its test client can't run beside Playwright's loop.
    for who, role in (("editor", ANALYST), ("admin", REVIEWER), ("viewer", QA)):
        LabRoleGrant.objects.create(
            membership=world.project.memberships.get(user=world.users[who]),
            role=role,
            granted_by=world.users["org_admin"],
        )
        permissions.forget(world.users[who])
    editor = world.users["editor"]
    return [
        str(entities.create(editor, LOT, world.project, {"label": label}).entity.pk)
        for label in labels
    ]


def approve(world: World, ref: str) -> None:
    """Signs for the lot as its author, a reviewer and QA, which locks it."""
    signed(world, "editor", ref, "in_review")
    signed(world, "admin", ref, "approved")
    signed(world, "viewer", ref, "approved")


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_purging_signed_records_takes_a_ticked_box(
    open_as: Any, world: World, color_scheme: str
) -> None:
    (ref,) = lots(world, "LOT A")
    approve(world, ref)
    page: Page = open_as("org_admin", f"/admin/plugins/{PLUGIN}/", color_scheme)
    report = page.get_by_role("region", name="What a purge would delete")
    expect(report).to_contain_text(
        "Of these records, 1 is signed and 1 is locked. A record can be both. The signatures "
        "stay, but once the records’ content and history are gone, Iki can’t check them."
    )
    form = page.get_by_role("region", name="Purge its data")
    why = form.get_by_role("textbox", name="Why")
    box = form.get_by_role("checkbox", name=BOX)
    name = form.get_by_role("textbox", name="Type the plugin’s name to confirm")
    expect(box).not_to_be_checked()
    assert_clean(page)
    shot(page, f"purge-form-{color_scheme}")

    # The box comes between the reason and the name. Sent without a tick, it's refused.
    why.focus()
    page.keyboard.type("Retention of 10 years over; QA approved.")
    page.keyboard.press("Tab")
    expect(box).to_be_focused()
    page.keyboard.press("Tab")
    expect(name).to_be_focused()
    page.keyboard.type("protein")
    page.keyboard.press("Enter")
    problem = page.get_by_role("alert", name="There’s a problem")
    expect(problem).to_contain_text(f"Type {PLUGIN} to confirm.")
    # The page moves focus to its error summary once it has loaded. Typing before then can
    # go astray: wait for it, as a person would be taken there.
    expect(problem).to_be_focused()

    name.fill(PLUGIN)
    name.press("Enter")
    expect(problem).to_contain_text(TICK_IT)
    expect(problem).to_be_focused()
    expect(box).not_to_be_checked()
    expect(box).to_have_accessible_description(TICK_IT)
    assert_clean(page)
    shot(page, f"purge-refused-{color_scheme}")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(NO_SIDEWAYS_SCROLL)
    assert_clean(page)
    shot(page, f"purge-refused-phone-{color_scheme}")
    page.set_viewport_size({"width": 1280, "height": 720})

    # The summary's link goes to the box. Ticked, it stays ticked when the name is refused,
    # and that refusal lands on its summary too, though the address now ends in #id_acknowledge.
    page.keyboard.press("Tab")
    expect(problem.get_by_role("link", name=TICK_IT)).to_be_focused()
    page.keyboard.press("Enter")
    expect(box).to_be_focused()
    page.keyboard.press("Space")
    expect(box).to_be_checked()
    name.fill("protein")
    name.press("Enter")
    expect(problem).to_contain_text(f"Type {PLUGIN} to confirm.")
    expect(problem).to_be_focused()
    expect(box).to_be_checked()
    assert_clean(page)
    shot(page, f"purge-ticked-{color_scheme}")

    name.fill(PLUGIN)
    page.keyboard.press("Tab")
    expect(form.get_by_role("button", name="Schedule the purge")).to_be_focused()
    page.keyboard.press("Enter")
    page.get_by_role("heading", name="Purge scheduled").wait_for()
    expect(page.get_by_role("region", name="What the purge deletes")).to_contain_text(
        "Of these records, 1 is signed and 1 is locked."
    )
    assert_clean(page)
    shot(page, f"purge-scheduled-{color_scheme}")
    scheduled = purge.pending(PLUGIN)
    assert scheduled is not None
    assert scheduled.report["acknowledged"] is True


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_record_signed_since_the_page_was_opened_is_reviewed_first(
    open_as: Any, world: World, color_scheme: str
) -> None:
    first, second = lots(world, "LOT A", "LOT B")
    approve(world, first)
    page: Page = open_as("org_admin", f"/admin/plugins/{PLUGIN}/", color_scheme)
    report = page.get_by_role("region", name="What a purge would delete")
    expect(report).to_contain_text("Of these records, 1 is signed and 1 is locked.")
    form = page.get_by_role("region", name="Purge its data")
    why = form.get_by_role("textbox", name="Why")
    box = form.get_by_role("checkbox", name=BOX)
    name = form.get_by_role("textbox", name="Type the plugin’s name to confirm")
    why.fill("Retention of 10 years over; QA approved.")
    box.focus()
    page.keyboard.press("Space")
    expect(box).to_be_checked()
    name.fill(PLUGIN)

    # The second lot is signed for before the form is sent.
    approve(world, second)
    name.press("Enter")
    problem = page.get_by_role("alert", name="There’s a problem")
    expect(problem).to_contain_text(purge.CHANGED)
    expect(problem).to_be_focused()
    expect(report).to_contain_text("Of these records, 2 are signed and 2 are locked.")
    expect(why).to_have_value("Retention of 10 years over; QA approved.")
    expect(box).not_to_be_checked()
    expect(name).to_have_value("")
    assert purge.pending(PLUGIN) is None
    assert_clean(page)
    shot(page, f"purge-changed-{color_scheme}")

    # They read it, and confirm that.
    box.focus()
    page.keyboard.press("Space")
    name.fill(PLUGIN)
    name.press("Enter")
    page.get_by_role("heading", name="Purge scheduled").wait_for()
    assert_clean(page)
    scheduled = purge.pending(PLUGIN)
    assert scheduled is not None
    assert scheduled.report["signed_records"] == 2
