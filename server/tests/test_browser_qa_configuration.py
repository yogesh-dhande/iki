# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Admin → QA configuration (ADR 0392), as an Auditor keeps it for a qualification packet.

Kinase Atlas is regulated, and its Admin chose Regulated QC for its purity checks. The
Auditor opens the page from the admin sidebar, sees the project regulated, who turned it on,
and the flow its new purity checks follow, then downloads the JSON: the very bytes the API
sent the page. The page passes axe in each engine."""

import json
import re
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    open_as,
    playwright,
    server,
    world,
)
from test_signatures import second_factor_provider
from test_states import ANALYST, QA, REVIEWER

from iki_server.org.services import set_project_regulated
from iki_server.reviews import choices

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

PURITY = "acme/protein.PurityCheck"
API = "/api/v1/qa-configuration"


def test_an_auditor_sees_a_regulated_projects_flow_and_downloads_what_the_api_sent(
    open_as: Any, world: World
) -> None:
    admin = world.users["admin"]
    set_project_regulated(world.project, True, by=admin, reason="GMP release testing")
    second_factor_provider()
    choices.choose(
        admin,
        project=world.project,
        type_name=PURITY,
        procedure="iki/core.result_review@1",
        flow="regulated_qc",
        binding={"analyst": ANALYST, "reviewer": REVIEWER, "qa": QA},
    )

    page = open_as("auditor", "/admin/audit/")
    link = page.get_by_role("navigation", name="Admin").get_by_role("link", name="QA configuration")
    with page.expect_response(f"**{API}") as answered:
        link.click()
    sent = answered.value.body()
    expect(page.get_by_role("heading", level=1)).to_have_text("QA configuration")
    expect(link).to_have_attribute("aria-current", "page")

    project = (
        page.get_by_role("table", name="Projects")
        .get_by_role("row")
        .filter(has_text=world.project.name)
    )
    expect(project).to_contain_text("Regulated")
    expect(project).to_contain_text(f"Turned on by {admin.name}")
    expect(project).to_contain_text("Its own choice for Purity check")

    flow = (
        page.get_by_role("table", name="Review flows")
        .get_by_role("row")
        .filter(has_text=PURITY)
        .filter(has_text=world.project.name)
    )
    expect(flow).to_contain_text("Regulated QC")
    expect(flow).to_contain_text("The project’s own choice")
    expect(flow).to_contain_text("Not from a starter")
    assert_clean(page)

    with page.expect_download() as downloading:
        page.get_by_role("button", name="Download as JSON").click()
    saved = downloading.value
    report = json.loads(sent)
    release = re.sub(r"[^A-Za-z0-9._-]+", "-", report["release"])
    assert saved.suggested_filename == (
        f"iki-qa-configuration-{release}-{report['generated_at'][:10]}.json"
    )
    # The bytes the API sent, not a copy written out again; and the API's report, as asked
    # again, differs only in when it was made.
    assert saved.path().read_bytes() == sent
    again = page.evaluate(f"() => fetch('{API}').then((r) => r.json())")
    assert again.pop("generated_at") and report.pop("generated_at")
    assert again == report
    here = next(p for p in report["projects"] if p["id"] == str(world.project.pk))
    assert here["regulated"] and here["regulated_changed_to"] is True
    assert here["regulated_changed_by"]["name"] == admin.name
