"""Preview, apply and switch a starter, preserving project grants and the reviewed plan (ADRs
0207 and 0303): a project's Admin applies the test installation's own plugin starter."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from threading import Barrier
from uuid import UUID

import pytest
from api_client import Api, problem
from django.db import connection, transaction
from django.http import Http404
from org_world import World, build_world
from test_signatures import second_factor_provider
from test_states import ANALYST, QA, REVIEWER

from iki_server.accounts.models import User
from iki_server.amounts.models import Movement
from iki_server.audit.models import AuditEvent
from iki_server.entities import registry
from iki_server.entities.models import Entity, Intake
from iki_server.files.models import File
from iki_server.org import services
from iki_server.org.models import LabRoleGrant, ProjectMembership
from iki_server.reviews import choices, pins
from iki_server.reviews.models import Choice
from iki_server.setup import starters

pytestmark = pytest.mark.django_db

STARTER = "acme/protein.purity_review"
PURITY = "acme/protein.PurityCheck"
CORE = "iki/core.result_review@1"


@dataclass
class Setup:
    world: World
    roles: dict[str, list[UUID]]


@pytest.fixture
def setup() -> Setup:
    world = build_world()
    second_factor_provider()
    member = world.project.memberships.get
    roles = {
        ANALYST: [member(user=world.users["editor"]).pk],
        REVIEWER: [member(user=world.users["runner"]).pk],
        QA: [member(user=world.users["viewer"]).pk],
    }
    return Setup(world, roles)


def flow_chosen(setup: Setup) -> str | None:
    chosen = pins.chosen(setup.world.project, PURITY)
    return chosen.flow if chosen is not None else None


def current(setup: Setup) -> int:
    """How many choices the project has in force."""
    return Choice.objects.filter(project=setup.world.project, superseded_at__isnull=True).count()


def test_applying_a_new_version_replaces_the_choice_an_older_one_made(setup: Setup) -> None:
    project, admin = setup.world.project, setup.world.users["admin"]
    previous = choices.choose(
        admin,
        project=project,
        type_name=PURITY,
        procedure=CORE,
        flow="regulated_qc",
        binding={"analyst": ANALYST, "reviewer": REVIEWER, "qa": QA},
        starter=f"{STARTER}@0.9.0",
    )
    args = (project, STARTER, "1.0.0", "regulated_qc", setup.roles)
    plan = starters.preview(*args, by=admin)
    assert plan["changed"]
    assert plan["replaces"] == {
        "source": "project",
        "type": PURITY,
        "type_label": "Purity check",
        "slot_labels": {"analyst": "Analyst", "reviewer": "Reviewer", "qa": "QA"},
        "choice_id": str(previous.pk),
        "slots": previous.binding,
        "procedure": CORE,
        "flow": "regulated_qc",
        "starter": f"{STARTER}@0.9.0",
    }
    assert starters.apply(*args, by=admin, plan=plan["plan"], reason="QC scope")["changed"]
    assert not starters.apply(*args, by=admin, plan=plan["plan"], reason="QC scope")["changed"]
    chosen = Choice.objects.get(project=project, superseded_at__isnull=True)
    assert chosen.starter == f"{STARTER}@1.0.0"
    assert current(setup) == 1
    assert AuditEvent.objects.get(action="starter.applied").data["before"] == plan["replaces"]


def test_preview_apply_replay_and_switch(setup: Setup) -> None:
    world, roles = setup.world, setup.roles
    project, admin = world.project, world.users["admin"]
    args = (project, STARTER, "1.0.0", "regulated_qc", roles)
    plan = starters.preview(*args, by=admin)
    assert plan["changed"]
    assert plan["result_type"] == PURITY
    assert plan["grants_to_add"] == {k: list(map(str, v)) for k, v in roles.items()}
    assert len(plan["plan"]) == 64
    assert (
        not Choice.objects.filter(project=world.project).exists()
        and not LabRoleGrant.objects.exists()
    )
    assert not AuditEvent.objects.filter(action="starter.applied").exists()

    applied = starters.apply(*args, by=admin, plan=plan["plan"], reason="QC scope")
    assert applied == plan
    # Sent again, the same approval changes nothing: it's set up that way already.
    replay = starters.apply(*args, by=admin, plan=plan["plan"], reason="QC scope")
    assert not replay["changed"] and replay["grants_to_add"] == {}
    assert LabRoleGrant.objects.filter(granted_by=admin).count() == 3
    events = AuditEvent.objects.filter(action="starter.applied", project=project, actor=admin)
    assert events.count() == 1
    first = events.get()
    assert first.data["before"] is None and first.data["after"]["flow"] == "regulated_qc"
    assert first.data["grants_added"] == plan["grants_to_add"]
    assert first.data["plan"] == plan["plan"]
    [listed] = [s for s in starters.list_starters(project) if s["id"] == STARTER]
    assert listed["applied"] == {"version": "1.0.0", "flow": "regulated_qc"}

    # Research asks for its reviewer alone.
    research_roles = {REVIEWER: roles[REVIEWER]}
    switch = (project, STARTER, "1.0.0", "research", research_roles)
    reviewed = starters.preview(*switch, by=admin)
    assert reviewed["regulated_before"] and reviewed["regulated_after"]
    assert reviewed["replaces"]["flow"] == "regulated_qc"
    assert reviewed["changed"] and reviewed["grants_to_add"] == {}
    # Another Admin revokes the reviewer's grant before this switch is applied. The switch
    # reviewed grants nothing (ADR 0207): applying it is refused, and changes nothing.
    revoked = LabRoleGrant.objects.get(role=REVIEWER)
    revoked.delete()
    with pytest.raises(starters.PlanChanged) as refused:
        starters.apply(*switch, by=admin, plan=reviewed["plan"])
    now = refused.value.plan
    assert now["grants_to_add"] == {REVIEWER: list(map(str, roles[REVIEWER]))}
    assert now["plan"] != reviewed["plan"]
    assert flow_chosen(setup) == "regulated_qc"
    assert not LabRoleGrant.objects.filter(role=REVIEWER).exists()
    assert events.count() == 1
    # Reviewed again, the switch shows the grant it adds back; applying that plan adds it.
    again = starters.preview(*switch, by=admin)
    assert again == now
    switched = starters.apply(*switch, by=admin, plan=again["plan"])
    assert switched["changed"] and switched["result_type"] == PURITY
    assert switched["grants_to_add"] == {REVIEWER: list(map(str, roles[REVIEWER]))}
    assert LabRoleGrant.objects.filter(role=QA).exists()
    assert LabRoleGrant.objects.filter(role=REVIEWER, granted_by=admin).exists()
    assert flow_chosen(setup) == "research"
    assert current(setup) == 1
    change = events.exclude(pk=first.pk).get()
    assert change.data["after"] == {"version": "1.0.0", "flow": "research", "procedure": CORE}
    assert change.data["grants_added"] == switched["grants_to_add"]
    assert change.data["plan"] == again["plan"]
    # No records: only the registry's lab lists' options, which the sync seeded (ADR 0270).
    assert not Entity.objects.exclude(type__in=list(registry.lab_lists())).exists()
    assert not File.objects.exists()
    assert not Movement.objects.exists()
    assert not Intake.objects.exists()


def test_a_stale_first_apply_adds_no_grants(setup: Setup) -> None:
    """Changing the choice after another Admin applied a flow requires a fresh preview."""
    world, roles = setup.world, setup.roles
    project, admin = world.project, world.users["admin"]
    args = (project, STARTER, "1.0.0", "regulated_qc", roles)
    mine = starters.preview(*args, by=admin)
    # The other Admin applies Research first, which adds the reviewer's grant.
    fewer = {REVIEWER: roles[REVIEWER]}
    theirs = starters.preview(project, STARTER, "1.0.0", "research", fewer, by=admin)
    starters.apply(project, STARTER, "1.0.0", "research", fewer, by=admin, plan=theirs["plan"])
    grants = set(LabRoleGrant.objects.values_list("membership_id", "role"))
    with pytest.raises(starters.PlanChanged) as refused:
        starters.apply(*args, by=admin, plan=mine["plan"])
    assert refused.value.plan["grants_to_add"] == {
        role: list(map(str, roles[role])) for role in (ANALYST, QA)
    }
    assert set(LabRoleGrant.objects.values_list("membership_id", "role")) == grants
    assert flow_chosen(setup) == "research"
    assert AuditEvent.objects.filter(action="starter.applied").count() == 1


def test_the_api_refuses_a_changed_plan_and_answers_what_applying_does_now(setup: Setup) -> None:
    """409 ``starter_plan_changed``, with the plan as it is now: applying that applies it."""
    world, roles = setup.world, setup.roles
    api = Api(world.browser("admin"))
    body = {
        "project": str(world.project.pk),
        "version": "1.0.0",
        "flow": "regulated_qc",
        "role_assignments": {k: list(map(str, v)) for k, v in roles.items()},
    }
    reviewed = api.post(f"/starters/{STARTER}/preview", body).json()
    # Another Admin grants the reviewer role first: applying would no longer grant it.
    membership = ProjectMembership.objects.get(pk=roles[REVIEWER][0])
    services.set_lab_roles(membership, {REVIEWER}, by=world.users["admin"])
    refused = problem(
        api.post(f"/starters/{STARTER}/apply", {**body, "plan": reviewed["plan"]}),
        409,
        "starter_plan_changed",
    )
    now = refused["plan"]
    assert REVIEWER in reviewed["grants_to_add"] and REVIEWER not in now["grants_to_add"]
    assert now == api.post(f"/starters/{STARTER}/preview", body).json()
    assert not Choice.objects.filter(project=world.project).exists()
    assert not AuditEvent.objects.filter(action="starter.applied").exists()
    assert LabRoleGrant.objects.count() == 1
    assert not now["regulated_before"] and now["regulated_after"]
    body["plan"] = now["plan"]
    assert (
        problem(api.post(f"/starters/{STARTER}/apply", body), 409, "refused")["errors"][0][
            "pointer"
        ]
        == "#/reason"
    )
    assert LabRoleGrant.objects.count() == 1
    assert not Choice.objects.exists()
    body.pop("plan")
    applied = api.post(
        f"/starters/{STARTER}/apply", {**body, "plan": now["plan"], "reason": "QC scope"}
    )
    assert applied.status_code == 200, applied.content
    assert applied.json()["grants_to_add"] == now["grants_to_add"]
    missing = problem(api.post(f"/starters/{STARTER}/apply", body), 422, "validation_failed")
    assert missing["errors"][0]["pointer"] == "#/plan"


def test_rejects_unusable_role_choices_and_a_stale_version_without_writes(setup: Setup) -> None:
    world, roles = setup.world, setup.roles
    project, admin = world.project, world.users["admin"]

    def attempt(
        assign: dict[str, list[UUID]], *, version: str = "1.0.0", starter: str = STARTER
    ) -> None:
        starters.apply(project, starter, version, "regulated_qc", assign, by=admin, plan="0" * 64)

    with pytest.raises(Http404):
        attempt(roles, starter="acme/protein.unknown")
    with pytest.raises(services.Refused, match="installed version"):
        attempt(roles, version="0.9.0")
    with pytest.raises(services.Refused, match="project member"):
        attempt({ANALYST: roles[ANALYST]})
    with pytest.raises(services.Refused, match="not a role"):
        attempt({**roles, "acme/protein.unrelated": roles[QA]})
    with pytest.raises(services.Refused, match="direct membership"):
        attempt({**roles, ANALYST: [world.archived.memberships.get(user=admin).pk]})
    with pytest.raises(services.Refused, match="active people"):
        attempt({**roles, QA: [project.memberships.get(user=world.users["inactive"]).pk]})
    with pytest.raises(services.Refused, match="Editor"):
        attempt({**roles, ANALYST: roles[QA]})
    # Three unique candidates overall still cannot cover the three distinct signatures.
    with pytest.raises(
        services.Refused, match="can’t sign every step of Regulated QC independently"
    ):
        attempt(
            {ANALYST: roles[ANALYST], REVIEWER: roles[ANALYST] * 5, QA: roles[QA] + roles[REVIEWER]}
        )
    assert (
        not Choice.objects.filter(project=world.project).exists()
        and not LabRoleGrant.objects.exists()
    )


@pytest.mark.parametrize("operation", [starters.preview, partial(starters.apply, plan="0" * 64)])
def test_archived_service_refuses_setup(setup: Setup, operation: object) -> None:
    assert callable(operation)
    with pytest.raises(services.Refused, match="Restore the project"):
        operation(
            setup.world.archived,
            STARTER,
            "1.0.0",
            "research",
            {REVIEWER: setup.roles[REVIEWER]},
            by=setup.world.users["admin"],
        )


@pytest.mark.django_db(transaction=True)
def test_concurrent_applies_keep_one_choice_and_other_role_grants(setup: Setup) -> None:
    """An ordinary membership update committed during two first applies stays on the member."""
    project, admin = setup.world.project, setup.world.users["admin"]
    membership = ProjectMembership.objects.get(pk=setup.roles[ANALYST][0])
    barrier = Barrier(3, timeout=20)
    # Both reviewed the same plan: the membership update below doesn't change what it does.
    reviewed = starters.preview(project, STARTER, "1.0.0", "regulated_qc", setup.roles, by=admin)[
        "plan"
    ]

    def apply() -> bool:
        try:
            actor = User.objects.get(pk=admin.pk)
            barrier.wait()
            return bool(
                starters.apply(
                    project,
                    STARTER,
                    "1.0.0",
                    "regulated_qc",
                    setup.roles,
                    by=actor,
                    plan=reviewed,
                    reason="QC scope",
                )["changed"]
            )
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        # The ordinary membership service acquires the project lock before reading its roles.
        # Both simultaneous first applies must see its commit before planning their additions.
        with transaction.atomic():
            services.set_lab_roles(membership, {QA}, by=admin)
            futures = [pool.submit(apply) for _ in range(2)]
            barrier.wait()
        assert sorted(f.result(timeout=20) for f in futures) == [False, True]
    assert set(membership.lab_roles.values_list("role", flat=True)) == {ANALYST, QA}
    assert Choice.objects.filter(project=project).count() == 1
    assert AuditEvent.objects.filter(action="starter.applied").count() == 1


def test_a_changed_deployment_default_invalidates_a_research_preview(setup: Setup) -> None:
    world = setup.world
    args = (world.project, STARTER, "1.0.0", "research", {REVIEWER: setup.roles[REVIEWER]})
    admin = world.users["admin"]
    reviewed = starters.preview(*args, by=admin)
    assert reviewed["replaces"] is None
    inherited = choices.choose(
        world.users["org_admin"],
        project=None,
        type_name=PURITY,
        procedure=CORE,
        flow="regulated_qc",
        binding={"analyst": ANALYST, "reviewer": REVIEWER, "qa": QA},
        reason="Use release testing by default",
    )
    with pytest.raises(starters.PlanChanged) as refused:
        starters.apply(*args, by=admin, plan=reviewed["plan"])
    fresh = refused.value.plan
    assert fresh["replaces"] == {
        "source": "deployment",
        "type": PURITY,
        "type_label": "Purity check",
        "slot_labels": {"analyst": "Analyst", "reviewer": "Reviewer", "qa": "QA"},
        "choice_id": str(inherited.pk),
        "procedure": CORE,
        "flow": "regulated_qc",
        "slots": inherited.binding,
        "starter": None,
    }
    assert not LabRoleGrant.objects.exists() and current(setup) == 0
    assert starters.apply(*args, by=admin, plan=fresh["plan"]) == fresh
    assert AuditEvent.objects.get(action="starter.applied").data["before"] == fresh["replaces"]


def test_project_regulation_has_a_reason_and_a_last_editor(setup: Setup) -> None:
    world = setup.world
    path = f"/projects/{world.project.pk}"
    admin, org, editor = (Api(world.browser(who)) for who in ("admin", "org_admin", "editor"))
    initial = admin.get(path).json()
    assert not initial["regulated"] and initial["can"]["change_regulated"]
    assert initial["regulated_changed_by"] is None and initial["regulated_changed_at"] is None
    turn_on = {"regulated": True, "reason": "Release testing"}
    assert editor.patch(path, turn_on).status_code == 403
    for reason in ("", "   "):
        assert (
            problem(admin.patch(path, dict(turn_on, reason=reason)), 409, "refused")["errors"][0][
                "pointer"
            ]
            == "#/reason"
        )
    active = admin.patch(path, turn_on).json()
    assert active["regulated"] and not active["can"]["change_regulated"]
    assert active["regulated_changed_by"]["id"] == str(world.users["admin"].pk)
    assert active["regulated_changed_at"]
    assert org.get(path).json()["can"]["change_regulated"]
    turn_off = {"regulated": False, "reason": "Release testing ended"}
    assert admin.patch(path, turn_off).status_code == 403
    assert (
        problem(org.patch(path, {"regulated": False}), 409, "refused")["errors"][0]["pointer"]
        == "#/reason"
    )
    after = org.patch(path, turn_off).json()
    assert not after["regulated"]
    assert after["regulated_changed_by"]["id"] == str(world.users["org_admin"].pk)
    events = AuditEvent.objects.filter(action="project.regulated_changed", project=world.project)
    assert events.count() == 2
    for name, payload in (("admin", turn_on), ("org_admin", turn_off)):
        event = events.get(actor=world.users[name])
        assert event.data["reason"] == payload["reason"]
        assert event.data["to"] == payload["regulated"]


def test_a_new_choice_with_the_same_starter_stamp_still_invalidates_the_plan(setup: Setup) -> None:
    world = setup.world
    admin = world.users["admin"]

    def qc() -> Choice:
        return choices.choose(
            admin,
            project=world.project,
            type_name=PURITY,
            procedure=CORE,
            flow="regulated_qc",
            binding={"analyst": ANALYST, "reviewer": REVIEWER, "qa": QA},
            starter=f"{STARTER}@1.0.0",
        )

    first = qc()
    args = (world.project, STARTER, "1.0.0", "research", {REVIEWER: setup.roles[REVIEWER]})
    preview = starters.preview(*args, by=admin)
    assert preview["replaces"]["choice_id"] == str(first.pk)
    other = qc()
    with pytest.raises(starters.PlanChanged) as refused:
        starters.apply(*args, by=admin, plan=preview["plan"])
    assert refused.value.plan["replaces"]["choice_id"] == str(other.pk)
    assert not LabRoleGrant.objects.exists()
