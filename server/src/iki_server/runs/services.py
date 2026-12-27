"""Launching and cancelling runs (ADR 0042).

:func:`launch` checks everything a run needs before it's queued, so a worker
never starts work that can't be committed: the caller may run the action's
tier in the project, the action can run on this deployment, every input is
an entity they can read, of the right type and not archived, the entities it
updates are ones they can edit, and every param fits. It records the
revision of each input, so the run's provenance says what it read.

A run reads only what belongs to its project (ADR 0066): its inputs must be
linked into it, and its file params be its files. Otherwise the launch raises
:class:`OutsideProject`, unless the caller asked to add the inputs to the
project first, which links them, audited, as the link API does.

A run an agent asks for through MCP, on a tier that needs approval, waits for
the person it acts for to approve it (:mod:`iki_server.runs.approvals`).
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.audit.models import Via
from iki_server.entities import access, hrids, registry, requests, states
from iki_server.entities import services as entity_services
from iki_server.entities.models import Entity
from iki_server.entities.values import Invalid, Refs, subtypes, to_db
from iki_server.org import permissions
from iki_server.org.calendar import project_date
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.runs import (
    approvals,
    budgets,
    catalog,
    endings,
    grants,
    included,
    input_files,
    launch_checks,
    launches,
    live,
    output_reviews,
    preauthorisations,
    queue,
    quotas,
    reuse,
    scan_waits,
    setups,
    workers,
)
from iki_server.runs import outside as sends
from iki_server.runs.input_files import is_file_list
from iki_server.runs.models import (
    BATCH_HRID_PREFIX,
    BATCH_HRID_SEQUENCE,
    FINISHED,
    HRID_PREFIX,
    HRID_SEQUENCE,
    SERVER_TIER,
    ActionRun,
    ApiConsent,
    Job,
    JobState,
    RunApproval,
    RunBatch,
    RunInclusion,
    RunInput,
    RunStatus,
    WorkflowRun,
    operator_change_reason,
)
from iki_spec.model import Action, Updates, Workflow, action_from_dict, action_to_dict
from iki_spec.values import value_problems

__all__ = [
    "TIER_PERMISSIONS",
    "OutsideProject",
    "cancel",
    "cancel_batch",
    "check_inputs",
    "check_launch",
    "check_params",
    "launch",
    "launch_each",
    "launchable_projects",
    "link_into_project",
    "may_launch",
    "outside_project",
    "reproduce",
    "visible_batches",
    "visible_runs",
]

#: The project permission each tier needs (Editor for client and backend, Runner above).
TIER_PERMISSIONS = queue.TIER_ACTIONS


class OutsideProject(Exception):  # noqa: N818 - reads as "they're outside the project"
    """Inputs the caller can read that aren't in the run's project. Launching with
    `add_to_project` adds them first."""

    def __init__(self, project: Project, entities: Sequence[Entity]) -> None:
        self.project = project
        self.entities = list(entities)
        hrids_ = [e.hrid for e in self.entities]
        listed = ", ".join(hrids_[:-1]) + f" and {hrids_[-1]}" if len(hrids_) > 1 else hrids_[0]
        verb = "aren't" if len(hrids_) > 1 else "isn't"
        them = "them" if len(hrids_) > 1 else "it"
        super().__init__(
            f"{listed} {verb} in {project.name}. A run reads only what's in its project: "
            f"add {them} to {project.name} first, and its members will be able to read {them}."
        )


def outside_project(
    user: User,
    project: Project,
    chosen: Mapping[str, Sequence[Entity]],
    errors: dict[str, list[str]],
    *,
    each: str | None = None,
) -> list[Entity]:
    """The inputs that aren't in `project` but could be added to it, in the order given.
    Ones whose project doesn't allow sharing them can't be (ADR 0067): they go in
    `errors`, as `each`'s go under ``entities``."""
    from iki_server.entities.services import not_shared

    wanted = {e.pk for entities in chosen.values() for e in entities}
    inside = set(access.in_project(project).filter(pk__in=wanted).values_list("pk", flat=True))
    allowed = set(
        access.shareable_into(user, project).filter(pk__in=wanted).values_list("pk", flat=True)
    )
    owners = {
        p.pk: p
        for p in Project.objects.filter(
            pk__in={e.owner_project_id for entities in chosen.values() for e in entities}
        )
    }
    seen: set[UUID] = set()
    out = []
    for name, entities in chosen.items():
        for e in entities:
            if e.pk in inside or e.pk in seen:
                continue
            seen.add(e.pk)
            if e.pk in allowed:
                out.append(e)
            else:
                key = "entities" if name == each else f"inputs/{name}"
                owner = owners[e.owner_project_id]  # type: ignore[index]
                errors.setdefault(key, []).append(not_shared(e, owner))
    return out


def link_into_project(user: User, project: Project, outside: Sequence[Entity]) -> None:
    from iki_server.entities import services as entities

    for entity in outside:
        entities.link(user, entity, project)


def visible_runs(user: Any) -> QuerySet[ActionRun]:  # noqa: ANN401 - User or AnonymousUser
    """Runs in projects whose data the user can read."""
    return ActionRun.objects.filter(project__in=access.readable_projects(user).values("pk"))


def visible_batches(user: Any) -> QuerySet[RunBatch]:  # noqa: ANN401 - User or AnonymousUser
    """Batches in projects whose data the user can read."""
    return RunBatch.objects.filter(project__in=access.readable_projects(user).values("pk"))


def _launch_inputs(
    user: User,
    action: Action,
    project: Project,
    inputs: Mapping[str, Sequence[UUID]],
    params: Mapping[str, Any],
    *,
    change_reason: str,
    add_to_project: bool,
) -> tuple[dict[str, list[Entity]], dict[str, Any], list[included.Pin], list[Entity]]:
    errors: dict[str, list[str]] = {}
    entities = check_inputs(user, action, project, inputs, errors, change_reason=change_reason)
    values = check_params(user, action, project, params, errors)
    if errors:
        raise Invalid(errors)
    pins = _pins(user, action, entities)
    outside = outside_project(user, project, included.reads(entities, pins), errors)
    if errors:
        raise Invalid(errors)
    if outside and not add_to_project:
        raise OutsideProject(project, outside)
    return entities, values, pins, outside


def check_launch(
    user: User,
    action: Action,
    project: Project,
    inputs: Mapping[str, Sequence[UUID]],
    params: Mapping[str, Any],
    *,
    reason: str = "",
    add_to_project: bool = False,
) -> None:
    """Read the declared launch checks against the current pinned input revisions."""
    may_launch(user, action, project)
    output_reviews.check(project, action.creates)
    entities, values, pins, outside = _launch_inputs(
        user,
        action,
        project,
        inputs,
        params,
        change_reason=operator_change_reason(audit.current_via(), reason, None),
        add_to_project=add_to_project,
    )
    sends.check_approved(project, action)
    for entity in outside:
        entity_services.check_link(user, entity, project)
    if action.checks:
        _check_launch_rules(project, action, entities, values, pins, [e.pk for e in outside])


def launch(
    user: User,
    action: Action,
    project: Project,
    inputs: Mapping[str, Sequence[UUID]],
    params: Mapping[str, Any],
    *,
    reason: str = "",
    reuse_results: bool = True,
    add_to_project: bool = False,
    batch: RunBatch | None = None,
    workflow: WorkflowRun | None = None,
    workflow_step: str = "",
    labels: Sequence[str] = (),
    consent: Sequence[str] = (),
) -> ActionRun:
    """Queue a run of `action` in `project`, or raise why it can't run. For a deterministic
    action, an identical earlier run's results are reused instead, unless `reuse_results`
    is off (ADR 0057). `add_to_project` links inputs from other projects into it first.
    A workflow's step names its `workflow` run and `workflow_step` (ADR 0079). An action
    that sends data to outside APIs needs them approved in the project, and `consent`
    naming each (ADR 0130).

    Raises :class:`PermissionDenied` if the caller can't run the action's tier in the project,
    :class:`Refused` if it can't run here now, :class:`Invalid` for inputs and params, and
    :class:`OutsideProject` for inputs that aren't in the project.
    """
    may_launch(user, action, project)
    reviews = output_reviews.check(project, action.creates)
    wanted = launch_labels(action, labels)
    entities, values, pins, outside = _launch_inputs(
        user,
        action,
        project,
        inputs,
        params,
        change_reason=operator_change_reason(audit.current_via(), reason, workflow),
        add_to_project=add_to_project,
    )
    sends.check_approved(project, action)
    with transaction.atomic():
        grants.check_launch(project, TIER_PERMISSIONS[action.tier])
        link_into_project(user, project, outside)
        made = _made(
            user,
            action,
            project,
            entities,
            values,
            setups.pin_for(action),
            settings=plugin_settings(action),
            reviews=reviews,
            reuse_results=reuse_results,
            pins=pins,
        )
        step = (workflow, workflow_step) if workflow is not None else None
        if made.original is not None:
            return _reuse(user, action, project, entities, values, reason, made, batch, step=step)
        budgets.check_launch(project, action)
        approval, coverage = approvals.ask(user, action, project)
        agreed = _consent(user, action, project, consent, workflow, coverage)
        run = _queue(
            user,
            action,
            project,
            entities,
            values,
            reason,
            approval,
            coverage,
            batch=batch,
            made=made,
            step=step,
            labels=wanted,
            consent=agreed,
        )
        if approval is not None:
            approvals.announce(
                approval, 1, action.label or action.qualified_name, path=f"/runs/{run.hrid}/"
            )
        return run


def launch_each(
    user: User,
    action: Action,
    project: Project,
    each: str,
    entity_ids: Sequence[UUID],
    inputs: Mapping[str, Sequence[UUID]],
    params: Mapping[str, Any],
    *,
    reason: str = "",
    reuse_results: bool = True,
    add_to_project: bool = False,
    workflow: WorkflowRun | None = None,
    workflow_step: str = "",
    labels: Sequence[str] = (),
    consent: Sequence[str] = (),
) -> list[ActionRun]:
    """Queue one run of `action` for each of `entity_ids` as its `each` input, the others the
    same for all, or none of them: raises as :func:`launch` does, with problems with the
    entities under ``entities``. A workflow's step names its `workflow` run and
    `workflow_step` (ADR 0079)."""
    may_launch(user, action, project)
    reviews = output_reviews.check(project, action.creates)
    wanted = launch_labels(action, labels)
    errors: dict[str, list[str]] = {}
    put = action.inputs.get(each)
    if put is None:
        errors["each"] = [f"`{action.qualified_name}` has no input `{each}`."]
    elif put.cardinality != "one":
        errors["each"] = ["This input takes several entities: give them to one run instead."]
    elif each in inputs:
        errors["each"] = [f"`{each}` is given in `inputs` too."]
    elif len(set(entity_ids)) != len(entity_ids):
        errors["entities"] = ["Each entity can be given once."]
    if errors:
        raise Invalid(errors)
    entities = check_inputs(
        user,
        action,
        project,
        {**inputs, each: entity_ids},
        errors,
        each=each,
        change_reason=operator_change_reason(audit.current_via(), reason, workflow),
    )
    values = check_params(user, action, project, params, errors)
    if f"inputs/{each}" in errors:
        errors["entities"] = errors.pop(f"inputs/{each}")
    if errors:
        raise Invalid(errors)
    try:
        pins = included.resolve(user, action, entities)
    except included.Unreadable as unreadable:
        raise Invalid(
            {"entities" if n == each else f"inputs/{n}": e for n, e in unreadable.errors.items()}
        ) from None
    outside = outside_project(user, project, included.reads(entities, pins), errors, each=each)
    if errors:
        raise Invalid(errors)
    if outside and not add_to_project:
        raise OutsideProject(project, outside)
    sends.check_approved(project, action)
    chosen = entities.pop(each)
    with transaction.atomic():
        grants.check_launch(project, TIER_PERMISSIONS[action.tier])
        link_into_project(user, project, outside)
        volumes = setups.pin_for(action)
        settings = plugin_settings(action)
        made = [
            _made(
                user,
                action,
                project,
                {**entities, each: [e]},
                values,
                volumes,
                settings=settings,
                reviews=reviews,
                reuse_results=reuse_results,
                pins=included.of_each(pins, each, position),
            )
            for position, e in enumerate(chosen)
        ]
        to_run = sum(1 for m in made if m.original is None)
        agreed = None
        if to_run:
            budgets.check_launch(project, action, to_run)
        # One request, one approval: a batch is approved or declined together. Runs that
        # reuse results run nothing, so they need none.
        approval, coverage = approvals.ask(user, action, project, runs=to_run)
        if to_run:
            agreed = _consent(user, action, project, consent, workflow, coverage)
        batch = start_batch(user, action, project, each, len(chosen), reason)
        step = (workflow, workflow_step) if workflow is not None else None
        runs = [
            _reuse(
                user,
                action,
                project,
                {**entities, each: [entity]},
                values,
                reason,
                m,
                batch,
                step=step,
            )
            if m.original is not None
            else _queue(
                user,
                action,
                project,
                {**entities, each: [entity]},
                values,
                reason,
                approval,
                coverage,
                batch=batch,
                made=m,
                step=step,
                labels=wanted,
                consent=agreed,
            )
            for entity, m in zip(chosen, made, strict=True)
        ]
        audit_batch(batch, action)
        if approval is not None and to_run:
            approvals.announce(
                approval,
                to_run,
                action.label or action.qualified_name,
                path=f"/batches/{batch.hrid}/",
            )
        return runs


def start_batch(
    user: User, action: Action, project: Project, each: str, size: int, reason: str
) -> RunBatch:
    """Records the batch before its runs are queued, in the same transaction."""
    return RunBatch.objects.create(
        hrid=_next_hrid(BATCH_HRID_PREFIX, BATCH_HRID_SEQUENCE),
        action=action.qualified_name,
        project=project,
        requested_by=user,
        via=audit.current_via(),
        client=audit.current_oauth_client(),
        agent=audit.current_agent(),
        reason=reason,
        each=each,
        size=size,
    )


def audit_batch(batch: RunBatch, action: Action) -> None:
    audit.record(
        "run.batch_launched",
        actor=batch.requested_by,
        target=batch,
        project=batch.project,
        data={"action": batch.action, "tier": action.tier, "runs": batch.size},
    )


def _consent(
    user: User,
    action: Action,
    project: Project,
    agreed: Sequence[str],
    workflow: WorkflowRun | None,
    coverage: preauthorisations.Coverage,
) -> ApiConsent | None:
    """The consent a launch gives for what its action sends to outside APIs (ADR 0130), or
    raises :class:`outside.ConsentRequired`. A run that waits for its person's approval
    gets theirs when they approve it: an agent doesn't consent for them."""
    given = sends.statements(action)
    if not given:
        return None
    if coverage.authority:
        return sends.record_consent(
            coverage.authority.authorised_by, project, action.qualified_name, given, via=Via.WEB
        )
    if not approvals.in_person(user):
        return None
    return sends.consent(
        user,
        project,
        action.qualified_name,
        given,
        agreed,
        covered_by=workflow.consent if workflow is not None else None,
    )


def input_taking(action: Action, types: Sequence[str]) -> str | None:
    """The first of `action`'s inputs that takes entities of every one of `types`."""
    for name, put in action.inputs.items():
        if all(registry.is_a(t, put.type) for t in types):
            return name
    return None


def may_launch(user: User, action: Action, project: Project) -> None:
    if not permissions.can(user, TIER_PERMISSIONS[action.tier], project):
        raise PermissionDenied
    if project.archived_at is not None:
        raise Refused(f"{project.name} is archived, so nothing new can run in it.")
    available = catalog.availability(action)
    if not available.available:
        raise Refused(available.reason or "This action can't run on this deployment.")


def launchable_projects(user: User) -> dict[str, list[Project]]:
    """The projects `user` may launch each tier's actions in, by name, as :func:`may_launch`
    decides it for the tier: active projects where :func:`permissions.can` allows the tier's
    permission (ADR 0374). A tier they may launch nowhere has an empty list.

    Running needs a role in the project, so only the projects the request can read are
    asked about: an Org Admin who isn't a member doesn't read every project to find none.
    It reads the projects and their roles in three queries, however many there are."""
    projects = list(
        access.readable_projects(user).filter(archived_at__isnull=True).order_by("name", "pk")
    )
    permissions.remember_roles(user, projects)
    return {
        tier: [p for p in projects if permissions.can(user, needs, p)]
        for tier, needs in TIER_PERMISSIONS.items()
        if tier != SERVER_TIER
    }


def launch_labels(action: Action, given: Sequence[str]) -> list[str]:
    """What a launcher asks of a self-hosted machine besides what `action` needs (ADR
    0112), as Iki keeps labels. They only narrow which machines take it. Raises
    :class:`Refused` for an action on another tier, which has no labels."""
    if not given:
        return []
    if action.tier != workers.SELF_HOSTED:
        raise Refused("Only self-hosted runs go to machines by their labels.", field="labels")
    return workers.clean_labels(tuple(given))


def plugin_settings(action: Action) -> dict[str, Any]:
    """The plugin's settings, pinned for this run."""
    if not registry.plugins()[action.plugin].settings:
        return {}
    try:
        values = registry.settings(action.plugin)
    except ImproperlyConfigured as error:
        raise Refused(f"{error} Until then, its actions can't run.") from None
    return {name: value for name, value in values.items() if value is not None}


def _queue(
    user: User,
    action: Action,
    project: Project,
    entities: Mapping[str, Sequence[Entity]],
    values: dict[str, Any],
    reason: str,
    approval: RunApproval | None,
    coverage: preauthorisations.Coverage,
    *,
    batch: RunBatch | None = None,
    made: _Made,
    copy_of: ActionRun | None = None,
    step: tuple[WorkflowRun, str] | None = None,
    labels: Sequence[str] = (),
    consent: ApiConsent | None = None,
) -> ActionRun:
    """Queues the run, or holds it for `approval`. Call inside a transaction, with its
    inputs and params checked. A reproduction is a `copy_of` the run it reproduces: its
    action as launched, plugin settings, inputs at the revisions it read, seed and labels.
    `labels` are its launcher's, checked, besides the ones the action needs here."""
    environment = catalog.environment(action)
    if approval is None:
        quotas.check_queued(project, action.tier)
    run = ActionRun.objects.create(
        status=RunStatus.AWAITING_APPROVAL if approval else RunStatus.QUEUED,
        approval=approval,
        credential=audit.current_credential(),
        preauthorisation=coverage.authority,
        reserved_cost=coverage.estimate,
        consent=consent,
        client=audit.current_oauth_client(),
        agent=audit.current_agent(),
        hrid=_next_hrid(),
        batch=batch,
        workflow=step[0] if step else None,
        workflow_step=step[1] if step else "",
        action=action.qualified_name,
        plugin_version=registry.plugins()[action.plugin].version,
        plugin_sha=made.sha,
        spec=copy_of.spec if copy_of else action_to_dict(action),
        project=project,
        requested_by=user,
        via=audit.current_via(),
        reason=reason,
        tier=copy_of.tier if copy_of else action.tier,
        environment=copy_of.environment if copy_of else action.environment,
        environment_image=made.image,
        environment_image_pull_secret=made.image_pull_secret,
        labels=copy_of.labels if copy_of else sorted({*catalog.labels(action), *labels}),
        params=values,
        plugin_settings=made.settings,
        calendar=copy_of.calendar if copy_of else made.calendar,
        volumes=made.volumes,
        seed=copy_of.seed if copy_of and copy_of.seed is not None else _seed(),
        reuse_key="" if copy_of else made.key,
        reference_mask=made.reference_mask,
        reproduces=copy_of,
        timeout=copy_of.timeout if copy_of else action.timeout,
        max_attempts=copy_of.max_attempts if copy_of else 1 + action.retry_max,
        retry_on=copy_of.retry_on if copy_of else list(action.retry_on),
    )
    if copy_of:
        RunInput.objects.bulk_create(
            RunInput(
                run=run,
                name=i.name,
                position=i.position,
                entity_id=i.entity_id,
                revision=i.revision,
                entry_revision=i.entry_revision,
            )
            for i in RunInput.objects.filter(run=copy_of).order_by("name", "position")
        )
        included.copy(run, copy_of)
    else:
        RunInput.objects.bulk_create(
            RunInput(
                run=run,
                name=name,
                position=index,
                entity=entity,
                revision=entity.revision,
                entry_revision=made.entry_revisions[entity.pk],
            )
            for name, chosen in entities.items()
            for index, entity in enumerate(chosen)
        )
        included.record(run, made.pins)
    pending: set[UUID] = set()
    try:
        given = included.manifest(run)
    except included.WaitingForScan as waiting:
        # It waits for them, rather than being refused (ADR 0234).
        given, pending = waiting.found, waiting.pending
    input_files.record_given(run, given)
    job = Job.objects.create(
        run=run,
        project=project,
        tier=action.tier,
        environment=f"{action.plugin}.{action.environment}",
        labels=run.labels,
        resources=asdict(environment.resources.at_least(action.resources)),
        lifecycle=action.lifecycle or "",
        state=JobState.AWAITING_APPROVAL if approval else JobState.QUEUED,
        outside=bool(run.spec.get("apis")),
    )
    if approval is None and not pending:
        queue.notify(action.tier)
    audit.record(
        "run.launched",
        actor=user,
        target=run,
        project=project,
        data={
            "action": action.qualified_name,
            "tier": action.tier,
            **approvals.launch_evidence(),
            **(
                {
                    "preauthorisation": str(coverage.authority.pk),
                    "authorised_by": str(coverage.authority.authorised_by_id),
                }
                if coverage.authority
                else {}
            ),
            "inputs": sum(len(e) for e in entities.values()),
            **({"calendar": run.calendar} if run.calendar is not None else {}),
            **({"image": made.image} if made.image else {}),
            **({"labels": run.labels} if run.labels else {}),
            **({"approval": str(approval.pk)} if approval else {}),
            **({"batch": batch.hrid} if batch else {}),
            **({"workflow": step[0].hrid, "step": step[1]} if step else {}),
            **({"reproduces": copy_of.hrid} if copy_of else {}),
        },
    )
    if pending:
        scan_waits.begin(job, run, pending)
    return run


@dataclass(frozen=True)
class _Made:
    """What a run's results depend on that isn't its inputs and params, its reuse key, and
    the identical run it reuses, if any."""

    sha: str
    settings: dict[str, Any]
    key: str
    original: ActionRun | None
    #: What its inputs' references name, which it reads too (ADR 0105).
    pins: list[included.Pin]
    volumes: dict[str, Any] | None
    entry_revisions: dict[UUID, int | None]
    reference_mask: list[str]
    image: str = ""
    image_pull_secret: str = ""
    calendar: dict[str, str] | None = None


def _check_launch_rules(
    project: Project,
    action: Action,
    entities: Mapping[str, Sequence[Entity]],
    values: Mapping[str, Any],
    pins: Sequence[included.Pin],
    prospective_links: Sequence[UUID] = (),
) -> tuple[dict[UUID, int | None], list[str]]:
    entry_revisions = {
        e.pk: entity_services.entry_revision(e) for group in entities.values() for e in group
    }
    mask = included.reference_mask(
        project, action, entities, entry_revisions, pins, prospective_links=prospective_links
    )
    launch_checks.check(action, entities, values, entry_revisions, mask)
    return entry_revisions, mask


def _made(
    user: User,
    action: Action,
    project: Project,
    entities: Mapping[str, Sequence[Entity]],
    values: Mapping[str, Any],
    volumes: dict[str, Any] | None,
    *,
    settings: dict[str, Any],
    reviews: output_reviews.Choices,
    reuse_results: bool,
    pins: list[included.Pin],
) -> _Made:
    pins = included.with_coverage(action, entities, pins, project.pk)
    sha = plugin_sha(action.plugin)
    bound = catalog.customer_image_for(action)
    image = bound.image if bound else ""
    entry_revisions, mask = _check_launch_rules(project, action, entities, values, pins)
    calendar = project_date(project.time_zone).evidence() if action.project_calendar else None
    key = reuse.key(
        action,
        sha,
        entities,
        values,
        settings,
        pins,
        reviews=reviews,
        entry_revisions=entry_revisions,
        reference_mask=mask,
        volumes=volumes,
        image_digest=launches.image_digest(image),
        calendar=calendar,
    )
    original = (
        reuse.find(user, key, project, reviews) if reuse_results and volumes is not None else None
    )
    if original is not None and included.still_scanning(
        action, entities, entry_revisions, pins, values
    ):
        # It reuses nothing before what it reads is scanned: it runs once that is.
        original = None
    pull_secret = (bound.pull_secret or "") if bound else ""
    return _Made(
        sha,
        settings,
        key,
        original,
        pins,
        volumes,
        entry_revisions,
        mask,
        image,
        pull_secret,
        calendar,
    )


def pin_waiting(run: ActionRun, action: Action) -> bool:
    """Complete a waiting run's launch key with its first available reference build.
    A second provisioner observes the winning pin, and a retry keeps it."""
    with transaction.atomic():
        volumes = setups.pin_for(
            action,
            pinned_image=bool(run.environment_image),
            image_pull_secret=run.environment_image_pull_secret,
        )
        if not volumes:
            return False
        key = reuse.with_volumes(run.reuse_key, volumes)
        if ActionRun.objects.filter(pk=run.pk, volumes__isnull=True).update(
            volumes=volumes, reuse_key=key
        ):
            run.volumes = volumes
            run.reuse_key = key
        else:
            run.refresh_from_db(fields=["volumes", "reuse_key"])
        return run.volumes is not None


def _pins(
    user: User | None, action: Action, entities: Mapping[str, Sequence[Entity]]
) -> list[included.Pin]:
    """What the inputs' included references name (ADR 0105), or :class:`Invalid` for ones
    `user` can't read."""
    try:
        return included.resolve(user, action, entities)
    except included.Unreadable as unreadable:
        raise Invalid({f"inputs/{n}": e for n, e in unreadable.errors.items()}) from None


def _reuse(
    user: User,
    action: Action,
    project: Project,
    entities: Mapping[str, Sequence[Entity]],
    values: dict[str, Any],
    reason: str,
    made: _Made,
    batch: RunBatch | None = None,
    *,
    step: tuple[WorkflowRun, str] | None = None,
) -> ActionRun:
    assert made.original is not None  # noqa: S101 - only called with one
    return reuse.reuse(
        user,
        action,
        project,
        entities,
        values,
        made.settings,
        reason,
        made.original,
        hrid=_next_hrid(),
        batch=batch,
        step=step,
        pins=made.pins,
        entry_revisions=made.entry_revisions,
    )


def _seed() -> int:
    """A seed for a run's random numbers: 31 bits, so it fits every tool's seed."""
    return secrets.randbelow(2**31)


def reproduce(
    user: User, run: ActionRun, *, reason: str = "", consent: Sequence[str] = ()
) -> ActionRun:
    """Queue a run that reproduces `run` exactly (ADR 0057): the same plugin commit, action
    as launched, params, plugin settings, inputs at the revisions it read, and seed. It
    writes nothing; when it ends, it says whether its results are the same.

    A run that reused another's results is reproduced as that one. Raises as :func:`launch`
    does, and :class:`Refused` if this deployment runs other code for its plugin."""
    original = reuse.reproducible(run)
    action = catalog.action(original.action)
    if action is None:
        raise Refused(f"{original.action} isn't installed now, so it can't run here.")
    may_launch(user, action, original.project)
    imported = original.imported or {}
    if imported.get("inputs") or imported.get("included"):
        raise included.Unavailable()
    if imported.get("unpinned"):
        # What it read of a registry entry is a revision no history here holds (ADR 0096).
        raise Refused(
            f"{original.hrid} read registry entry revisions this deployment doesn't hold, so "
            "it can't be reproduced exactly here."
        )
    why = reuse.blocked(
        original, plugin_sha(action.plugin), registry.plugins()[action.plugin].version
    )
    if why:
        raise Refused(why)
    bound = catalog.customer_image_for(action)
    image = bound.image if bound else ""
    if launches.image_digest(original.environment_image) != launches.image_digest(image):
        raise Refused(
            f"{original.hrid} cannot be reproduced exactly with this deployment's current "
            "image binding. Restore the digest-pinned image the original run used."
        )
    # What it read: its inputs, and what their references named (ADR 0105).
    read = (
        RunInput.objects.filter(run=original)
        .values("entity_id")
        .union(RunInclusion.objects.filter(run=original).values("entity_id"))
    )
    purged = list(
        access.tombstones(user).filter(pk__in=read).order_by("hrid").values_list("hrid", flat=True)
    )
    if purged:
        verb = "were" if len(purged) > 1 else "was"
        raise Refused(
            f"{', '.join(purged)} {verb} purged, so this run can't be reproduced: only "
            f"{'their tombstones are' if len(purged) > 1 else 'its tombstone is'} left."
        )
    readable = set(access.visible(user).filter(pk__in=read).values_list("pk", flat=True))
    # A lab list's option is its registry's (ADR 0270): whoever launches in the project
    # reads it, and it's in no project.
    options = included.options_of(
        original.project,
        RunInclusion.objects.filter(run=original).values_list("entity_id", flat=True),
    )
    if Entity.objects.filter(pk__in=read).exclude(pk__in=readable | options).exists():
        raise PermissionDenied
    gone = list(
        Entity.objects.filter(pk__in=read)
        .exclude(pk__in=options)
        .exclude(pk__in=access.in_project(original.project).values("pk"))
        .order_by("hrid")
        .values_list("hrid", flat=True)
    )
    if gone:
        listed = ", ".join(gone)
        verb = "aren't" if len(gone) > 1 else "isn't"
        raise Refused(
            f"{listed} {verb} in {original.project.name} any more, so this run can't be "
            "reproduced there: a run reads only what's in its project."
        )
    # It sends what the original sent, where it sent it: approved, and agreed to again.
    launched = action_from_dict(original.spec)
    sends.check_approved(original.project, launched)
    with transaction.atomic():
        grants.require(run)
        if original != run:
            grants.require(original)
        grants.check_launch(original.project, TIER_PERMISSIONS[action.tier])
        # A reproduction needs a new pin on the original build, even when another build
        # has since become current. Hold it through queuing so retirement sees the pin.
        if original.volumes is None or (
            setups.pin_for(launched, setups.build_id(original.volumes)) != original.volumes
        ):
            raise Refused(
                f"{original.hrid}'s reference data is retired or unavailable here, "
                "so it can't be reproduced exactly."
            )
        budgets.check_launch(original.project, action)
        approval, coverage = approvals.ask(user, launched, original.project)
        agreed = _consent(user, launched, original.project, consent, None, coverage)
        reproduction = _queue(
            user,
            action,
            original.project,
            {},
            dict(original.params),
            reason,
            approval,
            coverage,
            made=_Made(
                original.plugin_sha,
                dict(original.plugin_settings),
                "",
                None,
                [],
                original.volumes,
                {},
                original.reference_mask,
                image,
                (bound.pull_secret or "") if bound else "",
            ),
            copy_of=original,
            consent=agreed,
        )
        if approval is not None:
            approvals.announce(
                approval,
                1,
                action.label or action.qualified_name,
                path=f"/runs/{reproduction.hrid}/",
            )
        return reproduction


def check_inputs(
    user: User,
    action: Action | Workflow,
    project: Project,
    given: Mapping[str, Sequence[UUID]],
    errors: dict[str, list[str]],
    *,
    each: str | None = None,
    change_reason: str,
    updated: Sequence[Updates] | None = None,
) -> dict[str, list[Entity]]:
    """The entities for each input of a run in `project`, checked; problems go in `errors`.
    The `each` input is one entity per run: it may be given several. Those of `updated`
    inputs (by default, the action's), each with the fields it changes, must be ones the
    user can edit as `project`: a run writes as its own project alone, so a request sent
    between projects (ADR 0132) only in the fields of the side that project is."""
    for name in sorted(given.keys() - action.inputs.keys()):
        errors[f"inputs/{name}"] = [f"`{action.qualified_name}` has no input `{name}`."]
    given = {**given, **_from_project(action, project, given, errors)}
    wanted = {i for name in action.inputs for i in given.get(name, ())}
    found = {e.pk: e for e in access.visible(user).filter(pk__in=wanted)}
    if updated is None:
        updated = action.updates if isinstance(action, Action) else ()
    writes = {u.input: u.writes for u in updated}
    out: dict[str, list[Entity]] = {}
    for name, put in action.inputs.items():
        key = f"inputs/{name}"
        if key in errors:
            continue
        ids = list(given.get(name, ()))
        if not ids:
            if getattr(put, "from_project", False) and not put.optional:
                errors[key] = [f"{project.name} has no {_plural(put.type)} of its own yet."]
            elif not put.optional:
                errors[key] = ["Choose an entity for this input."]
            continue
        if put.cardinality == "one" and len(ids) > 1 and name != each:
            errors[key] = ["This input takes one entity."]
            continue
        if put.max is not None and len(ids) > put.max:
            errors[key] = [f"This input takes at most {put.max} entities."]
            continue
        if len(set(ids)) != len(ids):
            errors[key] = ["Each entity can be given once."]
            continue
        chosen: list[Entity] = []
        problems: list[str] = []
        for entity_id in ids:
            entity = found.get(entity_id)
            if entity is None:
                problems.append(f"No such entity, or you can't read it: {entity_id}.")
                continue
            if entity.archived_at is not None:
                problems.append(f"{entity.hrid} is archived.")
            elif not registry.is_a(entity.type, put.type):
                problems.append(f"{entity.hrid} is a {entity.type}, not a {put.type}.")
            elif name in writes and not access.can_edit(user, entity, acting_in=project):
                problems.append(
                    f"This action changes {entity.hrid}, and you can't edit it in its project."
                    if requests.spec_of(entity.type) is None
                    else f"This action changes {entity.hrid}, and you can't edit it as "
                    f"{project.name}."
                )
            elif name in writes and (side := _other_side(user, entity, project, writes[name])):
                problems.append(side)
            elif name in writes and (why := states.locked_why(entity)):
                problems.append(f"This action changes it, but {why}")
            chosen.append(entity)
        if problems:
            errors[key] = problems
        else:
            out[name] = chosen
    if updated and not change_reason.strip():
        from iki_server.entities import corrections

        targets: dict[UUID, set[str]] = {}
        replacements: dict[UUID, set[str]] = {}
        for update in updated:
            for entity in out.get(update.input, []):
                targets.setdefault(entity.pk, set()).update(update.writes)
                replacements.setdefault(entity.pk, set()).update(update.fields)
        if why := corrections.launch([found[pk] for pk in targets], targets, replacements):
            errors["reason"] = [why]
    _check_derived(user, action, project, out, errors)
    return out


def _check_derived(
    user: User,
    action: Action | Workflow,
    project: Project,
    chosen: Mapping[str, Sequence[Entity]],
    errors: dict[str, list[str]],
) -> None:
    """Each entity of an input ``derived_from`` another was made from that input's entity
    (ADR 0321): split, transferred or otherwise derived from it in the project, as far as
    the input says, as the launcher reads them."""
    from iki_server.entities import search
    from iki_server.graph import queries

    for name, put in action.inputs.items():
        made_from = getattr(put, "derived_from", None)
        given = chosen.get(name)
        if made_from is None or not given:
            continue
        key = f"inputs/{name}"
        sources = chosen.get(made_from.input)
        if not sources:
            errors[key] = [f"Choose the {made_from.input} these were made from first."]
            continue
        source = sources[0]
        q = queries.Query(
            source.pk, "downstream", made_from.depth, queries.kinds_of(made_from.edges)
        )
        try:
            found = queries.derived(user, project.pk, q, [e.pk for e in given])
        except search.TooSlow:
            errors[key] = [f"Finding what was made from {source.hrid} took too long."]
            continue
        stray = [
            f"{e.hrid} wasn't made from {source.hrid}, up to {made_from.depth} steps on."
            for e in given
            if e.pk not in found
        ]
        if stray:
            errors[key] = stray


#: The most records an input ``from_project`` is given, whatever its ``max``.
FROM_PROJECT_MAX = 1000


def _from_project(
    action: Action | Workflow,
    project: Project,
    given: Mapping[str, Sequence[UUID]],
    errors: dict[str, list[str]],
) -> dict[str, list[UUID]]:
    """What each of the action's inputs ``from_project`` is given (ADR 0232): every record
    of its type the project owns and hasn't archived, oldest first. They aren't chosen, so
    one given them is refused, as are more than it takes."""
    out: dict[str, list[UUID]] = {}
    for name, put in action.inputs.items():
        if not getattr(put, "from_project", False):
            continue
        key = f"inputs/{name}"
        if given.get(name):
            errors[key] = [
                f"It's given every {_plural(put.type, one=True)} {project.name} owns, so it "
                "isn't chosen: leave it out."
            ]
            continue
        at_most = min(put.max or FROM_PROJECT_MAX, FROM_PROJECT_MAX)
        ids = list(
            Entity.objects.filter(
                owner_project=project,
                type__in=sorted(subtypes(put.type)),
                archived_at__isnull=True,
                purged_at__isnull=True,
            )
            .order_by("pk")
            .values_list("pk", flat=True)[: at_most + 1]
        )
        if len(ids) > at_most:
            errors[key] = [
                f"{project.name} has more than {at_most} {_plural(put.type)}, the most this "
                "input takes. Archive those it no longer uses."
            ]
            continue
        out[name] = ids
    return out


def _plural(type_name: str, *, one: bool = False) -> str:
    """A type's records, as a sentence names them: "projects served"."""
    found = registry.types().get(type_name)
    if found is None:
        return "record" if one else "records"
    label = found.label if one else (found.label_plural or f"{found.label}s")
    return label[:1].lower() + label[1:] if label[1:2].islower() else label


def _other_side(user: User, entity: Entity, project: Project, fields: Iterable[str]) -> str:
    """Why a run in `project` can't change these fields of a request (ADR 0132): they're
    the other side's, which only a run in that side's project writes. Empty for another
    record, or when it can."""
    if requests.spec_of(entity.type) is None:
        return ""
    request = requests.of(entity)
    allowed = requests.sides(user, entity, request, acting_in=project)
    refused = requests.refused_fields(entity, sorted(fields), allowed, request)
    if not refused:
        return ""
    theirs = [n for n in refused if requests.is_service_field(entity.type, n)]
    quoted = [f"`{n}`" for n in sorted(refused)]
    listed = quoted[0] if len(quoted) == 1 else ", ".join(quoted[:-1]) + " and " + quoted[-1]
    them = "it" if len(quoted) == 1 else "them"
    if theirs and request is None:
        return (
            f"This action changes {listed} of {entity.hrid}, the service's once it's sent: "
            f"a run in the project it's sent to changes {them}, not one in {project.name}."
        )
    owner = request.service if theirs and request is not None else entity.owner_project
    assert owner is not None  # noqa: S101 - a request has a project
    return (
        f"This action changes {listed} of {entity.hrid}, {owner.name}'s side of the "
        f"request: a run in {owner.name} changes {them}, not one in {project.name}."
    )


def check_params(
    user: User,
    action: Action | Workflow,
    project: Project,
    given: Mapping[str, Any],
    errors: dict[str, list[str]],
) -> dict[str, Any]:
    for name in sorted(given.keys() - action.params.keys()):
        errors[f"params/{name}"] = [f"`{action.qualified_name}` has no param `{name}`."]
    values: dict[str, Any] = {}
    files: Refs | None = None
    for name, f in action.params.items():
        key = f"params/{name}"
        if name in given and given[name] is not None:
            if f.type == "file" or is_file_list(f):
                # Files the person can read, in the run's project, of a type and size the
                # param takes. One still being scanned is waited for (ADR 0234).
                files = files or Refs(
                    access.visible(user),
                    access.readable_files(user) & access.project_files(project),
                    scanning=True,
                )
                chosen = given[name] if isinstance(given[name], list) else [given[name]]
                if any(_elsewhere(user, project, v) for v in chosen):
                    errors[key] = [
                        f"That file isn't in {project.name}: a run reads only what's in its "
                        "project. Upload it there, or choose one of its files."
                        if not is_file_list(f)
                        else f"Not all those files are in {project.name}: a run reads only "
                        "what's in its project. Upload them there, or choose its files."
                    ]
                    continue
                if is_file_list(f) and len({str(v) for v in chosen}) != len(chosen):
                    errors[key] = ["Each file can be chosen once."]
                    continue
                try:
                    stored = to_db(f, given[name], files)
                except ValueError as error:
                    errors[key] = [f"The value {error}"]
                    continue
                values[name] = [str(v) for v in stored] if is_file_list(f) else str(stored)
                continue
            problems = value_problems(f, given[name])
            if problems:
                errors[key] = [f"The value {p}" for p in problems]
                continue
            values[name] = given[name]
        elif f.has_default:
            values[name] = f.default
        elif f.required:
            errors[key] = ["Choose a value for this param."]
    return values


def _elsewhere(user: User, project: Project, value: Any) -> bool:  # noqa: ANN401 - JSON
    """A file the user can read that isn't in `project`."""
    try:
        file_id = UUID(str(value))
    except ValueError:
        return False
    readable = access.readable_files(user).filter(pk=file_id)
    return readable.exists() and not access.project_files(project).filter(pk=file_id).exists()


def _next_hrid(prefix: str = HRID_PREFIX, sequence: str = HRID_SEQUENCE) -> str:
    # A run a check launches and rolls back (ADR 0228) spends no number.
    if (made := hrids.provisional_hrid(prefix)) is not None:
        return made
    return hrids.format_hrid(prefix, 6, hrids.draw(sequence))


def plugin_sha(plugin: str) -> str:
    record = registry.installed() or {}
    for entry in record.get("plugins", ()):
        if entry.get("name") == plugin:
            return str(entry.get("sha") or "")
    return ""


def changed_since(action: str, sha: str, *, since: str, then: str) -> str | None:
    """Why an approved run of `action`, asked for when its plugin was at commit `sha`, can't
    start: its plugin is at another commit now. None if it's at that one.

    An approval covers the code it was asked for (ADR 0079's 2026-12-11 amendment). A run
    waiting for its person's approval and a workflow's step both check this when they'd
    start, and fail with ``action_changed`` rather than run other code. `since` says when it
    was asked for ("this workflow started"), and `then` what to do instead ("Re-run it.")."""
    now = plugin_sha(action.split(".")[0])
    if now == sha:
        return None
    return (
        f"`{action}` changed since {since} (commit {_commit(sha)} → {_commit(now)}), so it "
        f"didn't run. {then}"
    )


def _commit(sha: str) -> str:
    return sha[:12] or "local code"


def cancel_batch(user: User, batch: RunBatch, *, reason: str = "") -> int:
    """Cancel every run of the batch that hasn't finished, as :func:`cancel` would each.
    Returns how many it cancelled or asked to stop."""
    if not permissions.can(user, TIER_PERMISSIONS[_batch_tier(batch)], batch.project):
        raise PermissionDenied
    count = 0
    with transaction.atomic():
        unfinished = (
            ActionRun.objects.filter(batch=batch, cancel_requested_at__isnull=True)
            .exclude(status__in=sorted(s.value for s in FINISHED))
            .order_by("id")
        )
        for run in unfinished:
            try:
                cancel(user, run, reason=reason)
            except Refused:
                continue  # it finished meanwhile
            count += 1
        audit.record(
            "run.batch_cancelled",
            actor=user,
            target=batch,
            project=batch.project,
            data={"runs": count, **({"reason": reason} if reason else {})},
        )
    return count


def _batch_tier(batch: RunBatch) -> str:
    tier = ActionRun.objects.filter(batch=batch).values_list("tier", flat=True).first()
    return tier or "backend"


def cancel(user: User, run: ActionRun, *, reason: str = "") -> ActionRun:
    """Cancel a run: at once if no worker has it yet, or by asking its worker to stop.

    Whoever may launch the run's tier in its project may cancel it.
    """
    if not permissions.can(user, TIER_PERMISSIONS[run.tier], run.project):
        raise PermissionDenied
    with transaction.atomic():
        # Jobs before their run, as the queue locks them, so the two never deadlock.
        job = Job.objects.select_for_update().filter(run=run).order_by("-attempt").first()
        run = ActionRun.objects.select_for_update().get(pk=run.pk)
        if run.finished:
            raise Refused(f"{run.hrid} has already finished ({run.get_status_display().lower()}).")
        if run.cancel_requested_at is not None:
            return run
        now = timezone.now()
        data = {"reason": reason} if reason else {}
        if job is None or job.state in (
            JobState.QUEUED,
            JobState.AWAITING_APPROVAL,
            JobState.PARKED,
        ):
            # A parked attempt stays as it ended: it parked.
            if job is not None and job.state != JobState.PARKED:
                job.state = JobState.CANCELLED
                job.finished_at = now
                job.save(update_fields=["state", "finished_at"])
            run.status = RunStatus.CANCELLED
            run.finished_at = now
            run.cancel_requested_at = now
            run.cancel_requested_by = user
            run.save(
                update_fields=[
                    "status",
                    "finished_at",
                    "cancel_requested_at",
                    "cancel_requested_by",
                ]
            )
            audit.record("run.cancelled", actor=user, target=run, project=run.project, data=data)
            # Queued again after an interruption, it may have saved progress (ADR 0069).
            endings.ended(run, job)
            # Parked on an outside API's job: the API is asked to cancel it (ADR 0130).
            sends.cancel_parked(run)
            if run.approval_id is not None:
                approvals.settle(
                    RunApproval.objects.select_for_update().get(pk=run.approval_id), user
                )
        else:
            run.cancel_requested_at = now
            run.cancel_requested_by = user
            run.save(update_fields=["cancel_requested_at", "cancel_requested_by"])
            audit.record(
                "run.cancel_requested", actor=user, target=run, project=run.project, data=data
            )
            if job.state == JobState.COMMITTING and hasattr(job, "bulk_import"):
                # Its import stops at its next chunk, writing nothing (ADR 0056).
                from iki_server.runs import tasks

                tasks.import_creates.enqueue(str(job.bulk_import.pk))
            else:
                # Its worker is watching for this: the command stops within a second. In a
                # packed job, it stops once every run in it is cancelled (ADR 0055).
                queue.notify_job(job.packed_into_id or job.pk)
        live.changed(run.pk, run.batch_id)
    return run
