"""Who was asked to review a record moves with it in its bundle (ADR 0378): each stage's
reviewer, who named them, by when, and where it stands, as it was, with the people mapped,
consistent with the procedure version the record is pinned to.

The QC lab's stability study: the analyst submits the 6-month pull's purity check and names
QA's reviewer for its release, due before the stability report goes out. The study moves to
the institute's Iki mid-review, and the named reviewer releases it there.
"""

from pathlib import Path
from typing import Any

import pytest
from api_client import Api
from org_world import World
from test_bundle_imports import SOURCE, applied, bundle_of, upload, world
from test_bundle_procedures import review_of, site_b, stability_release, submitted_pull
from test_review_assignments import assign, inbox, routes
from test_signatures import signed

from iki_server.audit.models import AuditEvent
from iki_server.bundles import reading
from iki_server.notifications.models import Notification
from iki_server.reviews.models import Assignment

pytestmark = pytest.mark.django_db
__all__ = ["world"]

#: When QA's release is due: before the 6-month stability report goes out.
DUE = "2027-02-01T17:00:00Z"


def assignments_of(record: Any) -> list[dict[str, Any]]:
    return [dict(a) for a in Assignment.objects.filter(entity_id=record).order_by("stage").values()]


def test_a_records_reviewers_arrive_as_they_were_named(world: World, tmp_path: Path) -> None:
    there: dict[str, Any] = {}

    def at_lab_a() -> list[Any]:
        stability_release(world)
        record = submitted_pull(world)
        named = assign(world, str(record.pk), "released", "admin", due=DUE)
        there.update(record=str(record.pk), named=named, rows=assignments_of(record.pk))
        return [record]

    path = bundle_of(world, tmp_path, at_lab_a, source=SOURCE)
    record = there["record"]
    bundle = reading.read(path, {}, limit=1024**3)
    assert bundle.manifest["counts"]["assignments"] == 1
    [line] = bundle.lines("assignments.ndjson")
    assert line["entity"] == record
    [carried] = line["assignments"]
    assert (carried["stage"], carried["due_at"], carried["active"]) == (
        "released",
        "2027-02-01T17:00:00+00:00",
        True,
    )
    assert carried["assignee"] == str(world.users["admin"].pk)
    assert carried["assigned_by"] == str(world.users["editor"].pk)

    target = site_b(world)
    api = Api(world.browser("admin"))
    made = upload(api, target, path)
    assert made["plan"]["applicable"], made["plan"]["problems"]
    assert made["plan"]["sections"]["assignments"] == {
        "records": 1,
        "assignments": 1,
        "here": 0,
        "differ": 0,
        "left": 0,
    }
    told = Notification.objects.count()
    done = applied(api, made, reason="The stability study moves to the institute's Iki")
    assert done["state"] == "applied", done

    # The assignment as it was: its ID, stage, due date, version and state, with the analyst
    # who named QA's reviewer, and the reviewer, as they are here.
    assert assignments_of(record) == there["rows"]
    event = AuditEvent.objects.get(action="bundle.imported")
    assert event.data["assignments"] == {"records": 1, "assignments": 1}
    # Nobody was told, and this deployment's audit log has no assignment of its own.
    assert Notification.objects.count() == told
    assert not AuditEvent.objects.filter(
        action__startswith="review.assign", target_id=record
    ).exists()
    # The reviewer finds it in their inbox here, against the stage of its pinned procedure.
    shown = {s["id"]: s for s in routes(world, record)["stages"]}
    assert shown["released"]["assignment"]["assignee"]["id"] == str(world.users["admin"].pk)
    assert [r["entity"] for r in inbox(world, "admin")] == [record]

    # They release it here, as named, and the assignment is done.
    signed(world, "admin", record, "released", field="review")
    assert review_of(record) == "released"
    row = Assignment.objects.get(entity_id=record, stage="released")
    assert not row.active and row.completed_revision is not None

    # The same bundle again adds nothing; the assignment here is this deployment's now.
    again = upload(api, target, path)
    assert again["plan"]["sections"]["assignments"]["assignments"] == 0
    assert again["plan"]["sections"]["assignments"]["differ"] == 1
