"""An admin composes a type's review stages in the app, as a new version (ADR 0370).

The fixture's Purity check follows core's result review under Regulated QC. Its project's
Admin adds a statistical review beside the independent review, signed in parallel by a
second reviewer. Saving makes a copy owned by the project; records made from then on
follow it, records already made keep the version they started with and their decisions.
"""

from typing import Any

import pytest
from api_client import problem
from django.db import ProgrammingError, transaction
from org_world import World
from test_api_entities import api_as
from test_review_assignments import assign, eligible, inbox
from test_review_pins import chosen, made, pin
from test_runs import world
from test_signatures import begin, ready, second_factor_provider, signed, standing
from test_states import ANALYST, QA, REVIEWER, roles

from iki_server.audit.models import AuditEvent
from iki_server.entities.models import Entity
from iki_server.org.services import Refused
from iki_server.reviews import pins
from iki_server.reviews.models import Composition, Procedure

pytestmark = pytest.mark.django_db

__all__ = ["world"]

PURITY = "acme/protein.PurityCheck"
CORE = "iki/core.result_review@1"
REASON = "SOP-QC-031 rev C adds a statistical review of potency results"


def path(world: World, suffix: str = "", *, project: bool = True) -> str:
    query = f"?project={world.project.pk}" if project else ""
    return f"/review-compositions/{PURITY}{suffix}{query}"


def read(world: World, who: str = "admin", *, project: bool = True) -> dict[str, Any]:
    answer = api_as(world, who).get(path(world, project=project))
    assert answer.status_code == 200, answer.content
    body: dict[str, Any] = answer.json()
    return body


def with_parallel_review(draft: dict[str, Any]) -> dict[str, Any]:
    """Core's Regulated QC with a statistical review beside the independent review."""
    steps = [dict(s) for s in draft["steps"]]
    reviewed = next(s for s in steps if s["key"] == "reviewed")
    reviewed["stages"] = [
        {"label": "Scientific review", "role": REVIEWER, "meaning": "review"},
        {"label": "Statistical review", "role": REVIEWER, "meaning": "review"},
    ]
    return {**draft, "steps": steps}


def check(world: World, draft: dict[str, Any], who: str = "admin") -> Any:
    return api_as(world, who).post(path(world, "/check"), {"draft": draft})


def save(
    world: World,
    draft: dict[str, Any],
    *,
    who: str = "admin",
    reason: str = REASON,
    based_on: str = CORE,
    project: bool = True,
) -> Any:
    return api_as(world, who).put(
        path(world, project=project), {"draft": draft, "reason": reason, "based_on": based_on}
    )


def regulated(world: World) -> None:
    chosen(world, "regulated_qc")
    roles(world, editor=(ANALYST,), viewer=(REVIEWER, QA), runner=(REVIEWER,), admin=(QA,))
    ready(world, second_factor_provider())


def test_a_parallel_review_is_saved_as_a_version_new_records_follow(world: World) -> None:
    regulated(world)
    before = made(world)
    body = read(world)
    assert body["can_edit"] and body["regulated"] and body["next_version"] == 1
    assert body["current"]["owner"] == "plugin"
    assert body["current"]["procedure"] == CORE
    assert [s["key"] for s in body["draft"]["steps"]] == ["submitted", "reviewed", "released"]
    released = body["draft"]["steps"][2]
    assert released["apart_from"] == ["submitted", "reviewed"]
    assert released["creator"] and released["editors"]

    draft = with_parallel_review(body["draft"])
    checked = check(world, draft)
    assert checked.status_code == 200, checked.content
    found = checked.json()
    assert found["problems"] == []
    assert found["changes"] == [
        "“Independently reviewed” is now signed by Scientific review by Reviewer (Review) and "
        "Statistical review by Reviewer (Review), in parallel."
    ]
    preview = {s["name"]: s for s in found["field"]["states"]}
    # The procedure's guards, then the type's own (the purity must be measured).
    assert [g["name"] for g in preview["reviewed"]["guards"]] == [
        "route",
        "independent",
        "distinct",
        "measured",
    ]
    assert [s["label"] for s in preview["reviewed"]["signatures"]] == [
        "Scientific review",
        "Statistical review",
    ]
    # Checking saved nothing.
    assert not Composition.objects.exists()

    answer = save(world, draft)
    assert answer.status_code == 200, answer.content
    saved = answer.json()
    qualified = saved["current"]["procedure"]
    assert qualified.startswith(f"app/project_{world.project.pk.hex}.purity_check_")
    assert qualified.endswith("@1")
    assert saved["current"]["owner"] == "app" and saved["current"]["version"] == 1
    assert saved["current"]["flow"] == "regulated_qc" and saved["regulated"]
    assert saved["next_version"] == 2
    [version] = saved["versions"]
    assert version["based_on"] == CORE and version["reason"] == REASON
    assert version["composed_by"]["id"] == str(world.users["admin"].pk)
    assert version["changes"] == found["changes"]
    # Saved here: nothing imported it.
    assert version["imported_from"] is None
    # The plugin's file is unchanged; the copy is the project's.
    assert Procedure.objects.filter(qualified=CORE).exists()
    assert pins.installed(qualified).plugin == f"app/project_{world.project.pk.hex}"

    event = AuditEvent.objects.get(action="review.procedure_composed")
    assert event.actor == world.users["admin"]
    assert event.data["reason"] == REASON
    assert event.data["changes"] == found["changes"]
    assert event.data["based_on"] == CORE
    signatures = event.data["definition"]["states"]["reviewed"]["signatures"]
    assert signatures[1]["label"] == "Statistical review"
    assert [sig["by"] for sig in signatures] == ["reviewer", "reviewer"]
    assert AuditEvent.objects.filter(
        action="review.procedure_chosen", data__procedure=qualified
    ).exists()

    # A record made before keeps the version it started with; one made now follows the new.
    after = made(world)
    assert pin(before["id"]) == (CORE, "regulated_qc")
    assert pin(after["id"]) == (qualified, "regulated_qc")
    record = api_as(world, "viewer").get(f"/entity-types/{PURITY}/flow?project={world.project.pk}")
    flows = {f["procedure"]: f for f in record.json()["review"]["flows"]}
    assert flows[qualified]["chosen"] and flows[qualified]["version"] == 1
    assert flows[qualified]["composed"]["reason"] == REASON
    assert flows[CORE]["composed"] is None


def test_each_parallel_stage_is_signed_by_someone_else_and_qa_by_neither(world: World) -> None:
    regulated(world)
    before = made(world)["id"]
    saved = save(world, with_parallel_review(read(world)["draft"]))
    assert saved.status_code == 200, saved.content
    ref = made(world)["id"]

    # Each parallel stage is a stage of its own to assign, and the same person can't take
    # both.
    stages = api_as(world, "editor").get(f"/entities/{ref}/review-assignments").json()["stages"]
    assert [(s["id"], s["label"]) for s in stages] == [
        ("reviewed", "Independently reviewed: Scientific review"),
        ("reviewed.1", "Independently reviewed: Statistical review"),
        ("released", "QA released"),
    ]
    assert "Each of Independently reviewed's signatures" in stages[1]["rule"]
    assign(world, ref, "reviewed", "viewer")
    assert str(world.users["viewer"].pk) not in eligible(world, ref, "reviewed.1")
    problem(
        api_as(world, "editor").put(
            f"/entities/{ref}/review-assignments/reviewed.1",
            {
                "assignee": str(world.users["viewer"].pk),
                "due_at": "2027-01-15T18:00:00Z",
                "version": None,
                "reason": "",
            },
            headers={"If-Match": f'"{Entity.objects.get(pk=ref).revision}"'},
        ),
        409,
        "reviewer_ineligible",
    )
    assign(world, ref, "reviewed.1", "runner")

    signed(world, "editor", ref, "submitted", field="review")
    assert [i["stage"] for i in inbox(world, "viewer")] == ["reviewed"]
    assert [i["stage"] for i in inbox(world, "runner")] == ["reviewed.1"]
    # The runner can't take the viewer's stage, and nobody signs both.
    with pytest.raises(Refused, match="Only the assigned reviewer"):
        begin(world, "runner", ref, "reviewed", index=0, field="review")
    signed(world, "viewer", ref, "reviewed", index=0, field="review")
    assert Entity.objects.get(pk=ref).revision == 2  # pending: not set until both sign
    with pytest.raises(Refused, match="Only the assigned reviewer"):
        begin(world, "viewer", ref, "reviewed", index=1, field="review")
    signed(world, "runner", ref, "reviewed", index=1, field="review")
    entity = Entity.objects.get(pk=ref)
    assert pins.field_of(entity) is not None
    from iki_server.entities import states

    assert states.values_of(entity)["review"] == "reviewed"
    # QA is someone other than each reviewer, the first as well as the last who signed.
    with pytest.raises(Refused, match="someone other than"):
        begin(world, "viewer", ref, "released", field="review")
    signed(world, "admin", ref, "released", field="review")
    assert sorted(s["meaning"] for s in standing(world, ref)) == [
        "approval",
        "authorship",
        "review",
        "review",
    ]

    # The record made before follows core's flow: one reviewer, whom the viewer can be.
    signed(world, "editor", before, "submitted", field="review")
    signed(world, "viewer", before, "reviewed", field="review")
    assert states.values_of(Entity.objects.get(pk=before))["review"] == "reviewed"


def test_errors_name_the_step_they_concern_and_nothing_is_saved(world: World) -> None:
    regulated(world)
    draft = read(world)["draft"]
    steps = draft["steps"]

    def problems(changed: dict[str, Any]) -> list[tuple[int | None, str]]:
        answer = check(world, changed)
        assert answer.status_code == 200, answer.content
        return [(p["step"], p["code"]) for p in answer.json()["problems"]]

    # QA's release no longer kept apart from the reviewer: a regulated flow refuses it.
    weaker = [*steps[:2], {**steps[2], "apart_from": ["submitted"]}]
    found = check(world, {**draft, "steps": weaker}).json()["problems"]
    assert [(p["step"], p["code"]) for p in found] == [(2, "regulated-release")]
    assert found[0]["message"].startswith(
        "This is a regulated flow, so its last step is an approval"
    )
    assert check(world, {**draft, "steps": weaker}).json()["field"] is None

    # QA's approval moved before the review: the flow no longer ends in an approval.
    reordered = [steps[0], steps[2], {**steps[1], "apart_from": ["submitted"]}]
    assert (2, "regulated-release") in problems({**draft, "steps": reordered})

    # A submission can't be one of several parallel signatures.
    parallel_submission = [
        {
            **steps[0],
            "stages": [
                *steps[0]["stages"],
                {"label": "Second author", "role": ANALYST, "meaning": "authorship"},
            ],
        },
        *steps[1:],
    ]
    assert (0, "parallel-authorship") in problems({**draft, "steps": parallel_submission})

    # A reviewer who needn't be anyone else.
    no_one = [steps[0], {**steps[1], "creator": False, "editors": False, "apart_from": []}]
    assert (1, "signer-undeclared") in problems({**draft, "steps": [*no_one, steps[2]]})

    # Two parallel stages need two different people holding the role.
    roles(world, runner=())
    lonely = with_parallel_review(draft)
    found = check(world, lonely).json()["problems"]
    assert [p["code"] for p in found] == ["cant-staff"]
    assert "Not enough different people in Kinase Atlas" in found[0]["message"]

    # A role nobody here holds.
    roles(world, viewer=(REVIEWER,), runner=(REVIEWER,), admin=())
    found = check(world, draft).json()["problems"]
    assert [(p["step"], p["code"]) for p in found] == [(2, "no-holders")]
    assert found[0]["message"] == (
        "No one in Kinase Atlas holds QA. Give the role to a member on the Members tab first."
    )

    answer = save(world, {**draft, "steps": weaker})
    body = problem(answer, 409, "review_composition_invalid")
    assert [p["code"] for p in body["problems"]] == ["regulated-release"]
    assert not Composition.objects.exists()
    assert pins.chosen(world.project, PURITY).procedure_id == CORE  # type: ignore[union-attr]


def test_saving_needs_a_reason_a_change_and_the_version_read(world: World) -> None:
    regulated(world)
    draft = read(world)["draft"]
    problem(save(world, draft, reason="  "), 409, "refused")
    problem(save(world, draft), 409, "refused")  # nothing changed
    renamed = {**draft, "label": "Regulated QC (SOP-QC-031)"}
    problem(
        save(world, renamed, based_on="iki/core.result_review@2"), 409, "review_composition_changed"
    )
    first = save(world, renamed)
    assert first.status_code == 200, first.content
    assert first.json()["versions"][0]["changes"] == [
        "Renamed the flow “Regulated QC” to “Regulated QC (SOP-QC-031)”."
    ]
    # A second editor working from the plugin's version is told it changed.
    problem(save(world, with_parallel_review(draft)), 409, "review_composition_changed")
    v1 = first.json()["current"]["procedure"]
    second = save(world, with_parallel_review(first.json()["draft"]), based_on=v1)
    assert second.status_code == 200, second.content
    body = second.json()
    assert body["current"]["version"] == 2 and body["current"]["procedure"].endswith("@2")
    assert [v["version"] for v in body["versions"]] == [2, 1]
    assert body["versions"][0]["based_on"] == v1
    # Versions are records: never changed.
    with pytest.raises(ProgrammingError, match="append-only"), transaction.atomic():
        Composition.objects.filter(version=1).update(reason="Tidied up")


def test_who_composes_follows_who_chooses(world: World) -> None:
    regulated(world)
    draft = with_parallel_review(read(world)["draft"])
    viewer = read(world, "viewer")
    assert not viewer["can_edit"]
    assert viewer["why_not"] == "Only Kinase Atlas’s Admins change how its records are reviewed."
    assert check(world, draft, who="editor").status_code == 403
    assert save(world, draft, who="editor").status_code == 403
    # The deployment's default is an Org Admin's, with no default chosen yet.
    default = read(world, "org_admin", project=False)
    assert default["current"] is None and not default["can_edit"]
    assert save(world, draft, who="admin", project=False).status_code == 403


def test_a_read_only_deployment_checks_drafts_but_saves_none(world: World) -> None:
    from django.core.management import call_command

    regulated(world)
    draft = with_parallel_review(read(world)["draft"])
    call_command(
        "read_only_mode", "enable", "--reason", "Validation window", "--operator", "Release eng"
    )
    assert check(world, draft).status_code == 200
    problem(save(world, draft), 409, "deployment_read_only")
    assert not Composition.objects.exists()


def test_a_token_given_another_project_reads_and_changes_none_of_this_ones() -> None:
    from org_world import build_world
    from test_oauth import bearer
    from test_token_reach import elsewhere, everything, token_for

    world = build_world()
    person = everything(world)
    token = token_for(person, projects=[elsewhere(world, person)])
    url = f"/review-compositions/{PURITY}?project={world.project.pk}"
    assert bearer(token, "GET", url, None, None).status_code in (403, 404)
    draft = {"label": "Regulated QC", "steps": []}
    assert bearer(
        token, "POST", url.replace("?", "/check?"), {"draft": draft}, None
    ).status_code in (
        403,
        404,
    )
