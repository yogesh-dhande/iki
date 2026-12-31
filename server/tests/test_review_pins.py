"""The server pins each reviewed record's procedure when it's created (ADR 0302) and enforces
the procedure's compiled guards (ADR 0301).

The fixture's Purity check says what it needs of a procedure. Core's result review and
the fixture lab's own two-person SOP both fit it. A project's Admin chooses one, or the
deployment's default applies, or the record is refused. A release case's findings follow
the procedure the case was opened under.
"""

import dataclasses
import json
from typing import Any

import pytest
from api_client import problem
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, migrations, transaction
from org_world import World
from test_api_entities import api_as, create
from test_runs import world
from test_signatures import begin, ready, second_factor_provider, signed
from test_states import ANALYST, QA, REVIEWER, roles

from iki_server.accounts.models import IdentityProvider
from iki_server.audit.models import AuditEvent
from iki_server.entities import registry, requests, services, states
from iki_server.entities.models import Entity, Request, Revision, RevisionKind
from iki_server.entities.values import shape
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.org.services import Refused
from iki_server.plugins import integrity
from iki_server.reviews import choices, pins, sync
from iki_server.reviews.models import Choice, Procedure
from iki_spec import procedures

pytestmark = pytest.mark.django_db

__all__ = ["world"]  # a fixture, from test_runs

PURITY = "acme/protein.PurityCheck"
CASE = "acme/protein.ReleaseCase"
FINDING = "acme/protein.CaseFinding"
ACTION = "acme/protein.CorrectiveAction"
CHECK = "acme/protein.EffectivenessCheck"
CORE = "iki/core.result_review@1"
LAB = "acme/protein.two_person@1"
BINDING = {"analyst": ANALYST, "reviewer": REVIEWER, "qa": QA}


def choose(
    world: World,
    flow: str,
    *,
    type_name: str = PURITY,
    procedure: str = CORE,
    binding: dict[str, str] | None = None,
    project: bool = True,
    reason: str = "",
    who: str | None = None,
) -> Any:
    query = f"?project={world.project.pk}" if project else ""
    who = who or ("admin" if project else "org_admin")
    return api_as(world, who).put(
        f"/review-choices/{type_name}{query}",
        {
            "procedure": procedure,
            "flow": flow,
            "binding": BINDING if binding is None else binding,
            "reason": reason,
        },
    )


def chosen(world: World, flow: str, **kw: Any) -> dict[str, Any]:
    if flow == "regulated_qc":
        second_factor_provider()
    answer = choose(world, flow, **kw)
    assert answer.status_code == 200, answer.content
    body: dict[str, Any] = answer.json()
    return body


def purity(world: World, who: str = "editor", **values: Any) -> Any:
    return create(api_as(world, who), world.project, {"purity": 98.2, **values}, PURITY)


def made(world: World, **values: Any) -> dict[str, Any]:
    answer = purity(world, **values)
    assert answer.status_code == 201, answer.content
    body: dict[str, Any] = answer.json()
    return body


def pin(ref: str) -> tuple[str, str] | None:
    found = pins.pin_of(Entity.objects.get(pk=ref))
    return (found.procedure, found.flow) if found else None


def offered(world: World, who: str, ref: str) -> dict[str, str | None]:
    """The review states ``who`` is offered, each with why they can't move it there: a
    signed state's why from its signatures, which are how it's set."""
    can = api_as(world, who).get(f"/entities/{ref}").json()["can"]
    signing = {s["to"]: s["why_not"] for s in can["sign"] if s["field"] == "review"}
    return {
        s["name"]: signing.get(s["name"], s["why_not"]) if s["signed"] else s["why_not"]
        for s in can["states"]["review"]
    }


#: How an independence guard refuses someone (ADR 0301).
SOMEONE_ELSE = "It must be signed by someone other than"


def test_a_record_isnt_made_until_its_procedure_is_chosen(world: World) -> None:
    body = problem(purity(world), 409, "procedure_not_chosen")
    assert body["detail"] == (
        "Purity check has no review procedure in Kinase Atlas. A project Admin chooses one "
        "in Project settings → Starters, from “Purity checks”."
    )
    assert not Entity.objects.filter(type=PURITY).exists()


def test_the_deployment_default_is_an_org_admins_with_a_reason(world: World) -> None:
    assert choose(world, "research", project=False, who="admin").status_code == 403
    refused = problem(choose(world, "research", project=False), 409, "refused")
    assert refused["errors"] == {"reason": [refused["detail"]]} or "Say why" in refused["detail"]
    body = chosen(world, "research", project=False, reason="SOP-QA-001 applies site-wide.")
    assert body["default"]["flow"] == "research"
    event = AuditEvent.objects.get(action="review.default_set")
    assert event.data["reason"] == "SOP-QA-001 applies site-wide."
    assert event.data["binding"] == BINDING
    # A project that hasn't chosen follows it.
    assert pin(made(world)["id"]) == (CORE, "research")


def test_each_record_keeps_the_procedure_it_was_made_under(world: World) -> None:
    chosen(world, "research", project=False, reason="Site default.")
    project = chosen(world, "regulated_qc")
    assert project["effective"]["flow"] == "regulated_qc"
    first = made(world)
    assert pin(first["id"]) == (CORE, "regulated_qc")
    assert first["values"]["review"] == "recorded"
    assert first["values"]["review_flow"] == "regulated_qc"
    chosen(world, "research")
    second = made(world)
    assert pin(second["id"]) == (CORE, "research")
    assert pin(first["id"]) == (CORE, "regulated_qc")
    assert list(offered(world, "editor", first["id"])) == ["submitted", "reviewed", "released"]
    assert list(offered(world, "editor", second["id"])) == ["signed_off"]
    # Clearing the project's choice leaves the deployment's for new records.
    api_as(world, "admin").post(f"/review-choices/{PURITY}/clear?project={world.project.pk}", {})
    assert pin(made(world)["id"]) == (CORE, "research")
    assert Choice.objects.filter(project=world.project).count() == 2


def test_no_one_gives_or_changes_a_pin(world: World) -> None:
    chosen(world, "research")
    body = problem(purity(world, review_flow="record_only"), 422, "validation_failed")
    assert {e["pointer"]: e["detail"] for e in body["errors"]}["#/values/review_flow"].startswith(
        "is set by Iki when the record is created"
    )
    ref = made(world)["id"]
    entity = Entity.objects.get(pk=ref)
    api = api_as(world, "editor")
    etag = api.get(f"/entities/{ref}")["ETag"]
    answer = api.patch(
        f"/entities/{ref}", {"values": {"review_flow": "record_only"}}, headers={"If-Match": etag}
    )
    assert answer.status_code in (409, 422), answer.content
    assert pin(ref) == (CORE, "research")
    # The database refuses a state the record's flow doesn't have.
    model = registry.model(PURITY)
    with pytest.raises(IntegrityError), transaction.atomic():
        model._default_manager.filter(pk=entity.pk).update(review="released")


def test_a_procedure_that_doesnt_fit_the_type_is_refused(world: World) -> None:
    body = problem(choose(world, "record_only"), 409, "refused")
    assert body["detail"] == (
        "iki/core.result_review@1 can't review Purity check: its flow `record_only` ends in "
        "`recorded`, and Purity check's readers take only `signed_off` or `released` as "
        "complete."
    )
    fitting = api_as(world, "viewer").get(f"/review-choices/{PURITY}").json()["fitting"]
    assert fitting == {
        CORE: ["research", "regulated_qc"],
        "iki/core.result_review@2": ["research", "regulated_qc"],
        LAB: ["two_person"],
    }


def test_regulated_qc_takes_three_different_people(world: World) -> None:
    ready(world)
    chosen(world, "regulated_qc")
    roles(
        world,
        editor=(ANALYST, REVIEWER),
        admin=(REVIEWER, QA),
        viewer=(QA,),
    )
    ref = made(world)["id"]
    signed(world, "editor", ref, "submitted", field="review")
    # Whoever made and submitted it doesn't review it, whichever roles they hold.
    why = offered(world, "editor", ref)["reviewed"]
    assert why is not None
    assert why.startswith(f"{SOMEONE_ELSE} whoever created the record")
    with pytest.raises(Refused):
        begin(world, "editor", ref, "reviewed", field="review")
    signed(world, "admin", ref, "reviewed", field="review")
    # The reviewer doesn't release it either.
    assert str(offered(world, "admin", ref)["released"]).startswith(SOMEONE_ELSE)
    signed(world, "viewer", ref, "released", field="review")
    entity = Entity.objects.get(pk=ref)
    assert states.values_of(entity)["review"] == "released"
    assert entity.locked_by == ["review"]


def test_a_pinned_regulated_record_requires_signing_assurance_after_a_provider_change(
    world: World,
) -> None:
    chosen(world, "regulated_qc")
    ready(world)
    roles(world, editor=(ANALYST,))
    ref = made(world)["id"]
    IdentityProvider.objects.filter(is_enabled=True).update(signing_assurance="re_sign_in")
    assert "second factor" in (offered(world, "editor", ref)["submitted"] or "")
    with pytest.raises(Refused, match="second factor"):
        begin(world, "editor", ref, "submitted", field="review")
    second_factor_provider()
    signed(world, "editor", ref, "submitted", field="review")


def test_the_types_own_people_and_guards_join_the_procedure(world: World) -> None:
    ready(world)
    chosen(world, "research")
    roles(world, editor=(ANALYST,), admin=(REVIEWER,))
    admin = str(world.users["admin"].pk)
    ref = made(world, analysts=[admin])["id"]
    # The admin ran the column, so they can't sign it off.
    assert str(offered(world, "admin", ref)["signed_off"]).startswith(SOMEONE_ELSE)
    other = made(world, purity=None)["id"]
    assert offered(world, "admin", other)["signed_off"] == "Record the purity before signing."


def test_a_lab_applies_its_own_sop_to_a_type_it_didnt_write(world: World) -> None:
    ready(world)
    body = chosen(world, "two_person", procedure=LAB, binding={"analyst": ANALYST, "checker": QA})
    assert body["effective"]["procedure"] == LAB
    roles(world, editor=(ANALYST,), viewer=(QA,), admin=(QA,))
    ref = made(world)["id"]
    assert list(offered(world, "editor", ref)) == ["submitted", "released"]
    signed(world, "editor", ref, "submitted", field="review")
    signed(world, "viewer", ref, "released", field="review")
    assert states.values_of(Entity.objects.get(pk=ref))["review"] == "released"


def test_a_cases_findings_follow_the_procedure_it_was_opened_under(world: World) -> None:
    editor = api_as(world, "editor")

    def case(code: str) -> Any:
        return create(editor, world.project, {"lot_code": code}, CASE)

    assert problem(case("L-1"), 409, "procedure_not_chosen")
    chosen(world, "regulated_qc", type_name=CASE)
    opened = case("L-1").json()
    assert pin(opened["id"]) == (CORE, "regulated_qc")
    chosen(world, "research", type_name=CASE)
    finding = create(editor, world.project, {"case": opened["id"], "finding": "Clear."}, FINDING)
    assert finding.status_code == 201, finding.content
    assert pin(finding.json()["id"]) == (CORE, "regulated_qc")
    # A follower's procedure isn't chosen: it's its case's.
    assert problem(choose(world, "research", type_name=FINDING), 409, "refused")


def test_an_installed_procedure_version_never_changes(world: World) -> None:
    row = Procedure.objects.get(qualified=LAB)
    other = {**row.definition, "label": f"{row.label}, revised"}
    Procedure.objects.filter(pk=row.pk).update(definition=other, digest=sync.digest(other))
    with pytest.raises(sync.Changed, match="declare the change as version 2"):
        sync.install_procedures()


def test_a_version_installed_as_another_release_wrote_it_is_the_same_version(
    world: World,
) -> None:
    """One kept with every attribute spelled out, as a release that wrote its defaults kept
    it, is the version its plugin declares: installing keeps it as it was installed."""
    row = Procedure.objects.get(qualified=LAB)
    whole = json.loads(json.dumps(dataclasses.asdict(sync.from_definition(row.definition))))
    spelled = {**{k: v for k, v in whole.items() if k != "file"}, "order": row.definition["order"]}
    assert spelled != row.definition
    assert sync.from_definition(spelled) == sync.from_definition(row.definition)
    Procedure.objects.filter(pk=row.pk).update(definition=spelled, digest=sync.digest(spelled))
    assert sync.install_procedures() == []
    kept = Procedure.objects.get(pk=row.pk)
    assert (kept.definition, kept.digest) == (spelled, sync.digest(spelled))


@pytest.fixture
def shared_roles(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each slot is played by default by the fixture lab's role of its name, as by the
    shared ``iki/lab_roles`` ones where they're installed (ADR 0304)."""
    monkeypatch.setattr(procedures, "SHARED_ROLES", "acme/protein")


def opened(world: World) -> dict[str, str]:
    """A release case, a finding of it, a corrective action for the finding and a check
    that the action worked, by type, each made by the editor."""
    editor = api_as(world, "editor")
    out: dict[str, str] = {}
    for type_name, values in (
        (CASE, {"lot_code": "L-24-117"}),
        (FINDING, {"case": "", "finding": "Endotoxin above the alert limit in vial 12."}),
        (ACTION, {"finding": "", "action": "Re-sanitise the filling line; retest vial 12."}),
        (CHECK, {"corrective_action": "", "effective": True}),
    ):
        values = {k: v or out[list(out)[-1]] for k, v in values.items()}
        answer = create(editor, world.project, values, type_name)
        assert answer.status_code == 201, answer.content
        out[type_name] = answer.json()["id"]
    return out


@pytest.mark.parametrize("follower", [ACTION, CHECK])
def test_a_followers_signers_are_the_roles_its_project_bound_however_far_it_follows(
    world: World, shared_roles: None, follower: str
) -> None:
    ready(world)
    # Only QA signs off this project's release cases, not every reviewer.
    chosen(
        world,
        "research",
        type_name=CASE,
        binding={"analyst": ANALYST, "reviewer": QA, "qa": QA},
    )
    roles(world, editor=(ANALYST,), admin=(REVIEWER,), viewer=(QA,))
    ref = opened(world)[follower]
    assert pin(ref) == (CORE, "research")
    assert offered(world, "admin", ref)["signed_off"] is not None
    with pytest.raises(PermissionDenied):
        begin(world, "admin", ref, "signed_off", field="review")
    signed(world, "viewer", ref, "signed_off", field="review")
    assert states.values_of(Entity.objects.get(pk=ref))["review"] == "signed_off"
    # Its flow is drawn with the roles that sign it here.
    body = api_as(world, "viewer").get(
        f"/entity-types/{follower}/flow", project=str(world.project.pk)
    )
    assert body.status_code == 200, body.content
    research = next(
        f
        for f in body.json()["review"]["flows"]
        if (f["procedure"], f["flow"]) == (CORE, "research")
    )
    assert research["chosen"] is True
    signing = next(s for s in research["field"]["states"] if s["name"] == "signed_off")
    assert signing["set_by"] == [QA]


def test_followers_are_found_however_far_they_follow(world: World) -> None:
    assert pins.followers(CASE) == [FINDING, ACTION, CHECK]
    assert [t for t in pins.governing(CHECK) if t in (CHECK, ACTION, FINDING, CASE)] == [
        CHECK,
        ACTION,
        FINDING,
        CASE,
    ]


def test_a_procedure_chosen_for_a_record_that_others_follow_must_fit_what_they_need(
    world: World,
) -> None:
    unfit = (
        "iki/core.result_review@1 can't review Case finding: its flow `record_only` ends in "
        "`recorded`, and Case finding's readers take only `signed_off` or `released` as "
        "complete."
    )
    project = problem(choose(world, "record_only", type_name=CASE), 409, "refused")
    assert project["detail"].startswith(unfit)
    assert "can't review Effectiveness check" in project["detail"]
    default = problem(
        choose(world, "record_only", type_name=CASE, project=False, reason="Site default."),
        409,
        "refused",
    )
    assert default["detail"] == project["detail"]
    assert not Choice.objects.filter(entity_type=CASE).exists()
    # Only the flows that fit every record that follows the case are offered.
    fitting = api_as(world, "viewer").get(f"/review-choices/{CASE}").json()["fitting"]
    assert fitting == {
        CORE: ["research", "regulated_qc"],
        "iki/core.result_review@2": ["research", "regulated_qc"],
        LAB: ["two_person"],
    }
    assert choices.fitting(CASE) == fitting


def test_a_choice_that_doesnt_fit_what_its_followers_need_pins_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However it was stored, a choice that doesn't fit the records that follow opens no case
    and pins no follower."""
    Choice.objects.create(
        project=world.project,
        entity_type=CASE,
        procedure_id=CORE,
        flow="record_only",
        binding=BINDING,
        chosen_by=world.users["admin"],
    )
    editor = api_as(world, "editor")
    refused = problem(
        create(editor, world.project, {"lot_code": "L-24-118"}, CASE), 409, "procedure_unfit"
    )
    assert "can't review Case finding" in refused["detail"]
    assert not Entity.objects.filter(type=CASE).exists()
    # A case opened under it while its followers went unchecked pins none of its findings.
    with monkeypatch.context() as unchecked:
        unchecked.setattr(pins, "followers", lambda type_name: [])
        case = create(editor, world.project, {"lot_code": "L-24-118"}, CASE)
    assert case.status_code == 201, case.content
    assert pin(case.json()["id"]) == (CORE, "record_only")
    finding = create(
        editor, world.project, {"case": case.json()["id"], "finding": "Clear."}, FINDING
    )
    assert problem(finding, 409, "procedure_unfit")["detail"].startswith(
        "iki/core.result_review@1 can't review Case finding: its flow `record_only`"
    )
    assert not Entity.objects.filter(type=FINDING).exists()


# --- A request, pinned as it's sent (ADR 0305) --------------------------------------------------

SEQUENCING = "acme/protein.SequencingRequest"


def genomics_core(world: World) -> Project:
    """A sequencing core that reviews its deliverables under the fixture lab's two-person
    SOP, and takes the world project's sequencing requests."""
    admin = world.users["admin"]
    core = Project.objects.create(team=world.team, name="Genomics Core", description="Short reads")
    ProjectMembership.objects.create(project=core, user=admin, role=ProjectRole.ADMIN)
    requests.set_intake(core, types=[SEQUENCING], from_registry=True, sources=[], by=admin)
    choices.choose(
        admin,
        project=core,
        type_name=SEQUENCING,
        procedure=LAB,
        flow="two_person",
        binding={"analyst": ANALYST, "checker": QA},
    )
    return core


def library(world: World) -> str:
    made = create(
        api_as(world, "editor"),
        world.project,
        {"title": "CEY652 whole-genome library, 2 x 150 bp"},
        SEQUENCING,
    )
    assert made.status_code == 201, made.content
    assert made["ETag"] == '"1"'
    return str(made.json()["id"])


def send(world: World, ref: str, core: Project, etag: str, reason: str = "") -> Any:
    return api_as(world, "editor").post(
        f"/entities/{ref}/submit",
        {"service": str(core.pk), "reason": reason},
        headers={"If-Match": etag},
    )


def everything_agrees_with_its_history() -> list[str]:
    """What a deploy's check finds after a plugin's data migration, which reads every type's
    records (ADR 0212): each record's values against its latest history row."""
    return list(integrity.differences([migrations.RunPython(migrations.RunPython.noop)]))


def test_sending_a_request_pins_it_in_a_revision_of_its_own(world: World) -> None:
    core = genomics_core(world)
    ref = library(world)
    sent = send(world, ref, core, '"1"', reason="Library QC passed on the TapeStation")
    assert sent.status_code == 200, sent.content
    # The sender carries on from the send's revision: no false conflict.
    assert sent["ETag"] == '"2"'
    assert sent.json()["revision"] == 2
    entity = Entity.objects.get(pk=ref)
    assert entity.revision == 2
    created, pinned = entity.revisions.order_by("number")
    assert (created.number, created.kind) == (1, RevisionKind.CREATED)
    assert (pinned.number, pinned.kind) == (2, RevisionKind.SENT)
    assert pinned.user == world.users["editor"]
    assert pinned.via == created.via
    assert pinned.reason == "Sent to Genomics Core. Library QC passed on the TapeStation"
    assert pinned.changed_fields == ["review_flow", "review_procedure"]
    # Its history row holds the pin, as the record does.
    part = shape(SEQUENCING).part_of("review_procedure")
    kept = part.history._default_manager.filter(entity_id=ref).order_by("revision")
    assert list(kept.values_list("revision", "review_procedure", "review_flow")) == [
        (1, None, None),
        (2, LAB, "two_person"),
    ]
    assert pin(ref) == (LAB, "two_person")
    assert services.provenance(entity)["review_flow"] == pinned
    # What the service was sent is the pinned revision, as its audit events say.
    assert Request.objects.get(entity_id=ref).revision == 2
    for action in ("request.submitted", "request.received"):
        data = AuditEvent.objects.get(action=action, target_id=ref).data
        assert data["revision"] == 2
        assert data["review"] == {"procedure": LAB, "flow": "two_person"}
    # A deploy's check of migrated records finds it agrees with its history.
    assert everything_agrees_with_its_history() == []
    # The pin was once written without a revision, and the check failed every plugin
    # upgrade with a data migration on a deployment that had sent one.
    unsent = library(world)
    part.model._default_manager.filter(pk=unsent).update(
        review_procedure=LAB, review_flow="two_person"
    )
    hrid = Entity.objects.get(pk=unsent).hrid
    assert everything_agrees_with_its_history() == [
        f'{hrid}\'s review_flow is "two_person", but its revision 1 holds null.',
        f'{hrid}\'s review_procedure is "{LAB}", but its revision 1 holds null.',
    ]


def test_a_request_pinned_already_keeps_its_pin_and_gets_no_revision(world: World) -> None:
    core = genomics_core(world)
    ref = library(world)
    editor = world.users["editor"]
    with transaction.atomic():
        locked = Entity.objects.select_for_update(no_key=True).get(pk=ref)
        first, revision = pins.pin_sent(editor, locked, core)
    assert first == pins.Pin(LAB, "two_person")
    assert revision is not None and revision.number == 2
    # The service chooses another way meanwhile: the request keeps the pin it has.
    choices.choose(
        world.users["admin"],
        project=core,
        type_name=SEQUENCING,
        procedure=CORE,
        flow="research",
        binding=BINDING,
    )
    with transaction.atomic():
        locked = Entity.objects.select_for_update(no_key=True).get(pk=ref)
        again, none = pins.pin_sent(editor, locked, core)
    assert (again, none) == (first, None)
    assert Entity.objects.get(pk=ref).revision == 2
    assert Revision.objects.filter(entity_id=ref).count() == 2
    assert everything_agrees_with_its_history() == []


def test_an_edit_from_before_the_send_is_refused_naming_the_send(world: World) -> None:
    core = genomics_core(world)
    ref = library(world)
    admin = api_as(world, "admin")
    read = admin.get(f"/entities/{ref}")["ETag"]
    assert send(world, ref, core, read).status_code == 200
    stale = admin.patch(
        f"/entities/{ref}",
        {"values": {"title": "CEY652 whole-genome library, 2 x 250 bp"}},
        headers={"If-Match": read},
    )
    body = problem(stale, 412, "stale")
    assert stale["ETag"] == '"2"'
    who = world.users["editor"].get_full_name()
    assert body["detail"] == (
        f"{who} sent it to Genomics Core since you read it: it’s at revision 2 now. "
        "Read it again, then make your change."
    )
    # Sending it again from the old revision says the same.
    again = problem(send(world, ref, core, read), 412, "stale")
    assert again["detail"].startswith(f"{who} sent it to Genomics Core since you read it")
    # From the revision the send made, the edit is saved.
    saved = admin.patch(
        f"/entities/{ref}",
        {"values": {"title": "CEY652 whole-genome library, 2 x 250 bp"}},
        headers={"If-Match": '"2"'},
    )
    assert saved.status_code == 200, saved.content
    assert saved["ETag"] == '"3"'


def test_list_additions_preserve_order_and_each_copy_of_an_item() -> None:
    from iki_server.entities.corrections import preserves_items

    old = ["a", "a", "b"]
    assert preserves_items(old, ["new", "a", "a", "middle", "b", "last"])
    assert not preserves_items(old, ["a", "b"])
    assert not preserves_items(old, ["a", "b", "a"])
    assert not preserves_items(old, None)


def test_saved_values_and_archive_follow_the_records_own_flow(world: World) -> None:
    from test_api_entities import patch

    chosen(world, "regulated_qc")
    record = made(world, purity=0)
    ref = record["id"]
    assert record["can"]["correction_reason_required"]
    assert record["can"]["archive_reason_required"]
    chosen(world, "research")
    research = made(world)
    api = api_as(world, "editor")
    path = f"/entities/{ref}"
    for values in ({"purity": 0}, {"run_on": "2026-01-16"}):
        saved = patch(api, ref, {"values": values}, api.get(path)["ETag"])
        assert saved.status_code == 200, saved.content
    for change in (
        {"values": {"purity": 89}},
        {"values": {"purity": None}},
        {"archived": True},
        {"archived": False},
    ):
        before = api.get(path)["ETag"]
        refused = patch(api, ref, {**change, "reason": "  "}, before)
        assert problem(refused, 422, "validation_failed")["errors"][0]["pointer"] == "#/reason"
        assert api.get(path)["ETag"] == before
        saved = patch(api, ref, {**change, "reason": " Repeat measurement "}, before)
        assert saved.status_code == 200, saved.content
        assert (
            Revision.objects.filter(entity_id=ref).latest("number").reason == "Repeat measurement"
        )
        other = research["id"]
        unregulated = patch(api, other, change, api.get(f"/entities/{other}")["ETag"])
        assert unregulated.status_code == 200, unregulated.content


def test_bulk_edits_check_every_record_before_writing(world: World) -> None:
    from iki_server.entities import pipeline

    chosen(world, "research")
    first = made(world)
    chosen(world, "regulated_qc")
    second = made(world)
    records = [
        Entity.objects.select_for_update(no_key=True).get(pk=r["id"]) for r in (first, second)
    ]
    with pytest.raises(states.CorrectionReason, match="saved value"):
        pipeline.commit_alike(
            records,
            {"purity": 92.0},
            user=world.users["editor"],
            reason=" ",
            changed={r.pk: ["purity"] for r in records},
        )
    assert not Revision.objects.filter(entity__in=records, number__gt=1).exists()


def test_an_unsigned_lock_is_personal_on_a_regulated_record(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_oauth import bearer, signed_in_token
    from test_states import offered as options
    from test_states import sample, set_

    roles(world, admin=(REVIEWER,))
    _, credentials = signed_in_token(world, "admin", scope="read write")
    token = credentials["access_token"]
    # The sample fixture has an unsigned review lock. Give it each procedure pin.
    for flow in ("research", "regulated_qc"):
        record = sample(world, flow)
        path = f"/entities/{record['id']}"
        with monkeypatch.context() as context:
            context.setattr(pins, "pin_of", lambda entity, name=flow: pins.Pin(CORE, name))
            context.setattr(
                pins,
                "pins_of",
                lambda records, *, stored=None: {e.pk: pins.pin_of(e) for e in records},
            )
            seen = bearer(token, "GET", path)
            assert seen.status_code == 200, seen.content
            why = options(seen.json())["reviewed"]
            response = bearer(
                token,
                "POST",
                path + "/states/status",
                {"state": "reviewed"},
                {"If-Match": seen["ETag"]},
            )
            if flow == "research":
                assert why is None
                assert response.status_code == 200, response.content
            else:
                assert why and "person" in why
                assert problem(response, 403, "forbidden")["detail"] == why
                assert set_(world, "admin", record["id"], "status", "reviewed")["locked"]


def test_a_regulated_hold_needs_a_person_even_with_the_qa_role(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iki_server.entities import holding
    from iki_server.org import permissions
    from iki_spec.model import HoldsSpec

    chosen(world, "regulated_qc")
    roles(world, admin=(QA,))
    record = Entity.objects.get(pk=made(world)["id"])
    user = world.users["admin"]
    # Add a QA hold to the regulated purity fixture.
    values = {"on_hold": True, "held_as": QA}
    monkeypatch.setattr(holding, "spec_of", lambda name: HoldsSpec((QA,), {QA: (QA,)}))
    monkeypatch.setattr(holding, "_values", lambda e: values)
    assert holding.lift_refusal(user, record, values) is None
    permissions.limit_to(user, permissions.TokenLimits(frozenset({"read", "write"})))
    why = holding.lift_refusal(user, record, values)
    assert why and "person" in why
    with pytest.raises(PermissionDenied, match="person"):
        holding.lift(user, record, "Reviewed", expected_revision=record.revision)


def test_a_run_checks_its_declared_fields_before_launch(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from uuid import UUID

    from test_runs import launch
    from test_states import MEASURE

    from iki_server.audit import log
    from iki_server.audit.models import Via
    from iki_server.entities.values import Invalid
    from iki_server.runs import catalog
    from iki_server.runs import services as runs
    from iki_server.runs.models import ActionRun

    # Run the fixture's measurement on the fixture with a pinned review procedure.
    actions = catalog.actions()
    action = actions[MEASURE]
    action = replace(action, inputs={"sample": replace(action.inputs["sample"], type=PURITY)})
    actions[MEASURE] = action
    monkeypatch.setattr(catalog, "actions", lambda: actions)
    chosen(world, "regulated_qc")
    ref = made(world, purity=0)["id"]
    editor = api_as(world)
    refused = launch(editor, world.project, {"sample": ref}, MEASURE, reason=" ")
    assert problem(refused, 422, "validation_failed")["errors"][0]["pointer"] == "#/reason"
    with log.using(log.Context(via=Via.TRIGGER)), pytest.raises(Invalid, match="saved value"):
        runs.launch(
            world.users["editor"],
            action,
            world.project,
            {"sample": [UUID(ref)]},
            {},
            reason="Generated by a trigger",
        )
    assert not ActionRun.objects.exists()
    for target, reason in (
        (ref, "Rerun after recalibration"),
        (made(world, purity=None)["id"], ""),
    ):
        answer = launch(editor, world.project, {"sample": target}, MEASURE, reason=reason)
        assert answer.status_code == 201, answer.content
