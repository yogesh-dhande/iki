"""Guards on setting a record's state (ADR 0128): allowed moves, four eyes, a person rather
than an agent, and conditions across state fields, each refusing with its message."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from api_client import problem
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from org_world import World
from test_api_entities import api_as
from test_rules import BATCH, _bsl3, _proteins, change, made, purged
from test_runs import world
from test_signatures import begin, evidence, ready, signed
from test_states import ANALYST, QA, REVIEWER, put, roles, set_

from iki_server.accounts import service_accounts
from iki_server.audit import log as audit
from iki_server.audit.models import Via
from iki_server.entities import guards, states
from iki_server.entities.models import Entity
from iki_server.org import permissions
from iki_server.org import services as org_services
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.plugins.models import HistoryChange
from iki_server.signatures import services as signing
from iki_server.signatures.models import Status
from iki_spec.model import Guard

pytestmark = pytest.mark.django_db

__all__ = ["world"]  # a fixture, from test_runs


def offered(world: World, who: str, ref: str, field: str = "status") -> dict[str, Any]:
    body = api_as(world, who).get(f"/entities/{ref}").json()
    return {s["name"]: (s["why_not"], s["guard"]) for s in body["can"]["states"][field]}


def test_a_type_says_its_states_guards(world: World) -> None:
    found = api_as(world, "viewer").get(f"/entity-types/{BATCH}").json()
    status = next(f for f in found["fields"] if f["name"] == "status")
    approved = next(s for s in status["states"] if s["name"] == "approved")
    assert [g["name"] for g in approved["guards"]] == ["reviewed", "four_eyes", "a_person"]
    assert approved["guards"][0]["check"] == 'state.from == "in_review"'


def test_a_guard_says_which_state_a_state_follows(world: World) -> None:
    roles(world, editor=(ANALYST,), admin=(REVIEWER,))
    batch = made(world, {"result": "fail"})
    assert offered(world, "admin", batch["id"])["approved"] == (
        "A batch is approved from In review.",
        "reviewed",
    )
    body = problem(put(world, "admin", batch["id"], "status", "approved"), 409, "guard_refused")
    assert (body["detail"], body["guard"]) == ("A batch is approved from In review.", "reviewed")
    set_(world, "editor", batch["id"], "status", "in_review")
    assert offered(world, "admin", batch["id"])["approved"] == (None, None)
    assert set_(world, "admin", batch["id"], "status", "approved")["locked"]


def test_whoever_submitted_it_doesnt_approve_it(world: World) -> None:
    roles(world, editor=(ANALYST, REVIEWER), admin=(REVIEWER,))
    batch = made(world, {"name": "L-7"})
    set_(world, "editor", batch["id"], "status", "in_review")
    why = "You submitted L-7 for review, so someone else approves it."
    assert offered(world, "editor", batch["id"])["approved"] == (why, "four_eyes")
    body = problem(put(world, "editor", batch["id"], "status", "approved"), 409, "guard_refused")
    assert body["guard"] == "four_eyes"
    # Sent back and submitted again by someone else, the latest submission counts.
    set_(world, "admin", batch["id"], "status", "in_testing")
    roles(world, admin=(REVIEWER, ANALYST))
    set_(world, "admin", batch["id"], "status", "in_review")
    assert set_(world, "editor", batch["id"], "status", "approved")["locked"]


def test_a_service_account_doesnt_approve_its_own_submission(world: World) -> None:
    """Four eyes holds for a service account as for a person: the actor is whoever the
    change is recorded as made by."""
    admin = world.users["org_admin"]
    bridge = service_accounts.create("LIMS bridge", "Posts instrument results.", by=admin)
    membership = ProjectMembership.objects.create(
        project=world.project, user=bridge, role=ProjectRole.EDITOR
    )
    org_services.set_lab_roles(membership, {ANALYST, REVIEWER}, by=admin)
    permissions.forget(bridge)
    batch = Entity.objects.get(pk=made(world, {"name": "L-9"})["id"])
    states.set_state(bridge, batch, "status", "in_review", expected_revision=batch.revision)
    batch.refresh_from_db()
    with pytest.raises(states.GuardRefused, match="You submitted L-9 for review") as refused:
        states.set_state(bridge, batch, "status", "approved", expected_revision=batch.revision)
    assert refused.value.guard == "four_eyes"
    batch.refresh_from_db()
    assert states.values_of(batch)["status"] == "in_review" and not batch.locked_by
    # Someone else approves it.
    roles(world, admin=(REVIEWER,))
    assert set_(world, "admin", str(batch.pk), "status", "approved")["locked"]


def test_a_guard_reads_another_state_field(world: World) -> None:
    roles(world, editor=(ANALYST,), admin=(QA,))
    batch = made(world, {"result": "pass", "purity": 95.0})
    set_(world, "admin", batch["id"], "custody", "quarantined")
    assert offered(world, "admin", batch["id"])["released"] == (
        "It's quarantined, so it isn't released.",
        "not_quarantined",
    )
    set_(world, "admin", batch["id"], "custody", "in_lab")
    assert set_(world, "admin", batch["id"], "status", "released")["values"]["status"] == "released"


def test_a_guard_sees_who_changed_a_field_since_the_latest_state_entry(world: World) -> None:
    roles(world, editor=(ANALYST,), admin=(ANALYST, REVIEWER))
    batch = made(world, {"purity": 95})
    ref = batch["id"]
    entity = Entity.objects.select_related("owner_project").get(pk=ref)
    field = states.state_fields(BATCH)["status"]
    check = Guard(
        name="independent",
        check=(
            'edits.status.in_testing.all(e, !("purity" in e.fields) || e.by != actor.person)'
            " && size(edits.status.certified) == 0"
        ),
        message="Another person must review this value.",
    )
    reviewed = replace(field.states["approved"], guards={check.name: check})

    def allowed(who: str) -> bool:
        return not guards.refusals(world.users[who], entity, "status", [reviewed], {})

    # Creation counts. Re-sending an equal measurement while editing another field does not.
    assert not allowed("editor")
    assert allowed("admin")
    assert change(world, ref, {"purity": 95, "name": "Amended"}, who="admin").status_code == 200
    assert allowed("admin")
    # Even after a different editor restores the old value, both people edited this revision.
    assert change(world, ref, {"purity": 96}, who="admin").status_code == 200
    assert change(world, ref, {"purity": 95}, who="editor").status_code == 200
    set_(world, "editor", ref, "status", "in_review")
    assert not allowed("admin")
    assert not allowed("editor")
    # The guard looks back to the latest entry, including after a return to the same state.
    set_(world, "admin", ref, "status", "in_testing")
    assert allowed("admin")
    assert allowed("editor")


def test_a_guard_tracks_an_edit_across_a_field_rename(world: World) -> None:
    ref = made(world, {})["id"]
    assert change(world, ref, {"well": "A1"}, who="admin").status_code == 200
    entity = Entity.objects.select_related("owner_project").get(pk=ref)
    # The revision retains the old name after a migration renames the history column.
    HistoryChange.objects.create(
        plugin="acme/protein",
        kind=HistoryChange.Kind.RENAME,
        part=BATCH,
        name="well",
        to="plate",
        # A deploy may have started before the edit it subsequently renamed.
        made_at=timezone.now() - timedelta(days=1),
    )
    check = Guard(
        name="independent",
        check='edits.status.in_testing.all(e, !("plate" in e.fields) || e.by != actor.person)',
        message="Someone else must review this plate.",
    )
    state = states.state_fields(BATCH)["status"].states["approved"]
    reviewed = replace(state, guards={check.name: check})
    assert "approved" in guards.refusals(world.users["admin"], entity, "status", [reviewed], {})
    assert "approved" not in guards.refusals(
        world.users["editor"], entity, "status", [reviewed], {}
    )


def test_an_edit_window_starts_at_the_records_actual_initial_state(world: World) -> None:
    roles(world, editor=(ANALYST,))
    ref = made(world, {"purity": 95})["id"]
    entity = Entity.objects.get(pk=ref)
    # Later the manifest changed the default for new records.
    fields = {"status": replace(states.state_fields(BATCH)["status"], initial="released")}
    for current in ["in_testing", "in_review"]:
        if current == "in_review":
            set_(world, "editor", ref, "status", current)
        history, edits = guards._history(entity, fields, {"status": current}, with_edits=True)
        assert history["status"][0]["to"] == "in_testing"
        assert edits["status"]["released"] == []
        assert "purity" in edits["status"]["in_testing"][0]["fields"]


def test_a_guard_over_a_list_reads_every_member(world: World) -> None:
    """A release is refused for its 201st protein as for its first."""
    roles(world, editor=(ANALYST,), admin=(QA,))
    listed = _proteins(world, 201)
    batch = made(world, {"result": "pass", "purity": 95.0, "proteins": listed})
    assert offered(world, "admin", batch["id"])["released"] == (None, None)
    # Found BSL-3 since: rules aren't checked again, but releasing it is.
    _bsl3(world, Entity.objects.get(pk=listed[200]))
    assert offered(world, "admin", batch["id"])["released"] == (
        "A batch of a BSL-3 protein isn't released.",
        "proteins_not_bsl3",
    )
    body = problem(put(world, "admin", batch["id"], "status", "released"), 409, "guard_refused")
    assert body["guard"] == "proteins_not_bsl3"


def test_a_guard_reading_a_record_of_a_purged_plugin_refuses_and_says_why(world: World) -> None:
    """A protein kept as a tombstone of a purged plugin (ADR 0092) can't be read: releasing
    is refused, naming the field, rather than worked out on the rest."""
    roles(world, editor=(ANALYST,), admin=(QA,))
    listed = _proteins(world, 2)
    batch = made(world, {"result": "pass", "purity": 95.0, "proteins": listed})
    purged(listed[1])
    assert offered(world, "admin", batch["id"])["released"] == (
        "A batch of a BSL-3 protein isn't released. (It couldn’t be checked: proteins refers "
        "to 1 record it can’t read, so it isn’t worked out on the rest.)",
        "proteins_not_bsl3",
    )
    body = problem(put(world, "admin", batch["id"], "status", "released"), 409, "guard_refused")
    assert body["guard"] == "proteins_not_bsl3"


def test_a_guard_that_cant_be_worked_out_refuses(world: World) -> None:
    roles(world, admin=(QA,))
    batch = made(world, {"purity": 95.0})
    # `when` holds (it has a purity), and its result is empty: no pass, no release.
    assert offered(world, "admin", batch["id"])["released"] == (
        "Only a batch that passed is released.",
        "passed",
    )


def test_a_guard_can_keep_agents_from_a_state(world: World) -> None:
    roles(world, editor=(ANALYST,), admin=(REVIEWER,))
    batch = made(world, {})
    set_(world, "editor", batch["id"], "status", "in_review")
    entity = Entity.objects.select_related("owner_project").get(pk=batch["id"])
    f = states.state_fields(BATCH)["status"]
    agent = audit.AgentInfo(client_id="cli-1", client_name="Lab bot")
    with audit.using(audit.Context(via=Via.MCP, oauth_client="Lab bot", agent=agent)):
        found = guards.refusals(
            world.users["admin"], entity, "status", [f.states["approved"]], {"status": "in_review"}
        )
    assert found["approved"].guard.name == "a_person"
    assert found["approved"].message == "A person approves it, not an agent."


def test_a_guard_isnt_checked_for_someone_without_the_role(world: World) -> None:
    batch = made(world, {})
    why, guard = offered(world, "viewer", batch["id"])["approved"]
    assert guard is None and why is not None and "Reviewer role" in why


# --- A state set by signing for it (ADR 0126) ---------------------------------------------------


def signable(world: World, who: str, ref: str) -> list[str | None]:
    """Why ``who`` may not give each of the signatures that certify the batch."""
    body = api_as(world, who).get(f"/entities/{ref}").json()
    found = next(t for t in body["can"]["sign"] if t["to"] == "certified")
    return [s["why_not"] for s in found["signatures"]]


def status(world: World, ref: str) -> str:
    found: str = api_as(world, "viewer").get(f"/entities/{ref}").json()["values"]["status"]
    return found


def test_a_signed_states_guards_are_checked_at_each_signature(world: World) -> None:
    """With its signer acting, and the signatures given so far: nobody signs a change a
    guard refuses, and the plugin says whether one person may give two."""
    ready(world)
    roles(world, editor=(ANALYST,), admin=(REVIEWER, QA), viewer=(QA,))
    batch = made(world, {"result": "fail"})
    passed = "Only a batch that passed is certified."
    assert signable(world, "admin", batch["id"]) == [passed, passed]
    with pytest.raises(Refused, match=passed):
        begin(world, "admin", batch["id"], "certified")
    assert change(world, batch["id"], {"result": "pass"}).status_code == 200
    signed(world, "admin", batch["id"], "certified", index=0)
    other = "You gave one of its signatures, so someone else gives the other."
    assert signable(world, "admin", batch["id"])[1] == other
    assert signable(world, "viewer", batch["id"])[1] is None
    with pytest.raises(Refused, match=other):
        begin(world, "admin", batch["id"], "certified", index=1)
    signed(world, "viewer", batch["id"], "certified")
    assert status(world, batch["id"]) == "certified"


def test_the_last_signature_checks_the_guards_again(world: World) -> None:
    """Two signings started at once each pass at their start; the one finished second is
    checked again, under the record's lock, and its guard refuses it."""
    ready(world)
    roles(world, admin=(REVIEWER, QA))
    batch = made(world, {"result": "pass"})
    second = begin(world, "admin", batch["id"], "certified", index=1, session="tab-2")
    signed(world, "admin", batch["id"], "certified", index=0)
    done = signing.finish(second, evidence(world, "admin"))
    assert done.status == Status.FAILED
    assert done.message == "You gave one of its signatures, so someone else gives the other."
    assert status(world, batch["id"]) == "in_testing"


# --- A page of records ----------------------------------------------------------------------------


def _batches(world: World, start: int, stop: int) -> list[str]:
    """Batches as a lab has them: some held for review, some in review (sent by either of
    two people), some edited since, some half certified, some quarantined."""
    made_ = []
    for i in range(start, stop):
        purity, result = ((80.0, "fail"), (95.0, "pass"), (None, None))[i % 3]
        # Out of its specification, it's saved with why, and held for review.
        why = {"hold_reason": "As measured on the SEC; retest booked."} if purity == 80.0 else {}
        ref = made(world, {"name": f"L-{i}", "purity": purity, "result": result}, **why)["id"]
        if i % 2:
            set_(world, ("editor", "admin")[i % 4 == 1], ref, "status", "in_review")
        if i % 5 == 0:
            assert change(world, ref, {"plate": f"P-{i}"}, **why).status_code == 200
        if i % 6 == 1:
            # Half certified: its review signature given, its QA approval to come.
            signed(world, "editor", ref, "certified", index=0)
        if i % 7 == 0:
            set_(world, "admin", ref, "custody", "quarantined")
        made_.append(ref)
    return made_


def _page_queries(world: World, refs: list[str]) -> int:
    """Counts the queries a reviewer's page of the batches takes, and checks each row says
    what the reviewer can do as its own page does, and as a search's page does."""
    api = api_as(world, "admin")
    with CaptureQueriesContext(connection) as queries:
        page = api.get("/entities", type=BATCH, limit=100)
    # Counted now: a later request clears the connection's log of them.
    count = len(queries)
    assert page.status_code == 200, page.content
    rows = {row["id"]: row for row in page.json()["items"]}
    assert set(rows) == set(refs)
    found = api.post("/entities/search", {"type": BATCH, "limit": 100})
    assert found.status_code == 200, found.content
    for row in found.json()["items"]:
        assert row["can"] == rows[row["id"]]["can"], row["hrid"]
    for ref in refs:
        alone = api.get(f"/entities/{ref}").json()
        assert rows[ref]["can"] == alone["can"], alone["hrid"]
    return count


def test_a_page_of_guarded_records_takes_as_many_queries_however_long_it_is(
    world: World,
) -> None:
    """Each row's states, holds and guards are worked out for the whole page at once, and
    each row says what its own page does: which states it may be set to and signed for,
    and why not."""
    ready(world)
    roles(world, editor=(ANALYST, REVIEWER), admin=(ANALYST, REVIEWER, QA))
    refs = _batches(world, 0, 2)
    few = _page_queries(world, refs)
    refs += _batches(world, 2, 50)
    assert _page_queries(world, refs) == few
