"""Routing a review uses the pinned procedure's signer rules and keeps decisions signed."""

from typing import Any

import pytest
from api_client import problem, seen
from org_world import World
from test_api_entities import api_as
from test_review_pins import chosen, made
from test_runs import world
from test_signatures import begin, evidence, ready, second_factor_provider, signed, standing
from test_states import ANALYST, QA, REVIEWER, roles, sample

from iki_server.audit.models import AuditEvent
from iki_server.notifications.models import Notification
from iki_server.org.services import Refused
from iki_server.signatures import services
from iki_server.signatures.models import Status

pytestmark = pytest.mark.django_db

__all__ = ["world"]

DUE = "2027-01-15T18:00:00Z"


def review_path(ref: str, stage: str = "") -> str:
    return f"/entities/{ref}/review-assignments" + (f"/{stage}" if stage else "")


def routes(world: World, ref: str, who: str = "editor") -> dict[str, Any]:
    response = api_as(world, who).get(review_path(ref))
    assert response.status_code == 200, response.content
    out: dict[str, Any] = response.json()
    return out


def assignment(world: World, ref: str, stage: str) -> dict[str, Any]:
    out: dict[str, Any] = next(s for s in routes(world, ref)["stages"] if s["id"] == stage)
    row: dict[str, Any] = out["assignment"]
    return row


def put(
    world: World,
    ref: str,
    stage: str,
    reviewer: str,
    *,
    who: str = "editor",
    version: int | None = None,
    reason: str = "",
    revision: int | None = None,
    due: str = DUE,
) -> Any:
    return api_as(world, who).put(
        review_path(ref, stage),
        {
            "assignee": str(world.users[reviewer].pk),
            "due_at": due,
            "version": version,
            "reason": reason,
        },
        headers=seen(revision if revision is not None else routes(world, ref)["revision"]),
    )


def assign(world: World, ref: str, stage: str, reviewer: str, **kwargs: Any) -> dict[str, Any]:
    response = put(world, ref, stage, reviewer, **kwargs)
    assert response.status_code == 200, response.content
    out: dict[str, Any] = response.json()
    return out


def eligible(world: World, ref: str, stage: str) -> set[str]:
    return {
        user["id"] for user in api_as(world, "editor").every(review_path(ref, stage) + "/eligible")
    }


def inbox(world: World, who: str) -> list[dict[str, Any]]:
    return api_as(world, who).every("/me/review-assignments")


def test_author_routes_an_independent_decision_to_one_reviewers_inbox(world: World) -> None:
    chosen(world, "research")
    roles(world, editor=(REVIEWER,), viewer=(REVIEWER,), runner=(REVIEWER,))
    ready(world)
    record = made(world)
    ref = record["id"]

    listed = eligible(world, ref, "signed_off")
    assert listed == {str(world.users[who].pk) for who in ("viewer", "runner")}
    assert api_as(world, "outsider").get(review_path(ref)).status_code == 404
    assert put(world, ref, "signed_off", "runner", who="viewer").status_code == 403
    problem(put(world, ref, "signed_off", "editor"), 409, "reviewer_ineligible")

    row = assign(world, ref, "signed_off", "viewer")
    assert row["status"] == "pending" and row["due_at"] == DUE
    assert routes(world, ref)["revision"] == record["revision"]
    assert inbox(world, "viewer") == [row]
    assert inbox(world, "runner") == []
    assert Notification.objects.filter(
        entity_id=ref,
        recipient=world.users["viewer"],
        kind="review.assigned",
        body__contains="due 15 Jan 2027, 18:00 UTC",
    ).exists()
    with pytest.raises(Refused, match="Only the assigned reviewer"):
        begin(world, "runner", ref, "signed_off", field="review")

    problem(
        put(world, ref, "signed_off", "runner", version=row["version"]),
        409,
        "review_assignment_refused",
    )
    attempt = begin(world, "viewer", ref, "signed_off", field="review")
    moved = assign(
        world,
        ref,
        "signed_off",
        "runner",
        who="admin",
        version=row["version"],
        reason="Primary reviewer is on leave",
    )
    problem(
        put(world, ref, "signed_off", "viewer", version=row["version"], reason="Out of date"),
        409,
        "review_assignment_changed",
    )
    assert inbox(world, "viewer") == []
    assert inbox(world, "runner") == [moved]
    change = AuditEvent.objects.get(action="review.assignment_changed")
    assert change.data["reason"] == "Primary reviewer is on leave"
    assert change.data["previous_assignee"] == row["assignee"]["id"]
    assert services.finish(attempt, evidence(world, "viewer")).status == Status.FAILED
    done = signed(world, "runner", ref, "signed_off", field="review")
    assert assignment(world, ref, "signed_off")["status"] == "completed"
    assert inbox(world, "runner") == []
    assert standing(world, ref)[0]["id"] == str(done.signature_id)


def test_an_assigned_reviewer_who_edits_needs_a_substitute(world: World) -> None:
    chosen(world, "research")
    roles(world, runner=(REVIEWER,), viewer=(REVIEWER,))
    ready(world)
    record = made(world)
    ref = record["id"]
    row = assign(world, ref, "signed_off", "runner")
    response = api_as(world, "runner").patch(
        f"/entities/{ref}", {"values": {"purity": 96}}, headers=seen(record["revision"])
    )
    assert response.status_code == 200, response.content

    invalid = assignment(world, ref, "signed_off")
    assert invalid["status"] == "needs_reassignment"
    assert invalid["invalid_reason"] == (
        "The assigned reviewer edited the record, so they can't review it."
    )
    assert invalid["version"] == row["version"] + 1
    assert str(world.users["runner"].pk) not in eligible(world, ref, "signed_off")
    assert inbox(world, "runner") == []
    assert Notification.objects.filter(
        entity_id=ref, recipient=world.users["editor"], kind="review.reassignment_needed"
    ).exists()
    with pytest.raises(Refused, match="Name a substitute"):
        begin(world, "viewer", ref, "signed_off", field="review")
    assign(
        world,
        ref,
        "signed_off",
        "viewer",
        version=invalid["version"],
        reason="Reviewer edited the record",
    )
    signed(world, "viewer", ref, "signed_off", field="review")


def test_role_restoration_does_not_reactivate_a_flagged_assignment(world: World) -> None:
    chosen(world, "research")
    roles(world, viewer=(REVIEWER,), runner=(REVIEWER,))
    ready(world)
    ref = made(world)["id"]
    row = assign(world, ref, "signed_off", "viewer")
    attempt = begin(world, "viewer", ref, "signed_off", field="review")

    roles(world, viewer=())
    roles(world, viewer=(REVIEWER,))
    flagged = assignment(world, ref, "signed_off")
    assert flagged["status"] == "needs_reassignment"
    assert flagged["version"] == row["version"] + 1
    assert inbox(world, "viewer") == []
    assert services.finish(attempt, evidence(world, "viewer")).status == Status.FAILED
    problem(
        put(world, ref, "signed_off", "viewer", version=flagged["version"], reason="Restored"),
        409,
        "reviewer_ineligible",
    )
    assign(
        world, ref, "signed_off", "runner", version=flagged["version"], reason="New duty reviewer"
    )


def test_correction_keeps_signatures_and_requeues_the_named_reviewer(world: World) -> None:
    chosen(world, "regulated_qc", procedure="iki/core.result_review@2")
    roles(world, editor=(ANALYST,), runner=(REVIEWER,), viewer=(REVIEWER,), admin=(QA,))
    ready(world, second_factor_provider())
    ref = made(world)["id"]
    review = assign(world, ref, "reviewed", "runner")
    qa = assign(world, ref, "released", "admin")
    assert review["status"] == qa["status"] == "planned"
    assert not inbox(world, "runner")

    submission = signed(world, "editor", ref, "submitted", field="review")
    assert inbox(world, "runner")[0]["stage"] == "reviewed"
    with pytest.raises(Refused, match="Only the assigned reviewer"):
        begin(world, "viewer", ref, "recorded", field="review", reason="Wrong line")
    decision = signed(world, "runner", ref, "reviewed", field="review")
    assert inbox(world, "admin")[0]["stage"] == "released"
    returned = signed(
        world, "admin", ref, "recorded", field="review", reason="Check the raw result"
    )
    assert assignment(world, ref, "reviewed")["status"] == "planned"
    assert inbox(world, "admin") == []
    assert Notification.objects.filter(
        entity_id=ref,
        recipient=world.users["editor"],
        kind="review.returned_for_correction",
        body__contains="Check the raw result",
    ).exists()

    signed(world, "editor", ref, "submitted", field="review")
    kept = inbox(world, "runner")[0]
    assert kept["id"] == review["id"] and kept["due_at"] == DUE
    second = assign(
        world, ref, "reviewed", "viewer", version=kept["version"], reason="Reviewer rota"
    )
    assert inbox(world, "viewer") == [second]
    entries = {item["id"]: item for item in standing(world, ref)}
    for original in (submission, decision, returned):
        assert entries[str(original.signature_id)]["verification"]["valid"]


def test_a_stage_cannot_open_with_a_reviewer_who_signed_an_earlier_stage(world: World) -> None:
    chosen(world, "regulated_qc")
    roles(world, editor=(ANALYST,), runner=(REVIEWER, QA), admin=(QA,))
    ready(world, second_factor_provider())
    ref = made(world)["id"]
    assign(world, ref, "reviewed", "runner")
    release = assign(world, ref, "released", "runner")
    signed(world, "editor", ref, "submitted", field="review")
    signed(world, "runner", ref, "reviewed", field="review")

    flagged = assignment(world, ref, "released")
    assert flagged["status"] == "needs_reassignment"
    assert flagged["version"] == release["version"] + 1
    assert inbox(world, "runner") == []
    assert eligible(world, ref, "released") == {str(world.users["admin"].pk)}


def test_deprovisioning_a_reviewer_flags_the_assignment(world: World) -> None:
    from iki_server.scim import services as scim

    chosen(world, "research")
    roles(world, viewer=(REVIEWER,))
    ref = made(world)["id"]
    assign(world, ref, "signed_off", "viewer")
    scim.deprovision(world.users["viewer"])
    row = assignment(world, ref, "signed_off")
    assert row["status"] == "needs_reassignment"
    assert AuditEvent.objects.filter(
        action="review.assignment_invalidated", data__assignment=row["id"]
    ).exists()


def test_a_stage_says_who_can_sign_it_and_every_change_to_who_does(world: World) -> None:
    """The picker says each stage's rule, and the record keeps who was asked, by whom,
    when and why: the assignment's history, beside the stage."""
    chosen(world, "research")
    roles(world, viewer=(REVIEWER,), runner=(REVIEWER,))
    record = made(world)
    ref = record["id"]
    (stage,) = routes(world, ref)["stages"]
    assert stage["roles"] == [REVIEWER]
    assert stage["role_labels"] == ["Reviewer"]
    assert stage["rule"] == (
        "It must be signed by someone other than whoever created the record, whoever "
        "changed it since it was Recorded and the person its analysts names."
    )
    assert stage["history"] == []

    row = assign(world, ref, "signed_off", "viewer")
    assert row["title"] == record["title"] and row["stage_label"] == "Signed off"
    assert inbox(world, "viewer")[0]["stage_label"] == "Signed off"
    assign(
        world,
        ref,
        "signed_off",
        "runner",
        who="admin",
        version=row["version"],
        reason="Primary reviewer is on leave",
        due="2027-01-20T18:00:00Z",
    )
    history = next(s for s in routes(world, ref)["stages"])["history"]
    assert [e["kind"] for e in history] == ["assigned", "ready", "changed", "ready"]
    named, _, moved, _ = history
    assert named["by"]["id"] == str(world.users["editor"].pk)
    assert named["assignee"]["name"] == world.users["viewer"].name
    assert named["due_at"] == DUE and named["reason"] is None
    assert moved["by"]["id"] == str(world.users["admin"].pk)
    assert moved["assignee"]["id"] == str(world.users["runner"].pk)
    assert moved["previous_assignee"]["id"] == str(world.users["viewer"].pk)
    assert moved["previous_due_at"] == DUE and moved["due_at"] == "2027-01-20T18:00:00Z"
    assert moved["reason"] == "Primary reviewer is on leave"
    assert moved["revision"] == record["revision"]

    # The record page has the same, so it's drawn with it.
    page = api_as(world, "viewer").get(f"/entities/{ref}/page").json()
    assert page["review_assignments"] == routes(world, ref, "viewer")


def test_a_record_without_signed_review_stages_has_none_on_its_page(world: World) -> None:
    ref = sample(world)["id"]
    assert routes(world, ref)["stages"] == []
    assert api_as(world, "editor").get(f"/entities/{ref}/page").json()["review_assignments"] is None


def test_admins_find_the_reviews_that_need_a_substitute(world: World) -> None:
    chosen(world, "research")
    roles(world, viewer=(REVIEWER,), runner=(REVIEWER,))
    flagged_ref = made(world)["id"]
    kept_ref = made(world)["id"]
    assign(world, flagged_ref, "signed_off", "viewer")
    kept = assign(world, kept_ref, "signed_off", "runner", due="2027-01-10T18:00:00Z")
    roles(world, viewer=())

    def managed(who: str, **query: Any) -> list[dict[str, Any]]:
        return api_as(world, who).every("/review-assignments", **query)

    flagged = assignment(world, flagged_ref, "signed_off")
    assert flagged["status"] == "needs_reassignment"
    assert flagged["invalid_reason"] == (
        "The assigned reviewer no longer holds an eligible project role."
    )
    assert managed("admin") == [kept, flagged]
    assert managed("admin", status="needs_reassignment") == [flagged]
    assert managed("admin", status=["pending", "planned"]) == [kept]
    assert managed("admin", project=str(world.archived.pk)) == []
    # Only a project's Admins: its author and reviewers have their own notifications.
    assert managed("editor") == managed("runner") == []

    assign(
        world,
        flagged_ref,
        "signed_off",
        "runner",
        who="admin",
        version=flagged["version"],
        reason="Viewer left the reviewer rota",
    )
    assert managed("admin", status="needs_reassignment") == []
    history = routes(world, flagged_ref)["stages"][0]["history"]
    assert [e["kind"] for e in history] == ["assigned", "ready", "flagged", "changed", "ready"]
    assert history[2]["by"]["id"] == str(world.users["admin"].pk)
    assert history[2]["reason"] == flagged["invalid_reason"]


def test_a_reviewers_open_inbox_reads_again_when_their_reviews_change(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.realtime import events

    chosen(world, "research")
    roles(world, viewer=(REVIEWER,), runner=(REVIEWER,))
    ready(world)
    ref = made(world)["id"]
    published: list[tuple[str, str]] = []
    real = events.publish

    def publish(user: Any, kind: str, data: Any = None) -> None:
        published.append((str(user), kind))
        real(user, kind, data)

    monkeypatch.setattr(events, "publish", publish)
    viewer, runner = (str(world.users[who].pk) for who in ("viewer", "runner"))
    row = assign(world, ref, "signed_off", "viewer")
    assert (viewer, "work") in published
    published.clear()
    assign(world, ref, "signed_off", "runner", who="admin", version=row["version"], reason="Leave")
    assert {(viewer, "work"), (runner, "work")} <= set(published)
    published.clear()
    signed(world, "runner", ref, "signed_off", field="review")
    assert (runner, "work") in published
