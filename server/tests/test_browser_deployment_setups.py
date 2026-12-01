# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""The pages whose words depend on how a lab set Iki up, in a real browser, under the setups
labs run (deployment_setups): provisioning over SCIM, signing that needs a second factor, a
calculation or a trigger turned off, and only the plugins Iki ships. The server's protein
plugin declares a calculation, as a lab's would; a Slurm cluster has a server of its own
(test_browser_slurm_binding). Each page says nothing the setup makes untrue, and offers
what can be done there and nothing else.

What a page says is the same in every engine, so these run in Chromium; each page's layout
is checked in all three by its own tests."""

import re
from collections.abc import Iterator
from typing import Any

import pytest
import yaml
from deployment_setups import (
    CALCULATION_REASON,
    declares_the_calculation,
    enable_scim,
    signs_with_a_second_factor,
    turn_off_calculation,
)
from first_party_dependencies import PRODUCT_PLUGINS
from iki_test_plugins import ensure_built
from org_world import World
from playwright.sync_api import Browser, Page, Playwright, Route, expect
from real_server import Server
from test_browser import (  # noqa: F401 - fixtures
    _orm_beside_playwright,
    assert_clean,
    browser_name,
    open_as,
    playwright,
    serving,
    world,
)
from test_signatures import LOT, provider, ready, second_factor_provider, signed

from iki_server.accounts.signing import SECOND_FACTOR_REQUIRED
from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant
from iki_server.runs import triggers
from iki_server.scim.models import ScimGroup, ScimGroupMember

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

ANALYST = "acme/protein.analyst"
TRIGGER = "acme/protein.flag_samples_of_changed_proteins"
#: The group a lab's identity provider pushes for the Structural Biology team.
GROUP = "Structural Biology (Entra ID)"
#: The sentences that end the Sign dialog, after what the provider asks for.
SIGNATURE_IS = (
    "That sign-in is your signature. It’s kept with your name, the date and time, what it means "
    "and how you signed in, and can’t be changed or taken off the record."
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
    """The browser tests' server, its protein plugin declaring a calculation."""
    with django_db_blocker.unblock():
        plugins = ensure_built("calculation", declares_the_calculation)
        with serving(tmp_path_factory, _s3_endpoint, _s3_bucket, plugins) as running:
            yield running


@pytest.fixture(scope="module")
def browser(playwright: Playwright) -> Iterator[Browser]:
    launched = playwright.chromium.launch()
    try:
        yield launched
    finally:
        launched.close()


def analyst(world: World, who: str = "editor") -> None:
    LabRoleGrant.objects.create(
        membership=world.project.memberships.get(user=world.users[who]),
        role=ANALYST,
        granted_by=world.users["admin"],
    )
    permissions.forget(world.users[who])


def made(world: World, type_name: str, values: dict[str, Any]) -> Entity:
    saved = entities.create(world.users["editor"], type_name, world.project, values)
    return Entity.objects.get(pk=saved.entity.pk)


# --- Provisioning over SCIM ------------------------------------------------------------------


def test_the_forms_that_add_people_say_who_makes_their_accounts(open_as: Any, world: World) -> None:
    provider()
    slug, team = world.project.slug, world.team
    members: Page = open_as("admin", f"/projects/{slug}/members/")
    signed_in = "People can be added once they’ve signed in to Iki for the first time."
    members.get_by_text(signed_in).wait_for()
    team_page: Page = open_as("org_admin", f"/teams/{team.slug}/")
    team_page.get_by_text(signed_in).wait_for()
    settings: Page = open_as("org_admin", "/admin/sign-in/")
    scim = settings.locator(
        "section", has=settings.get_by_role("heading", name="SCIM provisioning")
    )
    expect(scim.locator("dt:has-text('Status') + dd")).to_have_text("Off")
    expect(scim.get_by_role("button", name="Turn on provisioning")).to_be_visible()
    expect(scim.get_by_role("button", name="Turn off provisioning")).to_have_count(0)

    # The identity provider makes accounts now: no form says to have someone sign in.
    enable_scim(world)
    provisioned = "People can be added once your identity provider provisions them."
    members.reload()
    members.get_by_text(provisioned).wait_for()
    assert members.get_by_text("signed in").count() == 0
    members.get_by_role("textbox", name="Email address").fill("new.hire@example.com")
    members.get_by_role("button", name="Add person").click()
    members.get_by_text(
        "No one with that email address has an Iki account. Your identity provider provisions "
        "them: assign Iki to them there, then add them once it has."
    ).wait_for()
    assert_clean(members)

    settings.reload()
    expect(scim.locator("dt:has-text('Status') + dd")).to_have_text("On")
    scim.get_by_text("only people your identity provider has provisioned can sign in").wait_for()
    for offered in ("Rotate token", "Turn off provisioning"):
        expect(scim.get_by_role("button", name=offered)).to_be_visible()
    expect(scim.get_by_role("button", name="Turn on provisioning")).to_have_count(0)
    expect(
        scim.get_by_role("button", name=re.compile("^Revoke SCIM token ending in"))
    ).to_have_count(1)

    # A team whose group is linked takes its members from the provider: nobody adds or
    # removes them here.
    team_page.reload()
    team_page.get_by_text(provisioned).wait_for()
    linked = ScimGroup.objects.create(display_name=GROUP, team=team)
    ScimGroupMember.objects.create(group=linked, user=world.users["team_member"])
    team_page.reload()
    team_page.get_by_text(
        f"Members come from the identity provider group {GROUP}. Change who is in it at your "
        "identity provider."
    ).wait_for()
    assert team_page.get_by_role("heading", name="Add a member").count() == 0
    assert team_page.get_by_role("button", name=re.compile("^Remove ")).count() == 0
    settings.reload()
    groups = settings.get_by_role("list", name="Groups")
    expect(groups.get_by_role("link", name=team.name)).to_have_attribute(
        "href", f"/teams/{team.slug}/"
    )
    expect(groups.get_by_role("button", name=f"Unlink {GROUP} from {team.name}")).to_be_visible()


# --- Signing -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "setup", ["re-sign-in", "second-factor", "scim", "calculation-off", "trigger-off"]
)
def test_the_sign_dialog_says_how_the_signer_signs_in_again(
    open_as: Any, world: World, setup: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if setup == "second-factor":
        signs_with_a_second_factor(world)
    else:
        ready(world)
        analyst(world)
    if setup == "scim":
        enable_scim(world)
    elif setup == "calculation-off":
        turn_off_calculation(world, monkeypatch)
    elif setup == "trigger-off":
        triggers.enable(world.users["admin"], world.project, TRIGGER)
        triggers.disable(world.users["admin"], world.project, TRIGGER)
    lot = made(world, LOT, {"label": "LOT 2611-A"})
    page: Page = open_as("editor", f"/entities/{lot.hrid}/")
    heading = page.get_by_role("heading", name="Signatures", exact=True)
    heading.wait_for()
    page.locator("section", has=heading).get_by_role("button", name="Sign: Authorship").click()
    dialog = page.get_by_role("alertdialog", name=f"Sign {lot.hrid}: Authorship")
    note = dialog.get_by_text(re.compile("^Next, "))
    second = " Iki requires a second factor for this signature." if setup == "second-factor" else ""
    expect(note).to_have_text(f"Next, Test SSO asks you to sign in again.{second} {SIGNATURE_IS}")
    expect(dialog.get_by_role("button", name="Sign in again to sign")).to_be_enabled()
    if setup == "second-factor":
        assert_clean(page)


def test_a_procedure_that_needs_a_second_factor_isnt_offered_until_the_provider_asks_for_one(
    open_as: Any, world: World
) -> None:
    from iki_server.reviews import choices

    # The lab chose Regulated QC for its purity checks while its provider asked for a second
    # factor; since, an Org Admin set signing back to signing in again only.
    signs_with_a_second_factor(world)
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name="acme/protein.PurityCheck",
        procedure="iki/core.result_review@1",
        flow="regulated_qc",
        binding={
            "analyst": ANALYST,
            "reviewer": "acme/protein.reviewer",
            "qa": "acme/protein.qa",
        },
    )
    check = made(world, "acme/protein.PurityCheck", {"purity": 98.2})
    found = provider()
    found.signing_assurance = "re_sign_in"
    found.save(update_fields=["signing_assurance"])
    page: Page = open_as("editor", f"/entities/{check.hrid}/")
    heading = page.get_by_role("heading", name="Signatures", exact=True)
    heading.wait_for()
    sign = page.locator("section", has=heading).get_by_role("button", name=re.compile("^Sign: "))
    expect(sign.first).to_be_disabled()
    expect(sign.first).to_have_accessible_description(SECOND_FACTOR_REQUIRED)
    # The Org Admin's page says which it is now, and offers the second factor.
    settings: Page = open_as("org_admin", "/admin/sign-in/")
    assurance = settings.get_by_role("group", name="Signing assurance")
    expect(assurance.get_by_role("radio", name="Signing in again only", exact=True)).to_be_checked()
    amr = assurance.get_by_role("radio", name="Second factor required (OpenID Connect amr)")
    expect(amr).not_to_be_checked()
    expect(amr).to_be_enabled()
    found.signing_assurance = "oidc_amr"
    found.save(update_fields=["signing_assurance"])
    # A reload starts the app again, and on a busy machine it draws the record after an
    # assertion's five seconds: wait for the signatures, as when the page was opened.
    page.reload()
    heading.wait_for()
    expect(sign.first).to_be_enabled()
    expect(sign.first).not_to_have_accessible_description(SECOND_FACTOR_REQUIRED)
    settings.reload()
    expect(amr).to_be_checked()


def test_a_signatures_page_says_how_it_was_signed_not_how_signing_works_now(
    open_as: Any, world: World
) -> None:
    """A signature keeps how its signer signed in (ADR 0124): a lab that since requires a
    second factor and provisions over SCIM doesn't make one given by signing in again read as
    stronger than it was."""
    ready(world)
    analyst(world)
    lot = made(world, LOT, {"label": "LOT 2611-C"})
    signed(world, "editor", str(lot.pk), "in_review")
    second_factor_provider()
    enable_scim(world)
    summary = "Signed by signing in again (no second factor required)."

    page: Page = open_as("editor", f"/entities/{lot.hrid}/")
    given = page.get_by_role("list", name="Signatures given")
    given.get_by_text(summary, exact=True).wait_for()
    given.get_by_role("link", name=re.compile(r"^Authored by Editor on ")).click()
    page.wait_for_url(re.compile(rf"/entities/{lot.hrid}/signatures/[0-9a-f-]+/$"))
    page.get_by_role("heading", level=1, name=f"Authorship signature on {lot.hrid}").wait_for()
    how = page.get_by_role("region", name="How it was authenticated")
    how.get_by_text(summary, exact=True).wait_for()
    expect(how.locator("dt:has-text('Check Iki made') + dd")).to_have_text("Signing in again only")
    assert how.get_by_text(re.compile("verified by the identity provider")).count() == 0
    # It can still be checked: what it signed hasn't changed.
    check = page.get_by_role("region", name="Check it")
    check.get_by_role("button", name="Check this signature").click()
    check.get_by_text("Its key, what it signed and the record’s history all check out.").wait_for()
    assert_clean(page)


# --- A calculation or a trigger turned off -----------------------------------------------------


def test_a_turned_off_calculation_or_trigger_says_who_turned_it_off_and_who_turns_it_on(
    open_as: Any, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn_off_calculation(world, monkeypatch)
    triggers.enable(world.users["admin"], world.project, TRIGGER)
    triggers.disable(world.users["admin"], world.project, TRIGGER)
    protein = made(world, "acme/protein.Protein", {"sequence": "MKVLAAGIVGLLLAQ"})
    path = f"/projects/{world.project.slug}/automation/triggers/"

    # The project's Admin reads why each is off and may turn it back on.
    admin: Page = open_as("admin", path)
    calculation = (
        admin.get_by_role("list", name="Calculations")
        .get_by_role("listitem")
        .filter(has_text="Compute properties")
    )
    expect(calculation).to_contain_text("Admin turned it off")
    expect(calculation).to_contain_text(f": {CALCULATION_REASON}")
    expect(calculation.get_by_text("Off", exact=True)).to_be_visible()
    expect(calculation.get_by_role("button", name="Turn on")).to_be_visible()
    trigger = (
        admin.get_by_role("list", name="Triggers")
        .get_by_role("listitem")
        .filter(has_text=re.compile("^Flag a changed protein.s samples"))
    )
    expect(trigger).to_contain_text("Turned off by Admin")
    expect(trigger.get_by_text("Off", exact=True)).to_be_visible()
    expect(trigger.get_by_role("button", name="Turn on")).to_be_visible()
    expect(trigger.get_by_role("button", name="Turn off")).to_have_count(0)
    assert_clean(admin)

    # An editor reads the same, and is offered neither.
    editor: Page = open_as("editor", path)
    for name in ("Calculations", "Triggers"):
        rows = editor.get_by_role("list", name=name)
        rows.get_by_role("listitem").first.wait_for()
        expect(rows.get_by_role("button")).to_have_count(0)

    # The record it would keep says it's off there, why, and who turns it on: it never tells
    # someone who may not run it to run it.
    record: Page = open_as("viewer", f"/entities/{protein.hrid}/")
    waiting = record.get_by_role("status", name="Calculations")
    waiting.wait_for()
    expect(waiting).to_contain_text(
        f"Compute properties: It’s turned off in {world.project.name}: "
        f"{CALCULATION_REASON.rstrip('.')}. Someone who can run it there can work its values "
        "out again, and a project Admin can turn it back on in Automation → Triggers."
    )
    expect(waiting).not_to_contain_text("Run it to")


# --- Only the plugins Iki ships ----------------------------------------------------------------


def _declared(plugin: str) -> dict[str, Any]:
    manifest = PRODUCT_PLUGINS[plugin] / "plugin.yaml"
    loaded: dict[str, Any] = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    return loaded


def test_the_shipped_plugins_declare_no_workflow_and_no_outside_api() -> None:
    """What the pages below are shown in place of the test plugins' workflows and outside
    APIs: a shipped plugin that declares one makes this fail, and those tests then need it."""
    assert [p for p, d in PRODUCT_PLUGINS.items() if (d / "workflows").is_dir()] == []
    assert [p for p in PRODUCT_PLUGINS if _declared(p).get("apis")] == []


def _none(route: Route) -> None:
    route.fulfill(json={"items": [], "next_cursor": None})


def test_with_only_the_shipped_plugins_workflows_and_outside_apis_say_where_they_come_from(
    open_as: Any, world: World
) -> None:
    # The test plugins have workflows and an outside API; the shipped ones have neither.
    workflows = f"/projects/{world.project.slug}/automation/workflows/"
    admin: Page = open_as("admin", workflows)
    admin.get_by_role("link", name="Run a workflow").wait_for()
    admin.route(re.compile(r"/api/v1/workflows(\?[^/]*)?$"), _none)
    admin.goto(workflows)
    admin.get_by_text("No workflow is installed.", exact=False).wait_for()
    admin.get_by_text("An Org Admin adds one by installing a plugin that has it.").wait_for()
    expect(admin.get_by_role("link", name="Run a workflow")).to_have_count(0)
    admin.goto(f"{workflows}new/")
    admin.get_by_text("Workflows come from plugins", exact=False).wait_for()
    expect(admin.get_by_role("combobox", name="Workflow")).to_have_count(0)
    expect(admin.get_by_role("button", name=re.compile("^Run|^Start"))).to_have_count(0)

    org_admin: Page = open_as("org_admin", "/admin/outside-apis/")
    fold = org_admin.get_by_role("region", name=re.compile("^FoldCloud"))
    fold.wait_for()
    expect(fold.get_by_role("button", name="Approve for a project")).to_be_visible()
    org_admin.route(re.compile(r"/api/v1/outside-apis(\?[^/]*)?$"), _none)
    org_admin.goto("/admin/outside-apis/")
    org_admin.get_by_text(
        "No installed plugin sends data to an outside model or service, so there’s nothing to "
        "approve."
    ).wait_for()
    expect(org_admin.get_by_role("button", name="Approve for a project")).to_have_count(0)
    # What reaches the internet without an approval is still listed, as installed.
    org_admin.get_by_role("heading", name="Actions that reach the internet").wait_for()
    assert_clean(org_admin)
