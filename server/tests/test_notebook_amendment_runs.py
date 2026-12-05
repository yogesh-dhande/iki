"""A run continues to name its input revision after its notebook is amended."""

from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest
from api_client import Api, seen
from org_world import World
from test_notebook_amendments import release
from test_notebook_entries import draft_path, prose, response
from test_notebook_entries import world as world
from test_runs import COMPUTE
from test_signatures import signed

from iki_server.entities import services as entities
from iki_server.entities.models import Entity
from iki_server.entities.notebooks import ENTRY
from iki_server.org.models import Project, ProjectRole
from iki_server.runs import catalog, services
from iki_server.runs.models import ActionRun, RunInput
from iki_spec.model import Action, Input

pytestmark = pytest.mark.django_db


def reads_a_notebook() -> Action:
    installed = catalog.action(COMPUTE)
    assert installed is not None
    return replace(installed, inputs={"notebook": Input("notebook", ENTRY)}, updates=(), keeps=None)


def amend(world: World, source: dict[str, Any], revision: int) -> dict[str, Any]:
    return response(
        Api(world.browser("editor")).post(
            draft_path(source) + "/amendments",
            {"title": "Addendum", "reason": "Wrong calculation", "body": [prose("Corrected")]},
            headers=seen(revision),
        ),
        201,
    )


def test_run_keeps_the_revision_it_read_after_amendment(world: World) -> None:
    source, original = release(world)
    editor = Api(world.browser("editor"))
    run = services.launch(
        world.users["editor"],
        reads_a_notebook(),
        world.project,
        {"notebook": [UUID(source["id"])]},
        {},
    )
    [first] = response(editor.get(f"/runs/{run.pk}"))["inputs"]
    assert (first["entity"], first["revision"]) == (source["id"], original.revision + 1)
    assert first["amendment_chain"] is None

    addendum = amend(world, source, first["revision"])
    [pending] = response(editor.get(f"/runs/{run.pk}"))["inputs"]
    assert pending["amendment_chain"]["pending"]["id"] == addendum["id"]
    assert pending["amendment_chain"]["current"] == {
        "id": source["id"],
        "revision": first["revision"],
    }

    approval = signed(world, "editor", addendum["id"], "signed", field="review").signature
    assert approval is not None
    [final] = response(editor.get(f"/runs/{run.pk}"))["inputs"]
    assert (final["entity"], final["revision"]) == (first["entity"], first["revision"])
    released = {"id": addendum["id"], "revision": approval.revision + 1}
    assert final["amendment_chain"]["amended_by"] == released
    assert final["amendment_chain"]["current"] == released
    assert RunInput.objects.get(run=run).revision == first["revision"]


def test_run_reader_sees_no_amendment_they_cannot_read(world: World) -> None:
    source, original = release(world)
    admin = world.users["admin"]
    world.project.allow_sharing = True
    world.project.save(update_fields=["allow_sharing"])
    downstream = Project.objects.create(team=world.team, name="Downstream analysis")
    downstream.memberships.create(user=admin, role=ProjectRole.ADMIN)
    assert entities.link(admin, Entity.objects.get(pk=source["id"]), downstream)
    run = services.launch(
        admin, reads_a_notebook(), downstream, {"notebook": [UUID(source["id"])]}, {}
    )
    assert isinstance(run, ActionRun)
    world.project.memberships.filter(user=admin).delete()

    addendum = amend(world, source, original.revision + 1)
    signed(world, "editor", addendum["id"], "signed", field="review")
    reader = Api(world.browser("admin"))
    shown = reader.get(f"/runs/{run.pk}")
    [pinned] = response(shown)["inputs"]
    assert (pinned["entity"], pinned["revision"]) == (source["id"], original.revision + 1)
    assert pinned["amendment_chain"] is None
    assert addendum["id"] not in shown.text
