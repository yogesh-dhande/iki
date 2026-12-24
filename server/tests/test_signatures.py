"""Electronic signatures under 21 CFR Part 11 (ADR 0126, ADR 0124): a state that needs
``signatures`` is set by signing for it, each signer signing in again at the
identity provider; each signature binds its signer, its meaning and the record's content
at the revision it signs, and verifying it again finds anything changed since."""

import datetime as dt
import json
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.socialaccount.models import SocialAccount
from api_client import Api, problem
from django.core.management import CommandError, call_command
from django.db import connection, transaction
from django.db.utils import ProgrammingError
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from fake_idp import FakeIdP
from org_world import World
from test_api_entities import api_as, create, patch
from test_oauth import bearer, signed_in_token
from test_runs import protein, world
from test_states import ANALYST, QA, REVIEWER, roles

from iki_server.accounts import service_accounts
from iki_server.accounts.models import IdentityProvider, UserSession
from iki_server.audit.models import AuditEvent, RecordCheck
from iki_server.core import backup_health, read_only
from iki_server.core.postgresql import clock
from iki_server.entities import registry, states
from iki_server.entities import services as entity_services
from iki_server.entities.management.commands import verify_records
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid
from iki_server.notifications.models import Notification
from iki_server.org.services import Refused
from iki_server.signatures import proof, services, signing_keys
from iki_server.signatures.models import Acknowledgment, Signature, Signing, Status

pytestmark = pytest.mark.django_db

__all__ = ["world"]  # a fixture, from test_runs

LOT = "acme/protein.Lot"
SAMPLE = "acme/protein.Sample"


# --- The world: an identity provider, people with accounts there, a certification -------------


def provider(issuer: str = "https://idp.example.com/realms/test", **kw: Any) -> IdentityProvider:
    found = IdentityProvider.objects.filter(is_enabled=True).first()
    if found is not None:
        return found
    made = IdentityProvider(
        display_name="Test SSO",
        issuer=issuer,
        client_id=kw.pop("client_id", "iki-test"),
        authorization_endpoint=kw.pop("authorization_endpoint", f"{issuer}/authorize"),
        is_enabled=True,
        enabled_at=timezone.now(),
        **kw,
    )
    made.client_secret = "secret"
    made.save()
    return made


def second_factor_provider() -> IdentityProvider:
    """The fixture provider reports distinct methods for signings of regulated records."""
    found = provider()
    found.signing_assurance = "oidc_amr"
    found.signing_contexts = []
    found.save(update_fields=["signing_assurance", "signing_contexts"])
    return found


def ready(
    world: World, found: IdentityProvider | None = None, *, certify: bool = True
) -> IdentityProvider:
    """Everyone in the world has an account at the identity provider, and the organization
    recorded its certification."""
    found = found or provider()
    for user in world.users.values():
        # uid-editor, or uid-foreign-editor in a second world.
        uid = f"uid-{user.email.partition('@')[0]}"
        SocialAccount.objects.get_or_create(
            user=user, provider=found.provider_id, defaults={"uid": uid}
        )
    if certify and services.certified() is None:
        services.certify(world.users["org_admin"], dt.date(2026, 11, 1), "QA-DOC-0042")
    return found


def lot(world: World, label: str = "LOT A", **values: Any) -> dict[str, Any]:
    made = create(api_as(world, "editor"), world.project, {"label": label, **values}, LOT)
    assert made.status_code == 201, made.content
    body: dict[str, Any] = made.json()
    return body


def evidence(world: World, who: str, **kw: Any) -> services.Evidence:
    found = provider()
    return services.Evidence(
        protocol=kw.pop("protocol", "oidc"),
        issuer=found.issuer,
        subject=kw.pop("subject", f"uid-{world.users[who].email.partition('@')[0]}"),
        authenticated_at=kw.pop("authenticated_at", timezone.now()),
        methods=kw.pop("methods", ("pwd", "otp")),
        context=kw.pop("context", ""),
    )


def begin(
    world: World,
    who: str,
    ref: str,
    state: str,
    *,
    index: int | None = None,
    field: str = "status",
    reason: str = "",
    session: str | None = None,
) -> Signing:
    entity = Entity.objects.get(pk=ref)
    return services.begin(
        world.users[who],
        session or f"session-{who}",
        entity,
        field,
        state,
        index=index,
        expected_revision=entity.revision,
        expected_entry_revision=entity_services.entry_revision(entity),
        reason=reason,
        return_to=f"/entities/{entity.hrid}",
        acknowledge=True,
    )


def signed(world: World, who: str, ref: str, state: str, **kw: Any) -> Signing:
    """Signs as ``who``, as if they signed in again at the identity provider just now."""
    claims = kw.pop("evidence", {})
    signing = begin(world, who, ref, state, **kw)
    done = services.finish(signing, evidence(world, who, **claims))
    assert done.status == Status.SIGNED, done.message
    return done


def standing(world: World, ref: str, who: str = "viewer") -> list[dict[str, Any]]:
    answer = api_as(world, who).get(f"/entities/{ref}/signatures", verify="true")
    assert answer.status_code == 200, answer.content
    body: dict[str, Any] = answer.json()
    assert body["missing"] == []
    signatures: list[dict[str, Any]] = body["signatures"]
    return signatures


def offered(world: World, who: str, ref: str) -> dict[str, dict[str, Any]]:
    """The states the record may be set to by signing, as ``who`` reads it."""
    body = api_as(world, who).get(f"/entities/{ref}").json()
    return {t["to"]: t for t in body["can"]["sign"]}


@pytest.fixture
def lab(world: World) -> World:
    """The editor is an Analyst, the admin a Reviewer and the viewer QA."""
    ready(world)
    roles(world, editor=(ANALYST,), admin=(REVIEWER,), viewer=(QA,))
    return world


# --- What a type declares -----------------------------------------------------------------------


def test_reversals_and_edits_after_unlock_keep_their_reasons(lab: World) -> None:
    from iki_server.entities import states

    ref = lot(lab)["id"]
    entity = Entity.objects.get(pk=ref)
    signed(lab, "editor", ref, "in_review")
    signed(lab, "admin", ref, "approved")
    signed(lab, "viewer", ref, "approved")
    entity.refresh_from_db()
    with pytest.raises(states.NeedsSignatures):
        states.set_state(
            lab.users["admin"],
            entity,
            "status",
            "open",
            expected_revision=entity.revision,
            reason="Review again",
        )
    with pytest.raises(Invalid):
        begin(lab, "editor", ref, "in_review")
    with pytest.raises(Invalid):
        begin(lab, "admin", ref, "open")
    first = signed(lab, "admin", ref, "open", reason="Review again").signature
    assert (
        first is not None
        and json.loads(first.document)["signature"]["label"] == "Reversal of Review"
    )
    final = signed(lab, "viewer", ref, "open", reason="Review again").signature
    assert (
        final is not None
        and json.loads(final.document)["signature"]["label"] == "Reversal of QA approval"
    )
    api = api_as(lab, "editor")
    path = f"/entities/{ref}"
    for label in ("first correction", "second correction"):
        etag = api.get(path)["ETag"]
        body = {"values": {"label": label}}
        refused = api.patch(path, body, headers={"If-Match": etag})
        assert refused.status_code == 422 and refused.json()["errors"][0]["pointer"] == "#/reason"
        changed = api.patch(path, {**body, "reason": label}, headers={"If-Match": etag})
        assert changed.status_code == 200, changed.content
        assert (
            Revision.objects.get(entity=entity, number=changed.json()["revision"]).reason == label
        )


def test_reversal_keeps_the_roles_and_meaning_actually_signed(
    lab: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from django.core.exceptions import PermissionDenied

    ref = lot(lab)["id"]
    signed(lab, "editor", ref, "in_review")
    fields = states.state_fields(LOT)
    original = fields["status"].states["in_review"]
    monkeypatch.setitem(fields["status"].states, "in_review", replace(original, signatures=()))
    with pytest.raises(PermissionDenied):
        begin(lab, "admin", ref, "open", reason="New measurements")
    roles(lab, admin=(REVIEWER, ANALYST))
    reversal = signed(lab, "admin", ref, "open", reason="New measurements").signature
    assert reversal
    doc = json.loads(reversal.document)
    assert doc["change"]["reversal"] and doc["signature"]["roles"] == [ANALYST]
    assert doc["signature"]["label"] == "Reversal of " + original.signatures[0].label
    assert services.manifestation(doc).startswith("Reversed by ")


def test_a_type_says_which_states_are_signed_for(world: World) -> None:
    found = api_as(world, "viewer").get(f"/entity-types/{LOT}").json()
    [status] = [f for f in found["fields"] if f["name"] == "status"]
    by_name = {st["name"]: st for st in status["states"]}
    assert by_name["approved"]["signatures"] == [
        {
            "meaning": "review",
            "meaning_label": "Review",
            "verb": "Reviewed",
            "label": "Review",
            "statement": "I reviewed this record and found it in order.",
            "roles": [REVIEWER],
        },
        {
            "meaning": "approval",
            "meaning_label": "Approval",
            "verb": "Approved",
            "label": "QA approval",
            "statement": "I approve this lot.",
            "roles": [QA],
        },
    ]
    assert by_name["open"]["signatures"] == []
    # What each lab role lets its holders sign is listed with it.
    listed = {r["name"]: r["uses"] for r in api_as(world, "viewer").every("/lab-roles")}
    assert {
        "kind": "signature",
        "owner": LOT,
        "name": "status",
        "description": "sign “QA approval” to set Status to Approved on lots",
    } in listed[QA]


def test_a_signed_state_isnt_set_directly(lab: World) -> None:
    made = lot(lab)
    answer = api_as(lab, "editor").post(
        f"/entities/{made['id']}/states/status",
        {"state": "in_review", "reason": ""},
        headers={"If-Match": f'"{made["revision"]}"'},
    )
    problem(answer, 409, "signatures_required")
    assert "signs in again" in answer.json()["detail"]
    body = api_as(lab, "editor").get(f"/entities/{made['id']}").json()
    [in_review] = [st for st in body["can"]["states"]["status"] if st["name"] == "in_review"]
    assert (in_review["signed"], in_review["allowed"]) == (True, False)
    assert offered(lab, "editor", made["id"])["in_review"]["allowed"] is True
    # Nor through the service, whoever calls it.
    with pytest.raises(states.NeedsSignatures):
        states.set_state(
            lab.users["editor"],
            Entity.objects.get(pk=made["id"]),
            "status",
            "in_review",
            expected_revision=1,
        )


@pytest.mark.parametrize("hold", [False, True], ids=["refuses", "holds"])
def test_a_signed_state_isnt_given_while_a_rule_reading_it_breaks(
    lab: World, monkeypatch: pytest.MonkeyPatch, hold: bool
) -> None:
    """A state is a value the record saves (ADR 0127): nobody signs for one the plugins'
    rules reading it would refuse, nor one that would hold the record, as a signature gives
    no reason to hold it for."""
    from iki_server.entities import checking
    from iki_spec.model import Rule

    rule = Rule(
        name="reviewed_under_its_own_label",
        label="Reviewed under its own label",
        plugin="acme/protein",
        check='record.label != "LOT A"',
        when='record.status == "in_review"',
        message="Give the lot its own label before review.",
        hold=(QA,) if hold else (),
        reads=("label", "status"),
    )
    checks, every = checking.checks_of, checking.rules_of
    monkeypatch.setattr(
        checking, "checks_of", lambda t: (*checks(t), rule) if t == LOT else checks(t)
    )
    monkeypatch.setattr(checking, "rules_of", lambda t: (*every(t), rule) if t == LOT else every(t))
    made = lot(lab)
    [slot] = offered(lab, "editor", made["id"])["in_review"]["signatures"]
    assert slot["why_not"] == "Give the lot its own label before review."
    with pytest.raises(Refused, match="its own label"):
        begin(lab, "editor", made["id"], "in_review", reason="Ready")
    assert Entity.objects.get(pk=made["id"]).revision == made["revision"]
    # Kept, it's signed for.
    editor = api_as(lab, "editor")
    etag = editor.get(f"/entities/{made['id']}")["ETag"]
    relabelled = patch(editor, made["id"], {"values": {"label": "LOT 2026-118"}}, etag)
    assert relabelled.status_code == 200, relabelled.content
    signed(lab, "editor", made["id"], "in_review", reason="Ready")


# --- Signing ------------------------------------------------------------------------------------


def test_one_signature_sets_its_state(lab: World, monkeypatch: pytest.MonkeyPatch) -> None:
    made = lot(lab)
    instant = timezone.now().replace(microsecond=172901)
    monkeypatch.setattr(clock, "now", lambda: instant)
    signing = signed(lab, "editor", made["id"], "in_review", reason="Ready")
    entity = Entity.objects.get(pk=made["id"])
    assert entity.revision == 2
    revision = Revision.objects.get(entity=entity, number=2)
    assert (revision.kind, revision.state_field, revision.state_to) == (
        "state_changed",
        "status",
        "in_review",
    )
    assert revision.signatures == [signing.signature_id]
    assert revision.reason == "Ready"
    [shown] = standing(lab, made["id"])
    assert shown["status"] == "carried" and shown["carried_by"] == 2
    assert shown["revision"] == 1
    assert shown["manifestation"].startswith("Authored by Editor on ")
    assert shown["manifestation"].endswith(" UTC. Meaning: Authorship.")
    assert shown["verification"]["valid"] is True, shown["verification"]
    document = json.loads(shown["document"])
    assert document["change"] == {
        "field": "status",
        "field_label": "Status",
        "from": "open",
        "from_label": "Open",
        "to": "in_review",
        "to_label": "In review",
    }
    assert document["format"] == "iki/signature/v1"
    assert signing.signature_id is not None
    assert Signature.objects.get(pk=signing.signature_id).signed_at == instant
    assert document["signed_at"] == instant.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    assert document["record"]["revision"] == 1
    assert document["signer"] == {
        "id": str(lab.users["editor"].pk),
        "name": "Editor",
        "email": "editor@example.com",
    }
    assert document["authentication"]["methods"] == ["pwd", "otp"]
    assert proof.canonical(document) == shown["document"]
    # The first signature records the signer's acknowledgment (21 CFR 11.100).
    assert Acknowledgment.objects.get(user=lab.users["editor"]).statement == (
        services.ACKNOWLEDGMENT
    )
    actions = list(
        AuditEvent.objects.filter(action__startswith="signature.")
        .order_by("occurred_at")
        .values_list("action", flat=True)
    )
    assert actions[-3:] == ["signature.requested", "signature.acknowledged", "signature.signed"]
    moved = AuditEvent.objects.get(action="entity.state_changed")
    assert moved.data["signatures"] == [str(signing.signature_id)]
    # The revision says it was signed, and by whom.
    history = api_as(lab, "viewer").get(f"/entities/{made['id']}/revisions/2").json()
    [carried] = history["state"]["signatures"]
    assert carried["present"] is True
    assert carried["manifestation"] == shown["manifestation"]


def test_a_state_needs_each_of_its_signatures(lab: World) -> None:
    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review")
    approve = offered(lab, "viewer", made["id"])["approved"]
    assert [s["why_not"] for s in approve["signatures"]] == [
        "It needs someone with the Reviewer role in Kinase Atlas.",
        None,
    ]
    signed(lab, "admin", made["id"], "approved", reason="Data checked")
    entity = Entity.objects.get(pk=made["id"])
    assert entity.revision == 2  # still in review: one signature of two
    assert {s["status"] for s in standing(lab, made["id"])} == {"carried", "pending"}
    approve = offered(lab, "viewer", made["id"])["approved"]
    assert approve["allowed"] is True
    assert approve["signatures"][0]["given"]["signer"]["name"] == "Admin"
    signed(lab, "viewer", made["id"], "approved", reason="Approved for release")
    entity.refresh_from_db()
    assert entity.revision == 3
    last = Revision.objects.get(entity=entity, number=3)
    assert last.state_to == "approved"
    assert len(last.signatures) == 2
    assert last.reason == "Data checked\nApproved for release"
    assert all(s["verification"]["valid"] for s in standing(lab, made["id"]))


def test_each_signature_is_its_own_act(lab: World) -> None:
    """Whether one person may give two of a state's signatures is the plugin's rule: core
    asks only that each is a separate signing, re-authenticated, for its own slot."""
    roles(lab, runner=(REVIEWER, QA))
    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review")
    first = signed(lab, "runner", made["id"], "approved")
    assert first.index == 0
    with pytest.raises(Refused, match="Runner gave it"):
        begin(lab, "runner", made["id"], "approved", index=0)
    second = signed(lab, "runner", made["id"], "approved")
    assert second.index == 1 and second.signature_id != first.signature_id
    assert Entity.objects.get(pk=made["id"]).revision == 3


def test_record_verification_includes_its_current_registry_entry(world: World) -> None:
    api = api_as(world)
    made = protein(api, world.project)
    path = f"/entities/{made['id']}/signatures"
    current = api.get(path, verify="true").json()["current"]
    assert current == {"revision": 1, "entry_revision": 1, "ok": True, "detail": None}
    record = Entity.objects.get(pk=made["id"])
    entry = registry.entry_model(record.type)
    assert entry is not None
    assert entry._default_manager.filter(pk=record.entry_id).update(sequence="MKVAAA") == 1
    assert api.get(path, verify="true").json()["current"] == {**current, "ok": False}


def test_uninstalled_record_type_cannot_be_verified(
    lab: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = lot(lab)
    signing = signed(lab, "editor", made["id"], "in_review")
    api = api_as(lab, "viewer")
    installed = {name: t for name, t in registry.types().items() if name != LOT}
    monkeypatch.setattr(registry, "types", lambda: installed)
    body = api.get(f"/entities/{made['id']}/signatures", verify="true").json()
    current = body["current"]
    assert current["ok"] is None
    assert f"{LOT} isn’t installed" in current["detail"]
    verification = api.get(f"/signatures/{signing.signature_id}/verification").json()
    for result in (verification, body["signatures"][0]["verification"]):
        assert result["current"] == current
        assert result["valid"] is False
        [record] = [check for check in result["checks"] if check["name"] == "record"]
        assert record == {"name": "record", "ok": False, "detail": current["detail"]}

    with pytest.raises(CommandError, match="couldn’t be checked") as error:
        call_command("verify_records")
    assert LOT in str(error.value)
    assert backup_health._record_check(timezone.now()).alert == "records_unavailable"
    assert "failed verification" not in str(error.value)
    event = AuditEvent.objects.get(action="entity.verification_unavailable")
    assert event.target_id == made["id"]
    assert event.data["reason"] == current["detail"]
    alert = Notification.objects.get(kind=event.action)
    assert alert.recipient == lab.users["auditor"]
    assert LOT in alert.body and event.action in alert.path
    assert not AuditEvent.objects.filter(action="entity.verification_failed").exists()
    assert not Notification.objects.filter(kind="entity.verification_failed").exists()


def test_current_values_are_checked_separately_from_what_was_signed(lab: World) -> None:
    made = lot(lab)
    api = api_as(lab, "viewer")
    path = f"/entities/{made['id']}/signatures"
    assert api.get(path, verify="true").json()["current"]["ok"]
    signing = signed(lab, "editor", made["id"], "in_review")
    call_command("verify_records")
    assert not Notification.objects.filter(kind="entity.verification_failed").exists()

    registry.model(LOT)._default_manager.filter(pk=made["id"]).update(label="Owner edit")
    body = api.get(path, verify="true").json()
    assert body["current"] == {"revision": 2, "entry_revision": None, "ok": False, "detail": None}
    verification = api.get(f"/signatures/{signing.signature_id}/verification").json()
    for result in (verification, body["signatures"][0]["verification"]):
        assert result["valid"] is True
        assert result["current"] == body["current"]

    with pytest.raises(CommandError, match=r"1 of .* records failed"):
        call_command("verify_records")
    alert = Notification.objects.get(kind="entity.verification_failed")
    assert alert.recipient == lab.users["auditor"]
    event = AuditEvent.objects.get(action="entity.verification_failed")
    assert event.target_id == made["id"]
    assert event.data == {"revision": 2, "entry_revision": None}


def test_verification_resumes_after_the_last_committed_key(
    lab: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = lot(lab)
    second = lot(lab, label="LOT B")
    registry.model(LOT)._default_manager.filter(pk__in=[first["id"], second["id"]]).update(
        label="Changed"
    )
    monkeypatch.setattr(verify_records, "BATCH", 1)
    from iki_server.entities.consistency import check_current as real

    def stop(keys: Any) -> Any:
        if str(keys[0]) == second["id"]:
            raise RuntimeError("lost worker")
        return real(keys)

    monkeypatch.setattr(verify_records, "check_current", stop)
    with pytest.raises(RuntimeError, match="lost worker"):
        call_command("verify_records")
    progress = RecordCheck.objects.get()
    assert str(progress.last_key) == first["id"] and progress.mismatched == 1
    assert backup_health._record_check(timezone.now()).alert == "records_interrupted"
    events = AuditEvent.objects.filter(action="entity.verification_failed")
    assert events.get().actor_label == "iki-verify-records"
    assert not Notification.objects.filter(kind="entity.verification_failed").exists()
    monkeypatch.setattr(verify_records, "check_current", real)
    with pytest.raises(CommandError, match=r"2 of .* records failed"):
        call_command("verify_records")
    assert events.count() == 2
    assert Notification.objects.filter(kind="entity.verification_failed").count() == 1
    report = backup_health._record_check(timezone.now())
    assert report.alert == "records_mismatch" and "2 mismatched" in report.note
    assert first["id"] not in report.note and second["id"] not in report.note


def test_verification_deadline_fence_and_result_age(
    lab: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import closing

    lot(lab)
    with closing(connection.copy()) as peer, peer.cursor() as other:
        other.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))", [verify_records.LOCK])
        with pytest.raises(CommandError, match="already running"):
            call_command("verify_records")
        other.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", [verify_records.LOCK])
    read_only.set_mode(enabled=True, explanation="Upgrading", operator="Ada")
    with pytest.raises(CommandError, match="fenced"):
        call_command("verify_records")
    read_only.set_mode(enabled=False, explanation="Complete", operator="Ada")
    assert not RecordCheck.objects.exists()
    initial = backup_health._record_check(timezone.now())
    assert initial.state == "pending" and initial.alert is None
    assert initial.note == (
        "The first record check hasn't run yet. It's overdue if it hasn't finished "
        "8 days after Iki was installed."
    )
    later = timezone.now() + dt.timedelta(days=9)
    missed = backup_health._record_check(later)
    assert (missed.state, missed.alert) == ("warning", "records_overdue")
    assert dt.timedelta(hours=4) == verify_records.LIMIT
    with monkeypatch.context() as patcher:
        patcher.setattr(verify_records, "LIMIT", dt.timedelta(0))
        with pytest.raises(CommandError, match="four hours"):
            call_command("verify_records")
    assert RecordCheck.objects.get().interrupted
    call_command("verify_records")
    done = RecordCheck.objects.get()
    assert done.last_success == done.finished_at and done.last_checked > 0
    assert backup_health._record_check(timezone.now()).state == "good"
    assert backup_health._record_check(later).alert == "records_overdue"
    # A hard kill leaves only the database clock at the last batch.
    RecordCheck.objects.update(running=True, advanced_at=timezone.now() - dt.timedelta(minutes=16))
    stalled = backup_health._record_check(timezone.now())
    assert stalled.alert == "records_interrupted" and stalled.at == done.finished_at


def test_a_change_to_the_record_lapses_its_pending_signatures(lab: World) -> None:
    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review")
    signed(lab, "admin", made["id"], "approved")
    api = api_as(lab, "editor")
    etag = api.get(f"/entities/{made['id']}")["ETag"]
    assert api.get(f"/entities/{made['id']}").json()["can"]["edit_reason_required"]
    edit = {"values": {"yield_mg": 12.5}}
    for change in (edit, {"archived": True}):
        refused = problem(patch(api, made["id"], change, etag), 422, "validation_failed")
        assert refused["errors"][0]["pointer"] == "#/reason"
        assert "pending signature" in refused["errors"][0]["detail"]
    assert patch(api, made["id"], {**edit, "reason": "Reweighed"}, etag).status_code == 200
    shown = {s["change"]["to"]: s for s in standing(lab, made["id"])}
    assert shown["approved"]["status"] == "lapsed"
    assert shown["approved"]["verification"]["valid"] is True  # still what it signed
    assert shown["approved"]["verification"]["current"]["ok"]
    approve = offered(lab, "admin", made["id"])["approved"]
    assert approve["signatures"][0]["given"] is None
    assert approve["signatures"][0]["allowed"] is True


def test_a_signer_who_loses_the_role_no_longer_counts(lab: World) -> None:
    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review")
    signed(lab, "admin", made["id"], "approved")
    roles(lab, admin=())
    approve = offered(lab, "viewer", made["id"])["approved"]
    assert approve["signatures"][0]["given"] is None
    assert "no longer hold the Reviewer role" in approve["signatures"][0]["lapsed"]


def test_a_signer_withdraws_a_pending_signature(lab: World) -> None:
    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review")
    signing = signed(lab, "admin", made["id"], "approved")
    path = f"/signatures/{signing.signature_id}/withdrawal"
    assert api_as(lab, "viewer").post(path, {"reason": ""}).status_code == 403
    admin = api_as(lab, "admin")
    blank = problem(admin.post(path, {"reason": "  "}), 422, "validation_failed")
    assert blank["errors"][0]["pointer"] == "#/reason"
    assert "needs a reason" in blank["errors"][0]["detail"]
    answer = admin.post(path, {"reason": "Wrong lot"})
    assert answer.status_code == 200, answer.content
    assert answer.json()["status"] == "withdrawn"
    assert "Wrong lot" in answer.json()["status_detail"]
    problem(api_as(lab, "admin").post(path, {"reason": ""}), 409, "refused")
    # A carried one stays.
    [submitted] = [s for s in standing(lab, made["id"]) if s["change"]["to"] == "in_review"]
    path = f"/signatures/{submitted['id']}/withdrawal"
    problem(api_as(lab, "editor").post(path, {"reason": ""}), 409, "refused")


def test_a_withdrawal_does_not_count_after_another_person_edits(lab: World) -> None:
    made = lot(lab)
    ref = made["id"]
    signed(lab, "editor", ref, "in_review")
    signing = signed(lab, "admin", ref, "approved")
    reviewer = api_as(lab, "admin")
    seen = reviewer.get(f"/entities/{ref}")
    editor = api_as(lab, "editor")
    assert (
        patch(
            editor, ref, {"values": {"yield_mg": 12.5}, "reason": "Reweighed"}, seen["ETag"]
        ).status_code
        == 200
    )
    refused = problem(
        reviewer.post(f"/signatures/{signing.signature_id}/withdrawal", {"reason": "Wrong lot"}),
        409,
        "refused",
    )
    assert "lapsed" in refused["detail"] and "changed" in refused["detail"]
    assert not AuditEvent.objects.filter(action="signature.withdrawn").exists()


def test_a_reason_the_state_requires_is_each_signers(lab: World) -> None:
    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review")
    signed(lab, "admin", made["id"], "approved")
    signed(lab, "viewer", made["id"], "approved")
    with pytest.raises(Invalid):
        begin(lab, "viewer", made["id"], "released")
    signed(lab, "viewer", made["id"], "released", reason="Batch record complete")


def test_the_first_signature_needs_the_acknowledgment(lab: World) -> None:
    made = lot(lab)
    api = api_as(lab, "editor")
    answer = api.post(
        f"/entities/{made['id']}/signatures",
        {
            "field": "status",
            "state": "in_review",
            "reason": "",
            "acknowledge": False,
            "return_to": "/",
        },
        headers={"If-Match": '"1"'},
    )
    body = problem(answer, 422, "validation_failed")
    assert body["errors"][0]["pointer"] == "#/acknowledge"
    me = api.get("/me/signing").json()
    assert me["acknowledged"] is False and me["can_sign"] is True
    assert me["acknowledgment"] == services.ACKNOWLEDGMENT


def test_signing_comes_back_only_to_this_site(lab: World) -> None:
    made = lot(lab)
    for bad in ("https://evil.example.com/", "//evil.example.com/", "/\\evil", "entities"):
        answer = api_as(lab, "editor").post(
            f"/entities/{made['id']}/signatures",
            {"field": "status", "state": "in_review", "acknowledge": True, "return_to": bad},
            headers={"If-Match": '"1"'},
        )
        problem(answer, 422, "validation_failed")


def test_signing_signs_the_revision_its_signer_read(lab: World) -> None:
    made = lot(lab)
    answer = api_as(lab, "editor").post(
        f"/entities/{made['id']}/signatures",
        {"field": "status", "state": "in_review", "acknowledge": True, "return_to": "/"},
        headers={"If-Match": '"7"'},
    )
    problem(answer, 412, "stale")
    # It changed while they signed in again: nothing is signed.
    signing = begin(lab, "editor", made["id"], "in_review")
    api = api_as(lab, "editor")
    assert patch(api, made["id"], {"values": {"yield_mg": 1.0}}, '"1"').status_code == 200
    done = services.finish(signing, evidence(lab, "editor"))
    assert done.status == Status.FAILED
    assert "changed while you were signing in" in done.message
    assert not Signature.objects.exists()


def test_a_signature_names_the_records_its_state_is_set_on(lab: World) -> None:
    """A signed state's evidence (ADR 0333): QA releases the lot on its retained samples.
    The signing page names each, at its revision; the signature names each, with the
    SHA-256 of what that revision holds, and is made only on what its signer was shown."""
    ref = lot(lab)["id"]
    signed(lab, "editor", ref, "in_review")
    signed(lab, "admin", ref, "approved")
    signed(lab, "viewer", ref, "approved")
    editor = lab.users["editor"]

    def sample(values: dict[str, Any]) -> Entity:
        made = entity_services.create(editor, SAMPLE, lab.project, values)
        return Entity.objects.get(pk=made.entity.pk)

    retained = sample({"label": "LOT A retained 1", "lot": ref})
    gone = sample({"label": "LOT A spilled", "lot": ref})
    entity_services.set_archived(editor, gone, True, reason="Spilled before it was stored")
    (samples,) = offered(lab, "viewer", ref)["released"]["evidence"]
    # An archived one isn't among them: its `where` leaves it out.
    assert samples == {
        "name": "samples",
        "label": "Retained samples",
        "description": None,
        "records": [
            {
                "id": str(retained.pk),
                "hrid": retained.hrid,
                "title": retained.hrid,
                "type": SAMPLE,
                "type_label": "Sample",
                "revision": 1,
                "entry_revision": None,
                # A sample has no review to be final in.
                "final": None,
            }
        ],
        "unseen": 0,
    }
    # Another is retained while QA signs in again: it isn't signed on what they were shown.
    signing = begin(lab, "viewer", ref, "released", reason="Batch record complete")
    another = sample({"label": "LOT A retained 2", "lot": ref})
    done = services.finish(signing, evidence(lab, "viewer"))
    assert done.status == Status.FAILED
    assert "the records it's signed on, changed while you were signing in" in done.message
    done = signed(lab, "viewer", ref, "released", reason="Batch record complete")
    assert done.signature is not None
    document = json.loads(done.signature.document)
    assert document["evidence"] == {
        "samples": {
            "label": "Retained samples",
            "records": [
                {
                    "id": str(e.pk),
                    "type": SAMPLE,
                    "hrid": e.hrid,
                    "revision": 1,
                    "entry_revision": None,
                    "content_sha256": proof.sha256(services.canonical_content(e, 1, None)),
                }
                for e in (retained, another)
            ],
            "unseen": 0,
        }
    }
    (released,) = [s for s in standing(lab, ref) if s["change"]["to"] == "released"]
    assert released["evidence"] == [
        {
            "name": "samples",
            "label": "Retained samples",
            "records": [
                {"hrid": e.hrid, "type": SAMPLE, "revision": 1} for e in (retained, another)
            ],
            "unseen": 0,
        }
    ]
    assert released["verification"]["valid"], released["verification"]
    (check,) = [c for c in released["verification"]["checks"] if c["name"] == "evidence"]
    assert check["detail"] == (
        f"{retained.hrid}’s revision 1 and {another.hrid}’s revision 1 still hold what it "
        "was signed on."
    )


# --- Who can't sign -----------------------------------------------------------------------------


def test_no_token_can_sign(lab: World) -> None:
    made = lot(lab)
    _, tokens = signed_in_token(lab, "editor")
    answer = bearer(
        tokens["access_token"],
        "POST",
        f"/entities/{made['id']}/signatures",
        {"field": "status", "state": "in_review", "acknowledge": True, "return_to": "/"},
        {"If-Match": '"1"'},
    )
    body = problem(answer, 403, "cannot_sign")
    assert "no token, app or AI agent" in body["detail"]


def test_certification_requires_an_org_admin_in_person(world: World) -> None:
    from django.core.exceptions import PermissionDenied

    from iki_server.audit import log as audit
    from iki_server.audit.models import Via

    _, tokens = signed_in_token(world, "org_admin", scope="read write admin")
    payload = {"submitted_on": "2026-11-02", "reference": "QA-DOC-7"}
    path = "/signatures/certification"
    answer = bearer(tokens["access_token"], "POST", path, payload)
    assert "by a person" in problem(answer, 403, "forbidden")["detail"]

    agent = audit.AgentInfo(client_id="notebook", client_name="Notebook")
    with (
        audit.using(audit.Context(via=Via.MCP, agent=agent)),
        pytest.raises(PermissionDenied, match="by a person"),
    ):
        services.certify(world.users["org_admin"], dt.date(2026, 11, 2), "QA-DOC-7")
    assert services.certified() is None
    assert not AuditEvent.objects.filter(action="signature.certified").exists()


def test_nobody_signs_before_the_organization_certifies(world: World) -> None:
    ready(world, certify=False)
    roles(world, editor=(ANALYST,))
    made = lot(world)
    with pytest.raises(Refused, match=r"11\.100\(c\)"):
        begin(world, "editor", made["id"], "in_review")
    answer = api_as(world, "org_admin").post(
        "/signatures/certification", {"submitted_on": "2026-11-02", "reference": "QA-DOC-7"}
    )
    assert answer.status_code == 200, answer.content
    assert answer.json()["certification"]["reference"] == "QA-DOC-7"
    assert (
        api_as(world, "admin")
        .post("/signatures/certification", {"submitted_on": "2026-11-02", "reference": "x"})
        .status_code
        == 403
    )
    signed(world, "editor", made["id"], "in_review")


def test_service_accounts_and_the_nameless_cant_sign(lab: World) -> None:
    user = lab.users["editor"]
    user.name = ""
    user.save(update_fields=["name"])
    assert "name" in (services.why_cant_sign(user) or "")
    robot = service_accounts.create("Robot", "", by=lab.users["org_admin"])
    assert "Service accounts" in (services.why_cant_sign(robot) or "")


# --- Signing in again ---------------------------------------------------------------------------


@pytest.fixture
def oidc(lab: World, fake_idp: FakeIdP) -> FakeIdP:
    """The organization signs in at a real (fake) OpenID Connect provider."""
    IdentityProvider.objects.all().delete()
    found = provider(
        fake_idp.issuer,
        client_id=fake_idp.client_id,
        authorization_endpoint=fake_idp.discovery()["authorization_endpoint"],
    )
    found.client_secret = fake_idp.client_secret
    found.save()
    SocialAccount.objects.all().delete()
    ready(lab, found)
    return fake_idp


def start(api: Api, ref: str, state: str, **body: Any) -> dict[str, Any]:
    reviewed = api.get(f"/entities/{ref}")
    entry = reviewed.json()["entry"]
    answer = api.post(
        f"/entities/{ref}/signatures",
        {
            "field": "status",
            "state": state,
            "entry_revision": entry["revision"] if entry else None,
            "acknowledge": True,
            "return_to": f"/entities/{ref}",
            **body,
        },
        headers={"If-Match": reviewed["ETag"]},
    )
    assert answer.status_code == 201, answer.content
    started: dict[str, Any] = answer.json()
    return started


def at_idp(api: Api, idp: FakeIdP, started: dict[str, Any], /, **claims: Any) -> Any:
    """Follows the signing to the provider, signs in there, and returns Iki's answer."""
    go = api.browser.get(started["sign_in_url"])
    assert go.status_code == 302, go.content
    callback = urlsplit(idp.authorize(go["Location"], claims))
    answer = api.browser.get(f"{callback.path}?{callback.query}")
    answer.callback = f"{callback.path}?{callback.query}"  # type: ignore[attr-defined]
    return answer


def test_google_workspace_oidc_cannot_be_used_for_signing(lab: World, oidc: FakeIdP) -> None:
    IdentityProvider.objects.filter(is_enabled=True).update(
        issuer="https://accounts.google.com", google_workspace_domains=["example.com"]
    )
    api = api_as(lab, "editor")
    ref = lot(lab)["id"]
    reviewed = api.get(f"/entities/{ref}")
    answer = api.post(
        f"/entities/{ref}/signatures",
        {
            "field": "status",
            "state": "in_review",
            "reason": "Ready",
            "acknowledge": True,
            "return_to": f"/entities/{ref}",
        },
        headers={"If-Match": reviewed["ETag"]},
    )
    assert answer.status_code == 409, answer.content
    assert (
        "Google Workspace over OpenID Connect can’t be used for Part 11 signing"
        in (answer.json()["detail"])
    )


def test_signing_signs_in_again_at_the_identity_provider(lab: World, oidc: FakeIdP) -> None:
    made = lot(lab)
    api = api_as(lab, "editor")
    started = start(api, made["id"], "in_review", reason="Ready")
    assert started["status"] == "started"
    back = at_idp(api, oidc, started, sub="uid-editor", amr=["pwd", "mfa"], acr="loa2")
    replay = back.callback
    assert back.status_code == 302
    assert back["Location"] == f"/entities/{made['id']}?signing={started['id']}"
    request = oidc.authorizations[-1]
    assert request["prompt"] == "login" and request["max_age"] == "0"
    assert request["login_hint"] == "editor@example.com"
    assert len(request["nonce"]) >= 32 and request["code_challenge_method"] == "S256"
    done = api.get(f"/signings/{started['id']}").json()
    assert done["status"] == "signed", done
    assert done["set"] is True and done["state"] == "in_review"
    [shown] = standing(lab, made["id"])
    assert shown["authentication"]["protocol"] == "oidc"
    assert shown["authentication"]["issuer"] == oidc.issuer
    assert shown["authentication"]["subject"] == "uid-editor"
    assert shown["authentication"]["methods"] == ["pwd", "mfa"]
    assert shown["authentication"]["context"] == "loa2"
    # The session is the one it was: signing in again signs nobody in.
    assert api.get("/me").json()["email"] == "editor@example.com"
    # The provider's answer signs once: again, it's no signing's, and signs nothing.
    assert api.browser.get(started["sign_in_url"]).status_code == 404
    api.browser.get(replay)
    assert Signature.objects.count() == 1
    assert api.get("/me").json()["email"] == "editor@example.com"


@pytest.mark.parametrize(
    ("assurance", "contexts", "claims", "accepted"),
    [
        ("oidc_acr", ["mfa"], {}, False),
        ("oidc_acr", ["mfa"], {"acr": "password", "amr": ["mfa"]}, False),
        ("oidc_acr", ["mfa"], {"acr": "mfa"}, True),
        ("oidc_amr", [], {"amr": ["pwd"]}, False),
        ("oidc_amr", [], {"amr": ["otp"]}, False),
        ("oidc_amr", [], {"amr": ["pwd", "pin"]}, False),
        ("oidc_amr", [], {"amr": ["pwd", "otp"]}, True),
        ("oidc_amr", [], {"amr": ["mfa"]}, True),
        ("entra_acrs", ["c1"], {"acr": "c1"}, False),
        ("entra_acrs", ["c1"], {"acrs": "c1"}, False),
        ("entra_acrs", ["c1"], {"acrs": ["c2", "c1"]}, True),
    ],
)
def test_signing_requires_the_configured_evidence(
    lab: World,
    oidc: FakeIdP,
    assurance: str,
    contexts: list[str],
    claims: dict[str, Any],
    accepted: bool,
) -> None:
    IdentityProvider.objects.filter(is_enabled=True).update(
        signing_assurance=assurance, signing_contexts=contexts
    )
    made = lot(lab)
    api = api_as(lab, "editor")
    started = start(api, made["id"], "in_review")
    at_idp(api, oidc, started, sub="uid-editor", **claims)
    request = oidc.authorizations[-1]
    if assurance == "oidc_acr":
        assert request["acr_values"] == "mfa"
    elif assurance == "oidc_amr":
        assert json.loads(request["claims"]) == {"id_token": {"amr": {"essential": True}}}
    else:
        assert json.loads(request["claims"]) == {
            "id_token": {"acrs": {"essential": True, "value": "c1"}}
        }
    done = api.get(f"/signings/{started['id']}").json()
    if accepted:
        assert done["status"] == "signed", done
        auth = api.get(f"/signatures/{done['signature']}").json()["authentication"]
        assert auth["assurance"] == assurance
        assert auth["authenticated_at"]
        assert auth["context"] == (contexts[0] if contexts else "")
        assert auth["methods"] == claims.get("amr", [])
    else:
        assert done["status"] == "failed", done
        assert "second factor" in done["message"]
        assert not Signature.objects.exists()
        refused = AuditEvent.objects.get(action="signature.failed", data__signing=started["id"])
        assert refused.data["code"] == "weak"
        assert not refused.data["counts"]


def test_re_sign_in_only_copy_and_signature(lab: World, oidc: FakeIdP) -> None:
    made = lot(lab)
    api = api_as(lab, "editor")
    assert api.get("/me/signing").json()["requires_second_factor"] is False
    assert (
        "second factor" not in lab.browser("org_admin").get("/admin/signatures/").content.decode()
    )
    started = start(api, made["id"], "in_review")
    at_idp(api, oidc, started, sub="uid-editor", amr=["pwd"])
    assert "acr_values" not in oidc.authorizations[-1]
    assert "claims" not in oidc.authorizations[-1]
    done = api.get(f"/signings/{started['id']}").json()
    assert done["status"] == "signed", done
    auth = api.get(f"/signatures/{done['signature']}").json()["authentication"]
    assert auth["assurance"] == "re_sign_in"


def test_org_admin_changes_signing_assurance_with_a_reason(lab: World) -> None:
    from org_world import post

    path = "/admin/sign-in/"
    found = IdentityProvider.objects.get(is_enabled=True)
    data = {
        "action": "save_signing_assurance",
        "provider": str(found.pk),
        "signing_assurance": "entra_acrs",
        "signing_contexts": "c1",
        "signing_reason": "Conditional Access requires multifactor authentication",
    }
    assert post(lab.browser("admin"), path, data).status_code == 403
    admin = lab.browser("org_admin")
    assert post(admin, path, {**data, "signing_contexts": "c99"}).status_code == 400
    assert post(admin, path, data).status_code == 302
    found.refresh_from_db()
    assert (found.signing_assurance, found.signing_contexts) == ("entra_acrs", ["c1"])
    changed = AuditEvent.objects.get(action="identity_provider.signing_assurance_changed")
    assert changed.actor_id == lab.users["org_admin"].pk
    assert changed.data == {
        "before": {"mode": "re_sign_in", "contexts": []},
        "after": {"mode": "entra_acrs", "contexts": ["c1"]},
        "reason": data["signing_reason"],
    }
    assert "Iki requires a second factor for signing" in (
        admin.get("/admin/signatures/").content.decode()
    )


def test_sign_in_settings_explain_each_signing_assurance_choice(lab: World) -> None:
    """Each choice says what Iki checks and what the provider must send, described to
    assistive technology, and the page links the guide with each provider's steps."""
    from iki_server.accounts.signing_forms import GUIDE_URL

    page = lab.browser("org_admin").get("/admin/sign-in/").content.decode()
    for value, label, sends in (
        ("re_sign_in", "Signing in again only", "Iki doesn’t check for a second factor"),
        ("oidc_acr", "Second factor required (OpenID Connect acr)", "<code>acr_values</code>"),
        ("oidc_amr", "Second factor required (OpenID Connect amr)", "<code>mfa</code>"),
        (
            "entra_acrs",
            "Second factor required (Microsoft Entra authentication context)",
            "<code>auth_time</code> optional claim",
        ),
    ):
        radio = re.search(rf'<input type="radio"[^>]*value="{value}"[^>]*>', page)
        assert radio is not None, value
        described = re.search(r'aria-describedby="([^"]+)"', radio.group(0))
        assert described is not None, value
        description = re.search(rf'id="{described.group(1)}">(.*?)</span>', page, re.S)
        assert description is not None, value
        assert sends in description.group(1), value
        assert f">{label}</label>" in page
    assert "saml_context" not in page  # an OpenID Connect provider's choices only
    assert "return a fresh <code>auth_time</code> in the ID token" in page
    assert f'href="{GUIDE_URL}"' in page


def test_an_in_flight_request_cannot_use_a_changed_policy(lab: World, oidc: FakeIdP) -> None:
    found = IdentityProvider.objects.get(is_enabled=True)
    found.signing_assurance = "oidc_acr"
    found.signing_contexts = ["mfa"]
    found.save(update_fields=["signing_assurance", "signing_contexts"])
    api = api_as(lab, "editor")
    started = start(api, lot(lab)["id"], "in_review")
    go = api.browser.get(started["sign_in_url"])
    assert go.status_code == 302
    IdentityProvider.objects.filter(pk=found.pk).update(
        signing_assurance="re_sign_in", signing_contexts=[]
    )
    callback = urlsplit(oidc.authorize(go["Location"], {"sub": "uid-editor", "amr": ["pwd"]}))
    api.browser.get(f"{callback.path}?{callback.query}")
    done = api.get(f"/signings/{started['id']}").json()
    assert done["status"] == "failed"
    assert done["message"] == "Signing settings changed. Start signing again."
    assert not Signature.objects.exists()


def test_production_check_flags_re_sign_in_only(lab: World, settings: Any) -> None:
    from django.core.checks import Tags, run_checks

    settings.IKI_ENVIRONMENT = "production"

    def findings() -> list[str]:
        return [
            c.id
            for c in run_checks(
                tags=[Tags.security], include_deployment_checks=True, databases=["default"]
            )
            if c.id == "iki_signatures.W001"
        ]

    assert findings() == ["iki_signatures.W001"]
    IdentityProvider.objects.filter(is_enabled=True).update(
        signing_assurance="oidc_acr", signing_contexts=["mfa"]
    )
    assert not findings()


def test_an_earlier_sign_in_doesnt_sign(lab: World, oidc: FakeIdP) -> None:
    made = lot(lab)
    api = api_as(lab, "editor")
    started = start(api, made["id"], "in_review")
    at_idp(api, oidc, started, sub="uid-editor", auth_time=int(time.time()) - 3600)
    done = api.get(f"/signings/{started['id']}").json()
    assert done["status"] == "failed"
    assert "didn’t make you sign in again" in done["message"]
    started = start(api, made["id"], "in_review")
    at_idp(api, oidc, started, sub="uid-editor", auth_time=None)
    assert "auth_time" in api.get(f"/signings/{started['id']}").json()["message"]
    assert not Signature.objects.exists()
    assert not AuditEvent.objects.filter(action="signature.failed", data__counts=True).exists()


def test_an_answer_to_another_request_doesnt_sign(lab: World, oidc: FakeIdP) -> None:
    made = lot(lab)
    api = api_as(lab, "editor")
    started = start(api, made["id"], "in_review")
    at_idp(api, oidc, started, sub="uid-editor", nonce="someone-elses-nonce")
    done = api.get(f"/signings/{started['id']}").json()
    assert done["status"] == "failed" and "another request" in done["message"]
    assert AuditEvent.objects.get(action="signature.failed").data["counts"] is True


def test_cancelling_at_the_identity_provider_doesnt_count(lab: World, oidc: FakeIdP) -> None:
    made = lot(lab)
    api = api_as(lab, "editor")
    started = start(api, made["id"], "in_review")
    go = api.browser.get(started["sign_in_url"])
    state = parse_qs(urlsplit(go["Location"]).query)["state"][0]
    callback = f"/accounts/oidc/{provider().provider_id}/login/callback/"
    api.browser.get(callback, {"error": "access_denied", "state": state})
    done = api.get(f"/signings/{started['id']}").json()
    assert done["status"] == "cancelled"
    assert AuditEvent.objects.get(action="signature.failed").data["counts"] is False


def test_a_signing_is_only_its_starters_in_their_session(lab: World, oidc: FakeIdP) -> None:
    made = lot(lab)
    started = start(api_as(lab, "editor"), made["id"], "in_review")
    # The same person in another browser, and someone else, can't take it on.
    assert lab.browser("editor").get(started["sign_in_url"]).status_code == 404
    assert lab.browser("admin").get(started["sign_in_url"]).status_code == 404
    assert api_as(lab, "admin").get(f"/signings/{started['id']}").status_code == 404
    assert lab.browser("editor").get("/accounts/signing/not-a-uuid/").status_code == 404


def test_someone_else_signing_in_locks_signing_after_three_tries(lab: World, oidc: FakeIdP) -> None:
    made = lot(lab)
    api = api_as(lab, "editor")
    for attempt in range(3):
        started = start(api, made["id"], "in_review")
        at_idp(api, oidc, started, sub="uid-admin")
        done = api.get(f"/signings/{started['id']}").json()
        if attempt < 2:
            assert done["status"] == "failed" and "Someone else signed in" in done["message"]
    editor = lab.users["editor"]
    alerts = Notification.objects.filter(recipient=lab.users["org_admin"])
    assert alerts.filter(kind="signature.attempt_refused").count() == 3
    assert alerts.filter(kind="signature.locked").count() == 1
    assert Notification.objects.filter(recipient=editor, kind="signature.locked").exists()
    assert services.locked_out(editor)
    assert not UserSession.objects.filter(user=editor).exists()
    assert "locked" in (services.why_cant_sign(editor) or "")
    # An Org Admin unlocks it, saying why; nobody else can.
    path = f"/users/{editor.pk}/signing/unlock"
    why = {"reason": "Their colleague signed at their desk by mistake; spoke to both."}
    assert api_as(lab, "admin").post(path, why).status_code == 403
    assert api_as(lab, "org_admin").post(path, why).status_code == 204
    assert not services.locked_out(editor)
    problem(api_as(lab, "org_admin").post(path, why), 409, "refused")
    signed(lab, "editor", made["id"], "in_review")


def test_org_admins_certify_and_unlock_in_settings(world: World) -> None:
    """Admin → Electronic signatures: the certification (21 CFR 11.100(c)), who's locked out, and
    the keys. Org Admins act there; Auditors read it."""
    from org_world import post

    from iki_server.signatures import alerts

    ready(world, certify=False)
    admin = world.browser("org_admin")
    page = admin.get("/admin/signatures/").content.decode()
    assert "Nobody can sign until an Org Admin records" in page
    # A date to come is refused, as the service refuses it.
    later = (timezone.localdate() + dt.timedelta(days=2)).isoformat()
    refused = post(
        admin,
        "/admin/signatures/",
        {"action": "certify", "submitted_on": later, "reference": "QA-DOC-9"},
    )
    assert "It was sent on or before today." in refused.content.decode()
    assert services.certified() is None
    done = post(
        admin,
        "/admin/signatures/",
        {"action": "certify", "submitted_on": "2026-11-01", "reference": "QA-DOC-9"},
    )
    assert done.status_code == 302
    assert services.certified() is not None
    # Locked signing, and its unlocking.
    editor = world.users["editor"]
    alerts.lock(editor, 3)
    alert = Notification.objects.get(recipient=world.users["org_admin"], kind="signature.locked")
    assert alert.path == "/admin/signatures/"
    page = admin.get("/admin/signatures/").content.decode()
    assert "Unlock Editor’s signing" in page
    reader = world.browser("auditor").get("/admin/signatures/").content.decode()
    assert "QA-DOC-9" in reader and "Unlock Editor" not in reader
    # Not without saying why.
    unsaid = post(admin, "/admin/signatures/", {"action": "unlock", "user": str(editor.pk)})
    assert services.locked_out(editor)
    assert "Say why it’s safe to unlock" in admin.get(unsaid["Location"]).content.decode()
    post(
        admin,
        "/admin/signatures/",
        {"action": "unlock", "user": str(editor.pk), "reason": "Mistyped account at the IdP."},
    )
    assert not services.locked_out(editor)
    unlocked = AuditEvent.objects.get(action="signature.unlocked", target_id=str(editor.pk))
    assert unlocked.data == {"reason": "Mistyped account at the IdP."}


def test_nobody_unlocks_their_own_signing(world: World) -> None:
    """21 CFR 11.300(d): someone may have been trying to sign as them, so another Org
    Admin finds out who before it's unlocked; the page doesn't offer it to them."""
    from org_world import post

    from iki_server.accounts.models import User
    from iki_server.org.models import OrgRole, OrgRoleAssignment
    from iki_server.signatures import alerts

    ready(world)
    me = world.users["org_admin"]
    alerts.lock(me, 3)
    why = {"reason": "It was me, mistyping"}
    path = f"/users/{me.pk}/signing/unlock"
    said = problem(api_as(world, "org_admin").post(path, why), 403, "forbidden")
    assert "Another Org Admin unlocks your signing" in said["detail"]
    # A session of theirs, signed in again after the lock ended the others.
    browser = world.browser("org_admin")
    page = browser.get("/admin/signatures/").content.decode()
    assert "Another Org Admin unlocks yours." in page
    assert f"Unlock {me.name or me.email}’s signing" not in page
    post(browser, "/admin/signatures/", {"action": "unlock", "user": str(me.pk), **why})
    assert services.locked_out(me)
    assert not AuditEvent.objects.filter(action="signature.unlocked").exists()
    other = User.objects.create_user(email="second-admin@example.com", name="Second Admin")
    OrgRoleAssignment.objects.create(user=other, role=OrgRole.ORG_ADMIN)
    services.unlock(other, me, "Spoke to them: they mistyped their IdP account")
    assert not services.locked_out(me)


@pytest.mark.parametrize("scope", ["read write admin", "admin"])
def test_no_token_or_agent_unlocks_signing(world: World, scope: str) -> None:
    """Unlocking someone's signing is a person's act, as signing is: an Org Admin's
    token can't, nor an agent acting for them, whatever its scopes."""
    from iki_server.signatures import alerts

    ready(world)
    editor = world.users["editor"]
    alerts.lock(editor, 3)
    _, tokens = signed_in_token(world, "org_admin", scope=scope)
    path = f"/users/{editor.pk}/signing/unlock"
    refused = bearer(tokens["access_token"], "POST", path, {"reason": "Checked with them"})
    assert refused.status_code == 403, refused.content
    assert services.locked_out(editor)
    assert not AuditEvent.objects.filter(action="signature.unlocked").exists()
    # The person, in the web app, can.
    done = api_as(world, "org_admin").post(path, {"reason": "Checked with them"})
    assert done.status_code == 204, done.content


def test_an_unlock_says_why(world: World) -> None:
    from iki_server.signatures import alerts

    ready(world)
    editor = world.users["editor"]
    alerts.lock(editor, 3)
    path = f"/users/{editor.pk}/signing/unlock"
    org_admin = api_as(world, "org_admin")
    assert org_admin.post(path, {"reason": "   "}).status_code == 422
    assert org_admin.post(path).status_code == 422
    assert services.locked_out(editor)


@pytest.mark.parametrize("academic", [False, True], ids=["legacy", "academic"])
def test_saml_signing_forces_authentication(lab: World, saml_idp: Any, academic: bool) -> None:
    from fake_saml_idp import FakeSamlIdP, _cert_b64

    from iki_server.accounts.saml import SUBJECT_ID

    scope = "campus.example.edu"

    IdentityProvider.objects.all().delete()
    SocialAccount.objects.all().delete()
    found = IdentityProvider.objects.create(
        protocol="saml",
        display_name="Test SAML",
        issuer=saml_idp.entity_id,
        authorization_endpoint=saml_idp.sso_url,
        saml_certificate=_cert_b64(saml_idp.cert),
        saml_scopes=[scope] if academic else [],
        is_enabled=True,
        enabled_at=timezone.now(),
    )
    ready(lab, found)
    editor_uid = f"subject-id:editor@{scope}" if academic else "editor@example.com"
    SocialAccount.objects.filter(user=lab.users["editor"]).update(uid=editor_uid)
    made = lot(lab)
    api = api_as(lab, "editor")

    def sign(**kw: Any) -> dict[str, Any]:
        started = start(api, made["id"], "in_review")
        go = api.browser.get(started["sign_in_url"])
        assert go.status_code == 302, go.content
        request = FakeSamlIdP.read_request(go["Location"])
        assert request.force_authn is True
        assert request.contexts == tuple(IdentityProvider.objects.get(pk=found.pk).signing_contexts)
        name_id = kw.pop("name_id", "editor@example.com")
        if academic:
            subject = f"{name_id.split('@')[0]}@{scope}"
            kw["attributes"] = {SUBJECT_ID: subject}
            name_id = "generated-transient"
        response = saml_idp.respond(request, name_id=name_id, **kw)
        acs = api.browser.post(
            "/accounts/saml/sso/acs/",
            {"SAMLResponse": response, "RelayState": request.relay_state},
            HTTP_ORIGIN="https://idp.example.com",
        )
        assert acs.status_code == 302, acs.content
        back = api.browser.get(urlsplit(acs["Location"]).path)
        assert back.status_code == 302, back.content
        assert back["Location"].endswith(f"?signing={started['id']}")
        body: dict[str, Any] = api.get(f"/signings/{started['id']}").json()
        return body

    old = dt.datetime.now(dt.UTC) - dt.timedelta(hours=2)
    assert "didn’t make you sign in again" in sign(authn_instant=old)["message"]
    assert "Someone else" in sign(name_id="admin@example.com")["message"]
    assert sign(tamper=True)["status"] == "failed"
    mfa = "https://refeds.org/profile/mfa"
    IdentityProvider.objects.filter(pk=found.pk).update(
        signing_assurance="saml_context", signing_contexts=[mfa]
    )
    refused = sign()
    assert refused["status"] == "failed"
    assert "second factor" in refused["message"]
    assert not Signature.objects.exists()
    failed = AuditEvent.objects.get(action="signature.failed", data__signing=refused["id"])
    assert failed.data["code"] == "weak"
    done = sign(authn_context=mfa)
    assert done["status"] == "signed", done
    [shown] = standing(lab, made["id"])
    assert shown["authentication"]["protocol"] == "saml"
    assert shown["authentication"]["context"] == mfa
    assert shown["authentication"]["assurance"] == "saml_context"
    assert api.get("/me").json()["email"] == "editor@example.com"


# --- Verifying ----------------------------------------------------------------------------------


@contextmanager
def past_the_triggers() -> Iterator[Any]:
    """As a database superuser who turns the triggers off: what nothing in Iki can do."""
    with connection.cursor() as cursor:
        cursor.execute("SET session_replication_role = replica")
        try:
            yield cursor
        finally:
            cursor.execute("SET session_replication_role = DEFAULT")


def _failed(ref: str, world: World) -> dict[str, str]:
    body = api_as(world, "viewer").get(f"/entities/{ref}/signatures", verify="true").json()
    return {
        c["name"]: c["detail"]
        for s in body["signatures"]
        for c in s["verification"]["checks"]
        if not c["ok"]
    }


def test_changing_signed_history_in_sql_is_found(lab: World) -> None:
    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review")
    table = Entity.objects.get(pk=made["id"])
    from iki_server.entities.values import shape

    history = shape(LOT).parts[0].history._meta.db_table
    with past_the_triggers() as cursor:
        cursor.execute(
            f'UPDATE "{history}" SET label = %s WHERE entity_id = %s AND revision = 1',  # noqa: S608 - a test's own table name
            ["LOT B", table.pk],
        )
    failed = _failed(made["id"], lab)
    assert list(failed) == ["record"]
    assert "`label` changed" in failed["record"]


def test_moving_a_signature_to_another_record_is_found(lab: World) -> None:
    made, other = lot(lab), lot(lab, "LOT C")
    signing = signed(lab, "editor", made["id"], "in_review")
    with past_the_triggers() as cursor:
        cursor.execute(
            "UPDATE iki_signature SET entity_id = %s WHERE id = %s",
            [other["id"], signing.signature_id],
        )
    failed = _failed(other["id"], lab)
    assert "row" in failed and "record" in failed["row"]
    body = api_as(lab, "viewer").get(f"/entities/{made['id']}/signatures").json()
    assert body["missing"] == [
        f"Revision 2 was made with signature {signing.signature_id}, which signed another "
        "record or revision."
    ]


def test_changing_what_was_signed_breaks_the_signature(lab: World) -> None:
    made = lot(lab)
    signing = signed(lab, "editor", made["id"], "in_review")
    assert signing.signature is not None
    found = signing.signature
    document = json.loads(found.document)
    document["signature"]["meaning_label"] = "Approval"
    with past_the_triggers() as cursor:
        cursor.execute(
            "UPDATE iki_signature SET document = %s WHERE id = %s",
            [proof.canonical(document), found.pk],
        )
    assert "signature" in _failed(made["id"], lab)


def test_a_deleted_signature_is_missed(lab: World) -> None:
    made = lot(lab)
    signing = signed(lab, "editor", made["id"], "in_review")
    with past_the_triggers() as cursor:
        cursor.execute("DELETE FROM iki_signing")
        cursor.execute("DELETE FROM iki_signature WHERE id = %s", [signing.signature_id])
    body = api_as(lab, "viewer").get(f"/entities/{made['id']}/signatures").json()
    assert body["missing"] == [
        f"Revision 2 was made with signature {signing.signature_id}, which is gone."
    ]


def test_missing_signatures_are_listed_in_revision_order(
    lab: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = lot(lab)["id"]
    first = signed(lab, "editor", ref, "in_review")
    second = signed(lab, "admin", ref, "approved")
    signed(lab, "viewer", ref, "approved")
    with past_the_triggers() as cursor:
        cursor.execute("DELETE FROM iki_signing")
        cursor.execute(
            "DELETE FROM iki_signature WHERE id IN (%s, %s)",
            [first.signature_id, second.signature_id],
        )
    # Force an unordered query to return the later change first, regardless of the plan.
    monkeypatch.setattr(Revision._meta, "ordering", ["-number"])
    body = api_as(lab, "viewer").get(f"/entities/{ref}/signatures").json()
    assert body["missing"] == [
        f"Revision 2 was made with signature {first.signature_id}, which is gone.",
        f"Revision 3 was made with signature {second.signature_id}, which is gone.",
    ]


def test_a_key_this_deployment_doesnt_trust_fails(lab: World) -> None:
    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review")
    signing_keys.rotate()
    # A retired key still verifies what it signed.
    assert _failed(made["id"], lab) == {}
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM iki_signing")
        cursor.execute("UPDATE iki_signing_key SET private_encrypted = 'x'")
    signing_keys._private.cache_clear()
    assert "key" in _failed(made["id"], lab)


def test_the_signing_key_command_prints_and_rotates_keys(lab: World) -> None:
    from io import StringIO

    made = lot(lab)
    signed(lab, "editor", made["id"], "in_review")
    out = StringIO()
    call_command("signing_key", stdout=out)
    [first] = out.getvalue().splitlines()
    assert first.startswith("test=ed25519:") and first.endswith("signing now")
    out = StringIO()
    call_command("signing_key", "--operator", "Ada", "--rotate", stdout=out, stderr=StringIO())
    public = out.getvalue().strip().removeprefix("test=")
    assert signing_keys.current()[0].public == public
    rotated = AuditEvent.objects.get(action="signature.key_rotated")
    assert (rotated.via, rotated.actor_label) == ("cli", "Ada")
    assert rotated.data["key"] == public
    assert rotated.data["retired"] == [first.split("=")[1].split()[0]]
    # What the old key signed still verifies; the next signature is the new key's.
    assert _failed(made["id"], lab) == {}
    signed(lab, "admin", made["id"], "approved")
    assert Signature.objects.filter(key=public).count() == 1


def test_signatures_are_append_only(lab: World) -> None:
    made = lot(lab)
    signing = signed(lab, "editor", made["id"], "in_review")
    for statement in (
        "UPDATE iki_signature SET meaning = 'approval'",
        "DELETE FROM iki_signature_acknowledgment",
        "UPDATE iki_signature_certification SET reference = 'x'",
        "DELETE FROM iki_signature",
    ):
        with pytest.raises(ProgrammingError, match="append-only"), transaction.atomic():
            connection.cursor().execute(statement)
    assert signing.signature is not None
    signing.signature.refresh_from_db()
    assert signing.signature.meaning == "authorship"


def test_only_readers_see_signatures(lab: World) -> None:
    made = lot(lab)
    signing = signed(lab, "editor", made["id"], "in_review")
    for path in (
        f"/entities/{made['id']}/signatures",
        f"/signatures/{signing.signature_id}",
        f"/signatures/{signing.signature_id}/verification",
    ):
        assert api_as(lab, "outsider").get(path).status_code == 404, path
        assert api_as(lab, "viewer").get(path).status_code == 200, path


# --- History --------------------------------------------------------------------------------------


def _history_queries(lab: World, ref: str, cycles: int) -> int:
    """Signs the lot into review and sends it back ``cycles`` times, then counts the queries
    a page of its revisions takes."""
    for _ in range(cycles):
        signed(lab, "editor", ref, "in_review")
        signed(lab, "admin", ref, "open", reason="More data")
    api = api_as(lab, "viewer")
    with CaptureQueriesContext(connection) as queries:
        answer = api.get(f"/entities/{ref}/revisions", limit=100)
    assert answer.status_code == 200, answer.content
    items = answer.json()["items"]
    changed = [i for i in items if i["kind"] == "state_changed"]
    assert len(changed) == Revision.objects.filter(entity_id=ref, kind="state_changed").count()
    assert all(s["present"] for i in changed for s in i["state"]["signatures"])
    return len(queries)


def test_a_page_of_signed_history_takes_as_many_queries_however_long_it_is(lab: World) -> None:
    """Its state changes' type and signatures are found for the whole page at once."""
    roles(lab, admin=(REVIEWER, ANALYST))
    made = lot(lab)
    few = _history_queries(lab, made["id"], 1)
    assert _history_queries(lab, made["id"], 6) == few


def test_a_shared_fact_predicts_the_pending_signature_on_another_record(world: World) -> None:
    from test_bundle_entry_history import signed as sign_record

    from iki_server.org.models import Project, ProjectMembership, ProjectRole

    admin = world.users["admin"]
    other = Project.objects.create(team=world.team, name="Binding")
    ProjectMembership.objects.create(project=other, user=admin, role=ProjectRole.ADMIN)
    api = api_as(world, "admin")
    first = protein(api, world.project)
    second = protein(api, other)
    record = Entity.objects.get(pk=first["id"])
    assert (
        record.entry_id is not None
        and record.entry_id == Entity.objects.get(pk=second["id"]).entry_id
    )
    sign_record(record, admin)
    path = f"/entities/{second['id']}"
    shown = api.get(path)
    assert shown.json()["can"]["edit_reason_required"]
    assert not shown.json()["can"].get("archive_reason_required")
    change = {"values": {"ec_number": "1.2.3.4"}}
    refused = problem(patch(api, second["id"], change, shown["ETag"]), 422, "validation_failed")
    assert refused["errors"][0]["pointer"] == "#/reason"
    saved = patch(api, second["id"], {**change, "reason": "New characterization"}, shown["ETag"])
    assert saved.status_code == 200, saved.content
    assert not api.get(path).json()["can"].get("edit_reason_required")


def test_pending_signatures_are_checked_by_action_batch_and_workflow_launch(world: World) -> None:
    from test_bundle_entry_history import signed as sign_record
    from test_runs import launch, launch_each
    from test_workflows import start

    from iki_server.runs.models import ActionRun, WorkflowRun

    api = api_as(world)
    query = protein(api, world.project, "kit")["id"]
    target = protein(api, world.project, "met")["id"]
    sign_record(Entity.objects.get(pk=query), world.users["admin"])
    inputs = {"query": query, "target": target}
    for answer in (
        launch(api, world.project, {"protein": query}),
        launch_each(api, world.project, [target, query], reason=" "),
        start(api, world, inputs),
    ):
        errors = problem(answer, 422, "validation_failed")["errors"]
        assert errors[0]["pointer"] == "#/reason"
        assert "pending signature" in errors[0]["detail"]
    assert not ActionRun.objects.exists() and not WorkflowRun.objects.exists()
    launched = start(api, world, inputs, reason="Repeat after calibration")
    assert launched.status_code == 201, launched.content
    assert ActionRun.objects.get().change_reason == "Repeat after calibration"
