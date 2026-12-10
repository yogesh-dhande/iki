"""Each sample a request sends, on a line of its own (ADR 0335), with the core facility's
own request type: a tube sent alone and a box of tubes, each tube on its own line, pinned to
where it was as it was sent; received or rejected by the core's receipt, worked and failed by
the core, each with its reason; released with the result that covers it; and followed from
both sides and from the sample's own page. A request is delivered once every line is final.
"""

from pathlib import Path
from typing import Any

from api_client import Api, problem
from first_party_dependencies import PLUGINS
from org_world import World
from test_core_facility import (
    DELIVERY,
    PLAIN,
    REQUEST,
    REQUESTER,
    _accept,
    _facility,
    _facility_build,
    _make,
    _report,
    _send,
    _status,
)
from test_plugin_migrations import database, django

from iki_server.accounts.models import User
from iki_server.audit.models import AuditEvent
from iki_server.entities import request_lines, services
from iki_server.entities.models import (
    Entity,
    LineState,
    ProjectLink,
    RequestLine,
    RequestLineEvent,
    RequestLineResult,
)
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.storage import receipts
from iki_server.storage import services as storage

__all__ = ["database"]


def test_each_sample_is_followed_on_its_own_line(tmp_path: Path, database: str) -> None:
    exercise = django(
        _facility_build(tmp_path, database, PLUGINS / "samples"),
        database,
        "-c",
        "import django; django.setup(); from test_request_lines import exercise_lines; "
        "exercise_lines()",
    )
    assert exercise.returncode == 0, exercise.stdout + exercise.stderr


def test_a_request_changed_after_its_sent_adds_and_withdraws_lines(
    tmp_path: Path, database: str
) -> None:
    exercise = django(
        _facility_build(tmp_path, database),
        database,
        "-c",
        "import django; django.setup(); from test_request_lines import exercise_changes; "
        "exercise_changes()",
    )
    assert exercise.returncode == 0, exercise.stdout + exercise.stderr


def _tube(world: World, asking: Project, stock: Entity, name: str) -> Entity:
    return _make(
        world,
        REQUESTER,
        "iki/inventory.Tube",
        asking,
        name=name,
        contents=str(stock.pk),
        amount={"value": 20, "unit": "uL"},
    )


def _lines(api: Api, request: Entity, **query: str) -> dict[str, Any]:
    answer = api.get(f"/entities/{request.hrid}/request/lines", **query)
    assert answer.status_code == 200, answer.content
    body: dict[str, Any] = answer.json()
    return body


def _set(
    api: Api, request: Entity, lines: list[dict[str, Any]], state: str, reason: str = ""
) -> Any:
    return api.post(
        f"/entities/{request.hrid}/request/lines/state",
        {
            "lines": [{"id": line["id"], "revision": line["revision"]} for line in lines],
            "state": state,
            "reason": reason,
        },
    )


def exercise_lines() -> None:
    world, asking = _facility()
    core = world.project
    requester = world.users[REQUESTER]
    stock = _make(world, REQUESTER, "iki/core.Collection", asking, name="ABL1 kinase lysates")
    alone = _tube(world, asking, stock, "ABL1 lysate, clone 4")
    boxed = [_tube(world, asking, stock, f"ABL1 lysate, clone {n}") for n in (7, 9)]
    box = _make(
        world, REQUESTER, "iki/inventory.Box", asking, name="Shipment 12", rows=9, columns=9
    )
    storage.move(
        requester,
        [storage.Wanted(tube, box, at) for tube, at in zip(boxed, ("A1", "A2"), strict=True)],
        reason="Packed for the protein core",
    )
    box.refresh_from_db()
    request = _make(
        world,
        REQUESTER,
        REQUEST,
        asking,
        title="Intact mass of the ABL1 clones",
        tubes=[str(alone.pk), str(box.pk)],
    )
    _send(world, request, PLAIN)

    # A line per tube: the box's at their positions, pinned to the box as it was sent.
    lines = list(RequestLine.objects.filter(request_id=request.pk).order_by("number"))
    assert [(line.number, line.sample_id, line.item_id, line.position) for line in lines] == [
        (1, alone.pk, alone.pk, ""),
        (2, boxed[0].pk, box.pk, "A1"),
        (3, boxed[1].pk, box.pk, "A2"),
    ]
    assert {line.container_revision for line in lines[1:]} == {box.revision}
    assert all(line.state == LineState.EXPECTED and line.by_receipt for line in lines)
    assert RequestLineEvent.objects.filter(line__in=lines, before__isnull=True).count() == 3
    # What the box holds goes with it, for the core to read and report on.
    for tube in boxed:
        link = ProjectLink.objects.get(entity=tube, project=core)
        assert link.via_request_id == request.pk
    # Taking a tube out of the box later leaves what was sent as it was.
    storage.move(requester, [storage.Wanted(boxed[1], None)], reason="Kept one back")
    assert RequestLine.objects.get(sample=boxed[1]).position == "A2"

    asker, service = Api(world.browser(REQUESTER)), Api(world.browser("admin"))
    theirs = _lines(asker, request)
    assert theirs["can_set"] == []
    assert theirs["counts"]["expected"] == 3
    assert [line["position"] for line in theirs["items"]] == ["", "A1", "A2"]
    assert theirs["refs"][str(box.pk)]["hrid"] == box.hrid
    ours = _lines(service, request)
    assert ours["can_set"] == ["received", "rejected", "in_progress", "failed"]
    # Material received with a receipt is checked in by the receipt, not by hand.
    refused = problem(
        _set(service, request, ours["items"][:1], "received"), 422, "validation_failed"
    )
    assert refused["errors"][0]["pointer"] == "#/lines/0/id"
    problem(_set(asker, request, ours["items"][:1], "rejected", "Not ours"), 403, "forbidden")

    # The core receives the box, and rejects the tube that came alone.
    coordinator = world.users["admin"]
    receipt = receipts.start(coordinator, request)
    scanned = receipts.scan(coordinator, receipt, box.hrid)
    assert scanned.found == "matched"
    loose = receipt.lines.get(entity=alone)
    receipts.check(
        coordinator, scanned.receipt, loose.pk, "rejected", note="Lid cracked in transit"
    )
    receipt.refresh_from_db()
    receipt = receipts.describe(
        coordinator,
        receipt,
        handed_over_by="Courier, waybill 4471",
        plan_revision=receipt.plan_revision,
    )
    receipts.complete(
        coordinator, receipt, plan_revision=receipt.plan_revision, keep_in_custody=[scanned.line.pk]
    )
    ours = _lines(service, request)
    assert [(line["state"], line["reason"]) for line in ours["items"]] == [
        ("rejected", "Lid cracked in transit"),
        ("received", ""),
        ("received", ""),
    ]
    assert RequestLineEvent.objects.filter(receipt=receipt).count() == 3

    # Worked, each at the revision read; a stale one changes nothing.
    stale = problem(
        _set(service, request, [{**ours["items"][1], "revision": 1}], "in_progress"),
        422,
        "validation_failed",
    )
    assert stale["errors"][0]["pointer"] == "#/lines/0/revision"
    started = _set(service, request, ours["items"][1:], "in_progress")
    assert started.status_code == 200, started.content
    assert [line["state"] for line in started.json()["lines"]] == ["in_progress"] * 2
    # Sent again after a lost answer: found done, and recorded once.
    events = RequestLineEvent.objects.count()
    again = _set(service, request, ours["items"][1:], "in_progress")
    assert again.status_code == 200, again.content
    assert again.json()["lines"] == started.json()["lines"]
    assert RequestLineEvent.objects.count() == events
    assert AuditEvent.objects.filter(action="request.lines_changed").count() == 2
    unexplained = problem(
        _set(service, request, started.json()["lines"][1:], "failed"), 422, "validation_failed"
    )
    assert unexplained["errors"][0]["pointer"] == "#/reason"
    failed = _set(
        service, request, started.json()["lines"][1:], "failed", "No signal after two injections"
    )
    assert failed.status_code == 200, failed.content
    event = AuditEvent.objects.filter(action="request.lines_changed").latest("id")
    assert event.data["state"] == "failed" and event.data["samples"] == [str(boxed[1].pk)]
    assert {e.project_id for e in AuditEvent.objects.filter(action="request.lines_changed")} == {
        core.pk,
        asking.pk,
    }

    # The first boxed tube's result, released, releases its line, and delivery can follow.
    result = _make(
        world,
        "editor",
        DELIVERY,
        core,
        request=str(request.pk),
        outcome="fulfilled",
        report=_report(core, "intact-mass-clone-7.txt", b"Intact mass 32,114.2 Da"),
        material=str(boxed[0].pk),
    )
    try:
        _status(world, request, "admin", "delivered")
    except Refused as refused_delivery:
        assert "has no returned result yet" in str(refused_delivery)
    else:
        raise AssertionError("delivered before its last sample's result")
    _accept(world, result)
    (released,) = RequestLineResult.objects.filter(result=result)
    assert released.line.sample_id == boxed[0].pk
    assert RequestLine.objects.get(pk=released.line_id).state == LineState.RELEASED
    _status(world, request, "admin", "delivered")
    final = problem(
        _set(service, request, _lines(service, request)["items"][:1], "failed", "x"), 409, "refused"
    )
    assert "delivered" in final["detail"]

    # The asking project follows the tube from its own page.
    sent_in = asker.get(f"/entities/{boxed[0].hrid}/request-lines")
    assert sent_in.status_code == 200, sent_in.content
    (line,) = sent_in.json()["items"]
    assert (line["request"], line["state"], line["service"]["name"]) == (
        str(request.pk),
        "released",
        core.name,
    )
    assert [r["result"] for r in line["results"]] == [str(result.pk)]
    overview = asker.get(f"/entities/{boxed[0].hrid}/overview").json()
    assert [i["id"] for i in overview["sent_in"]["items"]] == [line["id"]]
    # Someone in neither project reads none of it.
    world.users["stranger"] = User.objects.create_user("stranger@example.com", "Stranger")
    stranger = Api(world.browser("stranger"))
    problem(stranger.get(f"/entities/{request.hrid}/request/lines"), 404, "not_found")


def exercise_changes() -> None:
    world, asking = _facility()
    stock = _make(world, REQUESTER, "iki/core.Collection", asking, name="HEK293 pellets")
    first, second = (_tube(world, asking, stock, f"Pellet {n}") for n in (1, 2))
    request = _make(
        world, REQUESTER, REQUEST, asking, title="Proteome of the pellets", tubes=[str(first.pk)]
    )
    _send(world, request, PLAIN)
    request.refresh_from_db()
    services.update(
        world.users[REQUESTER],
        request,
        {"tubes": [str(second.pk)]},
        expected_revision=request.revision,
    )
    lines = list(RequestLine.objects.filter(request_id=request.pk).order_by("number"))
    assert [(line.sample_id, line.state, line.reason) for line in lines] == [
        (first.pk, LineState.WITHDRAWN, request_lines.TAKEN_OFF),
        (second.pk, LineState.EXPECTED, ""),
    ]
    assert lines[1].number == 2
