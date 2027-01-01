# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Choosing who reviews (row 62ab, ADR 0340) in real browsers. A purity check is reviewed
under Regulated QC: its analyst names the reviewer and QA as they submit it; the reviewer
finds it in their inbox and signs the review; a project Admin moves a review to someone
else with a reason; a reviewer who loses their role is flagged until someone else is named;
and a return for correction keeps who was named. Each page passes axe, keeps its targets 24
pixels at least, fits a phone's width, and holds still once it's shown."""

import re
from datetime import UTC, datetime
from typing import Any

import pytest
from org_world import World
from playwright.sync_api import Locator, Page, expect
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
from test_browser_collection_rules import big_enough, fits, holds_still
from test_signatures import provider, ready, signed
from test_states import ANALYST, QA, REVIEWER

from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.org import permissions
from iki_server.org import services as org
from iki_server.org.models import LabRoleGrant
from iki_server.reviews import assignments, choices
from iki_server.reviews.models import Assignment

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

PURITY = "acme/protein.PurityCheck"
PROCEDURE = "iki/core.result_review@2"
BINDING = {"analyst": ANALYST, "reviewer": REVIEWER, "qa": QA}
#: The end of the day, in the time zone the pages are opened in: due that day.
DUE = datetime(2099, 1, 15, 23, 59, tzinfo=UTC)


def lab(world: World, fake_idp: Any = None) -> Entity:
    """Kinase Atlas reviews its purity checks under Regulated QC. Editor is its analyst,
    Runner and Viewer review, and Admin is QA; each signs in again at the fake provider
    with a second factor. Editor's ABL1 purity check is recorded, not yet submitted."""
    from allauth.socialaccount.models import SocialAccount

    from iki_server.accounts.models import IdentityProvider

    if fake_idp is not None:
        IdentityProvider.objects.all().delete()
        SocialAccount.objects.all().delete()
        found = provider(
            fake_idp.issuer,
            client_id=fake_idp.client_id,
            authorization_endpoint=fake_idp.discovery()["authorization_endpoint"],
        )
        found.client_secret = fake_idp.client_secret
    else:
        found = provider()
    found.signing_assurance = "oidc_amr"
    found.signing_contexts = []
    found.save()
    ready(world, found)
    # Granted here, not through the API: its test client can't run beside Playwright's loop.
    for who, role in (
        ("editor", ANALYST),
        ("runner", REVIEWER),
        ("viewer", REVIEWER),
        ("admin", QA),
    ):
        LabRoleGrant.objects.create(
            membership=world.project.memberships.get(user=world.users[who]),
            role=role,
            granted_by=world.users["org_admin"],
        )
        permissions.forget(world.users[who])
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=PURITY,
        procedure=PROCEDURE,
        flow="regulated_qc",
        binding=BINDING,
    )
    made = entities.create(world.users["editor"], PURITY, world.project, {"purity": 98.2})
    return Entity.objects.get(pk=made.entity.pk)


def name(world: World, record: Entity, stage: str, who: str, **kw: Any) -> Assignment:
    record.refresh_from_db()
    return assignments.assign(
        world.users[kw.pop("by", "editor")],
        record,
        stage,
        assignee=world.users[who].pk,
        due_at=kw.pop("due_at", DUE),
        reason=kw.pop("reason", ""),
        expected_revision=record.revision,
        expected_version=kw.pop("version", None),
    )


def choose(scope: Locator, label: str, person: str) -> None:
    """Picks someone in a reviewer picker, as people do: typing part of their name."""
    picker = scope.get_by_role("combobox", name=re.compile(f"^{re.escape(label)}"))
    picker.fill(person[:3])
    scope.page.get_by_role("option", name=re.compile(person)).click()
    expect(picker).to_have_value(person)


def sign_in_again(page: Page, dialog: Locator, fake_idp: Any, who: str, *, first: bool) -> None:
    """Signs in the dialog, then again at the provider with a second factor: agreeing
    first if it's their ``first`` signature."""
    fake_idp.browser_claims = {"sub": f"uid-{who}", "amr": ["pwd", "otp"]}
    if first:
        dialog.get_by_role("checkbox", name="I agree").check()
    dialog.get_by_role("button", name="Sign in again to sign").click()
    page.wait_for_url(re.compile(r"[?&]signing="))


def opened(open_as: Any, who: str, path: str) -> Page:
    page: Page = open_as(who, path, "light", "UTC")
    return page


def reviewers(page: Page) -> Locator:
    return page.get_by_role("region", name="Reviewers")


def test_an_analyst_names_each_reviewer_as_they_submit(
    open_as: Any, world: World, fake_idp: Any
) -> None:
    record = lab(world, fake_idp)
    page = opened(open_as, "editor", f"/entities/{record.hrid}/")
    card = reviewers(page)
    expect(card.get_by_role("list", name="Review stages")).to_contain_text(
        "Independently reviewed: Nobody named"
    )
    holds_still(page, "Signatures")
    page.get_by_role("region", name="Signatures").get_by_role(
        "button", name="Sign: Authorship"
    ).click()
    dialog = page.get_by_role("dialog", name=f"Sign {record.hrid}: Authorship")
    route = dialog.get_by_role("region", name="Who reviews it")
    reviewed = route.get_by_role("group", name="Independently reviewed")
    released = route.get_by_role("group", name="QA released")
    choose(reviewed, "Reviewer for", "Runner")
    reviewed.get_by_label("Due date for Independently reviewed").fill("2099-01-15")
    choose(released, "Reviewer for", "Admin")
    # Without a due date, it says so before anything is named or signed, and focus goes to it.
    dialog.get_by_role("button", name="Sign in again to sign").click()
    released.get_by_text("Choose when it’s due.").wait_for()
    expect(dialog.get_by_role("alert").first).to_have_text("Check the highlighted fields.")
    expect(released.get_by_label("Due date for QA released")).to_be_focused()
    assert not Assignment.objects.exists()
    released.get_by_label("Due date for QA released").fill("2099-01-20")
    assert_clean(page)
    big_enough(page, "Sign in again to sign", "Cancel")
    sign_in_again(page, dialog, fake_idp, "editor", first=True)
    page.get_by_text(f"You signed {record.hrid}. Its Review is Submitted now.").wait_for()

    stages = reviewers(page).get_by_role("list", name="Review stages")
    expect(stages).to_contain_text("Independently reviewed: Runner")
    expect(stages).to_contain_text("Due 15 Jan 2099. In their inbox now. Named by Editor.")
    expect(stages).to_contain_text("QA released: Admin")
    expect(stages).to_contain_text("It reaches their inbox when the record gets to this stage.")
    named = {a.stage: a for a in Assignment.objects.filter(entity=record)}
    assert named["reviewed"].assignee == world.users["runner"] and named["reviewed"].active
    assert named["released"].assignee == world.users["admin"] and not named["released"].active
    assert_clean(page)
    fits(page)


def test_a_reviewer_finds_their_review_in_their_inbox_and_signs_it(
    open_as: Any, world: World, fake_idp: Any
) -> None:
    record = lab(world, fake_idp)
    name(world, record, "reviewed", "runner")
    signed(world, "editor", str(record.pk), "submitted", field="review")
    page = opened(open_as, "runner", "/work/reviews/")
    inbox = page.get_by_role("list", name="Your reviews")
    row = inbox.get_by_role("listitem").filter(has_text=record.hrid)
    expect(row).to_contain_text("Independently reviewed")
    expect(row).to_contain_text("Due 15 Jan 2099 · Named by Editor")
    expect(
        page.get_by_role("navigation", name="Show").get_by_role("link", name="Reviews")
    ).to_have_attribute("aria-current", "page")
    assert_clean(page)
    fits(page)
    row.get_by_role("link").click()
    page.wait_for_url(re.compile(rf"/entities/{record.hrid}/.*#signatures$"))
    # Straight to where it's reviewed.
    section = page.get_by_role("region", name="Signatures")
    expect(section.get_by_text("You’re named to review it, due 15 Jan 2099.")).to_be_visible()
    sign = section.get_by_role("button", name=re.compile("^Sign: Review"))
    expect(sign).to_be_in_viewport()
    box = sign.bounding_box()
    assert box is not None and box["width"] >= 24 and box["height"] >= 24, box
    assert_clean(page)
    sign.click()
    dialog = page.get_by_role("dialog", name=re.compile(f"^Sign {record.hrid}"))
    sign_in_again(page, dialog, fake_idp, "runner", first=True)
    page.get_by_text(f"You signed {record.hrid}.").wait_for()
    assert Assignment.objects.get(entity=record, stage="reviewed").completed_revision is not None
    expect(reviewers(page)).to_contain_text("Decided in revision")

    page.goto("/work/reviews/")
    page.get_by_role("heading", name="No reviews for you").wait_for()
    holds_still(page, "No reviews for you")
    assert_clean(page)


def test_an_admin_moves_a_review_to_someone_else_with_a_reason(open_as: Any, world: World) -> None:
    record = lab(world)
    name(world, record, "reviewed", "runner")
    signed(world, "editor", str(record.pk), "submitted", field="review")
    page = opened(open_as, "admin", f"/entities/{record.hrid}/")
    card = reviewers(page)
    holds_still(page, "Reviewers")
    card.get_by_role("button", name="Change: Independently reviewed").click()
    dialog = page.get_by_role("dialog", name=f"Change: Independently reviewed of {record.hrid}")
    expect(dialog).to_contain_text("Earlier decisions and signatures stay as they are.")
    choose(dialog, "Reviewer", "Viewer")
    dialog.get_by_role("button", name="Save").click()
    dialog.get_by_text("Say why it’s changing. It’s kept in its history.").wait_for()
    dialog.get_by_role("textbox", name="Reason").fill("Runner is on leave until the 20th")
    assert_clean(page)
    big_enough(page, "Save", "Cancel")
    dialog.get_by_role("button", name="Save").click()
    dialog.wait_for(state="detached")

    stages = card.get_by_role("list", name="Review stages")
    expect(stages).to_contain_text("Independently reviewed: Viewer")
    card.get_by_role("button", name="History: Independently reviewed").click()
    history = card.get_by_role("list", name="History of Independently reviewed")
    expect(history).to_contain_text("Editor named Runner, due 15 Jan 2099.")
    expect(history).to_contain_text(
        "Admin moved it from Runner to Viewer. Reason: Runner is on leave until the 20th"
    )
    # The submission it was moved after stands as it was signed.
    given = page.get_by_role("list", name="Signatures given")
    expect(given.get_by_role("listitem")).to_have_count(1)
    expect(given).to_contain_text("Authorship")
    moved = Assignment.objects.get(entity=record, stage="reviewed")
    assert moved.assignee == world.users["viewer"] and moved.version == 2
    big_enough(page, "History: Independently reviewed")
    assert_clean(page)
    fits(page)


def test_a_reviewer_who_loses_their_role_is_flagged_until_someone_else_is_named(
    open_as: Any, world: World
) -> None:
    record = lab(world)
    name(world, record, "reviewed", "runner")
    signed(world, "editor", str(record.pk), "submitted", field="review")
    org.set_lab_roles(
        world.project.memberships.get(user=world.users["runner"]), set(), by=world.users["admin"]
    )
    permissions.forget(world.users["runner"])
    reason = "The assigned reviewer no longer holds an eligible project role."

    page = opened(open_as, "admin", "/work/substitutes/")
    flagged = page.get_by_role("list", name="Reviews that need someone else")
    row = flagged.get_by_role("listitem").filter(has_text=record.hrid)
    expect(row).to_contain_text("Runner, named by Editor")
    expect(row).to_contain_text(reason)
    assert_clean(page)
    fits(page)
    row.get_by_role("link").click()
    page.wait_for_url(re.compile(rf"/entities/{record.hrid}/.*#reviewers$"))
    card = reviewers(page)
    expect(card.get_by_role("note")).to_contain_text(
        f"Independently reviewed: Runner can’t review it any more. {reason}"
    )
    expect(card.get_by_text("Needs someone else", exact=True)).to_be_visible()
    holds_still(page, "Reviewers")
    assert_clean(page)
    big_enough(page, "Name someone else: Independently reviewed")
    card.get_by_role("button", name="Name someone else: Independently reviewed").click()
    dialog = page.get_by_role("dialog", name=re.compile("^Name someone else"))
    expect(dialog.get_by_label("Due date")).to_have_value("2099-01-15")
    choose(dialog, "Reviewer", "Viewer")
    dialog.get_by_role("textbox", name="Reason").fill("Runner moved to the chemistry team")
    assert_clean(page)
    dialog.get_by_role("button", name="Save").click()
    dialog.wait_for(state="detached")

    expect(card.get_by_role("note")).to_have_count(0)
    expect(card.get_by_role("list", name="Review stages")).to_contain_text(
        "Independently reviewed: Viewer"
    )
    card.get_by_role("button", name="History: Independently reviewed").click()
    expect(card.get_by_role("list", name="History of Independently reviewed")).to_contain_text(
        "Runner can’t review it any more."
    )
    page.goto("/work/substitutes/")
    page.get_by_role("heading", name="Every review has a reviewer").wait_for()
    assert_clean(page)


def test_a_return_for_correction_asks_for_its_reason_where_it_goes(
    open_as: Any, world: World, fake_idp: Any
) -> None:
    record = lab(world, fake_idp)
    name(world, record, "reviewed", "runner")
    name(world, record, "released", "admin")
    signed(world, "editor", str(record.pk), "submitted", field="review")
    signed(world, "runner", str(record.pk), "reviewed", field="review")

    # QA returns it for correction, from the keyboard, and presses on without a reason.
    page = opened(open_as, "admin", f"/entities/{record.hrid}/")
    holds_still(page, "Signatures")
    page.get_by_role("region", name="Signatures").get_by_role(
        "button", name="Sign: Returned for correction"
    ).press("Enter")
    dialog = page.get_by_role("dialog", name=f"Sign {record.hrid}: Returned for correction")
    # It can be signed once Iki says whether it's their first signature.
    go = dialog.get_by_role("button", name="Sign in again to sign")
    expect(go).to_be_enabled()
    go.press("Enter")
    # The dialog says so, and focus is at the reason, which says what it needs.
    expect(dialog.get_by_role("alert").first).to_have_text("Check the highlighted fields.")
    reason = dialog.get_by_role("textbox", name="Reason")
    expect(reason).to_be_focused()
    expect(reason).to_have_accessible_description(
        re.compile("^Say why: it’s signed with your signature.")
    )
    assert_clean(page)
    page.keyboard.type("The raw purity trace is missing its blank injection")
    expect(dialog.get_by_role("textbox", name="Reason")).to_have_value(
        "The raw purity trace is missing its blank injection"
    )
    assert_clean(page)


def test_a_return_for_correction_keeps_who_was_named(
    open_as: Any, world: World, fake_idp: Any
) -> None:
    record = lab(world, fake_idp)
    kept = name(world, record, "reviewed", "runner")
    name(world, record, "released", "admin")
    signed(world, "editor", str(record.pk), "submitted", field="review")
    signed(world, "runner", str(record.pk), "reviewed", field="review")
    signed(
        world, "admin", str(record.pk), "recorded", field="review", reason="Check the raw result"
    )

    page = opened(open_as, "editor", f"/entities/{record.hrid}/")
    card = reviewers(page)
    stages = card.get_by_role("list", name="Review stages")
    expect(stages).to_contain_text("Independently reviewed: Runner")
    card.get_by_role("button", name="History: QA released").click()
    expect(card.get_by_role("list", name="History of QA released")).to_contain_text(
        "Admin returned it for correction. Reason: Check the raw result"
    )
    holds_still(page, "Signatures")
    page.get_by_role("region", name="Signatures").get_by_role(
        "button", name="Sign: Authorship"
    ).click()
    dialog = page.get_by_role("dialog", name=f"Sign {record.hrid}: Authorship")
    route = dialog.get_by_role("region", name="Who reviews it")
    reviewed = route.get_by_role("group", name="Independently reviewed")
    expect(reviewed.get_by_role("combobox", name=re.compile("^Reviewer for"))).to_have_value(
        "Runner"
    )
    expect(reviewed.get_by_label("Due date for Independently reviewed")).to_have_value("2099-01-15")
    expect(
        route.get_by_role("group", name="QA released").get_by_role(
            "combobox", name=re.compile("^Reviewer for")
        )
    ).to_have_value("Admin")
    assert_clean(page)
    big_enough(page, "Sign in again to sign")
    fits(page)
    sign_in_again(page, dialog, fake_idp, "editor", first=False)
    page.get_by_text(f"You signed {record.hrid}. Its Review is Submitted now.").wait_for()
    again = Assignment.objects.get(entity=record, stage="reviewed")
    assert again.pk == kept.pk and again.active and again.due_at == DUE
    assert again.version == kept.version
