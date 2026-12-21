"""Routing a pinned review stage to one person, separately from its signed decision."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, QuerySet

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.core.postgresql import cursors
from iki_server.entities import access, guards, people, requests, services, states
from iki_server.entities.assignments import NamedWork
from iki_server.entities.models import Entity, Revision, RevisionKind
from iki_server.notifications import kinds
from iki_server.notifications.services import notify
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.realtime import events
from iki_server.reviews import pins
from iki_server.reviews.models import Assignment
from iki_server.signatures.models import Signature
from iki_server.web import timezones
from iki_spec import procedures
from iki_spec.model import State

if TYPE_CHECKING:
    from iki_server.signatures.changes import Change


class AssignmentRefused(Refused):
    """A review assignment could not be changed."""


class StaleAssignment(AssignmentRefused):
    """The assignment version read by the caller is stale."""


class IneligibleReviewer(AssignmentRefused):
    """The nominated person does not meet the stage's signer rules."""


@dataclass(frozen=True)
class Plan:
    """A record's signed review stages, by key: a state signed by one person is one stage,
    keyed by its name; a parallel stage's signatures are a stage each, keyed by
    :func:`~iki_spec.procedures.seat` (ADR 0370)."""

    field: str
    current: str
    route: tuple[str, ...]
    project: Project
    stages: dict[str, State]
    returns: dict[str, tuple[str, str]]
    sources: dict[str, tuple[str, ...]]
    #: Each stage's state, where its key isn't its state's name.
    states: dict[str, str] = dataclass_field(default_factory=dict)

    def state_of(self, stage: str) -> str:
        return self.states.get(stage, stage)

    def siblings(self, stage: str) -> list[str]:
        """The other stages signed in parallel with ``stage``."""
        state = self.state_of(stage)
        return [k for k in self.stages if k != stage and self.state_of(k) == state]


def plan_of(entity: Entity) -> Plan | None:
    found = pins.review_of(entity.type)
    pin = pins.pin_of(entity) if found and not found[1].opens else None
    if pin is None or found is None:
        return None
    procedure = pins.installed(pin.procedure)
    spec = found[1]
    field = pins.field_of(entity, pin)
    assert field is not None  # noqa: S101 - a pinned review with a field
    project = requests.field_project(entity, field.name)
    if project is None:
        return None
    flow = procedure.flows[pin.flow]
    route = procedures.route(flow, spec)
    stages: dict[str, State] = {}
    of: dict[str, str] = {}
    sources: dict[str, tuple[str, ...]] = {}
    for i, name in enumerate(route):
        if i == 0:
            continue
        state = field.states[name]
        if not any(s.meaning != "authorship" for s in state.signatures):
            continue
        came_from = (route[i - 1],) if spec.derived else flow.sources(name)
        if len(state.signatures) < 2:
            stages[name] = state
            sources[name] = came_from
            continue
        for index, wanted in enumerate(state.signatures):
            key = procedures.seat(name, index)
            stages[key] = replace(
                state,
                label=f"{state.label}: {wanted.label}",
                set_by=(wanted.role,) if wanted.role else state.set_by,
                signatures=(wanted,),
            )
            sources[key] = came_from
            if key != name:
                of[key] = name
    current = states.values_of(entity).get(field.name) or ""
    return Plan(
        field.name,
        current,
        route,
        project,
        stages,
        {
            name: (state.returns.to, state.returns.next_state)
            for name, state in field.states.items()
            if state.returns is not None
        },
        sources,
        of,
    )


def for_entity(entity: Entity) -> dict[str, Assignment]:
    return {row.stage: row for row in _rows().filter(entity=entity)}


def _rows() -> QuerySet[Assignment]:
    return Assignment.objects.select_related("entity__owner_project", "assignee", "assigned_by")


def inbox(user: User) -> QuerySet[Assignment]:
    return _rows().filter(
        assignee=user,
        entity__in=access.visible(user),
        entity__archived_at__isnull=True,
        entity__owner_project__archived_at__isnull=True,
        active=True,
        invalid_reason="",
    )


def can_assign(user: User, entity: Entity, plan: Plan, existing: Assignment | None) -> bool:
    if (
        entity.archived_at is not None
        or entity.purged_at is not None
        or entity.released_review_revision is not None
        or user.is_service_account
        or not permissions.can(user, Action.PROJECT_SET_STATE, plan.project)
    ):
        return False
    if existing is not None and permissions.can(user, Action.PROJECT_MANAGE, plan.project):
        return True
    if entity.created_by_id == user.pk:
        return True
    return _author(entity, plan.field) == user.pk


def _author(entity: Entity, field: str) -> UUID | None:
    return (
        Signature.objects.filter(
            entity=entity,
            field=field,
            meaning="authorship",
            pk__in=(
                ref
                for refs in Revision.objects.filter(
                    entity=entity, state_field=field, kind=RevisionKind.STATE_CHANGED
                ).values_list("signatures", flat=True)
                for ref in refs
            ),
        )
        .order_by("-revision", "-signed_at")
        .values_list("signer_id", flat=True)
        .first()
    )


def candidates(plan: Plan, stage: State) -> QuerySet[User]:
    """The people who hold a role that signs ``stage``. Someone Iki has no name for can't
    sign, since a signature shows it, so they're left out once they've signed in without
    one; before their first sign-in, which brings their name, they're offered by email."""
    roles = Q()
    for role in stage.set_by:
        roles |= Q(pk__in=people.nameable(plan.project, role).values("pk"))
    if not roles:
        return User.objects.none()
    return (
        people.nameable(plan.project)
        .filter(roles)
        .exclude(name__regex=r"^\s*$", last_login__isnull=False)
    )


def _refusals(
    entity: Entity, plan: Plan, stage: State, reviewers: Sequence[User]
) -> list[str | None]:
    if not reviewers:
        return []
    signer_guards = {
        name: rule for name, rule in stage.guards.items() if name in {"maker", "independent"}
    }
    if not signer_guards:
        return [None] * len(reviewers)
    values = services.current_values(services.specific(entity))
    ask = guards.Ask(entity, plan.field, [replace(stage, guards=signer_guards)], values)
    return [
        found[stage.name].message if stage.name in found else None
        for found in guards.refusals_of(None, [ask] * len(reviewers), actors=reviewers)
    ]


def eligible(entity: Entity, plan: Plan, stage: State, users: Iterable[User]) -> list[User]:
    """Of ``users``, those who can sign ``stage`` when the record gets to it: who'll read it
    then (a template's approver reads it only once it's submitted), and meets the stage's
    maker and independence rules."""
    users = list(users)
    came_from = {
        s
        for key, sources in plan.sources.items()
        if plan.state_of(key) == stage.name
        for s in sources
    }
    readers = access.readers_once(entity, users, plan.field, came_from)
    qualified = [user for user in users if user.pk in readers]
    return [
        user
        for user, why in zip(qualified, _refusals(entity, plan, stage, qualified), strict=True)
        if why is None
    ]


def _available(entity: Entity, plan: Plan, stage: State, reviewer: User) -> bool:
    return candidates(plan, stage).filter(pk=reviewer.pk).exists() and bool(
        eligible(entity, plan, stage, [reviewer])
    )


def changeable(plan: Plan, stage: str, existing: Assignment | None) -> bool:
    state = plan.state_of(stage)
    if plan.current not in plan.route or state == plan.current:
        return False
    if existing is not None and existing.completed_revision is not None:
        return False
    return plan.current in plan.sources[stage] or plan.route.index(plan.current) < plan.route.index(
        state
    )


def lock_project(project: Project) -> None:
    """Serialize assigned sign-offs and nominations with project membership changes."""
    Project.objects.select_for_update(no_key=True).get(pk=project.pk)


@transaction.atomic
def assign(
    user: User,
    entity: Entity,
    stage_name: str,
    *,
    assignee: UUID,
    due_at: datetime,
    reason: str,
    expected_revision: int,
    expected_version: int | None,
) -> Assignment:
    entity = Entity.objects.select_for_update(no_key=True).get(pk=entity.pk)
    if entity.revision != expected_revision:
        raise services.Stale(entity.revision)
    plan = plan_of(entity)
    if plan is None or stage_name not in plan.stages:
        raise AssignmentRefused("This record's pinned procedure has no such review stage.")
    lock_project(plan.project)
    existing = _rows().filter(entity=entity, stage=stage_name).first()
    if not access.can_read(user, entity) or not can_assign(user, entity, plan, existing):
        raise PermissionDenied(
            "The author can name the reviewer, and a project Admin can substitute."
        )
    if (existing.version if existing else None) != expected_version:
        raise StaleAssignment("The review assignment changed. Read it again and retry.")
    if not changeable(plan, stage_name, existing):
        raise AssignmentRefused("This review stage has already been decided for this cycle.")
    reason = reason.strip()
    if existing is not None:
        if existing.invalid_reason and existing.assignee_id == assignee:
            raise IneligibleReviewer("Name a substitute for the reviewer who lost eligibility.")
        if existing.assignee_id == assignee and existing.due_at == due_at:
            return existing
        if not reason:
            raise AssignmentRefused(
                "Give a reason for changing the review assignment.", field="reason"
            )
    stage = plan.stages[stage_name]
    reviewer = candidates(plan, stage).filter(pk=assignee).first()
    if reviewer is None or not eligible(entity, plan, stage, [reviewer]):
        raise IneligibleReviewer("This person is not eligible to sign this review stage.")
    if assignee in sibling_assignees(entity, plan, stage_name):
        raise IneligibleReviewer(
            "This person reviews another stage signed in parallel with this one: each is "
            "signed by someone else."
        )
    previous = existing.assignee if existing is not None else None
    was_due = existing.due_at if existing is not None else None
    row = existing or Assignment(entity=entity, stage=stage_name)
    row.assignee = reviewer
    row.assigned_by = user
    row.due_at = due_at
    row.active = plan.current in plan.sources[stage_name]
    row.invalid_reason = ""
    if existing is not None:
        row.version += 1
    row.save()
    _audit(
        "review.assignment_changed" if existing else "review.assigned",
        row,
        actor=user,
        revision=entity.revision,
        reason=reason,
        previous_assignee=str(previous.pk) if previous is not None else None,
        previous_due_at=was_due.isoformat() if was_due is not None else None,
    )
    if previous is not None and previous.pk != reviewer.pk:
        _tell(
            row,
            [previous],
            kinds.REVIEW_UNASSIGNED,
            f"Your review was reassigned: {services.named(entity)}",
            reason,
            actor=user,
        )
    if row.active:
        _ready(row, stage, actor=user, reason=reason)
    return row


def sibling_assignees(entity: Entity, plan: Plan, stage: str) -> set[UUID]:
    """Who is named for the stages signed in parallel with ``stage``, this cycle."""
    siblings = plan.siblings(stage)
    if not siblings:
        return set()
    return set(
        Assignment.objects.filter(
            entity=entity, stage__in=siblings, completed_revision__isnull=True
        ).values_list("assignee_id", flat=True)
    )


def decision_seats(change: Change, index: int) -> list[str]:
    """The stages whose assignments decide signature ``index`` of ``change``: its own; for
    a return for correction, any of the next decision's, whose reviewers may return it."""
    stage = decision_stage(change)
    if stage is None:
        return []
    if (correction := change.correction) is not None:
        return [procedures.seat(stage, i) for i in range(max(1, len(correction.signatures)))]
    if len(change.signatures) < 2:
        return [stage]
    return [procedures.seat(stage, index)]


def decision_stage(change: Change) -> str | None:
    if change.how is None or not change.how.procedure:
        return None
    if (stage := change.correction) is not None:
        return stage.name
    if not change.reversal and any(s.meaning != "authorship" for s in change.signatures):
        return change.to
    return None


def for_decisions(entities: Iterable[Entity]) -> dict[tuple[UUID, str], Assignment]:
    return {
        (row.entity_id, row.stage): row
        for row in Assignment.objects.filter(
            entity__in=set(entities), completed_revision__isnull=True
        )
    }


def for_decision(
    entity: Entity, change: Change, index: int = 0, *, lock: bool = False, user: User | None = None
) -> Assignment | None:
    """The assignment deciding signature ``index`` of ``change``: for a return, the next
    decision's that ``user`` holds, if any, else its first."""
    seats = decision_seats(change, index)
    if not seats:
        return None
    rows = Assignment.objects.filter(
        entity=entity, stage__in=seats, completed_revision__isnull=True
    )
    found = _chosen(list(rows), seats, user)
    if lock and found is not None and (project := requests.field_project(entity, change.field)):
        lock_project(project)
        return _chosen(list(rows.all()), seats, user)
    return found


def _chosen(rows: list[Assignment], seats: list[str], user: User | None) -> Assignment | None:
    rows.sort(key=lambda r: seats.index(r.stage))
    mine = [r for r in rows if user is not None and r.assignee_id == user.pk]
    found = mine or rows
    return found[0] if found else None


def refusal(row: Assignment | None, user: User) -> str | None:
    if row is None:
        return None
    if row.invalid_reason:
        return (
            "The assigned reviewer lost eligibility. Name a substitute before deciding this stage."
        )
    if row.assignee_id != user.pk:
        return "Only the assigned reviewer can decide this review stage."
    return None


def refusal_of(rows: Sequence[Assignment], user: User) -> str | None:
    """Why ``user`` can't decide a signature assigned as ``rows`` say: none of them is
    theirs. None when unassigned, or one of them is theirs and still valid."""
    if not rows:
        return None
    mine = [r for r in rows if r.assignee_id == user.pk]
    return refusal(mine[0] if mine else rows[0], user)


def changed(entity: Entity, revision: Revision) -> None:
    """Refresh routing after a record edit or state change under the record lock."""
    if revision.kind not in {RevisionKind.EDITED, RevisionKind.STATE_CHANGED}:
        return
    rows = list(_rows().filter(entity=entity).select_for_update(of=("self",)).order_by("pk"))
    if not rows or (plan := plan_of(entity)) is None:
        return
    transition = revision.kind == RevisionKind.STATE_CHANGED and revision.state_field == plan.field
    for row in rows:
        stage = plan.stages.get(row.stage)
        if stage is None:
            continue
        state = plan.state_of(row.stage)
        if transition and revision.state_to == state:
            row.active = False
            row.completed_revision = revision.number
            row.save(update_fields=["active", "completed_revision"])
            events.publish(row.assignee_id, "work", {})
            _audit(
                "review.assignment_completed", row, actor=revision.user, revision=revision.number
            )
            _tell(
                row,
                [row.assigned_by],
                kinds.REVIEW_COMPLETED,
                f"{stage.label} completed on {services.named(entity)}",
                "",
                actor=revision.user,
            )
            continue
        if transition and plan.returns.get(revision.state_from) == (revision.state_to, state):
            _audit(
                "review.assignment_returned",
                row,
                actor=revision.user,
                revision=revision.number,
                reason=revision.reason,
            )
        if transition and row.completed_revision is not None:
            before = (
                plan.route.index(revision.state_from) if revision.state_from in plan.route else -1
            )
            after = plan.route.index(plan.current) if plan.current in plan.route else -1
            if after < plan.route.index(state) <= before or plan.current in plan.sources[row.stage]:
                row.completed_revision = None
                row.save(update_fields=["completed_revision"])
        if row.completed_revision is not None:
            continue
        active = plan.current in plan.sources[row.stage]
        became_active = active and not row.active
        if active != row.active:
            row.active = active
            row.save(update_fields=["active"])
        if not row.invalid_reason and not _available(entity, plan, stage, row.assignee):
            edited = revision.kind == RevisionKind.EDITED and revision.user_id == row.assignee_id
            _invalidate(
                row,
                plan,
                revision.user,
                "The assigned reviewer edited the record, so they can't review it."
                if edited
                else "The assigned reviewer no longer meets the stage's signer rules.",
            )
        elif became_active and not row.invalid_reason:
            _ready(row, stage, actor=revision.user)


def lock_membership_projects(projects: QuerySet[Project]) -> None:
    list(
        Project.objects.filter(pk__in=projects.values("pk"))
        .order_by("pk")
        .select_for_update(no_key=True)
        .values_list("pk", flat=True)
    )


def _unresolved(projects: Collection[UUID] | None) -> QuerySet[Assignment]:
    rows = _rows().filter(completed_revision__isnull=True, invalid_reason="")
    if projects is not None:
        rows = rows.filter(
            Q(entity__owner_project_id__in=projects)
            | Q(entity__iki_request__service_id__in=projects)
        )
    return rows


@dataclass(frozen=True)
class NamedReview(NamedWork):
    stage: str
    review_assignment_id: UUID


def preview_role_losses(
    reader: User,
    reviewer: User,
    lab_roles_after: Mapping[UUID, frozenset[str]],
    *,
    after: UUID | None,
    limit: int,
) -> list[NamedReview]:
    """Visible, unresolved review stages that would need a substitute after a role loss."""
    readable = set(
        access.readable_projects(reader).filter(pk__in=lab_roles_after).values_list("pk", flat=True)
    )
    if not readable or limit <= 0:
        return []
    rows = _unresolved(readable).filter(assignee=reviewer, entity__in=access.visible(reader))
    if after is not None:
        rows = rows.filter(pk__gt=after)
    result = []
    with cursors.rows(rows.order_by("pk")) as scan:
        for row in scan:
            plan = plan_of(row.entity)
            if plan is None or plan.project.pk not in readable:
                continue
            stage = plan.stages.get(row.stage)
            if stage is None or not lab_roles_after[plan.project.pk].isdisjoint(stage.set_by):
                continue
            if not candidates(plan, stage).filter(pk=reviewer.pk).exists():
                continue
            result.append(
                NamedReview(
                    id=row.entity_id,
                    hrid=row.entity.hrid,
                    type=row.entity.type,
                    project_id=plan.project.pk,
                    field=plan.field,
                    field_label=stage.label,
                    required_lab_role=stage.set_by[0] if len(stage.set_by) == 1 else None,
                    eligible_after=False,
                    stage=row.stage,
                    review_assignment_id=row.pk,
                )
            )
            if len(result) == limit:
                break
    return result


def roles_changed(
    *,
    actor: User | None,
    projects: QuerySet[Project] | None = None,
    users: QuerySet[User] | None = None,
) -> None:
    """Record an eligibility loss after a project or team membership change."""
    project_ids = None if projects is None else set(projects.values_list("pk", flat=True))
    rows = _unresolved(project_ids)
    if users is not None:
        rows = rows.filter(assignee__in=users)
    for row in rows.select_for_update(of=("self",)).order_by("pk"):
        plan = plan_of(row.entity)
        if (
            plan is None
            or (project_ids is not None and plan.project.pk not in project_ids)
            or (stage := plan.stages.get(row.stage)) is None
        ):
            continue
        if not candidates(plan, stage).filter(pk=row.assignee_id).exists():
            _invalidate(
                row, plan, actor, "The assigned reviewer no longer holds an eligible project role."
            )


def _invalidate(row: Assignment, plan: Plan, actor: User | None, reason: str) -> None:
    row.invalid_reason = reason
    row.version += 1
    row.save(update_fields=["invalid_reason", "version"])
    _audit("review.assignment_invalidated", row, actor=actor, reason=reason)
    recipients = User.objects.filter(
        pk__in={
            row.assignee_id,
            row.entity.created_by_id,
            _author(row.entity, plan.field),
            row.assigned_by_id,
        }
    )
    _tell(
        row,
        recipients,
        kinds.REVIEW_REASSIGNMENT_NEEDED,
        f"A substitute reviewer is needed for {services.named(row.entity)}",
        reason,
    )


def _ready(row: Assignment, stage: State, *, actor: User | None, reason: str = "") -> None:
    _audit("review.assignment_ready", row, actor=actor)
    # Said in their own time zone, as their clock shows it.
    due = timezones.moment_words(row.due_at, timezones.person_zone(row.assignee))
    body = f"{stage.label} is due {due}."
    if reason:
        body += f" {reason}"
    _tell(row, [row.assignee], kinds.REVIEW_ASSIGNED, f"Review {services.named(row.entity)}", body)


def _tell(
    row: Assignment,
    recipients: Iterable[User],
    kind: kinds.Kind,
    title: str,
    body: str,
    *,
    actor: User | None = None,
) -> None:
    recipients = list(recipients)
    visible = access.readers(row.entity, recipients)
    told = [person for person in recipients if person.pk in visible]
    notify(
        told,
        kind,
        title=title,
        body=body,
        project=row.entity.owner_project,
        actor=actor,
        path=f"/entities/{row.entity_id}",
        about=[row.entity],
    )
    # Their review inbox changed: an open My work reads it again (ADR 0122).
    for person in told:
        events.publish(person.pk, "work", {})


def _audit(action: str, row: Assignment, *, actor: User | None, **data: object) -> None:
    log.record(
        action,
        actor=actor,
        target=row.entity,
        project=row.entity.owner_project,
        data={
            "assignment": str(row.pk),
            "stage": row.stage,
            "assignee": str(row.assignee_id),
            "due_at": row.due_at.isoformat(),
            "version": row.version,
            **data,
        },
    )
