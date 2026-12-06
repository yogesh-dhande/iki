"""Composing a type's review stages in the app (ADR 0370).

A project's Admin, or an Org Admin for the deployment's default, edits the flow new
records of a type follow: its steps in order, each signed by one person or by several in
parallel, who signs each (a lab role), and whom each signer must be someone other than.
What they compose is turned into a review procedure manifest and checked as a plugin's
file is (:func:`check`): against the same schema, read by the same reader, with the same
procedure checks and the same pairing with the type (ADR 0301), and then against the
people who could sign it here.

Saving installs it as a new procedure version owned by the app (``app/<place>``), which
never changes, and makes it the current choice for the type (ADR 0302). Records made from
then on are pinned to it; records already made keep the version they started with, and
their decisions. The first version composed from a plugin's procedure is a copy: the
plugin's file stays as it is. Each version is kept with who saved it, when, why and what
changed (:class:`~iki_server.reviews.models.Composition`), and audited.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from django.db import connection, transaction

from iki_server.audit import log as audit
from iki_server.entities import people, registry
from iki_server.org import lab_roles, permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.reviews import choices, pins, sync
from iki_server.reviews.models import Choice, Composition, Flow, FlowState, Procedure
from iki_spec import procedures, schemas
from iki_spec.model import SIGNATURE_MEANINGS, Field, ReviewProcedure, ReviewState

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.org.models import Project

__all__ = [
    "MEANINGS",
    "CompositionChanged",
    "CompositionInvalid",
    "Draft",
    "Problem",
    "Stage",
    "Step",
    "check",
    "composed",
    "draft_of",
    "save",
    "versions",
]

#: Where the app keeps the procedures it composes, as their plugin part.
APP = "app/"
#: What a stage's signature can mean. A submission (authorship) is its maker's alone.
MEANINGS = ("authorship", "review", "approval", "verification", "responsibility", "witness")
#: The most steps after the first state, and the most stages in one step: the schema's.
MAX_STEPS = 9
MAX_STAGES = 5


class CompositionChanged(Refused):
    """Someone changed how the type is reviewed here since the editor read it."""

    code = "review_composition_changed"


class CompositionInvalid(Refused):
    """A draft that can't be saved: ``extensions`` lists each problem with its step."""

    code = "review_composition_invalid"

    def __init__(self, problems: Sequence[Problem]) -> None:
        super().__init__(
            problems[0].message if len(problems) == 1 else "Fix the problems shown, then save."
        )
        self.extensions = {"problems": [vars(p) for p in problems]}


@dataclass(frozen=True)
class Stage:
    """One signature of a step: who gives it (a lab role), what it means and its name."""

    label: str
    role: str
    meaning: str


@dataclass(frozen=True)
class Step:
    """A step records pass through after their first state: one stage, signed by one
    person, or several in parallel, each by someone else.

    ``key`` names it in the draft: an existing step's state, or any other name for a new
    one, which saving names. ``apart_from`` lists the keys of earlier steps whose signers
    its signers must be someone other than."""

    key: str
    label: str
    stages: tuple[Stage, ...]
    creator: bool = True
    editors: bool = True
    apart_from: tuple[str, ...] = ()
    #: Its signers can return the record for correction instead of signing.
    can_return: bool = False


@dataclass(frozen=True)
class Draft:
    """A flow as the editor composes it."""

    label: str
    steps: tuple[Step, ...]
    summary: str = ""


@dataclass(frozen=True)
class Problem:
    """Why a draft can't be saved, in plain words, and the step (and stage) it concerns:
    None for the flow as a whole."""

    message: str
    code: str
    step: int | None = None
    stage: int | None = None


@dataclass
class Built:
    """A draft as a procedure, and what checking it found."""

    manifest: dict[str, Any]
    binding: dict[str, str]
    #: Each step's state, in order.
    names: list[str]
    procedure: ReviewProcedure | None = None
    problems: list[Problem] = field(default_factory=list)


# --- Where, and from what ---------------------------------------------------------------------


def _place(project: Project | None) -> str:
    return f"{APP}project_{project.pk.hex}" if project is not None else f"{APP}deployment"


def _name(type_name: str) -> str:
    """The app's procedure name for a type's compositions: its name in snake case, and a
    few characters of a digest so two plugins' types of one name don't share it."""
    local = type_name.rpartition(".")[2]
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", local).lower()
    snake = re.sub(r"[^a-z0-9]+", "_", snake).strip("_") or "type"
    if not snake[0].isalpha():
        snake = "t_" + snake
    snake = re.sub(r"_+", "_", snake)[:40].rstrip("_")
    return f"{snake}_{hashlib.sha256(type_name.encode()).hexdigest()[:8]}"


def _require(user: User, project: Project | None) -> None:
    choices.require_person(user)
    if project is None:
        permissions.require(user, Action.ORG_MANAGE)
    else:
        permissions.require(user, Action.PROJECT_MANAGE, project)
        if project.archived_at is not None:
            raise Refused(f"{project.name} is archived. Restore it to change how it reviews.")


def can_edit(user: User, project: Project | None) -> bool:
    if user.is_service_account:
        return False
    if project is None:
        return permissions.can(user, Action.ORG_MANAGE)
    return project.archived_at is None and permissions.can(user, Action.PROJECT_MANAGE, project)


def current(project: Project | None, type_name: str) -> Choice | None:
    """What new records of the type follow here: the project's choice for it or an
    ancestor, else the deployment's; for the deployment, its own default."""
    if project is not None:
        return pins.chosen(project, type_name)
    lineage = registry.effective(type_name).chain
    rows = list(
        Choice.objects.filter(
            project__isnull=True, entity_type__in=lineage, superseded_at__isnull=True
        ).select_related("procedure")
    )
    rows.sort(key=lambda c: lineage.index(c.entity_type))
    return rows[0] if rows else None


def composed(qualified: str) -> Composition | None:
    """The composition that made an app-owned procedure version, or None for a plugin's."""
    if not qualified.startswith(APP):
        return None
    return (
        Composition.objects.filter(procedure_id=qualified)
        .select_related("composed_by", "project")
        .first()
    )


def versions(project: Project | None, type_name: str) -> list[Composition]:
    """Every version composed for the type here, newest first."""
    return list(
        Composition.objects.filter(project=project, entity_type=type_name)
        .select_related("composed_by", "based_on")
        .order_by("-version")
    )


# --- A procedure, as the editor reads it ---------------------------------------------------


def draft_of(procedure: ReviewProcedure, flow: str, binding: Mapping[str, str]) -> Draft:
    """A procedure's flow as steps: each state after the first on its route."""
    route = procedure.flows[flow].route
    steps: list[Step] = []
    for i, name in enumerate(route[1:], start=1):
        st = procedure.states[name]
        steps.append(
            Step(
                key=name,
                label=st.label,
                stages=_stages(st, binding),
                creator=any(ex.kind == "creator" for ex in st.independent_of),
                editors=any(ex.kind == "editors" for ex in st.independent_of),
                apart_from=tuple(
                    s
                    for ex in st.independent_of
                    if ex.kind == "signers"
                    for s in ex.states
                    if s in route[1:i]
                ),
                can_return=_returned_by(procedure, route[i - 1]) is not None and i > 1,
            )
        )
    found = procedure.flows[flow]
    return Draft(label=found.label, steps=tuple(steps), summary=found.summary)


def _returned_by(procedure: ReviewProcedure, state: str) -> str | None:
    returns = procedure.states[state].returns
    return returns.by if returns is not None else None


def _stages(st: ReviewState, binding: Mapping[str, str]) -> tuple[Stage, ...]:
    if st.signature is not None:
        slot = st.set_by[0] if st.set_by else ""
        return (Stage(st.signature.label, binding.get(slot, ""), st.signature.meaning),)
    if st.signatures:
        return tuple(Stage(s.label, binding.get(s.by, ""), s.meaning) for s in st.signatures)
    # An unsigned step: whoever plays its slot sets it, and no one signs.
    slot = st.set_by[0] if st.set_by else ""
    return (Stage(st.label, binding.get(slot, ""), ""),)


# --- From the editor's draft to a manifest ----------------------------------------------------


def _slug(label: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:40].rstrip("_") or "step"
    if not base[0].isalpha():
        base = "s_" + base
    base = re.sub(r"_+", "_", base)
    name, n = base, 2
    while name in taken:
        name = f"{base}_{n}"
        n += 1
    return name


def _slot_names(
    base: ReviewProcedure, binding: Mapping[str, str], roles: Sequence[str]
) -> dict[str, str]:
    """A slot for each role a stage names: the slot the base binds it to, where it does,
    else one named after the role."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    for slot, role in binding.items():
        if role in roles and role not in out and slot in base.slots:
            out[role] = slot
            taken.add(slot)
    for role in roles:
        if role in out:
            continue
        base_name = re.sub(r"[^a-z0-9]+", "_", role.rpartition(".")[2].lower()).strip("_")
        if not base_name or not base_name[0].isalpha() or base_name in permissions_roles():
            base_name = "signer_" + base_name if base_name else "signer"
        name, n = base_name[:44], 2
        while name in taken:
            name = f"{base_name[:44]}_{n}"
            n += 1
        out[role] = name
        taken.add(name)
    return out


def permissions_roles() -> tuple[str, ...]:
    """The project roles a slot can't be named after (the schema's ``roleName``)."""
    return ("viewer", "editor", "runner", "admin")


def _summary(draft: Draft, labels: Mapping[str, str], open_label: str) -> str:
    if not draft.steps:
        return f"The work is kept as {open_label.lower()}, and no one signs it."
    parts = []
    for step in draft.steps:
        who = [labels.get(s.role, s.role) for s in step.stages]
        if len(who) > 1:
            parts.append(f"{step.label} (" + ", ".join(who) + ", in parallel)")
        else:
            parts.append(f"{step.label} ({who[0]})")
    text = "Recorded, then " + ", then ".join(parts) + "."
    return text[:500]


def build(
    base: ReviewProcedure,
    base_flow: str,
    binding: Mapping[str, str],
    draft: Draft,
    *,
    plugin: str,
    name: str,
    version: int,
) -> Built:
    """The procedure manifest ``draft`` composes from ``base``'s ``base_flow``: what it
    keeps of the base (each kept state's description, reason, lock and on-edit return; the
    first state; the flow's other moves and guards on the states it still has; the
    procedure's label, description and annotations) and what the draft changes."""
    flow = base.flows[base_flow]
    open_name = flow.route[0]
    roles = list(dict.fromkeys(s.role for step in draft.steps for s in step.stages))
    slot_of = _slot_names(base, binding, roles)
    labels = lab_roles.labels()
    taken = {open_name}
    names: list[str] = []
    for step in draft.steps:
        if step.key in base.states and step.key != open_name and step.key not in taken:
            st_name = step.key
        else:
            st_name = _slug(step.label, taken | set(base.states))
        taken.add(st_name)
        names.append(st_name)
    keys = {step.key: names[i] for i, step in enumerate(draft.steps)}
    base_states = procedures_manifest_states(base)

    states: dict[str, Any] = {}
    open_state = dict(base_states[open_name])
    open_state["set_by"] = [slot_of[r] for r in roles] or open_state.get("set_by") or []
    if not open_state["set_by"]:
        open_state.pop("set_by")
    states[open_name] = open_state
    for i, step in enumerate(draft.steps):
        st_name = names[i]
        kept = base_states.get(st_name, {}) if st_name in base.states else {}
        state: dict[str, Any] = {"label": step.label.strip()}
        for k in ("reason", "on_edit"):
            if k in kept:
                state[k] = kept[k]
        state["locks"] = kept.get("locks", True)
        slots = list(dict.fromkeys(slot_of[s.role] for s in step.stages))
        if slots:
            state["set_by"] = slots
        signed = [s for s in step.stages if s.meaning]
        if len(signed) == 1 and len(step.stages) == 1:
            stage = signed[0]
            sig: dict[str, Any] = {"meaning": stage.meaning}
            if stage.label.strip():
                sig["label"] = stage.label.strip()
            old = base.states[st_name].signature if st_name in base.states else None
            if old is not None and old.meaning == stage.meaning and old.statement:
                sig["statement"] = old.statement
            state["signature"] = sig
        elif signed:
            state["signatures"] = [
                {
                    "meaning": s.meaning,
                    **({"label": s.label.strip()} if s.label.strip() else {}),
                    "by": slot_of[s.role],
                }
                for s in step.stages
            ]
        if signed and any(s.meaning == "authorship" for s in signed) and len(step.stages) == 1:
            state["maker"] = True
        elif signed:
            apart: list[Any] = []
            if step.creator:
                apart.append("creator")
            if step.editors:
                old_editors = next(
                    (x for x in kept.get("independent_of", ()) if _is_editors(x)), None
                )
                apart.append(old_editors if old_editors is not None else "editors")
            earlier = [keys[k] for k in step.apart_from if k in keys and keys[k] in names[:i]]
            if earlier:
                apart.append({"signers": list(dict.fromkeys(earlier))})
            if apart:
                state["independent_of"] = apart
        if kept.get("description") and _same_step(base, st_name, step, binding):
            state["description"] = kept["description"]
        states[st_name] = state
    # A step whose signers can return the record: the step before it says so.
    for i, step in enumerate(draft.steps):
        if step.can_return and i > 0 and step.stages:
            states[names[i - 1]]["returns"] = {"to": open_name, "by": slot_of[step.stages[0].role]}

    route = [open_name, *names]
    moves = {
        target: [s for s in sources if s in states]
        for target, sources in flow.moves.items()
        if target in states
    }
    moves = {t: s for t, s in moves.items() if s}
    guards = []
    for extra in flow.guards:
        on = [s for s in extra.on if s in route]
        if on:
            guards.append(
                {
                    "name": extra.guard.name,
                    "on": on,
                    "reads": list(extra.guard.reads),
                    "check": extra.guard.check,
                    "message": extra.guard.message,
                }
            )
    open_label = base.states[open_name].label
    flow_out: dict[str, Any] = {
        "label": draft.label.strip(),
        "summary": draft.summary.strip() or _summary(draft, labels, open_label),
        "route": route,
    }
    if moves:
        flow_out["moves"] = moves
    if guards:
        flow_out["guards"] = guards
    slots_out = {}
    for role in roles:
        slot = slot_of[role]
        found = base.slots.get(slot)
        slots_out[slot] = {
            "label": found.label if found is not None else labels.get(role, slot),
            **(
                {"description": found.description}
                if found is not None and found.description
                else {}
            ),
        }
    if not slots_out:
        # A procedure has a slot; one no step names is only a warning.
        slots_out = {s: {"label": base.slots[s].label} for s in list(base.slots)[:1]}
    manifest: dict[str, Any] = {
        "apiVersion": "iki/v1",
        "kind": "ReviewProcedure",
        "name": name,
        "version": version,
        "label": base.label,
        **({"description": base.description} if base.description else {}),
        "slots": slots_out,
        "states": states,
        "flows": {base_flow: flow_out},
    }
    if base.annotations:
        manifest["annotations"] = dict(base.annotations)
    bound = {slot_of[r]: r for r in roles}
    for slot in slots_out:
        bound.setdefault(slot, binding.get(slot, ""))
    return Built(manifest=manifest, binding=bound, names=names)


def _is_editors(item: Any) -> bool:  # noqa: ANN401 - a manifest's exclusion
    return item == "editors" or (isinstance(item, dict) and "editors" in item)


def _same_step(base: ReviewProcedure, name: str, step: Step, binding: Mapping[str, str]) -> bool:
    st = base.states[name]
    return st.label == step.label.strip() and _stages(st, binding) == step.stages


def procedures_manifest_states(procedure: ReviewProcedure) -> dict[str, dict[str, Any]]:
    """Each of a procedure's states as its manifest declares it."""
    out: dict[str, dict[str, Any]] = {}
    for name, st in procedure.states.items():
        state: dict[str, Any] = {"label": st.label}
        if st.description:
            state["description"] = st.description
        if st.set_by:
            state["set_by"] = list(st.set_by)
        if st.locks:
            state["locks"] = True
        if st.reason:
            state["reason"] = st.reason
        if st.on_edit:
            state["on_edit"] = st.on_edit
        if st.independent_of:
            state["independent_of"] = [_exclusion(ex) for ex in st.independent_of]
        out[name] = state
    return out


def _exclusion(ex: Any) -> Any:  # noqa: ANN401 - an Exclusion, as a manifest has it
    if ex.kind == "creator":
        return "creator"
    if ex.kind == "editors":
        return {"editors": {"fields": list(ex.fields)}} if ex.fields else "editors"
    if ex.kind == "signers":
        return {"signers": list(ex.states)}
    return {"people": list(ex.people)}


# --- Checking -------------------------------------------------------------------------------


def _plain(message: str, words: Mapping[str, str]) -> str:
    """A manifest's message in the editor's words: each `name` it quotes as its label."""
    return re.sub(
        r"`([^`]+)`",
        lambda m: f"“{words[m.group(1)]}”" if m.group(1) in words else m.group(1),
        message,
    )


#: What a procedure check means for a step the editor composed, in its words.
STEP_WORDS = {
    "signer-undeclared": "Say whom its signer must be someone other than: at least whoever "
    "created the record.",
    "parallel-authorship": "A submission is signed by whoever made the record alone. Give it "
    "a step of its own.",
    "parallel-maker": "Its signers review someone else’s work, so say whom they must be "
    "someone other than.",
    "return-after-approval": "An approval or release can’t be followed by a return for "
    "correction: the step before this one approves.",
    "regulated-release": "This is a regulated flow, so its last step is a QA approval whose "
    "signer is someone other than whoever created or edited the record and everyone who "
    "signed before.",
}


def _step_of(path: Sequence[str | int], names: Sequence[str]) -> tuple[int | None, int | None]:
    """The step (and stage) a manifest path is in, or None for the flow as a whole."""
    if len(path) >= 2 and path[0] == "states" and path[1] in names:
        index = names.index(str(path[1]))
        if len(path) >= 3 and path[2] == "returns":
            # Declared on the step before the one whose signers return it.
            return (index + 1 if index + 1 < len(names) else index), None
        stage = path[3] if len(path) >= 4 and path[2] == "signatures" else None
        return index, stage if isinstance(stage, int) else None
    if len(path) >= 2 and path[0] == "flows":
        return None, None
    return None, None


def check(
    type_name: str,
    project: Project | None,
    base: ReviewProcedure,
    base_flow: str,
    binding: Mapping[str, str],
    draft: Draft,
    *,
    version: int,
) -> Built:
    """The draft as a procedure, and why it can't be saved, if it can't: the plugin
    validator's own checks, the pairing with the type and every type that follows it, the
    lab roles, and, for a project, whether the people who hold them can sign it with every
    pair kept apart."""
    plugin = _place(project)
    built = build(
        base, base_flow, binding, draft, plugin=plugin, name=_name(type_name), version=version
    )
    out = built.problems
    labels = lab_roles.labels()
    declared = lab_roles.declared()
    words = {n: draft.steps[i].label for i, n in enumerate(built.names)}
    words.update({n: st.label for n, st in base.states.items() if n not in words})
    words[base_flow] = draft.label
    words.update({slot: labels.get(role, role) for slot, role in built.binding.items()})

    if not draft.label.strip():
        out.append(Problem("Name the flow.", "flow-label"))
    if len(draft.steps) > MAX_STEPS:
        out.append(Problem(f"A flow has at most {MAX_STEPS} steps.", "too-many-steps"))
    for i, step in enumerate(draft.steps):
        if not step.label.strip():
            out.append(Problem("Name this step.", "step-label", i))
        if not step.stages:
            out.append(Problem("Give this step someone who signs it.", "no-stages", i))
        if len(step.stages) > MAX_STAGES:
            out.append(
                Problem(f"A step has at most {MAX_STAGES} stages in parallel.", "too-many", i)
            )
        for j, stage in enumerate(step.stages):
            if stage.role not in declared:
                out.append(Problem("Choose the lab role that signs it.", "unknown-role", i, j))
            # A step one person sets without signing has no meaning; a parallel one is signed.
            if stage.meaning not in MEANINGS and (stage.meaning or len(step.stages) > 1):
                out.append(Problem("Choose what its signature means.", "meaning", i, j))
            if len(step.stages) > 1 and not stage.label.strip():
                out.append(Problem("Name this stage.", "stage-label", i, j))
        if len(step.stages) > 1 and len({s.label.strip() for s in step.stages}) < len(step.stages):
            out.append(Problem("Give each stage of this step its own name.", "same-label", i))
        if step.can_return and i == 0:
            out.append(
                Problem(
                    "The first step can’t return the record: it’s still being recorded.",
                    "return-first",
                    i,
                )
            )
    if out:
        return built
    # The plugin validator's own checks, in order: the schema, then the procedure's rules.
    for issue in schemas.check("review-procedure", built.manifest):
        at_step, at_stage = _step_of(issue.path, built.names)
        out.append(Problem(_plain(issue.message, words), "schema", at_step, at_stage))
    if out:
        return built
    procedure = procedures.read_procedure(plugin, built.manifest, None)
    built.procedure = procedure
    for found in procedures.check_procedure(procedure):
        if found.warning:
            continue
        at_step, at_stage = _step_of(found.path, built.names)
        if found.code == "regulated-release":
            at_step = len(built.names) - 1 if built.names else None
        message = STEP_WORDS.get(found.code) or _plain(found.message, words)
        problem = Problem(message, found.code, at_step, at_stage)
        if problem not in out:
            out.append(problem)
    # The pairing with the type, and every type that follows it (ADR 0301).
    name = procedure.qualified_name
    for sentence in pins.misfits(type_name, procedure, [base_flow]):
        text = sentence.replace(f"{name} can't review ", "This flow can’t review ")
        out.append(Problem(_plain(text, words), "misfit"))
    if not out and project is not None:
        out.extend(_staffing(project, procedure, base_flow, type_name, built))
    return built


def _staffing(
    project: Project, procedure: ReviewProcedure, flow: str, type_name: str, built: Built
) -> list[Problem]:
    """Whether the people who hold each role in ``project`` can sign every stage, with
    every pair that must be different people kept apart."""
    review = pins.review_of(type_name)
    plan = procedures.staffing(procedure, flow, review[1] if review is not None else None)
    holders: dict[str, set[Any]] = {}
    out: list[Problem] = []
    for slot in plan.slots:
        role = built.binding.get(slot, "")
        holders[slot] = set(people.nameable(project, role).values_list("pk", flat=True))
    for key, slots in plan.steps.items():
        if any(holders.get(s) for s in slots):
            continue
        state = plan.state_of(key)
        step = built.names.index(state) if state in built.names else None
        stage = int(key.rpartition(".")[2]) if key != state else (0 if step is not None else None)
        role = lab_roles.label(built.binding.get(slots[0], "")) if slots else "the role"
        out.append(
            Problem(
                f"No one in {project.name} holds {role}. Give the role to a member on the "
                "Members tab first.",
                "no-holders",
                step,
                stage if step is not None and len(procedure.states[state].signatures) > 1 else None,
            )
        )
    if not out and not procedures.can_staff(plan, holders):
        out.append(
            Problem(
                f"Not enough different people in {project.name} hold these roles for each "
                "step’s signer to be someone other than those they must be. Give the roles "
                "to more members on the Members tab, or ask for fewer different people.",
                "cant-staff",
            )
        )
    return out


# --- Saving ---------------------------------------------------------------------------------


def _lock(project: Project | None, type_name: str) -> None:
    """Serializes compositions and choices for one type in one place."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"iki-review-composition:{_place(project)}:{type_name}"],
        )


def _next_version(project: Project | None, type_name: str) -> int:
    latest = (
        Composition.objects.filter(project=project, entity_type=type_name)
        .order_by("-version")
        .values_list("version", flat=True)
        .first()
    )
    return (latest or 0) + 1


def next_version(project: Project | None, type_name: str) -> int:
    return _next_version(project, type_name)


def save(
    user: User,
    *,
    project: Project | None,
    type_name: str,
    draft: Draft,
    reason: str,
    based_on: str,
) -> Composition:
    """Installs ``draft`` as the next version and makes it the current choice for the type
    here. ``based_on``: the procedure version the editor started from, which must still
    be the current choice. Raises :class:`Refused` with the first problem, and
    :class:`CompositionChanged` when someone changed it meanwhile."""
    _require(user, project)
    choices.reviewed(type_name)
    reason = reason.strip()
    if not reason:
        raise Refused(
            "Say why you’re changing it: a change to a review procedure is kept with its reason.",
            field="reason",
        )
    if len(reason) > choices.MAX_REASON:
        raise Refused(f"Say why in {choices.MAX_REASON} characters or fewer.", field="reason")
    with transaction.atomic():
        _lock(project, type_name)
        now = current(project, type_name)
        if now is None:
            raise Refused(
                "Choose how these records are reviewed first, from a starter. Then you can "
                "change its stages here."
            )
        if now.procedure_id != based_on:
            raise CompositionChanged(
                "Someone changed how these records are reviewed here since you opened it. "
                "Review the current stages, then save again."
            )
        base = pins.installed(now.procedure_id)
        binding = pins.binding(project.pk if project else None, type_name, now.procedure_id)
        binding = {**binding, **now.binding}
        version = _next_version(project, type_name)
        built = check(type_name, project, base, now.flow, binding, draft, version=version)
        if built.problems or built.procedure is None:
            raise CompositionInvalid(built.problems or [Problem("It can’t be saved.", "")])
        procedure = built.procedure
        before = draft_of(base, now.flow, binding)
        changes = describe_changes(before, draft, lab_roles.labels(), base, now.flow)
        if not changes:
            raise Refused("Nothing changed: these are the stages new records follow already.")
        data = sync.definition(procedure)
        row = Procedure.objects.create(
            qualified=procedure.qualified_name,
            plugin=procedure.plugin,
            name=procedure.name,
            version=procedure.version,
            label=procedure.label,
            definition=data,
            digest=sync.digest(data),
        )
        for flow_name, flow in procedure.flows.items():
            Flow.objects.create(procedure=row, name=flow_name, label=flow.label)
            FlowState.objects.bulk_create(
                FlowState(procedure=row, flow=flow_name, state=s, locks=procedure.states[s].locks)
                for s in flow.states
            )
        composition = Composition.objects.create(
            procedure=row,
            project=project,
            entity_type=type_name,
            version=version,
            flow=now.flow,
            based_on_id=now.procedure_id,
            based_on_flow=now.flow,
            binding=built.binding,
            changes=changes,
            reason=reason,
            composed_by=user,
        )
        audit.record(
            "review.procedure_composed",
            actor=user,
            target=composition,
            project=project,
            data={
                "type": type_name,
                "procedure": row.qualified,
                "version": version,
                "flow": now.flow,
                "based_on": now.procedure_id,
                "binding": built.binding,
                "changes": changes,
                "reason": reason,
                "definition": data,
            },
        )
        choices.choose(
            user,
            project=project,
            type_name=type_name,
            procedure=row.qualified,
            flow=now.flow,
            binding=built.binding,
            reason=reason,
        )
    return composition


# --- What changed ---------------------------------------------------------------------------


def _who(stage: Stage, labels: Mapping[str, str]) -> str:
    role = labels.get(stage.role, stage.role.rpartition(".")[2])
    meaning = SIGNATURE_MEANINGS[stage.meaning].label if stage.meaning in SIGNATURE_MEANINGS else ""
    return f"{stage.label} by {role}" + (f" ({meaning})" if meaning else "")


def _signed_by(step: Step, labels: Mapping[str, str]) -> str:
    who = [_who(s, labels) for s in step.stages]
    if len(who) > 1:
        return ", ".join(who[:-1]) + " and " + who[-1] + ", in parallel"
    return who[0] if who else "no one"


def _apart(step: Step, label_of: Mapping[str, str]) -> list[str]:
    out = []
    if step.creator:
        out.append("whoever created the record")
    if step.editors:
        out.append("whoever edited it")
    out += [f"whoever signed “{label_of.get(k, k)}”" for k in step.apart_from]
    return out


def describe_changes(
    before: Draft,
    after: Draft,
    labels: Mapping[str, str],
    base: ReviewProcedure | None = None,
    base_flow: str | None = None,
) -> list[str]:
    """What ``after`` changes from ``before``, a sentence each, as the audit trail and the
    version history say it."""
    out: list[str] = []
    old = {s.key: s for s in before.steps}
    new = {s.key: s for s in after.steps}
    label_of = {**{k: s.label for k, s in old.items()}, **{k: s.label for k, s in new.items()}}
    if before.label != after.label.strip():
        out.append(f"Renamed the flow “{before.label}” to “{after.label.strip()}”.")
    for key, step in old.items():
        if key not in new:
            out.append(f"Removed the step “{step.label}”.")
    for key, step in new.items():
        if key not in old:
            out.append(f"Added the step “{step.label}”, signed by {_signed_by(step, labels)}.")
    kept_before = [k for k in old if k in new]
    kept_after = [k for k in new if k in old]
    if kept_before != kept_after:
        order = ", then ".join(f"“{new[k].label}”" for k in kept_after)
        out.append(f"Changed the order of the steps to {order}.")
    for key in kept_after:
        a, b = old[key], new[key]
        if a.label != b.label.strip():
            out.append(f"Renamed the step “{a.label}” to “{b.label.strip()}”.")
        if a.stages != b.stages:
            out.append(f"“{b.label}” is now signed by {_signed_by(b, labels)}.")
        if _apart(a, label_of) != _apart(b, label_of):
            apart = _apart(b, label_of)
            out.append(
                f"“{b.label}”’s signer must now be someone other than "
                + (", ".join(apart[:-1]) + " and " + apart[-1] if len(apart) > 1 else apart[0])
                + "."
                if apart
                else f"“{b.label}”’s signer no longer needs to be someone else."
            )
        if a.can_return != b.can_return:
            out.append(
                f"“{b.label}”’s signers can now return the record for correction."
                if b.can_return
                else f"“{b.label}”’s signers can no longer return the record for correction."
            )
    if base is not None and base_flow is not None:
        kept = {s.key for s in after.steps}
        route = [base.flows[base_flow].route[0], *kept]
        out.extend(
            f"The check “{extra.guard.message}” no longer applies: its step was removed."
            for extra in base.flows[base_flow].guards
            if not any(s in route for s in extra.on)
        )
    return out


def preview_field(
    type_name: str, procedure: ReviewProcedure, flow: str, binding: Mapping[str, str]
) -> Field | None:
    """The review field a record pinned to the draft would have, to draw: None for a type
    that only opens work for others."""
    found = pins.review_of(type_name)
    if found is None or found[1].opens:
        return None
    review = found[1]
    placeholder = registry.effective(type_name).fields[review.field]
    compiled = procedures.review_field(
        review, procedure, flow, binding=dict(binding), people=pins.people_kind(type_name)
    )
    return replace(placeholder, states=compiled.states, initial=compiled.initial)
