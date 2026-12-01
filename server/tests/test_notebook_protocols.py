"""The publication, history and electronic signatures of a controlled notebook method."""

import json
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any

import pytest
from api_client import Api, problem, seen
from django.db import connection
from org_world import World, build_world
from test_notebook_entries import AUTHOR, choose, fixture_file, make, prose, response, section
from test_signatures import begin, ready, signed
from test_states import roles

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.entities import notebooks, protocols, services, states
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid
from iki_server.org.services import Refused
from iki_server.reviews import choices
from iki_server.signatures import services as signing
from iki_server.signatures.models import Signature

pytestmark = pytest.mark.django_db

APPROVER = "iki/core.protocol_approver"
PUBLISHER = "iki/core.protocol_publisher"


@pytest.fixture
def world() -> World:
    world = build_world()
    roles(world, editor=(AUTHOR,), admin=(APPROVER, PUBLISHER), viewer=(PUBLISHER,))
    ready(world)
    choose(world, "author_signed")
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure="iki/core.notebook_protocol_review@1",
        flow="approval",
        binding={"author": AUTHOR, "approver": APPROVER},
    )
    return world


def api(world: World, who: str = "editor") -> Api:
    return Api(world.browser(who))


def family(world: World) -> str:
    answer = response(
        api(world).post(
            "/notebook-protocols", {"project": str(world.project.pk), "title": "Controlled method"}
        ),
        201,
    )
    assert answer["hrid"].startswith("NPT-")
    return str(answer["id"])


def date_in(days: int = 0) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


def step(text: str, *, required: bool = True) -> dict[str, Any]:
    return {"kind": "step", "instruction": text, "required": required}


def draft(
    world: World,
    method: str,
    label: str,
    *,
    days: int = 0,
    body: list[dict[str, Any]] | None = None,
) -> str:
    answer = response(
        api(world).post(
            f"/notebook-protocols/{method}/versions",
            {
                "version": label,
                "effective_from": date_in(days),
                "body": body
                if body is not None
                else [
                    section("Setup"),
                    step("Record the instrument status."),
                    step("Review the log."),
                ],
            },
        ),
        201,
    )
    assert answer["hrid"].startswith("NPV-")
    return str(answer["id"])


def version(ref: str) -> str:
    return f"/notebook-protocol-versions/{ref}"


def current(world: World, ref: str) -> dict[str, Any]:
    return response(api(world).get(version(ref)))


def publish(
    world: World, ref: str, *, who: str = "admin", state: str = "published", reason: str = ""
) -> Any:
    return api(world, who).post(
        version(ref) + "/publication",
        {"state": state, "reason": reason},
        headers=seen(current(world, ref)["revision"]),
    )


def approve(world: World, ref: str) -> None:
    signed(world, "editor", ref, "submitted", field="review")
    signed(world, "admin", ref, "approved", field="review")


def start_with(world: World, ref: str, **changes: Any) -> Any:
    return api(world).post(
        version(ref) + "/start-from",
        {
            "project": str(world.project.pk),
            "title": "Run the method",
            "section_date": date_in(),
            **changes,
        },
    )


def run_url(entry: dict[str, Any]) -> str:
    return f"/notebook-entries/{entry['id']}/protocol-run"


def test_approval_locks_the_method_and_publication_uses_roles_and_signatures(world: World) -> None:
    method = family(world)
    ref = draft(world, method, "1")
    initial = current(world, ref)
    assert initial["review"] == "recorded"
    assert initial["review_procedure"] == "iki/core.notebook_protocol_review@1"
    assert initial["publication"] == "unpublished" and initial["approval_revision"] is None
    assert start_with(world, ref).status_code == 409
    assert "signature" in problem(publish(world, ref), 409, "refused")["detail"]
    # The generic state API has the same guard as the protocol endpoint.
    generic = api(world, "admin").post(
        f"/entities/{ref}/states/publication",
        {"state": "published"},
        headers=seen(initial["revision"]),
    )
    assert generic.status_code == 409
    assert publish(world, ref, who="editor").status_code == 403
    assert (
        api(world)
        .post(
            f"/entities/{ref}/states/review",
            {"state": "approved"},
            headers=seen(initial["revision"]),
        )
        .status_code
        == 409
    )

    blocks = initial["body"]
    blocks[1]["instruction"] = "Read the current instrument status."
    edited = response(
        api(world).patch(version(ref), {"body": blocks}, headers=seen(initial["revision"]))
    )
    assert edited["body"][1]["block_id"] == blocks[1]["block_id"]
    assert edited["body"][1]["instruction"] == blocks[1]["instruction"]
    assert (
        api(world)
        .patch(version(ref), {"version": "2"}, headers=seen(initial["revision"]))
        .status_code
        == 412
    )
    with pytest.raises(Refused):
        begin(world, "admin", ref, "approved", field="review")

    roles(world, editor=(AUTHOR, APPROVER))
    signed(world, "editor", ref, "submitted", field="review")
    with pytest.raises(Refused):
        begin(world, "editor", ref, "approved", field="review")
    signed(world, "admin", ref, "approved", field="review")
    approved = current(world, ref)
    assert approved["review"] == "approved" and not approved["startable"]
    assert start_with(world, ref).status_code == 409
    proof = Signature.objects.get(entity_id=ref, state="approved")
    assert proof.meaning == "approval"
    assert all(check.ok for check in signing.verify(proof))
    assert approved["approval_revision"] == proof.revision + 1 == approved["revision"]
    assert (
        api(world)
        .patch(version(ref), {"version": "edited"}, headers=seen(approved["revision"]))
        .status_code
        == 409
    )

    available = response(publish(world, ref, who="viewer"))
    assert available["startable"] and available["publication"] == "published"
    assert available["approval_revision"] == approved["revision"]
    assert all(check.ok for check in signing.verify(proof))
    listed = response(api(world).get("/notebook-protocols", project_id=str(world.project.pk)))
    assert [item["id"] for item in listed["items"]] == [method]
    versions = response(api(world).get(f"/notebook-protocols/{method}/versions"))
    assert [item["id"] for item in versions["items"] if item["startable"]] == [ref]


def test_only_the_current_effective_version_can_start_and_pins_do_not_move(world: World) -> None:
    method = family(world)
    attachment = fixture_file(world, "image/png", "a")
    body = [
        section("Setup"),
        prose("Read the instructions."),
        {"kind": "image", "image": str(attachment.pk), "caption": "Display"},
        step("Check the display."),
    ]
    first = draft(world, method, "1", days=-1, body=body)
    approve(world, first)
    response(publish(world, first))
    entry = response(start_with(world, first), 201)
    run = response(api(world).get(run_url(entry)))
    pin = run["protocol"]
    assert pin["id"] == first and pin["version"] == "1"
    assert pin["revision"] == current(world, first)["approval_revision"]
    assert pin["body"][2]["image"] == str(attachment.pk)
    assert entry["values"]["body"][3]["block_id"] != pin["body"][3]["block_id"]
    assert run["steps"][0]["block_id"] == pin["body"][3]["block_id"]
    assert pin["newer_version_note"] is None
    assert entry["pinned"][0]["revision"] == pin["revision"]

    future = draft(world, method, "scheduled", days=1)
    approve(world, future)
    assert not response(publish(world, future))["startable"]
    assert "effective date" in problem(start_with(world, future), 409, "refused")["detail"]
    with_note = response(api(world).get(run_url(entry)))
    assert (
        with_note["protocol"]["newer_version_note"]
        == "A newer protocol version has been published."
    )
    response(start_with(world, first), 201)
    response(publish(world, future, state="withdrawn", reason="Replace the scheduled method."))

    second = draft(world, method, "2")
    approve(world, second)
    assert response(publish(world, second))["startable"]
    assert start_with(world, first).status_code == 409
    assert response(api(world).get(run_url(entry)))["protocol"] == with_note["protocol"]

    older = draft(world, method, "earlier effective date", days=-1)
    approve(world, older)
    assert "after its predecessor" in problem(publish(world, older), 409, "refused")["detail"]
    assert publish(world, second, state="withdrawn").status_code == 422
    withdrawn = response(publish(world, second, state="withdrawn", reason="Method withdrawn."))
    assert not withdrawn["startable"] and withdrawn["publication"] == "withdrawn"
    assert start_with(world, second).status_code == 409
    assert start_with(world, first).status_code == 409
    assert publish(world, second).status_code == 409
    assert response(api(world).get(run_url(entry)))["protocol"]["body"] == pin["body"]
    event = AuditEvent.objects.filter(action="entity.state_changed", target_id=second).latest(
        "occurred_at"
    )
    assert event.data["reason"] == "Method withdrawn."


def test_required_outcomes_are_attributed_and_part_of_the_signature(world: World) -> None:
    method = family(world)
    source = draft(
        world,
        method,
        "1",
        body=[
            step("Confirm the reading."),
            step("Record inspection."),
            step("Check note.", required=False),
        ],
    )
    approve(world, source)
    response(publish(world, source))
    entry = response(start_with(world, source), 201)
    url = run_url(entry)
    open_run = response(api(world).get(url))
    first, second, optional = [row["block_id"] for row in open_run["steps"]]
    with pytest.raises(Refused, match="required protocol step"):
        begin(world, "editor", entry["id"], "signed", field="review")
    assert (
        api(world)
        .put(
            f"{url}/steps/{second}",
            {"status": "skipped", "reason": "  "},
            headers=seen(open_run["revision"]),
        )
        .status_code
        == 422
    )
    assert (
        api(world, "viewer")
        .put(f"{url}/steps/{first}", {"status": "done"}, headers=seen(open_run["revision"]))
        .status_code
        == 403
    )

    one = response(
        api(world).put(
            f"{url}/steps/{first}", {"status": "done"}, headers=seen(open_run["revision"])
        )
    )
    assert one["steps"][0]["by"] == str(world.users["editor"].pk)
    assert datetime.fromisoformat(one["steps"][0]["at"]).tzinfo is not None
    stale = api(world).put(
        f"{url}/steps/{second}",
        {"status": "skipped", "reason": "Instrument out of service."},
        headers=seen(open_run["revision"]),
    )
    assert stale.status_code == 412 and stale["ETag"] == f'"{one["revision"]}"'
    two = response(
        api(world, "via_team").put(
            f"{url}/steps/{second}",
            {"status": "skipped", "reason": "  Instrument out of service.  "},
            headers=seen(one["revision"]),
        )
    )
    assert two["steps"][1]["reason"] == "Instrument out of service."
    assert two["steps"][1]["by"] == str(world.users["via_team"].pk)
    assert two["steps"][2]["block_id"] == optional and two["steps"][2]["status"] == "pending"
    assert (
        response(api(world).get(url, revision=open_run["revision"]))["steps"] == open_run["steps"]
    )
    assert AuditEvent.objects.filter(
        action="notebook.protocol_step_recorded",
        target_id=entry["id"],
        actor=world.users["via_team"],
        data__step=second,
    ).exists()

    signed(world, "editor", entry["id"], "signed", field="review")
    proof = Signature.objects.get(entity_id=entry["id"])
    assert all(check.ok for check in signing.verify(proof))
    content = json.loads(proof.content)["values"]
    assert content[protocols.SOURCE][0]["record_id"] == source
    assert content[protocols.STEPS][1]["status"] == "skipped"
    assert content[protocols.STEPS][1]["reason"] == two["steps"][1]["reason"]
    assert content[protocols.STEPS][1]["by"] == two["steps"][1]["by"]
    assert content[protocols.STEPS][1]["at"] == two["steps"][1]["at"]
    after = response(api(world).get(url))
    assert (
        api(world)
        .put(f"{url}/steps/{optional}", {"status": "done"}, headers=seen(after["revision"]))
        .status_code
        == 409
    )


def test_entry_copy_and_generic_actions_do_not_make_or_edit_a_protocol_run(world: World) -> None:
    method = family(world)
    ref = draft(world, method, "1")
    approve(world, ref)
    response(publish(world, ref))
    entry = response(start_with(world, ref), 201)
    target = Entity.objects.get(pk=entry["id"])
    user = world.users["editor"]
    for name in (protocols.SOURCE, protocols.STEPS):
        with pytest.raises(Invalid):
            services.update(
                user, target, {name: []}, expected_revision=target.revision, by_run=True
            )
        with pytest.raises(Invalid):
            services.create(
                user, target.type, world.project, {"title": "Forged", name: []}, by_run=True
            )

    copied = response(
        api(world).post(
            f"/notebook-entries/{target.pk}/revisions/{target.revision}/start-from",
            {"project": str(world.project.pk), "title": "From entry", "section_date": date_in()},
        ),
        201,
    )
    assert copied["values"]["started_from"][0]["record_id"] == entry["id"]
    assert response(api(world).get(run_url(copied)))["protocol"] is None
    assert response(api(world).get(run_url(make(world, title="Regular note"))))["steps"] == []
    assert Revision.objects.filter(entity=target, number=target.revision).exists()


def test_foreign_projects_cannot_read_or_run_the_method(world: World) -> None:
    method = family(world)
    ref = draft(world, method, "1")
    approve(world, ref)
    response(publish(world, ref))
    foreign = build_world("foreign-")
    assert api(foreign).get(version(ref)).status_code == 404
    assert api(foreign).get(f"/notebook-protocols/{method}/versions").status_code == 404
    assert start_with(foreign, ref).status_code == 404
    assert start_with(world, ref, project=str(foreign.project.pk)).status_code == 404


def test_legacy_draft_snapshots_do_not_report_edits_for_new_empty_cells() -> None:
    before = {**section(), "block_id": "original"}
    after = {**before, "instruction": None, "required": None}
    assert notebooks.block_changes([before], [after]) == []


@pytest.mark.django_db(transaction=True)
def test_two_approved_versions_cannot_both_publish_on_the_same_date(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    method = family(world)
    first, second = draft(world, method, "1"), draft(world, method, "2")
    for ref in (first, second):
        approve(world, ref)

    ready_to_publish = Barrier(2)
    condition = protocols._publication_problem

    def check(
        entity: Entity,
        state: str,
        values: Mapping[str, Any],
        user: User | None,
        *,
        lock: bool = False,
    ) -> str | None:
        result = condition(entity, state, values, user, lock=lock)
        if not lock and state == "published":
            assert result is None
            ready_to_publish.wait(timeout=10)
        return result

    def publish_one(ref: str) -> bool:
        try:
            found = Entity.objects.get(pk=ref)
            states.set_state(
                world.users["admin"],
                found,
                "publication",
                "published",
                expected_revision=found.revision,
            )
        except Refused as error:
            assert "after its predecessor" in str(error)
            return False
        finally:
            connection.close()
        return True

    monkeypatch.setattr(protocols, "_publication_problem", check)
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(publish_one, [first, second])) == [False, True]
    assert protocols.current_version(Entity.objects.get(pk=method).pk, world.project.pk) in {
        Entity.objects.get(pk=first).pk,
        Entity.objects.get(pk=second).pk,
    }


def test_research_author_signs_and_publishes_their_own_method(world: World) -> None:
    assert choices.fitting(protocols.VERSION)[protocols.RESEARCH] == ["research", "approval"]
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure=protocols.RESEARCH,
        flow="research",
        binding={"author": AUTHOR, "approver": APPROVER},
    )
    roles(world, admin=(AUTHOR, APPROVER, PUBLISHER))
    ref = draft(world, family(world), "Research 1")
    assert current(world, ref)["review_flow"] == "research"
    assert publish(world, ref, who="editor").status_code == 409
    signed(world, "editor", ref, "signed", field="review")
    assert publish(world, ref, who="admin").status_code == 409
    published = response(publish(world, ref, who="editor"))
    proof = Signature.objects.get(entity_id=ref)
    assert proof.meaning == "authorship"
    assert published["approval_revision"] == proof.revision + 1
    assert published["startable"]
    entry = response(start_with(world, ref), 201)
    assert response(api(world).get(run_url(entry)))["protocol"]["revision"] == proof.revision + 1
