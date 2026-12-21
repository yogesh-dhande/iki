"""A page of records takes as many queries however many records and projects it holds.

``GET /entities`` and ``POST /entities/search`` say what the reader may do with each record,
from their roles in its project and the review procedure it's pinned to. Both are read for
the page at once, and say what each record's own page does.
"""

from typing import Any

import pytest
from api_client import Api
from django.db import connection
from django.test.utils import CaptureQueriesContext
from org_world import World
from test_notebook_entries import AUTHOR, QA, REVIEWER, make, world
from test_signatures import ready
from test_states import ANALYST, SAMPLE

from iki_server.accounts.models import User
from iki_server.entities import notebooks
from iki_server.org.models import LabRoleGrant, Project, ProjectMembership, ProjectRole
from iki_server.reviews import choices

pytestmark = pytest.mark.django_db

__all__ = ["world"]  # a fixture, from test_notebook_entries


def choose(world: World, project: Project | None, reviewer: str) -> None:
    choices.choose(
        world.users["admin" if project else "org_admin"],
        project=project,
        type_name=notebooks.ENTRY,
        procedure="iki/core.notebook_review@4",
        flow="research",
        binding={"author": AUTHOR, "reviewer": reviewer, "qa": QA},
        reason="Second-person review of every entry.",
    )


def join(user: User, project: Project, role: ProjectRole, *lab_roles: str) -> None:
    membership = ProjectMembership.objects.create(project=project, user=user, role=role)
    for name in lab_roles:
        LabRoleGrant.objects.create(membership=membership, role=name)


def signs_in(world: World, user: User) -> Api:
    """As ``user``, who can sign records too."""
    world.users[user.name] = user
    ready(world)
    return Api(world.browser(user.name))


def new_project(world: World, name: str, *, reviewer: str | None = None) -> Project:
    """A project the world's editor writes in. Its entries are reviewed by ``reviewer``, as
    it chose, or as the deployment did."""
    project = Project.objects.create(team=world.team, name=name)
    join(world.users["editor"], project, ProjectRole.EDITOR, AUTHOR)
    join(world.users["admin"], project, ProjectRole.ADMIN, REVIEWER)
    if reviewer is not None:
        choose(world, project, reviewer)
    return project


def page_of(world: World, type_name: str, *, records: int, projects: int) -> Api:
    """Someone who reads just these records, spread over just these projects."""
    name = f"reader-{type_name.rpartition('.')[2].lower()}-{records}-{projects}"
    reader = User.objects.create_user(f"{name}@example.com", name)
    owners = [
        new_project(world, f"{name} {i}", reviewer=None if i % 2 else REVIEWER)
        for i in range(projects)
    ]
    for project in owners:
        join(reader, project, ProjectRole.EDITOR, AUTHOR, REVIEWER, ANALYST)
    for i in range(records):
        values: dict[str, Any] = (
            {"title": f"Day {i}"} if type_name == notebooks.ENTRY else {"label": f"{name} {i}"}
        )
        make(world, type_name=type_name, project=owners[i % projects], **values)
    return signs_in(world, reader)


def read(api: Api, how: str, type_name: str) -> list[dict[str, Any]]:
    answer = (
        api.get("/entities", type=type_name, limit=100)
        if how == "list"
        else api.post("/entities/search", {"type": type_name, "limit": 100})
    )
    assert answer.status_code == 200, answer.content
    items: list[dict[str, Any]] = answer.json()["items"]
    return items


def queries_of(api: Api, how: str, type_name: str, *, records: int, projects: int) -> int:
    read(api, how, type_name)  # what a first request reads once
    with CaptureQueriesContext(connection) as queries:
        items = read(api, how, type_name)
    assert len(items) == records
    assert len({row["owner_project"]["id"] for row in items}) == projects
    return len(queries)


@pytest.mark.parametrize("type_name", [notebooks.ENTRY, SAMPLE], ids=["pinned", "unpinned"])
def test_a_page_takes_as_many_queries_however_many_records_and_projects_it_holds(
    world: World, type_name: str
) -> None:
    """A lab lead's page of everyone's entries, each pinned to a review procedure whose
    roles its project or the deployment chose, and one of samples, which no procedure
    reviews."""
    choose(world, None, QA)
    shapes = {
        "small": {"records": 4, "projects": 2},
        "more records": {"records": 24, "projects": 2},
        "more projects": {"records": 24, "projects": 24},
    }
    pages = {name: page_of(world, type_name, **shape) for name, shape in shapes.items()}
    for how in ("list", "search"):
        counts = {
            name: queries_of(pages[name], how, type_name, **shape) for name, shape in shapes.items()
        }
        assert set(counts.values()) == {counts["small"]}, (how, counts)


# --- What it says ------------------------------------------------------------------------------


def alone(api: Api, row: dict[str, Any]) -> dict[str, Any]:
    answer = api.get(f"/entities/{row['id']}")
    assert answer.status_code == 200, answer.content
    can: dict[str, Any] = answer.json()["can"]
    return can


def may(api: Api, type_name: str) -> dict[str, dict[str, Any]]:
    """What the page says its reader may do with each record, by title or label, once
    the list, the search and each record's own page agree."""
    listed, searched = (read(api, how, type_name) for how in ("list", "search"))
    assert {r["id"]: r["can"] for r in searched} == {r["id"]: r["can"] for r in listed}
    for row in listed:
        assert row["can"] == alone(api, row), row["title"]
    name = "title" if type_name == notebooks.ENTRY else "label"
    return {row["values"][name]: row["can"] for row in listed}


def witness(can: dict[str, Any]) -> str | None:
    """Why the reader may not sign as an entry's witness, or None if they may."""
    [signing] = [s for s in can["sign"] if s["to"] == "witnessed"]
    why: str | None = signing["why_not"]
    assert signing["allowed"] is (why is None)
    return why


def needs(role: str, project: str) -> str:
    return f"It needs someone with the {role} role in {project}."


@pytest.fixture
def labs(world: World) -> dict[str, Project]:
    """Projects whose entries different roles witness: Reviewers, as Assays chose after
    first choosing QA; and QA in Biology and Chemistry, as the deployment chose."""
    choose(world, None, QA)
    found = {name: new_project(world, name) for name in ("Assays", "Biology", "Chemistry")}
    choose(world, found["Assays"], QA)
    choose(world, found["Assays"], REVIEWER)
    for name, project in found.items():
        for day in (1, 2):
            make(world, project=project, title=f"{name} {day}")
    return found


def test_a_page_says_what_each_record_does_on_its_own(
    world: World, labs: dict[str, Project]
) -> None:
    people = {n: User.objects.create_user(f"{n}@example.com", n) for n in ("rita", "ed", "mia")}
    for project in labs.values():
        join(people["rita"], project, ProjectRole.VIEWER)
        join(people["ed"], project, ProjectRole.EDITOR, REVIEWER)
    join(people["mia"], labs["Assays"], ProjectRole.EDITOR, QA)
    join(people["mia"], labs["Biology"], ProjectRole.EDITOR, QA)
    join(people["mia"], labs["Chemistry"], ProjectRole.VIEWER, QA)
    seen = {}
    for name, user in people.items():
        cans = may(signs_in(world, user), notebooks.ENTRY)
        assert len(cans) == 6
        for lab in labs:
            assert cans[f"{lab} 1"] == cans[f"{lab} 2"]
        seen[name] = {lab: cans[f"{lab} 1"] for lab in labs}
    edits = {name: [cans[lab]["edit"] for lab in labs] for name, cans in seen.items()}
    assert edits == {
        "rita": [False, False, False],
        "ed": [True, True, True],
        "mia": [True, True, False],
    }
    whys = {name: [witness(cans[lab]) for lab in labs] for name, cans in seen.items()}
    assert whys["ed"] == [
        None,
        needs("Notebook QA", "Biology"),
        needs("Notebook QA", "Chemistry"),
    ]
    # A Viewer who holds the role signs, though they can't edit.
    assert whys["mia"] == [needs("Notebook reviewer", "Assays"), None, None]
    assert whys["rita"] == [
        needs("Notebook reviewer", "Assays"),
        needs("Notebook QA", "Biology"),
        needs("Notebook QA", "Chemistry"),
    ]


def test_a_page_says_the_readers_roles_as_they_are_at_each_request(
    world: World, labs: dict[str, Project]
) -> None:
    """In one session: a role taken away, or a procedure's roles chosen again, shows on the
    next page, and never on anyone else's."""
    editor, admin = (Api(world.browser(who)) for who in ("editor", "admin"))
    held = ProjectMembership.objects.get(user=world.users["editor"], project=labs["Assays"])
    assert all(can["edit"] for can in may(editor, notebooks.ENTRY).values())
    before = may(admin, notebooks.ENTRY)
    assert witness(before["Assays 1"]) is None
    assert witness(before["Biology 1"]) == needs("Notebook QA", "Biology")

    held.role = ProjectRole.VIEWER
    held.save()
    assert {title for title, can in may(editor, notebooks.ENTRY).items() if can["edit"]} == {
        "Biology 1",
        "Biology 2",
        "Chemistry 1",
        "Chemistry 2",
    }
    assert may(admin, notebooks.ENTRY) == before

    choose(world, labs["Biology"], REVIEWER)
    after = may(admin, notebooks.ENTRY)
    assert witness(after["Biology 1"]) is None
    assert {t: c for t, c in after.items() if not t.startswith("Biology")} == {
        t: c for t, c in before.items() if not t.startswith("Biology")
    }


def test_a_page_with_a_record_from_a_project_its_reader_isnt_in(world: World) -> None:
    """A sample shared with the reader's project, on a page beside one of its own: they may
    change only theirs."""
    theirs, ours = (Project.objects.create(team=world.team, name=n) for n in ("Core", "Screens"))
    for project in (theirs, ours):
        join(world.users["editor"], project, ProjectRole.EDITOR, ANALYST)
        make(world, type_name=SAMPLE, project=project, label=f"{project.name} sample")
    shared = read(Api(world.browser("editor")), "list", SAMPLE)[0]
    linked = Api(world.browser("editor")).put(f"/entities/{shared['id']}/projects/{ours.pk}")
    assert linked.status_code in (200, 201), linked.content
    join(world.users["outsider"], ours, ProjectRole.EDITOR, ANALYST)
    cans = may(Api(world.browser("outsider")), SAMPLE)
    assert {title: can["edit"] for title, can in cans.items()} == {
        "Core sample": False,
        "Screens sample": True,
    }
    assert {s["why_not"] for s in cans["Core sample"]["states"]["status"]} == {
        "It needs a role in Core."
    }
    assert None in {s["why_not"] for s in cans["Screens sample"]["states"]["status"]}
