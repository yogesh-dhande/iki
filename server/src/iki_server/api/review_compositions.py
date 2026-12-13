"""Composing a type's review stages in the app (ADR 0370).

- ``GET /review-compositions/{type}``: the flow new records of the type follow here, as
  steps an admin can edit, the version it is and every version composed before, with
  who saved each, when, why and what changed. With ``project``, the project's; without,
  the deployment's default.
- ``POST /review-compositions/{type}/check``: a draft checked as saving checks it, each
  problem with the step it concerns, and the flow drawn as the server would enforce it.
- ``PUT /review-compositions/{type}``: saves a draft as the next version, which new
  records follow. Records already made keep the version they started with.

Reading needs the project's read access (any signed-in person for the deployment's);
checking and saving need its Admin (an Org Admin for the deployment's default).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from django.http import HttpRequest
from ninja import Field, Router, Schema
from pydantic import ConfigDict

from iki_server.accounts.models import User
from iki_server.api import common
from iki_server.api.entities import FlowFieldOut, _flow_field
from iki_server.api.problems import Problem
from iki_server.entities import registry
from iki_server.org import lab_roles, permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.reviews import choices, compose, pins, readiness
from iki_server.reviews.models import Composition

router = Router(tags=["reviews"])

Meaning = Literal[
    "", "authorship", "review", "approval", "verification", "responsibility", "witness"
]


class CompositionStage(Schema):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(max_length=200, description="Its name, such as “Statistical review”.")
    role: str = Field(max_length=200, description="The lab role whose holders sign it.")
    meaning: Meaning = Field(
        description="What its signature means; empty for a step set without a signature."
    )


class CompositionStep(Schema):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(
        min_length=1,
        max_length=63,
        description="Its state, for a step the current version has; any other name for a "
        "new one, which saving names.",
    )
    label: str = Field(max_length=200)
    stages: list[CompositionStage] = Field(
        max_length=compose.MAX_STAGES,
        description="Who signs it: one stage, or several signed in parallel, each by "
        "someone else. All must sign.",
    )
    creator: bool = Field(True, description="Its signers are someone other than its creator.")
    editors: bool = Field(True, description="Its signers are someone other than its editors.")
    apart_from: list[str] = Field(
        default_factory=list,
        max_length=compose.MAX_STEPS,
        description="The keys of earlier steps whose signers its signers must be someone "
        "other than.",
    )
    can_return: bool = Field(
        False,
        description="Its signers can return the record for correction instead of signing.",
    )


class CompositionDraft(Schema):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(max_length=200, description="The flow's name, such as “Regulated QC”.")
    summary: str = Field(
        "", max_length=500, description="What it asks of people; written from its steps if empty."
    )
    steps: list[CompositionStep] = Field(max_length=compose.MAX_STEPS + 1)


class CompositionCheckIn(Schema):
    model_config = ConfigDict(extra="forbid")

    draft: CompositionDraft


class CompositionSaveIn(Schema):
    model_config = ConfigDict(extra="forbid")

    draft: CompositionDraft
    reason: str = Field(max_length=choices.MAX_REASON, description="Why it's changed.")
    based_on: str = Field(
        max_length=160,
        description="The procedure version new records followed when the draft was read: "
        "`current.procedure`. Saving is refused if it changed since.",
    )


class CompositionProblemOut(Schema):
    message: str
    code: str
    step: int | None = Field(description="The step it concerns, from 0; null for the flow.")
    stage: int | None = Field(description="The stage of that step it concerns, if one.")


class CompositionPersonOut(Schema):
    id: UUID
    name: str


class CompositionImportOut(Schema):
    deployment: str = Field(description="The deployment it was composed at.")
    bundle_import: UUID | None = Field(
        description="The import that brought it, if you may see it: an Org Admin who is the "
        "project's Admin."
    )
    project_slug: str | None = Field(
        description="The project it was imported into, for the import's link: null when "
        "`bundle_import` is."
    )


class CompositionVersionOut(Schema):
    version: int
    procedure: str = Field(description="The procedure version it installed.")
    flow: str
    based_on: str = Field(description="The procedure version it was edited from.")
    based_on_label: str
    composed_by: CompositionPersonOut
    composed_at: datetime
    reason: str
    changes: list[str] = Field(description="What changed from the version it was based on.")
    imported_from: CompositionImportOut | None = Field(
        description="For a version a bundle import brought (ADR 0378): where it was composed. "
        "Who composed it and when are as it was composed there."
    )


class CompositionCurrentOut(Schema):
    procedure: str = Field(description="What new records follow, as `plugin.name@version`.")
    procedure_label: str
    version: int = Field(description="The procedure's version number.")
    flow: str
    flow_label: str
    owner: Literal["plugin", "app"] = Field(
        description="`plugin`: a plugin's file declares it, and saving makes a copy owned "
        "here; `app`: it was composed in the app."
    )
    plugin: str | None = Field(description="The plugin that declares it, for a plugin's.")
    inherited: bool = Field(
        description="It's the deployment's default, or an ancestor type's choice: saving "
        "makes this place's own."
    )
    composed: CompositionVersionOut | None


class CompositionOut(Schema):
    entity_type: str
    type_label: str
    project: UUID | None = Field(description="Null for the deployment's default.")
    can_edit: bool
    why_not: str | None = Field(description="Why the caller can't compose it, if they can't.")
    regulated: bool = Field(
        description="It's a regulated flow: its last step stays an approval by someone "
        "independent of whoever created, edited or signed the record before."
    )
    open_label: str | None = Field(description="The state records start in, such as Recorded.")
    current: CompositionCurrentOut | None = Field(
        description="What new records follow. Null: nothing is chosen yet."
    )
    draft: CompositionDraft | None = Field(description="The current flow, as steps to edit.")
    next_version: int = Field(description="The version number saving makes.")
    versions: list[CompositionVersionOut] = Field(description="Every version, newest first.")


class CompositionCheckOut(Schema):
    problems: list[CompositionProblemOut]
    changes: list[str] = Field(description="What saving changes, a sentence each.")
    field: FlowFieldOut | None = Field(
        description="The review field a record following the draft would have, to draw. Null "
        "when the draft has problems, or for a type that only opens work for others."
    )


def _place(me: User, project: UUID | None, action: Action) -> Any:  # noqa: ANN401 - a Project or None
    return common.project(me, project, action) if project else None


def _type(name: str) -> str:
    if name not in registry.types():
        raise Problem(404, f"There’s no entity type {name}.")
    choices.reviewed(name)
    return name


def _person(user: User) -> dict[str, Any]:
    return {"id": user.pk, "name": user.name or user.email}


def _imported_from(me: User, row: Composition) -> dict[str, Any] | None:
    made = row.bundle_import
    if made is None:
        return None
    shown = permissions.can(me, Action.PROJECT_IMPORT, made.project)
    return {
        "deployment": str(made.source.get("deployment", "")),
        "bundle_import": made.pk if shown else None,
        "project_slug": made.project.slug if shown else None,
    }


def _version_out(me: User, row: Composition) -> dict[str, Any]:
    return {
        "version": row.version,
        "procedure": row.procedure_id,
        "flow": row.flow,
        "based_on": row.based_on_id,
        "based_on_label": row.based_on.label,
        "composed_by": _person(row.composed_by),
        "composed_at": row.composed_at,
        "reason": row.reason,
        "changes": list(row.changes),
        "imported_from": _imported_from(me, row),
    }


def _draft_out(draft: compose.Draft) -> dict[str, Any]:
    return {
        "label": draft.label,
        "summary": draft.summary,
        "steps": [
            {
                "key": s.key,
                "label": s.label,
                "stages": [vars(x) for x in s.stages],
                "creator": s.creator,
                "editors": s.editors,
                "apart_from": list(s.apart_from),
                "can_return": s.can_return,
            }
            for s in draft.steps
        ],
    }


def _draft_in(draft: CompositionDraft) -> compose.Draft:
    return compose.Draft(
        label=draft.label,
        summary=draft.summary,
        steps=tuple(
            compose.Step(
                key=s.key,
                label=s.label,
                stages=tuple(compose.Stage(x.label, x.role, x.meaning) for x in s.stages),
                creator=s.creator,
                editors=s.editors,
                apart_from=tuple(s.apart_from),
                can_return=s.can_return,
            )
            for s in draft.steps
        ),
    )


def _why_not(me: User, project: Any, type_name: str) -> str | None:  # noqa: ANN401 - a Project or None
    if compose.can_edit(me, project):
        return None
    if project is None:
        return "Only an Org Admin changes the deployment’s default review stages."
    if project.archived_at is not None:
        return f"{project.name} is archived. Restore it to change how it reviews."
    return f"Only {project.name}’s Admins change how its records are reviewed."


def composition(me: User, project: Any, type_name: str) -> dict[str, Any]:  # noqa: ANN401 - a Project or None
    found = registry.types()[type_name]
    now = compose.current(project, type_name)
    rows = compose.versions(project, type_name)
    can = compose.can_edit(me, project)
    why = _why_not(me, project, type_name)
    out: dict[str, Any] = {
        "entity_type": type_name,
        "type_label": found.label or found.name,
        "project": project.pk if project is not None else None,
        "can_edit": can and now is not None,
        "why_not": why
        or (
            None
            if now is not None
            else "Choose how these records are reviewed first, from a starter. Then you can "
            "change its stages here."
        ),
        "regulated": False,
        "open_label": None,
        "current": None,
        "draft": None,
        "next_version": compose.next_version(project, type_name),
        "versions": [_version_out(me, r) for r in rows],
    }
    if now is None:
        return out
    procedure = pins.installed(now.procedure_id)
    binding = {
        **pins.binding(project.pk if project else None, type_name, now.procedure_id),
        **now.binding,
    }
    made = compose.composed(now.procedure_id)
    out["regulated"] = readiness.needs_second_factor(procedure, now.flow)
    out["open_label"] = procedure.states[procedure.flows[now.flow].route[0]].label
    out["current"] = {
        "procedure": now.procedure_id,
        "procedure_label": procedure.label,
        "version": procedure.version,
        "flow": now.flow,
        "flow_label": procedure.flows[now.flow].label,
        "owner": "app" if made is not None else "plugin",
        "plugin": None if made is not None else procedure.plugin,
        "inherited": now.project_id != (project.pk if project else None)
        or now.entity_type != type_name,
        "composed": _version_out(me, made) if made is not None else None,
    }
    out["draft"] = _draft_out(compose.draft_of(procedure, now.flow, binding))
    return out


@router.get(
    "/review-compositions/{qualified:name}",
    response=CompositionOut,
    summary="A type's review stages, to compose",
    by_alias=True,
)
def get_composition(request: HttpRequest, name: str, project: UUID | None = None) -> dict[str, Any]:
    me = common.caller(request)
    common.require_scope(me, "read")
    found = _place(me, project, Action.PROJECT_READ)
    return composition(me, found, _type(name))


def _checked(me: User, project: Any, type_name: str, draft: CompositionDraft) -> dict[str, Any]:  # noqa: ANN401 - a Project or None
    now = compose.current(project, type_name)
    if now is None:
        raise Refused(
            "Choose how these records are reviewed first, from a starter. Then you can change "
            "its stages here."
        )
    base = pins.installed(now.procedure_id)
    binding = {
        **pins.binding(project.pk if project else None, type_name, now.procedure_id),
        **now.binding,
    }
    wanted = _draft_in(draft)
    built = compose.check(
        type_name,
        project,
        base,
        now.flow,
        binding,
        wanted,
        version=compose.next_version(project, type_name),
    )
    field = None
    if not built.problems and built.procedure is not None:
        preview = compose.preview_field(type_name, built.procedure, now.flow, built.binding)
        field = _flow_field(preview) if preview is not None else None
    return {
        "problems": [vars(p) for p in built.problems],
        "changes": compose.describe_changes(
            compose.draft_of(base, now.flow, binding),
            wanted,
            lab_roles.labels(),
            base,
            now.flow,
        ),
        "field": field,
    }


@router.post(
    "/review-compositions/{qualified:name}/check",
    response=CompositionCheckOut,
    summary="Check a draft of a type's review stages",
    by_alias=True,
)
def check_composition(
    request: HttpRequest, name: str, payload: CompositionCheckIn, project: UUID | None = None
) -> dict[str, Any]:
    """The draft checked as saving checks it, saving nothing."""
    me = common.caller(request)
    common.require_scope(me, "write")
    choices.require_person(me)
    found = _place(me, project, Action.PROJECT_MANAGE)
    if found is None:
        permissions.require(me, Action.ORG_MANAGE)
    type_name = _type(name)
    return _checked(me, found, type_name, payload.draft)


@router.put(
    "/review-compositions/{qualified:name}",
    response=CompositionOut,
    summary="Save a type's review stages as a new version",
    by_alias=True,
)
def put_composition(
    request: HttpRequest, name: str, payload: CompositionSaveIn, project: UUID | None = None
) -> dict[str, Any]:
    """Saves the draft as the next version, which records made from then on follow. A
    procedure a plugin's file declares stays as it is: saving makes a copy owned here."""
    me = common.caller(request)
    common.require_scope(me, "write")
    found = _place(me, project, Action.PROJECT_MANAGE)
    type_name = _type(name)
    compose.save(
        me,
        project=found,
        type_name=type_name,
        draft=_draft_in(payload.draft),
        reason=payload.reason,
        based_on=payload.based_on,
    )
    return composition(me, found, type_name)
