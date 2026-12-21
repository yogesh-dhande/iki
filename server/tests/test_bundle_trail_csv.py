"""A record's audit trail CSV holds its whole life (ADR 0176, ADR 0378): what happened to it
before an import brought it here, as the source deployment recorded it and its page shows
under "Before it came here", then what happened here, in one file a reviewer reads top to
bottom.

At Lab A, a reviewer asks for the miniprep kit's lot number on a pKD46 plasmid prep, its
author answers and corrects the answer, and she resolves the thread. The prep moves here,
where the thread is reopened and its author adds that the lot is noted in the batch
record.
"""

from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from org_world import World
from test_audit_trail import trail
from test_bundle_history import discussed, moved, plasmid
from test_bundle_imports import SOURCE, world

from iki_server.api.trails import BEFORE, COLUMNS
from iki_server.bundles.models import ImportedEvent
from iki_server.entities import comments
from iki_server.entities.models import CommentThread, Entity

pytestmark = pytest.mark.django_db
__all__ = ["world"]

NOTED = "Lot 172045881 is noted in batch record BR-2026-1187 too."

#: The columns before the source's were added, in their places.
EARLIER = [
    "Record",
    "Project",
    "Of",
    "Revision",
    "When (UTC)",
    "What",
    "Who",
    "Email",
    "How",
    "Run",
    "Agent",
    "Reason",
    "Field",
    "Before",
    "After",
    "Signatures",
    "Rule reviews",
]


def test_the_trail_csv_holds_what_happened_before_it_came_here(
    world: World, tmp_path: Path
) -> None:
    def made_there() -> list[Any]:
        prep = plasmid(world)
        discussed(world, prep)
        return [prep]

    done = moved(world, tmp_path, made_there)
    prep = Entity.objects.get(type="acme/dna.Plasmid", owner_project=world.project)
    # Here, the project's Admin reopens the thread, and the author adds to it.
    thread = CommentThread.objects.get(pin__entity=prep)
    comments.set_resolved(thread, world.users["admin"], resolved=False)
    comments.reply(CommentThread.objects.get(pk=thread.pk), world.users["editor"], NOTED)

    assert COLUMNS[: len(EARLIER)] == EARLIER
    rows = trail(Api(world.browser("viewer")), str(prep.pk))
    # Its revisions, then what happened there, then what happened here.
    kinds = [r["Of"] for r in rows]
    revisions = kinds.count("Record") + kinds.count("Registry entry")
    assert kinds[revisions:] == [BEFORE] * 4 + ["Discussion"] * 2
    assert set(kinds[:revisions]) == {"Record", "Registry entry"}
    there = [r for r in rows if r["Of"] == BEFORE]
    assert [r["What"] for r in there] == [
        "Opened a comment thread",
        "Replied to a comment thread",
        "Edited a comment",
        "Resolved a comment thread",
    ]
    assert [r["When (UTC)"] for r in there] == sorted(r["When (UTC)"] for r in there)
    # Marked with where each happened and its ID there, and who it was there and is here.
    assert {r["Source deployment"] for r in there} == {SOURCE}
    events = list(
        ImportedEvent.objects.filter(target_id=str(prep.pk)).order_by("occurred_at", "event_id")
    )
    assert [r["Source event"] for r in there] == [str(e.event_id) for e in events]
    opened = there[0]
    assert (opened["Who"], opened["Email"]) == ("Maria Chen", "maria.chen@lab-a.example")
    assert opened["Project"] == world.project.name
    assert '"anchor": "record"' in opened["After"]
    assert {r["Source deployment"] for r in rows[:revisions]} == {SOURCE}
    assert {r["Bundle import"] for r in rows} == {""}
    viewer = Api(world.browser("viewer"))
    first = viewer.get(f"/entities/{prep.pk}/revisions/1").json()
    assert first["source_deployment"] == SOURCE
    assert first["bundle_import"] is None and first["import_project_slug"] is None
    admin = trail(Api(world.browser("admin")), str(prep.pk))
    assert {r["Bundle import"] for r in admin[:revisions]} == {done["id"]}
    here = [r for r in rows if r["Of"] == "Discussion"]
    assert {(r["Source deployment"], r["Source event"]) for r in here} == {("", "")}
    assert NOTED in rows[-1]["After"]
