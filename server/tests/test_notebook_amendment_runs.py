"""A run continues to name its input revision after its notebook is amended."""

from dataclasses import replace

import pytest
from api_client import Api, seen
from org_world import World
from test_notebook_amendments import release
from test_notebook_entries import draft_path, prose, response
from test_notebook_entries import world as world
from test_runs import COMPUTE
from test_signatures import signed

from iki_server.entities.notebooks import ENTRY
from iki_server.runs import catalog, services
from iki_server.runs.models import RunInput
from iki_spec.model import Input

pytestmark = pytest.mark.django_db


def test_run_keeps_the_revision_it_read_after_amendment(world: World) -> None:
    from uuid import UUID

    source, original = release(world)
    editor = Api(world.browser("editor"))
    installed = catalog.action(COMPUTE)
    assert installed is not None
    action = replace(
        installed, inputs={"notebook": Input("notebook", ENTRY)}, updates=(), keeps=None
    )
    run = services.launch(
        world.users["editor"], action, world.project, {"notebook": [UUID(source["id"])]}, {}
    )
    [first] = response(editor.get(f"/runs/{run.pk}"))["inputs"]
    assert (first["entity"], first["revision"]) == (source["id"], original.revision + 1)
    assert first["amendment_chain"] is None

    addendum = response(
        editor.post(
            draft_path(source) + "/amendments",
            {"title": "Addendum", "reason": "Wrong calculation", "body": [prose("Corrected")]},
            headers=seen(first["revision"]),
        ),
        201,
    )
    approval = signed(world, "editor", addendum["id"], "signed", field="review").signature
    assert approval is not None
    [final] = response(editor.get(f"/runs/{run.pk}"))["inputs"]
    assert (final["entity"], final["revision"]) == (first["entity"], first["revision"])
    assert final["amendment_chain"]["current"] == {
        "id": addendum["id"],
        "revision": approval.revision + 1,
    }
    assert RunInput.objects.get(run=run).revision == first["revision"]
