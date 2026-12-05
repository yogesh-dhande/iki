# ruff: noqa: F811 - test_browser's fixtures, imported by name, are parameters here.
"""Team Admins keep their team's roster (row 62ai, ADR 0341, ADR 0364) in real browsers. An
Org Admin appoints a Team Admin; the Team Admin adds a member and removes them, seeing first
the project roles and lab roles it gives or takes away and the reviews that would need
someone else; they can't appoint anyone or add themselves; a team whose members come from
an identity provider group is read-only; and linking a group first makes its Team Admins
members. Each page passes axe, keeps its targets 24 pixels at least, fits a phone's width,
and holds still once it's shown."""

import re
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
from test_browser_review_assignments import lab, name
from test_states import REVIEWER

from iki_server.audit.models import AuditEvent
from iki_server.org import permissions
from iki_server.org import services as org
from iki_server.org.models import (
    LabRoleGrant,
    ProjectMembership,
    ProjectRole,
    TeamMembership,
    TeamRole,
)
from iki_server.reviews.models import Assignment
from iki_server.scim.models import ScimGroup, ScimGroupMember

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.built_web_app]

TEAM_PAGE = "/teams/structural-biology/"


def roster(page: Page) -> Locator:
    return page.get_by_role("list", name="Members")


def row(page: Page, who: str) -> Locator:
    return roster(page).get_by_role("listitem").filter(has_text=who)


def keeper(world: World) -> None:
    """Team Member keeps Structural Biology's roster: the Org Admin appointed them."""
    org.set_team_role(
        world.team, world.users["team_member"], TeamRole.ADMIN, by=world.users["org_admin"]
    )


def granted(world: World) -> None:
    """Structural Biology's members are Runners in Kinase Atlas, and review its purity checks:
    a lab whose reviewers are whoever is on the team."""
    grant = ProjectMembership.objects.create(
        project=world.project, team=world.team, role=ProjectRole.RUNNER
    )
    LabRoleGrant.objects.create(
        membership=grant, role=REVIEWER, granted_by=world.users["org_admin"]
    )


def test_an_org_admin_appoints_a_team_admin(open_as: Any, world: World) -> None:
    page: Page = open_as("org_admin", "/teams/")
    teams = page.get_by_role("list", name="Teams")
    structural = teams.get_by_role("listitem").filter(has_text="Structural Biology")
    expect(structural).to_contain_text("1 member · No Team Admin")
    assert_clean(page)
    fits(page)
    structural.get_by_role("link", name="Structural Biology").click()
    page.wait_for_url(f"**{TEAM_PAGE}")
    holds_still(page, "Members")
    expect(
        page.get_by_text("Team Admins add and remove Structural Biology’s members.")
    ).to_be_visible()
    member = row(page, "Team Member")
    expect(member).to_contain_text("Added on")
    # The audit log is the Auditors' (ADR 0024): an Org Admin isn't offered its links.
    expect(page.get_by_role("link", name=re.compile("audit log"))).to_have_count(0)
    big_enough(page, "Change role of Team Member", "Remove Team Member from Structural Biology")
    assert_clean(page)

    member.get_by_role("button", name="Change role of Team Member").click()
    dialog = page.get_by_role("alertdialog", name="Change Team Member’s role in Structural Biology")
    dialog.get_by_role("radio", name=re.compile("^Team Admin")).check()
    expect(dialog).to_contain_text("Team Member is told, and the change is recorded")
    assert_clean(page)
    big_enough(page, "Change role", "Cancel")
    dialog.get_by_role("button", name="Change role").click()
    page.get_by_text("Team Member is a Team Admin of Structural Biology now.").wait_for()
    expect(member.get_by_text("Team Admin", exact=True)).to_be_visible()
    appointed = TeamMembership.objects.get(team=world.team, user=world.users["team_member"])
    assert appointed.role == TeamRole.ADMIN
    assert AuditEvent.objects.filter(
        action="team.admin_granted", team=world.team, actor=world.users["org_admin"]
    ).exists()

    page.get_by_role("navigation", name="Breadcrumb").get_by_role("link", name="Teams").click()
    expect(structural).to_contain_text("Team Admin: Team Member")
    assert_clean(page)


def test_a_team_admin_adds_and_removes_a_member_seeing_what_changes(
    open_as: Any, world: World
) -> None:
    record = lab(world)
    keeper(world)
    granted(world)
    page: Page = open_as("team_member", TEAM_PAGE)
    holds_still(page, "Add a member")
    expect(page.get_by_text("You’re a Team Admin: you add and remove")).to_be_visible()
    card = page.get_by_role("region", name="Add a member")
    card.get_by_role("textbox", name="Email address").fill("outsider@example.com")
    card.get_by_role("button", name="Add member").click()
    dialog = page.get_by_role("alertdialog", name="Add Outsider to Structural Biology?")
    projects = dialog.get_by_role("list", name="In each project")
    expect(projects).to_contain_text("Kinase Atlas")
    expect(projects).to_contain_text("Role: No access → Runner")
    expect(projects).to_contain_text("Lab roles: Gains Reviewer")
    assert_clean(page)
    big_enough(page, "Add to team", "Cancel")
    fits(page)
    assert not TeamMembership.objects.filter(team=world.team, user=world.users["outsider"]).exists()
    dialog.get_by_role("button", name="Add to team").click()
    page.get_by_text("Added Outsider to Structural Biology.").wait_for()
    expect(row(page, "Outsider")).to_contain_text("Added by Team Member on")
    permissions.forget(world.users["outsider"])

    # Outsider reviews a purity check now; removing them would leave it without a reviewer.
    name(world, record, "reviewed", "outsider")
    page.reload()
    holds_still(page, "Add a member")
    row(page, "Outsider").get_by_role(
        "button", name="Remove Outsider from Structural Biology"
    ).click()
    dialog = page.get_by_role("alertdialog", name="Remove Outsider from Structural Biology?")
    projects = dialog.get_by_role("list", name="In each project")
    expect(projects).to_contain_text("Role: Runner → No access")
    expect(projects).to_contain_text("Lab roles: Loses Reviewer")
    work = dialog.get_by_role("list", name="Work that would need someone else")
    review = work.get_by_role("link", name=record.hrid)
    expect(review).to_have_attribute("href", f"/entities/{record.hrid}/#reviewers")
    expect(work).to_contain_text("Needs someone else: they’d no longer be Reviewer.")
    assert_clean(page)
    big_enough(page, "Remove from team", "Cancel")
    fits(page)
    dialog.get_by_role("button", name="Remove from team").click()
    page.get_by_text("Removed Outsider from Structural Biology.").wait_for()
    expect(row(page, "Outsider")).to_have_count(0)
    flagged = Assignment.objects.get(entity=record, stage="reviewed")
    assert flagged.invalid_reason, "the review needs someone else now"
    assert list(
        AuditEvent.objects.filter(team=world.team, actor=world.users["team_member"])
        .order_by("occurred_at", "id")
        .values_list("action", flat=True)
    ) == ["team.member_added", "team.member_removed"]
    assert_clean(page)


def test_a_team_admin_cant_appoint_anyone_or_add_themselves(open_as: Any, world: World) -> None:
    keeper(world)
    org.add_team_member(world.team, world.users["viewer"], by=world.users["org_admin"])
    org.set_team_role(
        world.team, world.users["viewer"], TeamRole.ADMIN, by=world.users["org_admin"]
    )
    org.add_team_member(world.team, world.users["editor"], by=world.users["org_admin"])
    page: Page = open_as("team_member", TEAM_PAGE)
    holds_still(page, "Add a member")
    expect(
        page.get_by_text("Only an Org Admin appoints or removes Team Admins, you included.")
    ).to_be_visible()
    # Nobody's role can be changed here, and no Team Admin removed, themselves included.
    expect(roster(page).get_by_role("button", name=re.compile("^Change role"))).to_have_count(0)
    for admin in ("Team Member", "Viewer"):
        expect(row(page, admin).get_by_text("Team Admin", exact=True)).to_be_visible()
        expect(row(page, admin).get_by_role("button")).to_have_count(0)
    expect(
        row(page, "Editor").get_by_role("button", name=re.compile("^Remove Editor"))
    ).to_be_visible()
    assert_clean(page)

    card = page.get_by_role("region", name="Add a member")
    card.get_by_role("textbox", name="Email address").fill("team_member@example.com")
    card.get_by_role("button", name="Add member").click()
    card.get_by_text("You’re already in Structural Biology.").first.wait_for()
    expect(page.get_by_role("alertdialog")).to_have_count(0)
    assert_clean(page)
    fits(page)


def test_a_linked_team_is_read_only(open_as: Any, world: World) -> None:
    linked = ScimGroup.objects.create(display_name="SG-Structural-Biology", team=world.team)
    ScimGroupMember.objects.create(group=linked, user=world.users["team_member"])
    for who in ("org_admin", "team_member"):
        page: Page = open_as(who, TEAM_PAGE)
        holds_still(page, "Members")
        note = page.get_by_role("main").get_by_role("note")
        expect(note).to_contain_text(
            "Members come from the identity provider group SG-Structural-Biology. Change who is "
            "in it at your identity provider"
        )
        unlink = note.get_by_role("link", name="Sign-in and provisioning")
        expect(unlink).to_have_count(1 if who == "org_admin" else 0)
        expect(page.get_by_role("heading", name="Add a member")).to_have_count(0)
        expect(roster(page).get_by_role("button")).to_have_count(0)
        assert_clean(page)
        fits(page)


def test_linking_a_group_first_makes_its_team_admins_members(open_as: Any, world: World) -> None:
    keeper(world)
    group = ScimGroup.objects.create(display_name="SG-Structural-Biology")
    ScimGroupMember.objects.create(group=group, user=world.users["team_member"])
    page: Page = open_as("org_admin", f"/admin/sign-in/groups/{group.pk}/?team={world.team.pk}")
    admins = page.get_by_role("region", name="Team Admins (1)")
    expect(admins).to_contain_text("Its Team Admin becomes an ordinary member first")
    expect(admins).to_contain_text("team_member@example.com")
    link = page.get_by_role("button", name="Remove the Team Admin role and link group")
    box = link.bounding_box()
    assert box is not None and box["width"] >= 24 and box["height"] >= 24, box
    assert_clean(page)
    fits(page)
    link.click()
    page.wait_for_url("**/admin/sign-in/")
    page.get_by_text(
        "Linked SG-Structural-Biology to Structural Biology. It now decides who is on it. "
        "Team Member is an ordinary member now."
    ).wait_for()
    assert_clean(page)
    page.get_by_role("list", name="Groups").get_by_role("link", name="Structural Biology").click()
    page.wait_for_url(f"**{TEAM_PAGE}")
    holds_still(page, "Members")
    expect(page.get_by_role("main").get_by_role("note")).to_contain_text(
        "the team has no Team Admins while it’s linked"
    )
    expect(row(page, "Team Member").get_by_text("Team Admin", exact=True)).to_have_count(0)
    assert (
        TeamMembership.objects.get(team=world.team, user=world.users["team_member"]).role
        == TeamRole.MEMBER
    )
    assert AuditEvent.objects.filter(action="team.admin_revoked", team=world.team).exists()
    assert_clean(page)
