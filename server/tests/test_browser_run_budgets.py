# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Monthly run budgets (ADR 0050) in each browser, on a deployment with prices: a person
sets, changes and revokes an app's on its grant page, an Admin changes and revokes a
trigger's on the project's triggers page, and a run past its budget asks for approval of
that launch only."""

import json
import os
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.db import connections
from org_world import World
from playwright.sync_api import Page, expect
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser,
    browser_name,
    open_as,
    playwright,
    serving,
    world,
)
from test_oauth import signed_in_token

from iki_server.audit.models import AuditEvent
from iki_server.oauth.models import Consent
from iki_server.runs.models import RunPreauthorisation

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

TRIGGER = "acme/protein.flag_samples_of_changed_proteins"
OVER = (
    "This launch would exceed the pre-authorised monthly budget. After spending and "
    "reservations, $0.40 remains this month. The estimated cost is $2.00."
)


@pytest.fixture(scope="module")
def server(
    browser_app_assets: None,
    django_db_setup: None,
    django_db_blocker: Any,
    tmp_path_factory: pytest.TempPathFactory,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> Iterator[Server]:
    """The browser tests' server, its backend machines priced in US dollars."""
    data = json.loads(Path(os.environ["IKI_COMPUTE_FILE"]).read_text())
    data["templates"]["backend-small"].update(currency="USD", price_per_hour=1.0)
    path = tmp_path_factory.mktemp("compute") / "compute.json"
    path.write_text(json.dumps(data))
    with (
        django_db_blocker.unblock(),
        serving(tmp_path_factory, _s3_endpoint, _s3_bucket, IKI_COMPUTE_FILE=str(path)) as running,
    ):
        yield running


def signed_in(world: World) -> None:
    """The admin lets an app start runs, through its OAuth sign-in. In a thread of its own:
    Django's test client can't run in Playwright's, which has an event loop."""

    def sign_in() -> None:
        try:
            signed_in_token(world, "admin", scope="read write run")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as thread:
        thread.submit(sign_in).result()


def said(page: Page, text: str) -> None:
    """A page's message after a change."""
    expect(page.get_by_role("status").filter(has_text=text)).to_be_visible()


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_setting_changing_and_revoking_an_apps_run_budget(
    open_as: Any, world: World, color_scheme: str
) -> None:
    signed_in(world)
    consent = Consent.objects.get(user=world.users["admin"])
    page: Page = open_as("admin", "/account/apps/", color_scheme)
    line = page.get_by_text(re.compile("^Run budget: none"))
    expect(line).to_contain_text("costly runs it starts wait for your approval")
    assert_clean(page)
    line.get_by_role("link", name="Set one").click()
    page.wait_for_url(re.compile(f"/account/apps/grants/{consent.grant}/#run-budget$"))
    budget = page.locator(f"#budget-grant-{consent.grant}")
    expect(budget).to_contain_text("No run budget, so each costly run it starts waits")
    assert_clean(page)

    # Set: its form unfolds, and says what's reserved and what choosing outside APIs agrees to.
    budget.get_by_text("Set a run budget", exact=True).click()
    expect(budget).to_contain_text("Iki reserves its estimated cost from the budget")
    expect(budget).to_contain_text("send data to the outside APIs approved for each project")
    assert_clean(page)
    budget.get_by_role("spinbutton", name="Each month").fill("40")
    budget.get_by_role("checkbox", name="VM runs").uncheck()
    budget.get_by_role("button", name="Set budget").click()
    said(page, "Set a run budget of $40.00 a month for")
    budget = page.locator(f"#budget-grant-{consent.grant}")
    expect(budget.locator("dt:has-text('Remaining') + dd")).to_have_text("$40.00")
    expect(budget.locator("dt:has-text('Covers') + dd")).to_have_text("Container runs")
    expect(budget.locator("dt:has-text('Set by') + dd")).to_have_text(
        world.users["admin"].get_full_name()
    )
    assert_clean(page)

    # A refused change says why beside the form, which stays open.
    budget.get_by_text("Change budget", exact=True).click()
    amount = budget.get_by_role("spinbutton", name="Each month")
    amount.fill("0")
    budget.get_by_role("button", name="Save budget").click()
    errors = page.get_by_role("alert").filter(has_text="There’s a problem")
    expect(errors).to_contain_text("Enter an amount more than zero.")
    expect(errors).to_be_focused()  # the page has loaded, and nothing typed goes astray
    assert_clean(page)

    budget = page.locator(f"#budget-grant-{consent.grant}")
    budget.get_by_role("spinbutton", name="Each month").fill("55.50")
    budget.get_by_role("checkbox", name="Priced outside APIs").check()
    budget.get_by_role("button", name="Save budget").click()
    said(page, "to $55.50 a month.")
    budget = page.locator(f"#budget-grant-{consent.grant}")
    expect(budget.locator("dt:has-text('Covers') + dd")).to_have_text(
        "Container runs and priced outside APIs"
    )

    budget.get_by_role("button", name="Revoke budget").click()
    said(page, "Its costly runs wait for approval again.")
    expect(page.locator(f"#budget-grant-{consent.grant}")).to_contain_text("No run budget")
    assert_clean(page)
    assert list(
        AuditEvent.objects.filter(action__startswith="run.preauthorisation_")
        .order_by("occurred_at")
        .values_list("action", flat=True)
    ) == [
        "run.preauthorisation_set",
        "run.preauthorisation_changed",
        "run.preauthorisation_revoked",
    ]


def test_changing_and_revoking_a_triggers_run_budget(open_as: Any, world: World) -> None:
    from iki_server.runs import triggers
    from iki_server.runs.preauthorisations import trigger_key

    admin = world.users["admin"]
    row = triggers.enable(admin, world.project, TRIGGER)
    RunPreauthorisation.objects.create(
        credential=trigger_key(row),
        authorised_by=admin,
        amount=Decimal(40),
        currency="USD",
        kinds=["container"],
    )
    page: Page = open_as("admin", f"/projects/{world.project.slug}/automation/triggers/")
    budget = page.get_by_role("region", name="Run budget")
    expect(budget.locator("dt:has-text('Each month') + dd")).to_have_text("$40.00")
    expect(budget.locator("dt:has-text('Remaining') + dd")).to_have_text("$40.00")
    expect(budget.locator("dt:has-text('Ends') + dd")).to_have_text("When it’s turned off")
    assert_clean(page)

    budget.get_by_role("button", name=re.compile("^Change budget for ")).click()
    dialog = page.get_by_role("dialog", name=re.compile("^Run budget for "))
    expect(dialog).to_contain_text("Iki reserves its estimated cost from the budget")
    apis = dialog.get_by_role("checkbox", name="Priced outside APIs")
    expect(apis).not_to_be_checked()
    assert_clean(page)
    amount = dialog.get_by_role("textbox", name="Each month")
    amount.fill("")
    dialog.get_by_role("button", name="Save budget").click()
    expect(amount).to_have_attribute("aria-invalid", "true")
    expect(dialog).to_contain_text("Enter what it may spend in a month, such as 50.")
    assert_clean(page)
    amount.fill("25")
    with page.expect_response(lambda r: r.request.method == "PUT") as saved:
        dialog.get_by_role("button", name="Save budget").click()
    assert saved.value.status == 200, saved.value.text()
    assert saved.value.request.post_data_json == {"amount": "25", "kinds": ["container"]}
    page.get_by_text(re.compile("to \\$25\\.00 a month\\.$")).wait_for()
    expect(budget.locator("dt:has-text('Each month') + dd")).to_have_text("$25.00")

    budget.get_by_role("button", name=re.compile("^Revoke budget for ")).click()
    confirm = page.get_by_role("alertdialog", name=re.compile("^Revoke the run budget for "))
    assert_clean(page)
    confirm.get_by_role("button", name="Revoke budget").click()
    page.get_by_text(re.compile("Its costly runs wait for your approval again\\.$")).wait_for()
    # Its runs cost nothing, so with no budget there's none to show.
    expect(page.get_by_role("region", name="Run budget")).to_have_count(0)
    assert RunPreauthorisation.objects.get().revoked_at is not None
    assert_clean(page)


@pytest.mark.parametrize("color_scheme", ["light", "dark"])
def test_a_launch_past_its_run_budget_asks_for_that_launch_only(
    open_as: Any, world: World, color_scheme: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.audit import log as audit
    from iki_server.audit.models import Via
    from iki_server.entities import services as entities
    from iki_server.runs import approvals, catalog, services
    from iki_server.runs.models import ActionRun, RunApproval, RunStatus

    admin = world.users["admin"]
    action = catalog.action("acme/protein.compute_properties")
    assert action is not None
    made = [
        entities.create(admin, "acme/protein.Protein", world.project, {"sequence": s, "name": n})
        for n, s in [("ABL1", "MKV"), ("SRC", "MGS")]
    ]
    # The test deployment has backend workers only: hold that tier, as Iki holds the
    # container and VM tiers, for an agent acting for the admin.
    monkeypatch.setattr(approvals, "APPROVAL_TIERS", approvals.APPROVAL_TIERS | {"backend"})
    with audit.using(audit.Context(via=Via.MCP, oauth_client="Claude")):
        first, _ = services.launch_each(
            admin, action, world.project, "protein", [m.entity.pk for m in made], {}, {}
        )
    # Why, as the pre-authorisation stood at launch.
    RunApproval.objects.update(reason=OVER)

    page = open_as("admin", f"/runs/{first.hrid}/", color_scheme)
    request = page.locator(
        "section", has=page.get_by_role("heading", name="Waiting for your approval")
    )
    expect(request).to_contain_text(f"{OVER} They wait for you.")
    expect(request).to_contain_text(
        "Approving covers this batch only. The monthly run budget stays as it is."
    )
    assert_clean(page)
    request.get_by_role("button", name="Approve 2 runs").click()
    page.get_by_text("Approved 2 runs.").wait_for()
    assert set(ActionRun.objects.values_list("status", flat=True)) == {RunStatus.QUEUED}
    assert_clean(page)
