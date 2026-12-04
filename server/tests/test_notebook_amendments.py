"""A new signed addendum preserves the released notebook revision and its proof."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from typing import Any

import pytest
from api_client import Api, problem, seen
from django.db import connection, connections
from org_world import World
from test_notebook_entries import (
    QA,
    REVIEWER,
    checkpoint,
    choose,
    draft_path,
    make,
    prose,
    response,
)
from test_notebook_entries import world as world
from test_signatures import begin, signed
from test_states import roles

from iki_server.audit.models import AuditEvent
from iki_server.entities import notebook_amendments
from iki_server.entities.models import Entity
from iki_server.org.services import Refused
from iki_server.reviews import pins
from iki_server.signatures import services as signing
from iki_server.signatures.models import Signature
from iki_spec.model import Field
from iki_spec.model import Signature as SignatureSpec

pytestmark = pytest.mark.django_db


def release(world: World) -> tuple[dict[str, Any], Signature]:
    entry = make(world, title="Released observations", body=[prose("Original conclusion")])
    editor = Api(world.browser("editor"))
    draft = editor.get(draft_path(entry) + "/draft").json()
    checkpoint(editor, draft_path(entry), draft, "sign")
    original = signed(world, "editor", entry["id"], "signed", field="review").signature
    assert original is not None
    return entry, original


def test_amendment_needs_a_reason_and_a_fresh_signature_on_the_addendum(world: World) -> None:
    entry, original = release(world)
    original_checks = signing.verify(original)
    assert all(check.ok for check in original_checks)
    original_bytes = original.content, bytes(original.signature), original.document
    editor = Api(world.browser("editor"))
    source = draft_path(entry)
    before = editor.get(f"/entities/{entry['id']}").json()
    headers = seen(before["revision"])
    payload = {
        "title": "Corrected observations",
        "reason": "The control was transposed",
        "body": [prose("Corrected conclusion")],
    }

    problem(
        editor.post(source + "/amendments", {**payload, "reason": "  "}, headers=headers),
        422,
        "validation_failed",
    )
    problem(editor.post(source + "/amendments", payload), 428, "precondition_required")
    problem(editor.post(source + "/amendments", payload, headers=seen(1)), 412, "stale")
    choose(world, "research")
    addendum = response(editor.post(source + "/amendments", payload, headers=headers), 201)
    target = draft_path(addendum)
    chain = response(editor.get(source + "/amendments"))
    assert chain["current"]["id"] == entry["id"]
    assert chain["pending"]["id"] == addendum["id"]
    assert chain["amended_by"] is None
    assert addendum["values"]["review_flow"] == "author_signed"
    assert response(editor.get(target + "/amendments"))["amends"]["revision"] == before["revision"]
    problem(editor.post(source + "/amendments", payload, headers=headers), 409, "amendment_exists")

    problem(
        editor.post(
            f"/entities/{addendum['id']}/states/review",
            {"state": "signed"},
            headers=seen(addendum["revision"]),
        ),
        409,
        "signatures_required",
    )
    draft = response(editor.get(target + "/draft"))
    checkpoint(editor, target, draft, "sign")
    proof = signed(world, "editor", addendum["id"], "signed", field="review").signature
    assert proof is not None and all(check.ok for check in signing.verify(proof))
    evidence = json.loads(proof.content)["values"]
    assert evidence["amendment"][0]["record_id"] == entry["id"]
    assert evidence["amendment"][0]["reason"] == payload["reason"]
    chain = response(editor.get(source + "/amendments"))
    assert chain["pending"] is None
    assert chain["current"] == chain["amended_by"]
    assert chain["current"]["id"] == addendum["id"]
    assert response(editor.get(f"/entities/{entry['id']}"))["values"] == before["values"]
    original.refresh_from_db()
    assert (original.content, bytes(original.signature), original.document) == original_bytes
    assert signing.verify(original) == original_checks
    for action in ("notebook.amendment_started", "notebook.amendment_released"):
        event = AuditEvent.objects.get(action=action)
        assert event.data["source"] == entry["id"]
        assert event.data["amendment"] == addendum["id"]


def test_only_an_editor_of_the_released_entry_can_start_an_amendment(world: World) -> None:
    editor = Api(world.browser("editor"))
    viewer = Api(world.browser("viewer"))
    draft = make(world, title="Still a draft")
    payload = {"title": "Addendum", "reason": "Fix the conclusion"}
    problem(
        editor.post(draft_path(draft) + "/amendments", payload, headers=seen(draft["revision"])),
        409,
        "refused",
    )
    source, proof = release(world)
    href = draft_path(source) + "/amendments"
    condition = seen(proof.revision + 1)
    problem(viewer.post(href, payload, headers=condition), 403, "forbidden")
    addendum = response(editor.post(href, payload, headers=condition), 201)
    with pytest.raises(Refused, match="Write the corrected conclusion"):
        begin(world, "editor", addendum["id"], "signed", field="review")
    problem(
        editor.patch(
            f"/entities/{addendum['id']}",
            {"values": {"amendment": []}},
            headers=seen(addendum["revision"]),
        ),
        422,
        "validation_failed",
    )


def test_a_disabled_pending_signer_does_not_release_the_addendum(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    choose(world, "research")
    existing = pins.field_of

    def two_signatures(entity: Entity, pin: pins.Pin | None = None) -> Field | None:
        field = existing(entity, pin)
        if field is None or "witnessed" not in field.states:
            return field
        state = field.states["witnessed"]
        witness = replace(state.signatures[0], role=REVIEWER)
        approval = SignatureSpec.from_manifest(
            {"meaning": "approval", "role": QA}, plugin="iki/core"
        )
        return replace(
            field,
            states={
                **field.states,
                "witnessed": replace(
                    state,
                    signatures=(witness, approval),
                    set_by=(REVIEWER, QA),
                ),
            },
        )

    monkeypatch.setattr(pins, "field_of", two_signatures)
    source = make(world, title="Two witnesses", body=[prose("Original conclusion")])
    signed(world, "admin", source["id"], "witnessed", field="review")
    released = signed(world, "viewer", source["id"], "witnessed", field="review").signature
    assert released is not None

    editor = Api(world.browser("editor"))
    path = draft_path(source) + "/amendments"
    data = {"title": "Addendum", "reason": "Wrong calculation", "body": [prose("Corrected")]}
    target = response(editor.post(path, data, headers=seen(released.revision + 1)), 201)
    witness = signed(world, "admin", target["id"], "witnessed", field="review").signature
    assert witness is not None and signing.standing([witness])[witness.pk].status == "pending"
    roles(world, runner=(REVIEWER,))
    admin = world.users["admin"]
    admin.is_active = False
    admin.save(update_fields=["is_active"])
    signed(world, "viewer", target["id"], "witnessed", field="review")
    assert signing.standing([witness])[witness.pk].status == "lapsed"
    assert response(editor.get(path))["current"]["id"] == source["id"]

    signed(world, "runner", target["id"], "witnessed", field="review")
    assert response(editor.get(path))["current"]["id"] == target["id"]


@pytest.mark.django_db(transaction=True)
def test_concurrent_starts_have_one_winner(world: World) -> None:
    entry, original = release(world)
    source = Entity.objects.get(pk=entry["id"])
    barrier = Barrier(2)

    def start() -> str:
        try:
            barrier.wait(timeout=10)
            notebook_amendments.start(
                world.users["editor"],
                source,
                original.revision + 1,
                "Fix the conclusion",
                {"title": "Addendum", "body": []},
            )
        except notebook_amendments.AmendmentExists as error:
            return error.code
        finally:
            connections.close_all()
        return "created"

    assert not connection.in_atomic_block
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: start(), range(2)))
    assert sorted(outcomes) == ["amendment_exists", "created"]


def test_search_and_its_csv_report_the_current_conclusion(world: World) -> None:
    from test_search_exports import by_header, download

    source, proof = release(world)
    reader = Api(world.browser("editor"))
    path = draft_path(source) + "/amendments"
    data = {"title": "Addendum", "reason": "Wrong calculation", "body": [prose("Corrected")]}
    amendment = response(reader.post(path, data, headers=seen(proof.revision + 1)), 201)
    fixed = signed(world, "editor", amendment["id"], "signed", field="review").signature
    assert fixed is not None

    query = {"type": "iki/core.NotebookEntry", "q": "Released observations"}
    [hit] = response(reader.post("/entities/search", query))["items"]
    assert hit["id"] == source["id"]
    assert hit["values"]["body"][0]["prose"][0]["text"] == "Original conclusion"
    assert hit["amendment_chain"]["current"] == {
        "id": amendment["id"],
        "revision": fixed.revision + 1,
    }
    [notebook_hit] = response(
        reader.get(f"/projects/{world.project.pk}/notebook/entries", q="Original conclusion")
    )["items"]
    assert notebook_hit["amendment_chain"] == hit["amendment_chain"]
    exported, rows = download(reader, **query)
    assert exported.status_code == 200
    [row] = by_header(rows)
    assert row["UUID"] == source["id"]
    assert (
        row["Amended by"] == row["Current conclusion"] == f"{amendment['id']}@{fixed.revision + 1}"
    )
