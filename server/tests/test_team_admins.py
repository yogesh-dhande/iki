"""Team roster delegation and its project and assignment impact."""

import pytest
from api_client import problem
from django.utils import timezone
from org_world import World
from test_api import api_as, world
from test_assignments import made, pk
from test_lab_roles import give
from test_review_assignments import assign, assignment
from test_review_pins import chosen
from test_review_pins import made as review_record
from test_states import ANALYST, REVIEWER, roles, set_

from iki_server.audit.models import AuditEvent
from iki_server.notifications.models import Notification
from iki_server.org import services
from iki_server.org.models import Project, ProjectMembership, ProjectRole, TeamMembership
from iki_server.scim import services as scim
from iki_server.scim.models import ScimGroup

pytestmark = pytest.mark.django_db

__all__ = ["world"]


def test_roster_delegation_is_team_scoped(world: World) -> None:
    org = api_as(world, "org_admin")
    maintainer = api_as(world, "team_member")
    team = f"/teams/{world.team.pk}"
    subject = f"{team}/members/{pk(world, 'outsider')}"
    own = f"{team}/members/{pk(world, 'team_member')}"
    assert org.put(f"{own}/role", {"role": "admin"}).json()["role"] == "admin"
    assert maintainer.get(team).json()["can"] == {
        "manage": False,
        "manage_roster": True,
        "manage_admins": False,
        "create_projects": True,
    }
    assert maintainer.get(f"{team}/members").json()["items"][0]["role"] == "admin"
    assert "yourself" in problem(maintainer.put(own), 409, "refused")["detail"]
    problem(maintainer.patch(team, {"description": "Changed"}), 403, "forbidden")
    problem(maintainer.put(f"{own}/role", {"role": "member"}), 403, "forbidden")

    TeamMembership.objects.create(team=world.other_team, user=world.users["team_member"])
    other = f"/teams/{world.other_team.pk}/members/{pk(world, 'outsider')}"
    problem(maintainer.put(other), 403, "forbidden")
    ProjectMembership.objects.create(
        project=world.project, team=world.team, role=ProjectRole.EDITOR
    )
    projects = f"/projects/{world.project.pk}/members"
    problem(
        maintainer.put(f"{projects}/teams/{world.other_team.pk}", {"role": "admin"}),
        403,
        "forbidden",
    )
    problem(
        maintainer.put(f"{projects}/users/{pk(world, 'outsider')}", {"role": "admin"}),
        403,
        "forbidden",
    )

    assert maintainer.put(subject).json()["role"] == "member"
    assert maintainer.put(subject).status_code == 200
    assert maintainer.delete(subject).status_code == 204
    problem(maintainer.delete(subject), 404, "not_found")
    assert org.put(f"{own}/role", {"role": "member"}).json()["role"] == "member"
    problem(maintainer.put(subject), 403, "forbidden")

    for principal, actor, actions, kinds in (
        (
            "outsider",
            "team_member",
            ["team.member_added", "team.member_removed"],
            ["team.added", "team.removed"],
        ),
        (
            "team_member",
            "org_admin",
            ["team.admin_granted", "team.admin_revoked"],
            ["team.admin_granted", "team.admin_revoked"],
        ),
    ):
        assert (
            list(
                AuditEvent.objects.filter(
                    team=world.team, target_id=pk(world, principal), actor=world.users[actor]
                )
                .order_by("id")
                .values_list("action", flat=True)
            )
            == actions
        )
        assert (
            list(
                Notification.objects.filter(
                    recipient=world.users[principal], actor=world.users[actor]
                )
                .order_by("id")
                .values_list("kind", flat=True)
            )
            == kinds
        )


def test_identity_provider_controls_roster_and_admins(world: World) -> None:
    org = api_as(world, "org_admin")
    team = f"/teams/{world.team.pk}"
    member = f"{team}/members/{pk(world, 'team_member')}"
    ScimGroup.objects.create(display_name="Lab directory", team=world.team)
    detail = org.get(team).json()
    assert detail["linked_groups"] == ["Lab directory"]
    # Not on its roster, an Org Admin manages the team but can't start a project in it.
    assert detail["can"] == {
        "manage": True,
        "manage_roster": False,
        "manage_admins": False,
        "create_projects": False,
    }
    for response in (
        org.put(f"{team}/members/{pk(world, 'outsider')}"),
        org.delete(member),
        org.put(f"{member}/role", {"role": "admin"}),
        org.post(f"{member}/preview", {"operation": "remove"}),
    ):
        assert "Lab directory" in problem(response, 409, "refused")["detail"]


def test_existing_admins_must_be_demoted_before_idp_linking(world: World) -> None:
    org = api_as(world, "org_admin")
    member = f"/teams/{world.team.pk}/members/{pk(world, 'team_member')}"
    group = ScimGroup.objects.create(display_name="Lab directory")
    assert org.put(f"{member}/role", {"role": "admin"}).status_code == 200
    with pytest.raises(services.Refused, match="Remove the Team Admin roles"):
        scim.link_group(group, world.team, by=world.users["org_admin"])
    group.refresh_from_db()
    assert group.team is None
    assert org.put(f"{member}/role", {"role": "member"}).status_code == 200
    scim.link_group(group, world.team, by=world.users["org_admin"])
    group.refresh_from_db()
    assert group.team == world.team


def test_only_org_admins_can_remove_a_team_admin(world: World) -> None:
    org = api_as(world, "org_admin")
    maintainer = api_as(world, "team_member")
    base = f"/teams/{world.team.pk}/members"
    person = f"{base}/{pk(world, 'outsider')}"
    problem(org.put(f"{person}/role", {"role": "admin"}), 404, "not_found")
    assert org.put(person).status_code == 200
    assert org.put(f"{person}/role", {"role": "admin"}).status_code == 200
    assert org.put(f"{base}/{pk(world, 'team_member')}/role", {"role": "admin"}).status_code == 200
    assert "Only an Org Admin" in problem(maintainer.delete(person), 409, "refused")["detail"]
    assert org.delete(person).status_code == 204
    assert AuditEvent.objects.filter(
        action="team.admin_revoked", team=world.team, target_id=pk(world, "outsider")
    ).exists()


def test_preview_reports_effective_access_and_named_open_work(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = api_as(world, "org_admin")
    maintainer = api_as(world, "team_member")
    team = f"/teams/{world.team.pk}"
    person = f"{team}/members/{pk(world, 'viewer')}"
    assert (
        org.put(f"{team}/members/{pk(world, 'team_member')}/role", {"role": "admin"}).status_code
        == 200
    )
    assert maintainer.put(person).status_code == 200
    grant = ProjectMembership.objects.create(
        project=world.project, team=world.team, role=ProjectRole.RUNNER
    )
    assert give(world, grant, REVIEWER, ANALYST).status_code == 200
    roles(world, viewer=(ANALYST,), editor=(ANALYST,))
    TeamMembership.objects.create(team=world.other_team, user=world.users["viewer"])
    cross_team = Project.objects.create(team=world.other_team, name="Shared project")
    ProjectMembership.objects.create(project=cross_team, team=world.team, role=ProjectRole.VIEWER)
    opened = made(world, {"reviewer": pk(world, "viewer"), "helpers": [pk(world, "viewer")]})
    set_(world, "editor", opened["id"], "status", "in_testing")
    set_(world, "editor", opened["id"], "status", "in_review")
    made(world, {"reviewer": pk(world, "viewer")}, label="Pending")

    preview = maintainer.post(f"{person}/preview", {"operation": "remove"})
    assert preview.status_code == 200, preview.content
    result = preview.json()
    assert result["changes_membership"]
    changes = {p["project"]["id"]: p for p in result["projects"]}
    assert changes[str(world.project.pk)] == {
        "project": {
            "id": str(world.project.pk),
            "name": world.project.name,
            "slug": world.project.slug,
        },
        "role_before": "runner",
        "role_after": "editor",
        "lab_roles_gained": [],
        "lab_roles_lost": [REVIEWER],
    }
    assert changes[str(cross_team.pk)]["role_after"] is None
    assert set(changes) == {str(world.project.pk), str(cross_team.pk)}
    assert [(a["id"], a["field"], a["eligible_after"]) for a in result["assignments"]] == [
        (opened["id"], "reviewer", False),
    ]
    assert result["next_assignment_cursor"] is None
    assert org.post(f"{person}/preview", {"operation": "remove"}).json()["assignments"] == []
    assert TeamMembership.objects.filter(team=world.team, user=world.users["viewer"]).exists()

    assert maintainer.delete(person).status_code == 204
    gained = maintainer.post(f"{person}/preview", {"operation": "add"}).json()
    assert gained["projects"][0] == {
        **changes[str(world.project.pk)],
        "role_before": "editor",
        "role_after": "runner",
        "lab_roles_gained": [REVIEWER],
        "lab_roles_lost": [],
    }
    assert [(a["id"], a["field"], a["eligible_after"]) for a in gained["assignments"]] == [
        (opened["id"], "reviewer", True),
    ]

    assert maintainer.put(person).status_code == 200
    second = made(world, {"reviewer": pk(world, "viewer")}, label="Second review")
    set_(world, "editor", second["id"], "status", "in_testing")
    set_(world, "editor", second["id"], "status", "in_review")
    monkeypatch.setattr("iki_server.org.roster.ASSIGNMENT_LIMIT", 1)
    proposed = {"operation": "remove"}
    first_page = maintainer.post(f"{person}/preview", proposed).json()
    cursor = first_page["next_assignment_cursor"]
    assert cursor and [a["id"] for a in first_page["assignments"]] == [opened["id"]]
    second_page = maintainer.post(
        f"{person}/preview", {**proposed, "assignment_cursor": cursor}
    ).json()
    assert [a["id"] for a in second_page["assignments"]] == [second["id"]]
    assert second_page["next_assignment_cursor"] is None
    problem(
        maintainer.post(f"{person}/preview", {"operation": "add", "assignment_cursor": cursor}),
        422,
        "validation_failed",
    )


@pytest.mark.parametrize("path", ["manual", "link", "scim"])
def test_roster_changes_flag_reviews_that_lose_the_pinned_role(
    world: World, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    team = f"/teams/{world.team.pk}"
    reviewer = world.users["viewer"]
    subject = f"{team}/members/{reviewer.pk}"
    org = api_as(world, "org_admin")
    maintainer = api_as(world, "team_member")
    grant = ProjectMembership.objects.create(
        project=world.project, team=world.team, role=ProjectRole.VIEWER
    )
    assert give(world, grant, REVIEWER).status_code == 200
    group = None
    if path == "scim":
        reviewer.provisioned_at = timezone.now()
        reviewer.save(update_fields=["provisioned_at"])
        group = scim.create_group("Reviewers", "", [reviewer.pk])
        scim.link_group(group, world.team, by=world.users["org_admin"])
    else:
        assert org.put(subject).status_code == 200

    chosen(world, "research")
    first = review_record(world)["id"]
    row = assign(world, first, "signed_off", "viewer")
    if path == "manual":
        role_path = f"{team}/members/{pk(world, 'team_member')}/role"
        assert org.put(role_path, {"role": "admin"}).status_code == 200
        assert org.put(f"{subject}/role", {"role": "admin"}).status_code == 200
        assert org.put(f"{subject}/role", {"role": "member"}).status_code == 200
        assert assignment(world, first, "signed_off") == row

        proposal = {"operation": "remove"}
        roles(world, viewer=(REVIEWER,))
        assert maintainer.post(f"{subject}/preview", proposal).json()["assignments"] == []
        roles(world, viewer=())
        second = review_record(world)["id"]
        second_row = assign(world, second, "signed_off", "viewer")
        roles(world, editor=(ANALYST,))
        sample = made(world, {"reviewer": str(reviewer.pk)})
        set_(world, "editor", sample["id"], "status", "in_testing")
        set_(world, "editor", sample["id"], "status", "in_review")
        monkeypatch.setattr("iki_server.org.roster.ASSIGNMENT_LIMIT", 1)
        preview = maintainer.post(f"{subject}/preview", proposal)
        assert preview.status_code == 200, preview.content
        data = preview.json()
        assert [(a["id"], a["stage"]) for a in data["assignments"]] == [(sample["id"], None)]
        assert data["next_assignment_cursor"]
        data = maintainer.post(
            f"{subject}/preview", {**proposal, "assignment_cursor": data["next_assignment_cursor"]}
        ).json()
        assert [
            (a["id"], a["stage"], a["review_assignment_id"], a["eligible_after"])
            for a in data["assignments"]
        ] == [(first, "signed_off", row["id"], False)]
        cursor = data["next_assignment_cursor"]
        assert cursor
        rest = maintainer.post(
            f"{subject}/preview", {**proposal, "assignment_cursor": cursor}
        ).json()
        assert [a["review_assignment_id"] for a in rest["assignments"]] == [second_row["id"]]
        assert rest["next_assignment_cursor"] is None
        assert org.post(f"{subject}/preview", proposal).json()["assignments"] == []
        assert assignment(world, first, "signed_off") == row
        assert maintainer.delete(subject).status_code == 204
        assert maintainer.put(subject).status_code == 200
    elif path == "link":
        group = scim.create_group("Empty roster", "", [])
        scim.link_group(group, world.team, by=world.users["org_admin"])
    else:
        assert group is not None
        scim.replace_group(group, group.display_name, None, [])
        scim.replace_group(group, group.display_name, None, [reviewer.pk])

    flagged = assignment(world, first, "signed_off")
    assert flagged["status"] == "needs_reassignment"
    assert flagged["version"] == row["version"] + 1
    assert AuditEvent.objects.filter(
        action="review.assignment_invalidated", data__assignment=row["id"]
    ).exists()
    assert Notification.objects.filter(
        entity_id=first, recipient=world.users["editor"], kind="review.reassignment_needed"
    ).exists()


def test_teams_say_who_keeps_their_rosters(world: World) -> None:
    """The list says how many are in each team, its Team Admins and the reader's own role,
    so an Org Admin sees who keeps each roster at a glance; a team's page finds it by its
    address; and its members say who added them."""
    org = api_as(world, "org_admin")
    member = api_as(world, "team_member")
    team = f"/teams/{world.team.pk}"
    assert org.put(f"{team}/members/{pk(world, 'outsider')}").status_code == 200
    role = org.put(f"{team}/members/{pk(world, 'team_member')}/role", {"role": "admin"})
    assert role.status_code == 200
    listed = {t["slug"]: t for t in org.get("/teams").json()["items"]}
    structural = listed[world.team.slug]
    assert structural["member_count"] == world.team.memberships.count()
    assert structural["admins"] == [
        {"id": pk(world, "team_member"), "name": world.users["team_member"].get_full_name()}
    ]
    assert structural["my_role"] is None
    assert listed[world.other_team.slug]["admins"] == []
    mine = member.get("/teams", slug=world.team.slug).json()["items"]
    assert [(t["id"], t["my_role"]) for t in mine] == [(str(world.team.pk), "admin")]
    assert member.get("/teams", slug="no-such-team").json()["items"] == []
    detail = member.get(team).json()
    assert detail["admins"] == structural["admins"] and detail["my_role"] == "admin"
    added = {m["user"]["id"]: m["added_by"] for m in org.get(f"{team}/members").json()["items"]}
    assert added[pk(world, "outsider")] == {
        "id": pk(world, "org_admin"),
        "name": world.users["org_admin"].get_full_name(),
    }


@pytest.mark.parametrize("operation", ["add", "remove"])
def test_a_roster_change_is_made_only_as_it_was_previewed(world: World, operation: str) -> None:
    """With the preview's plan, a change is made only if it still does what the preview
    showed (ADR 0365): a project granted to the team since refuses it, and nothing changes;
    previewed again, it goes through."""
    maintainer = api_as(world, "team_member")
    org = api_as(world, "org_admin")
    team = f"/teams/{world.team.pk}"
    role = org.put(f"{team}/members/{pk(world, 'team_member')}/role", {"role": "admin"})
    assert role.status_code == 200
    person = f"{team}/members/{pk(world, 'outsider')}"
    if operation == "remove":
        assert maintainer.put(person).status_code == 200
    ProjectMembership.objects.create(
        project=world.project, team=world.team, role=ProjectRole.VIEWER
    )
    shown = maintainer.post(f"{person}/preview", {"operation": operation}).json()
    assert len(shown["plan"]) == 64
    assert maintainer.post(f"{person}/preview", {"operation": operation}).json() == shown
    later = Project.objects.create(team=world.team, name="Thermal shift screens")
    ProjectMembership.objects.create(project=later, team=world.team, role=ProjectRole.EDITOR)

    change = maintainer.put if operation == "add" else maintainer.delete
    refused = problem(change(person, plan=shown["plan"]), 409, "roster_plan_changed")
    assert "Preview it again" in refused["detail"]
    in_team = TeamMembership.objects.filter(team=world.team, user=world.users["outsider"]).exists()
    assert in_team == (operation == "remove")
    again = maintainer.post(f"{person}/preview", {"operation": operation}).json()
    assert again["plan"] != shown["plan"]
    assert {p["project"]["name"] for p in again["projects"]} == {
        world.project.name,
        later.name,
    }
    assert change(person, plan=again["plan"]).status_code in (200, 204)
    in_team = TeamMembership.objects.filter(team=world.team, user=world.users["outsider"]).exists()
    assert in_team == (operation == "add")
    problem(change(person, plan="not-a-plan"), 422, "validation_failed")
