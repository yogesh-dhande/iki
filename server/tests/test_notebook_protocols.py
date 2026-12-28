"""The publication, history and electronic signatures of a controlled notebook method."""

import json
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any
from uuid import UUID

import pytest
from api_client import Api, problem, seen
from django.db import connection
from org_world import World, build_world
from test_notebook_entries import AUTHOR, choose, fixture_file, make, prose, response, section
from test_signatures import begin, ready, second_factor_provider, signed
from test_states import roles

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.entities import notebooks, protocols, services, states
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid
from iki_server.org.models import ProjectMembership, ProjectRole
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


def date_in(days: int = 0) -> str:
    return (datetime.now(UTC).date() + timedelta(days=days)).isoformat()


def step(text: str, *, required: bool = True) -> dict[str, Any]:
    return {"kind": "step", "instruction": text, "required": required}


def version_in(
    label: str, *, days: int = 0, body: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "version": label,
        "effective_from": date_in(days),
        "body": body
        if body is not None
        else [section("Setup"), step("Record the instrument status."), step("Review the log.")],
    }


def protocol(
    world: World, label: str = "1", *, days: int = 0, body: list[dict[str, Any]] | None = None
) -> tuple[str, str]:
    """A protocol and its first version's draft, made together: their IDs."""
    answer = response(
        api(world).post(
            "/notebook-protocols",
            {
                "project": str(world.project.pk),
                "title": "Controlled method",
                "first_version": version_in(label, days=days, body=body),
            },
        ),
        201,
    )
    assert answer["protocol"]["hrid"].startswith("NPT-")
    assert answer["first_version"]["hrid"].startswith("NPV-")
    assert answer["first_version"]["protocol"] == answer["protocol"]["id"]
    return str(answer["protocol"]["id"]), str(answer["first_version"]["id"])


def draft(
    world: World,
    method: str,
    label: str,
    *,
    days: int = 0,
    body: list[dict[str, Any]] | None = None,
) -> str:
    """A later version's draft."""
    answer = response(
        api(world).post(
            f"/notebook-protocols/{method}/versions", version_in(label, days=days, body=body)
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
    method, ref = protocol(world)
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
    listed = response(api(world).get("/notebook-protocols", project=str(world.project.pk)))
    assert [item["id"] for item in listed["items"]] == [method]
    versions = response(api(world).get(f"/notebook-protocols/{method}/versions"))
    assert [item["id"] for item in versions["items"] if item["startable"]] == [ref]


def test_only_the_current_effective_version_can_start_and_pins_do_not_move(world: World) -> None:
    attachment = fixture_file(world, "image/png", "a")
    body = [
        section("Setup"),
        prose("Read the instructions."),
        {"kind": "image", "image": str(attachment.pk), "caption": "Display"},
        step("Check the display."),
    ]
    method, first = protocol(world, "1", days=-1, body=body)
    approve(world, first)
    response(publish(world, first))
    path = version(first) + "/start-from"
    payload = {
        "project": str(world.project.pk),
        "title": "Run the method",
        "section_date": date_in(),
    }
    headers = {"Idempotency-Key": "start"}
    entry = response(api(world).post(path, payload, headers=headers), 201)
    replay = response(api(world).post(path, payload, headers=headers), 201)
    assert replay["id"] == entry["id"] and replay["protocol_start"] == entry["protocol_start"]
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
    _, source = protocol(
        world,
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
    first, second = [row["block_id"] for row in open_run["steps"]]
    optional = open_run["protocol"]["body"][2]["block_id"]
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
    assert two["differences"]["skipped"] == [two["steps"][1]]
    assert (
        api(world)
        .put(f"{url}/steps/{optional}", {"status": "done"}, headers=seen(two["revision"]))
        .status_code
        == 404
    )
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
        .put(f"{url}/steps/{first}", {"status": "done"}, headers=seen(after["revision"]))
        .status_code
        == 409
    )


def test_entry_copy_runs_the_current_protocol_and_generic_actions_cannot_forge_a_pin(
    world: World,
) -> None:
    from test_notebook_capture import row, table

    method, ref = protocol(world, "1", days=-1)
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

    client = api(world)
    checkpoint = response(client.get(f"/notebook-entries/{target.pk}/draft"))
    binding = table(
        row(1250, "Source measurement", "ABL1", 98.5, ["original"]),
        step_id=checkpoint["body"][1]["block_id"],
    )
    response(
        client.patch(
            f"/entities/{target.pk}",
            {"values": {"body": [*checkpoint["body"], {"kind": "table", "table": binding}]}},
            headers=seen(checkpoint["revision"]),
        )
    )
    target.refresh_from_db()
    newer = draft(world, method, "2", body=[step("Check the new display.")])
    approve(world, newer)
    response(publish(world, newer))
    copy_url = f"/notebook-entries/{target.pk}/revisions/{target.revision}"
    preview = response(
        api(world).get(
            copy_url + "/copy-preview", project=str(world.project.pk), section_date=date_in()
        )
    )
    assert preview["protocol"] == {
        "source_version": ref,
        "effective_version": newer,
        "version": "2",
        "changed": True,
    }
    assert "current_effective_protocol" in preview["included"]
    assert "table" in preview["included"] and "table_rows" in preview["omitted"]
    preview_table = preview["body"][0]["table"]
    assert preview_table["rows"] == [] and preview_table["step_id"] is None
    assert [column["field"] for column in preview_table["columns"]] == [
        column["field"] for column in binding["columns"]
    ]
    assert "step_outcomes" in preview["omitted"] and "signatures" in preview["omitted"]
    copied = response(
        api(world).post(
            f"/notebook-entries/{target.pk}/revisions/{target.revision}/start-from",
            {"project": str(world.project.pk), "title": "From entry", "section_date": date_in()},
        ),
        201,
    )
    assert copied["values"]["started_from"][0]["entity_id"] == entry["id"]
    pin = copied["protocol_start"]
    assert pin["entity_id"] == newer and pin["selection"] == "current_effective"
    assert copied["values"]["protocol_version"] == [pin]
    run = response(api(world).get(run_url(copied)))
    assert run["protocol"]["id"] == newer
    reused_table = copied["values"]["body"][-1]["table"]
    assert reused_table["type"] == binding["type"] and reused_table["rows"] == []
    assert reused_table.get("step_id") is None
    assert reused_table["columns"] == binding["columns"]
    assert [row["status"] for row in run["steps"]] == ["pending"]
    assert response(api(world).get(run_url(entry)))["protocol"]["id"] == ref
    assert response(api(world).get(run_url(make(world, title="Regular note"))))["steps"] == []
    assert Revision.objects.filter(entity=target, number=target.revision).exists()


def test_foreign_projects_cannot_read_or_run_the_method(world: World) -> None:
    method, ref = protocol(world)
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
    method, first = protocol(world, "1")
    second = draft(world, method, "2")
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
    assert choices.fitting(protocols.VERSION)[protocols.REVIEW_PROCEDURE] == [
        "research",
        "regulated_qc",
    ]
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure=protocols.REVIEW_PROCEDURE,
        flow="research",
        binding={"author": AUTHOR, "approver": APPROVER},
    )
    roles(world, admin=(AUTHOR, PUBLISHER))
    ref = protocol(world, "Research 1")[1]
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


def test_regulated_protocol_is_authored_as_a_draft_and_run_as_recorded_data(world: World) -> None:
    from test_bundle_entry_history import signed as sign_record
    from test_notebook_entries import QA, REVIEWER

    ready(world, second_factor_provider())
    roles(world, editor=(AUTHOR,), admin=(APPROVER, PUBLISHER, REVIEWER), viewer=(QA,))
    choose(world, "regulated_qc")
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure=protocols.REVIEW_PROCEDURE,
        flow="regulated_qc",
        binding={"author": AUTHOR, "approver": APPROVER},
    )
    client = api(world)
    method, ref = protocol(world, days=-2)
    path = f"/notebook-protocols/{method}"
    can = response(client.get(f"/entities/{ref}"))["can"]
    assert not can.get("correction_reason_required") and can["archive_reason_required"]
    for day, name in ((-1, "Check the display"), (0, "Check the calibration")):
        title = response(client.get(path))
        response(client.patch(path, {"title": name}, headers=seen(title["revision"])))
        changes = version_in(name, days=day, body=[step(name)])
        saved = response(
            client.patch(version(ref), changes, headers=seen(current(world, ref)["revision"]))
        )
        assert saved["version"] == name and saved["effective_from"] == date_in(day)
        assert saved["body"][0]["instruction"] == name

    approve(world, ref)
    response(publish(world, ref))
    entry = response(start_with(world, ref), 201)
    run = response(client.get(run_url(entry)))
    route = f"{run_url(entry)}/steps/{run['steps'][0]['block_id']}"
    deviation = {
        "status": "done_with_deviation",
        "performed": "Used the spare display.",
        "reason": "Primary display unavailable.",
    }
    logged = response(client.put(route, deviation, headers=seen(run["revision"])))
    refusal = client.put(route, {"status": "done"}, headers=seen(logged["revision"]))
    assert (
        problem(refusal, 422, "notebook_reason_required")["causes"][0]["cause"]
        == "recorded_content"
    )

    pending = draft(world, method, "Next", days=1)
    sign_record(Entity.objects.get(pk=pending), world.users["admin"])
    refused = client.patch(
        version(pending), {"version": "Revised"}, headers=seen(current(world, pending)["revision"])
    )
    assert refused.status_code == 422 and b"pending signature" in refused.content


def test_regulated_preset_allows_a_signed_return_and_independent_approval(world: World) -> None:
    ready(world, second_factor_provider())
    choices.choose(
        world.users["admin"],
        project=world.project,
        type_name=protocols.VERSION,
        procedure=protocols.REVIEW_PROCEDURE,
        flow="regulated_qc",
        binding={"author": AUTHOR, "approver": APPROVER},
    )
    roles(world, editor=(AUTHOR, APPROVER))
    ref = protocol(world, "Regulated 1")[1]
    signed(world, "editor", ref, "submitted", field="review")
    with pytest.raises(Refused):
        begin(world, "editor", ref, "approved", field="review")
    assert publish(world, ref).status_code == 409
    with pytest.raises(Refused):
        begin(world, "editor", ref, "recorded", field="review", reason="Withdraw")
    returned = signed(
        world, "admin", ref, "recorded", field="review", reason="Add an equipment check"
    ).signature
    assert returned is not None and returned.meaning == "correction_return"
    assert current(world, ref)["review"] == "recorded"
    signed(world, "editor", ref, "submitted", field="review")
    signed(world, "admin", ref, "approved", field="review")
    assert response(publish(world, ref))["startable"]


def test_steps_keep_exact_ids_and_wording_through_draft_and_entity_writes(world: World) -> None:
    ref = protocol(world, "1", body=[step("Check the display.")] * 2)[1]
    approve(world, ref)
    response(publish(world, ref))
    entry = response(start_with(world, ref), 201)
    client = api(world)
    run = response(client.get(run_url(entry)))
    original, next_original = run["steps"]
    route = f"/notebook-entries/{entry['id']}/draft"
    before = response(client.get(route))
    first, second = before["body"]
    assert first["source_block_id"] == original["block_id"]
    assert second["source_block_id"] == next_original["block_id"]
    assert [first["block_id"], second["block_id"]] == [
        original["entry_block_id"],
        next_original["entry_block_id"],
    ]
    for body in (
        [{**first, "instruction": "Replace the published wording."}, second],
        [second, first],
        [first],
        [{**first, "source_block_id": next_original["block_id"]}, second],
    ):
        problem(
            client.put(
                route, {"edit": before["edit"], "body": body}, headers=seen(run["revision"])
            ),
            422,
            "validation_failed",
        )
        problem(
            client.patch(
                f"/entities/{entry['id']}",
                {"values": {"body": body}},
                headers=seen(run["revision"]),
            ),
            422,
            "validation_failed",
        )
    body = [first, prose("An observation."), second]
    after = response(
        client.put(route, {"edit": before["edit"], "body": body}, headers=seen(run["revision"]))
    )
    response(
        client.post(
            f"/notebook-entries/{entry['id']}/checkpoints",
            {"edit": after["edit"]},
            headers=seen(run["revision"]),
        )
    )
    difference = response(client.get(run_url(entry)))["differences"]["additions"]
    assert len(difference) == 1 and difference[0]["block"]["prose"][0]["text"] == "An observation."
    assert difference[0]["after_step"] == original["block_id"]
    assert difference[0]["before_step"] == next_original["block_id"]


def test_deviation_is_required_and_bulk_done_keeps_it_in_the_signed_content(world: World) -> None:
    ref = protocol(world, "1")[1]
    approve(world, ref)
    response(publish(world, ref))
    entry = response(start_with(world, ref), 201)
    client = api(world)
    url = run_url(entry)
    initial = response(client.get(url))
    path = f"{url}/steps/{initial['steps'][0]['block_id']}"
    deviation = {
        "status": "done_with_deviation",
        "performed": "Used the backup display.",
        "reason": "The primary display was offline.",
    }
    for missing in ("reason", "performed"):
        problem(
            client.put(path, {**deviation, missing: " "}, headers=seen(initial["revision"])),
            422,
            "validation_failed",
        )
    changed = response(client.put(path, deviation, headers=seen(initial["revision"])))
    assert changed["differences"]["deviations"] == [changed["steps"][0]]
    done = response(client.post(f"{url}/finish-steps", {}, headers=seen(changed["revision"])))
    assert done["revision"] == changed["revision"] + 1
    assert done["steps"][0] == changed["steps"][0]
    assert done["steps"][1]["status"] == "done"
    assert done["steps"][1]["reason"] is None and done["steps"][1]["at"]
    assert response(client.post(f"{url}/finish-steps", {}, headers=seen(done["revision"]))) == done
    signed(world, "editor", entry["id"], "signed", field="review")
    proof = Signature.objects.get(entity_id=entry["id"])
    assert all(check.ok for check in signing.verify(proof))
    outcome = json.loads(proof.content)["values"][protocols.STEPS][0]
    assert {key: outcome[key] for key in deviation} == deviation


def test_the_running_project_controls_use_of_shared_publications(world: World) -> None:
    receiving = build_world("receiving-")
    other = build_world("unshared-")
    choose(receiving, "author_signed")
    file = fixture_file(world, "image/png", "d")
    method, ref = protocol(
        world,
        "1",
        body=[
            step("Check the display."),
            {"kind": "image", "image": str(file.pk), "caption": "Display"},
        ],
    )
    approve(world, ref)
    response(publish(world, ref))
    pending = draft(world, method, "2", days=1)
    owner = api(world)
    route = f"/notebook-protocols/{method}"
    # Only the destination's editor can run. It has no access to the owner's drafts.
    assert start_with(receiving, ref).status_code == 404
    shared = response(
        owner.patch(
            route,
            {"sharing": {"scope": "projects", "projects": [str(receiving.project.pk)]}},
            headers=seen(1),
        )
    )
    reader = api(receiving)
    dest = str(receiving.project.pk)
    listed = response(reader.get("/notebook-protocols", project=dest))
    assert [item["id"] for item in listed["items"]] == [method]
    assert listed["items"][0]["sharing"] is None
    assert [
        row["id"] for row in response(reader.get(f"{route}/versions", project=dest))["items"]
    ] == [ref]
    assert reader.get(version(pending), project=dest).status_code == 404
    response(reader.get(version(ref), project=dest))
    response(reader.get(f"/files/{file.pk}"))
    assert (
        api(receiving, "viewer")
        .post(
            version(ref) + "/start-from",
            {"project": dest, "title": "Denied", "section_date": date_in()},
        )
        .status_code
        == 403
    )
    assert reader.patch(version(ref), {"version": "Hacked"}, headers=seen(4)).status_code == 404
    entry = response(start_with(receiving, ref), 201)
    assert entry["owner_project"]["id"] == dest
    assert start_with(other, ref).status_code == 404
    ProjectMembership.objects.create(
        project=other.project, user=world.users["editor"], role=ProjectRole.EDITOR
    )
    assert start_with(world, ref, project=str(other.project.pk)).status_code == 409
    global_scope = response(
        owner.patch(route, {"sharing": {"scope": "deployment"}}, headers=seen(shared["revision"]))
    )
    choose(other, "author_signed")
    response(start_with(other, ref), 201)
    response(owner.patch(route, {"sharing": None}, headers=seen(global_scope["revision"])))
    assert start_with(receiving, ref).status_code == 404
    assert response(reader.get(run_url(entry)))["protocol"]["id"] == ref
    response(reader.get(f"/files/{file.pk}"))


def test_earlier_runs_keep_exact_step_links_from_creation_history(world: World) -> None:
    ref = protocol(world, "1", body=[step("Check the display.")] * 2)[1]
    approve(world, ref)
    response(publish(world, ref))
    publication = current(world, ref)
    source_ids = [block["block_id"] for block in publication["body"]]
    historical_rows = [
        {
            "block_id": source_id,
            "required": True,
            "status": "pending",
            "by": None,
            "at": None,
            "reason": None,
        }
        for source_id in source_ids
    ]
    saved = services.create(
        world.users["editor"],
        notebooks.ENTRY,
        world.project,
        {"title": "Earlier run", "body": [step("Check the display.")] * 2},
        _protocol_run=protocols.RunStart(
            UUID(ref), publication["approval_revision"], historical_rows, frozenset()
        ),
    )
    identifier = str(saved.entity.pk)
    client = api(world)
    copied = response(client.get(f"/notebook-entries/{identifier}/draft"))["body"]
    assert all(block.get("source_block_id") is None for block in copied)
    run = response(client.get(run_url({"id": identifier})))
    assert [(row["block_id"], row["entry_block_id"]) for row in run["steps"]] == list(
        zip(source_ids, (block["block_id"] for block in copied), strict=True)
    )


def test_protocol_title_sharing_and_draft_edits_carry_the_reason_in_a_regulated_project(
    world: World,
) -> None:
    from iki_server.org.services import set_project_regulated

    method, ref = protocol(world)
    client = api(world)
    path = f"/notebook-protocols/{method}"
    assert not response(client.get(path))["correction_reason_required"]
    set_project_regulated(world.project, True, by=world.users["admin"], reason="Quality procedures")
    [row] = client.every(f"{path}/versions")
    assert row["correction_reason_required"]
    for route, changes in ((path, {"title": "Reference method"}), (version(ref), {"version": "2"})):
        original = response(client.get(route))
        assert original["correction_reason_required"]
        headers = seen(original["revision"])
        problem(client.patch(route, changes, headers=headers), 422, "validation_failed")
        reason = "Align with approved naming"
        saved = response(client.patch(route, {**changes, "reason": reason}, headers=headers))
        revision = Revision.objects.get(entity_id=saved["id"], number=saved["revision"])
        assert revision.reason == reason
    problem(
        client.patch(
            path,
            {"sharing": {"scope": "deployment"}},
            headers=seen(response(client.get(path))["revision"]),
        ),
        422,
        "validation_failed",
    )
    shared = response(
        client.patch(
            path,
            {"sharing": {"scope": "deployment"}, "reason": "Everyone needs this method"},
            headers=seen(response(client.get(path))["revision"]),
        )
    )
    problem(
        client.patch(path, {"sharing": None}, headers=seen(shared["revision"])),
        422,
        "validation_failed",
    )
    restricted = response(
        client.patch(
            path,
            {"sharing": None, "reason": "Method under review"},
            headers=seen(shared["revision"]),
        )
    )
    assert (
        Revision.objects.get(entity_id=method, number=restricted["revision"]).reason
        == "Method under review"
    )
