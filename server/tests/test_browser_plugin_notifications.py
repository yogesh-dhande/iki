# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""A notification one plugin adds to another's type (ADR 0387), in real browsers. The fixture
plugin acme/prediction adds "Prediction method changed" to acme/protein's proteins. A project
Admin finds it off in the project's settings, reads what it sends and whom it tells, and turns
it on from the keyboard: the change is announced, focus stays on the checkbox, and the choice
is kept and audited. A Viewer doesn't see it. The page passes axe in both themes.
"""

import re
from typing import Any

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

from iki_server.audit.models import AuditEvent
from iki_server.org.models import Project

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

KIND = "acme/protein.Protein.acme/prediction.prediction_changed"
LABEL = "Prediction method changed"


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_an_admin_turns_on_a_notification_a_plugin_adds(
    open_as: Any, world: World, color_scheme: str
) -> None:
    page: Page = open_as("admin", "/projects/kinase-atlas/settings/", color_scheme)
    card = page.get_by_role("region", name="Notifications from plugins")
    box = card.get_by_role("checkbox", name=LABEL, exact=True)
    expect(box).not_to_be_checked()
    expect(box).to_have_accessible_description(
        re.compile(r"The acme/prediction plugin adds it to proteins\.")
    )
    assert_clean(page)

    box.focus()
    page.keyboard.press("Space")
    expect(page.get_by_role("status").filter(has_text=f"Turned on “{LABEL}”")).to_have_text(
        f"Turned on “{LABEL}” in {world.project.name}."
    )
    expect(box).to_be_checked()
    expect(box).to_be_focused()
    assert KIND in Project.objects.get(pk=world.project.pk).enabled_extension_notifications
    assert AuditEvent.objects.filter(
        action="project.notification_policy_changed", project_id=world.project.pk
    ).exists()
    assert_clean(page)

    page.reload()
    expect(
        page.get_by_role("region", name="Notifications from plugins").get_by_role(
            "checkbox", name=LABEL, exact=True
        )
    ).to_be_checked()


def test_a_viewer_doesnt_see_the_projects_plugin_notifications(open_as: Any, world: World) -> None:
    page: Page = open_as("viewer", "/projects/kinase-atlas/settings/")
    expect(page.get_by_text("Only the project’s Admins can change its")).to_be_visible()
    expect(page.get_by_role("heading", name="Notifications from plugins")).to_have_count(0)
    assert_clean(page)
