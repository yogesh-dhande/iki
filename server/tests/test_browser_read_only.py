# ruff: noqa: F811 - imported fixtures are also parameters below.
"""The read-only banner in an actual web app session."""

from typing import Any

import pytest
from playwright.sync_api import expect
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    browser,
    browser_name,
    open_as,
    playwright,
    server,
    world,
)

from iki_server.core import read_only

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]


def test_the_banner_shows_the_operators_reason_and_goes_away_on_resume(open_as: Any) -> None:
    reason = "Validating the December release <QA>"
    read_only.set_mode(enabled=True, explanation=reason, operator="Release engineering")
    page = open_as("admin", "/", "light")
    banner = page.get_by_role("status").filter(has_text="Read-only mode")
    expect(banner).to_contain_text(reason)
    read_only.set_mode(enabled=False, explanation="Validated", operator="Release engineering")
    page.reload()
    expect(banner).to_have_count(0)


def test_recovery_and_read_only_banners_are_both_visible(open_as: Any) -> None:
    from iki_server.core import recovery_mode

    recovery_mode.enable(explanation="Verifying restored work <QA>", operator="Operator")
    read_only.set_mode(enabled=True, explanation="Reviewing imported data", operator="Operator")
    page = open_as("admin", "/", "light")
    recovery = page.get_by_role("status").filter(has_text="Recovery mode")
    expect(recovery).to_contain_text("Verifying restored work <QA>")
    expect(page.get_by_role("status").filter(has_text="Read-only mode")).to_contain_text(
        "Reviewing imported data"
    )
    recovery_mode.disable(explanation="Verified", operator="Operator")
    page.reload()
    expect(recovery).to_have_count(0)
    expect(page.get_by_role("status").filter(has_text="Read-only mode")).to_be_visible()
