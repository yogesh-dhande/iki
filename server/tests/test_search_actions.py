"""Actions in search everything (ADR 0374): each installed action is listed once, if this
deployment can run it and its caller may launch it in at least one active project, with
every such project and no other. One a person can't run, or a project they can't run it
in, never appears."""

from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from django.db import connection
from django.test.utils import CaptureQueriesContext
from org_world import World, build_world
from test_oauth import bearer, signed_in_token
from test_runs import bind_vm

from iki_server.api import everything
from iki_server.entities import registry
from iki_server.org import permissions
from iki_server.org.models import Project, ProjectMembership, ProjectRole, Team
from iki_server.runs import catalog

pytestmark = pytest.mark.django_db

ALIGN = "acme/protein.align_pair"
ALPHAFOLD = "acme/prediction.predict_structure"


@pytest.fixture
def world() -> World:
    catalog.compute.cache_clear()
    return build_world()


def member(world: World, who: str, name: str, role: ProjectRole = ProjectRole.EDITOR) -> Project:
    """A project of the world's team where `who` has `role`."""
    project = Project.objects.create(team=world.team, name=name)
    ProjectMembership.objects.create(project=project, user=world.users[who], role=role)
    permissions.forget(world.users[who])
    return project


def actions(api: Api, q: str) -> dict[str, Any]:
    answer = api.get("/search", q=q, kind="actions")
    assert answer.status_code == 200, answer.content
    [group] = answer.json()["groups"]
    assert group["kind"] == "actions"
    assert group["label"] == "Actions"
    assert group["href"] is None
    found: dict[str, Any] = group
    return found


def named(group: dict[str, Any]) -> list[str]:
    return [r["id"] for r in group["results"]]


def test_an_action_runnable_in_one_project_opens_its_run_form_there(world: World) -> None:
    group = actions(Api(world.browser("editor")), "align")
    assert group["total"] == 1
    [align] = group["results"]
    assert align == {
        **align,
        "kind": "action",
        "id": ALIGN,
        "title": "Align two proteins",
        "detail": "Acme/protein",
        "hrid": None,
        "type": None,
        "projects": [
            {"id": str(world.project.pk), "name": "Kinase Atlas", "slug": world.project.slug}
        ],
        "href": f"/projects/{world.project.slug}/runs/new/?action=acme%2Fprotein.align_pair",
    }


def test_an_action_runnable_in_two_projects_is_listed_once_with_both(world: World) -> None:
    enzymes = member(world, "editor", "Enzymes")
    group = actions(Api(world.browser("editor")), "align two")
    assert named(group) == [ALIGN]
    [align] = group["results"]
    # By name, and no run form until a project is chosen.
    assert [p["name"] for p in align["projects"]] == ["Enzymes", "Kinase Atlas"]
    assert align["projects"][0]["slug"] == enzymes.slug
    assert align["href"] == ""


def test_no_project_to_run_it_in_lists_nothing(world: World) -> None:
    """A Viewer runs nothing, an archived project runs nothing new, and an Org Admin runs
    only where they're a member: none of them are offered an action, nor its projects."""
    viewer = actions(Api(world.browser("viewer")), "align")
    assert (viewer["total"], viewer["results"]) == (0, [])
    only_archived = world.users["team_member"]
    ProjectMembership.objects.create(
        project=world.archived, user=only_archived, role=ProjectRole.ADMIN
    )
    assert named(actions(Api(world.browser("team_member")), "align")) == []
    assert named(actions(Api(world.browser("org_admin")), "align")) == []
    # The editor's archived project isn't offered beside the active one.
    [align] = actions(Api(world.browser("editor")), "align")["results"]
    assert "Old Screens" not in [p["name"] for p in align["projects"]]


def test_a_removed_member_no_longer_finds_it(world: World) -> None:
    api = Api(world.browser("editor"))
    assert named(actions(api, "align")) == [ALIGN]
    ProjectMembership.objects.filter(project=world.project, user=world.users["editor"]).delete()
    permissions.forget(world.users["editor"])
    assert named(actions(api, "align")) == []


def test_a_team_grant_counts_as_its_members_own(world: World) -> None:
    """The world's Chemistry team is an Editor of Kinase Atlas: its members run there."""
    [align] = actions(Api(world.browser("via_team")), "align")["results"]
    assert [p["name"] for p in align["projects"]] == ["Kinase Atlas"]


def test_a_tier_is_offered_only_where_its_role_is_held(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """AlphaFold runs on a VM, which takes Runner: a Runner finds it, an Editor doesn't, and
    an Editor who is a Runner elsewhere is offered only that project."""
    bind_vm(monkeypatch, tmp_path)
    assert named(actions(Api(world.browser("runner")), "predict structure")) == [ALPHAFOLD]
    editor = Api(world.browser("editor"))
    assert named(actions(editor, "predict structure")) == []
    screens = member(world, "editor", "Fragment Screens", ProjectRole.RUNNER)
    [alphafold] = actions(editor, "predict structure")["results"]
    assert [p["name"] for p in alphafold["projects"]] == ["Fragment Screens"]
    assert alphafold["href"].startswith(f"/projects/{screens.slug}/runs/new/")
    # The aligner, a backend action, runs in both.
    [align] = actions(editor, "align")["results"]
    assert [p["name"] for p in align["projects"]] == ["Fragment Screens", "Kinase Atlas"]


def test_an_action_this_deployment_cant_run_isnt_offered(
    world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Until a VM is bound for AlphaFold, not even a Runner is offered it."""
    runner = Api(world.browser("runner"))
    assert named(actions(runner, "predict structure")) == []
    bind_vm(monkeypatch, tmp_path)
    assert named(actions(runner, "predict structure")) == [ALPHAFOLD]


def test_an_uninstalled_or_detached_plugins_actions_arent_offered(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = Api(world.browser("editor"))
    installed = registry.plugins()
    monkeypatch.setattr(
        registry,
        "plugins",
        lambda: {name: p for name, p in installed.items() if name != "acme/protein"},
    )
    assert named(actions(api, "align")) == []
    monkeypatch.setattr(registry, "plugins", lambda: installed)
    assert named(actions(api, "align")) == [ALIGN]
    monkeypatch.setattr(registry, "detached", lambda: frozenset({"acme/protein"}))
    assert named(actions(api, "align")) == []


def test_every_word_matches_its_label_name_or_plugin_and_label_starts_come_first(
    world: World,
) -> None:
    api = Api(world.browser("editor"))
    assert named(actions(api, "two proteins")) == [ALIGN]
    assert named(actions(api, "align_pair")) == [ALIGN]
    assert named(actions(api, "proteins align")) == [ALIGN]
    assert named(actions(api, "align tree")) == []
    # "import" starts three labels, and is in no other: those, by label.
    assert [r["title"] for r in actions(api, "import")["results"]] == [
        "Import plasmids from a GenBank file",
        "Import proteins from a FASTA file",
        "Import samples from a CSV file",
    ]
    # Anything acme/protein can do matches its plugin's name, five to a group by default.
    every = Api(world.browser("editor")).get("/search", q="acme/protein").json()
    plugin = next(g for g in every["groups"] if g["kind"] == "actions")
    assert len(plugin["results"]) == 5
    assert plugin["total"] > 5


def test_actions_come_first_in_search_everything(world: World) -> None:
    body = Api(world.browser("editor")).get("/search", q="align").json()
    assert [g["kind"] for g in body["groups"]] == list(everything.KINDS)
    assert body["groups"][0]["kind"] == "actions"
    assert [r["id"] for r in body["groups"][0]["results"]] == [ALIGN]


def test_another_organizations_projects_never_appear(world: World) -> None:
    foreign = build_world(prefix="foreign-")
    member(foreign, "editor", "foreign-Enzymes")
    [align] = actions(Api(world.browser("editor")), "align")["results"]
    assert [p["name"] for p in align["projects"]] == ["Kinase Atlas"]
    [theirs] = actions(Api(foreign.browser("editor")), "align")["results"]
    assert [p["name"] for p in theirs["projects"]] == ["foreign-Enzymes", "foreign-Kinase Atlas"]


def test_a_token_is_offered_what_it_may_run_where_it_may(world: World) -> None:
    """An app's token runs nothing without the run scope, and only in its projects."""
    member(world, "editor", "Enzymes")
    path = "/search?q=align&kind=actions"
    _, tokens = signed_in_token(world, scope="read run", projects=[world.project])
    found = bearer(tokens["access_token"], "GET", path).json()
    [align] = found["groups"][0]["results"]
    assert [p["name"] for p in align["projects"]] == ["Kinase Atlas"]
    _, tokens = signed_in_token(world, scope="read")
    assert bearer(tokens["access_token"], "GET", path).json()["groups"][0]["results"] == []


def test_finding_actions_takes_the_same_queries_however_many_projects(world: World) -> None:
    """Projects and roles are read once each (ADR 0374): a person in twelve projects costs
    no more queries than one in one, and text no action matches reads none of them."""
    api = Api(world.browser("editor"))
    actions(api, "align")  # The session's first request warms what every request reads.

    def counted(q: str) -> int:
        with CaptureQueriesContext(connection) as queries:
            actions(api, q)
        return len(queries)

    nothing = counted("no action has this")
    one = counted("acme")
    assert one - nothing <= 3
    team = Team.objects.create(name="Protein Sciences")
    for n in range(11):
        project = Project.objects.create(team=team, name=f"Expression batch {n + 1:02}")
        ProjectMembership.objects.create(
            project=project, user=world.users["editor"], role=ProjectRole.EDITOR
        )
    permissions.forget(world.users["editor"])
    assert counted("acme") == one
    [align] = actions(api, "align")["results"]
    assert len(align["projects"]) == 12
