"""Which procedure a reviewed record follows, and its review field as that procedure has it
(ADRs 0301, 0302, 0304).

Creating a record of a reviewed type stamps ``review_procedure`` and ``review_flow``:
from the project's choice for the type or an ancestor, else the deployment's default,
else, for ``pinned: {by: field}``, from the record that field names. A request is pinned
as it's sent instead, from its service's choice, in a revision of its own (ADR 0305).
Neither is a refusal, :class:`ProcedureNotChosen`: a record is never made under a
procedure no one chose. The stamp never changes.

A record's review field is its type's, with the states, guards, roles and signatures of
its pinned flow compiled from the procedure version installed here, the procedure's
slots bound to the lab roles its project chose for them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass, field, replace
from functools import cache, lru_cache
from typing import TYPE_CHECKING, Any

from django.db.models import Q

from iki_server.entities import registry
from iki_server.org.services import Refused
from iki_server.reviews import readiness, sync
from iki_server.reviews.models import Choice, Procedure
from iki_spec import effective, procedures
from iki_spec.model import (
    PINNED_FIELDS,
    Field,
    ReviewProcedure,
    ReviewSpec,
    names_people,
)

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.entities.models import Entity, Revision
    from iki_server.org.models import Project

__all__ = [
    "Pin",
    "ProcedureNotChosen",
    "ProcedureUnfit",
    "at_send",
    "binding",
    "bound",
    "chosen",
    "creation_choice",
    "field_of",
    "flow_field",
    "followers",
    "forget",
    "governing",
    "installed",
    "misfits",
    "nearest",
    "not_ready",
    "people_kind",
    "pin_of",
    "pin_sent",
    "review_of",
    "stamp",
]


class ProcedureNotChosen(Refused):
    """No one has chosen the procedure a new record of the type would follow."""

    code = "procedure_not_chosen"


class ProcedureUnfit(Refused):
    """The procedure a new record would follow doesn't fit what its type, or a type that
    follows it, needs (ADR 0301)."""

    code = "procedure_unfit"


@dataclass(frozen=True)
class Pin:
    #: Who plays the procedure's slots on the record, once :func:`bound` has read it.
    binding: Mapping[str, str] | None = field(default=None, kw_only=True, compare=False)
    procedure: str
    flow: str

    @property
    def regulated(self) -> bool:
        return procedures.regulated(installed(self.procedure), self.flow)


def review_of(type_name: str) -> tuple[str, ReviewSpec] | None:
    """The type in ``type_name``'s lineage that declares its review, and the review."""
    types = registry.types()
    found = types.get(type_name)
    return effective.review_of(types, found) if found is not None else None


@cache
def installed(qualified: str) -> ReviewProcedure:
    """An installed procedure version, as it was installed: a version never changes."""
    return sync.from_definition(Procedure.objects.get(qualified=qualified).definition)


def forget() -> None:
    """Forgets every version read, and every flow compiled from one: as a version is
    installed (:func:`~iki_server.reviews.sync.keep`)."""
    installed.cache_clear()
    _compiled.cache_clear()


def _lineage(type_name: str) -> tuple[str, ...]:
    return registry.effective(type_name).chain


def _follows(type_name: str) -> tuple[str, ...]:
    """The types the record a follower's ``pinned: {by: field}`` names may be; none for a
    type that isn't a follower."""
    found = review_of(type_name)
    if found is None or found[1].by is None:
        return ()
    ref = registry.effective(type_name).fields.get(found[1].by)
    return tuple(t for t in (ref.to if ref is not None else ()) if t in registry.types())


def governing(type_name: str) -> list[str]:
    """The types whose choice pins ``type_name``'s records, each followed by its ancestors,
    nearest first: its own lineage, then for a follower the lineage of each type its ``by``
    may name, and of each type theirs may, however far, up to the type whose procedure is
    chosen (ADR 0305)."""
    out: list[str] = []
    seen = {type_name}
    queue = [type_name]
    while queue:
        name = queue.pop(0)
        out += [t for t in _lineage(name) if t not in out]
        for target in _follows(name):
            if target not in seen:
                seen.add(target)
                queue.append(target)
    return out


def followers(type_name: str) -> list[str]:
    """The reviewed types whose records follow the procedure chosen for ``type_name``'s,
    however far, nearest first: each whose ``by`` may name one of its records, then each
    whose ``by`` may name one of theirs (ADR 0305)."""
    types = registry.types()
    out: list[str] = []
    seen = {type_name}
    queue = [type_name]
    while queue:
        name = queue.pop(0)
        lineage = _lineage(name)
        for candidate in types:
            if candidate in seen:
                continue
            if any(t in lineage or name in _lineage(t) for t in _follows(candidate)):
                seen.add(candidate)
                out.append(candidate)
                queue.append(candidate)
    return out


def misfits(
    type_name: str, procedure: ReviewProcedure, flows: Iterable[str], *, own: bool = True
) -> list[str]:
    """Why ``procedure``'s ``flows`` can't review ``type_name``'s records (unless not
    ``own``) or those of any type that follows them, however far, one sentence each, as
    the validator says them; empty if they fit (ADR 0301)."""
    from iki_server.entities import notebook_templates

    template = registry.is_a(type_name, notebook_templates.TYPE)
    template_procedure = procedure.qualified_name == notebook_templates.REVIEW_PROCEDURE
    if template and not template_procedure:
        return ["Choose the notebook template approval procedure for controlled blank forms."]
    if template_procedure and not template:
        return ["The notebook template approval procedure is for controlled blank forms."]
    flows = list(flows)
    types = registry.types()
    out: list[str] = []
    for name in [*([type_name] if own else []), *followers(type_name)]:
        found = review_of(name)
        if found is None:
            continue
        for sentence in procedures.misfits(
            found[1], types[name].label, procedure, flows, fields=registry.effective(name).fields
        ):
            if sentence not in out:
                out.append(sentence)
    return out


def _unfit(sentences: list[str]) -> ProcedureUnfit:
    return ProcedureUnfit(
        " ".join(sentences) + " A project Admin chooses one that fits in Project settings → "
        "Starters."
    )


def nearest(lineage: Iterable[str], choices: Mapping[str, Choice]) -> Choice | None:
    """The choice for this type or its nearest ancestor, within one scope."""
    return next((choices[name] for name in lineage if name in choices), None)


def chosen(project: Project, type_name: str) -> Choice | None:
    """The current choice for ``type_name``'s new records in ``project``: the project's for
    it or its nearest ancestor with one, else the deployment's, likewise."""
    lineage = _lineage(type_name)
    rows = list(
        Choice.objects.filter(
            Q(project=project) | Q(project__isnull=True),
            entity_type__in=lineage,
            superseded_at__isnull=True,
        ).select_related("procedure")
    )
    return nearest(
        lineage, {c.entity_type: c for c in rows if c.project_id is not None}
    ) or nearest(lineage, {c.entity_type: c for c in rows if c.project_id is None})


def _not_chosen(project: Project, type_name: str) -> ProcedureNotChosen:
    from iki_server.setup import starters

    label = registry.types()[type_name].label
    lineage = _lineage(type_name)
    offered = sorted(
        {f"“{s.label}”" for s, _ in starters.declared().values() if s.governs in lineage}
    )
    where = f", from {' or '.join(offered)}" if offered else ""
    return ProcedureNotChosen(
        f"{label} has no review procedure in {project.name}. A project Admin chooses one "
        f"in Project settings → Starters{where}."
    )


def _entity_id(value: Any) -> Any:  # noqa: ANN401 - a reference as the form gives it
    return getattr(value, "pk", value)


def _project_pin(project: Project, type_name: str, found: tuple[str, ReviewSpec]) -> Pin:
    choice = chosen(project, type_name)
    if choice is None:
        raise _not_chosen(project, type_name)
    if (
        choice.flow == "regulated_qc"
        and choice.procedure.plugin == "iki/core"
        and choice.procedure.name == "notebook_review"
        and registry.is_a(type_name, "iki/core.NotebookEntry")
        and choice.procedure_id not in sync.declared()
    ):
        raise ProcedureNotChosen(
            "This project uses a retired Regulated QC notebook procedure. A project "
            "Admin chooses the current procedure in Project settings → Starters."
        )
    pin = Pin(choice.procedure_id, choice.flow)
    review = found[1]
    if review.opens:
        unfit = misfits(type_name, installed(pin.procedure), [pin.flow], own=False)
        if unfit:
            raise _unfit(unfit)
    elif choice.entity_type != type_name and review_of(choice.entity_type) != found:
        unfit = misfits(type_name, installed(pin.procedure), [pin.flow])
        if unfit:
            raise _unfit(unfit)
    return pin


def creation_choice(project: Project, type_name: str) -> Pin | None:
    """Check and return the project pin available before a new record has values.

    A procedure inherited from a reference needs the actual record, so it is checked
    when the record is created. Requests are checked as they are sent.
    """
    found = review_of(type_name)
    if found is not None and found[1].by is None and not at_send(type_name):
        return _project_pin(project, type_name, found)
    return None


def stamp(
    project: Project, type_name: str, given: Mapping[str, Any], *, inherited: Pin | None = None
) -> dict[str, Any]:
    """What a new record of ``type_name`` in ``project`` is pinned to, as its values:
    ``review_procedure``, ``review_flow`` and its review field, in its flow's first state.
    Empty for a type that isn't reviewed. Raises :class:`ProcedureNotChosen`."""
    from iki_server.entities.models import Entity

    found = review_of(type_name)
    if found is None or at_send(type_name):
        return {}
    _, review = found
    if inherited is not None:
        pin = inherited
    elif review.by is not None:
        opener_id = _entity_id(given.get(review.by))
        opener = Entity.objects.filter(pk=opener_id).first() if opener_id else None
        followed = pin_of(opener) if opener is not None else None
        label = registry.types()[type_name].label
        if followed is None:
            raise ProcedureNotChosen(
                f"{label} follows the review procedure of its {review.by}, which has none."
            )
        pin = followed
        # A record follows only a procedure that fits what its own type needs.
        unfit = procedures.misfits(
            review,
            label,
            installed(pin.procedure),
            [pin.flow],
            fields=registry.effective(type_name).fields,
        )
        if unfit:
            raise _unfit(unfit)
    else:
        pin = _project_pin(project, type_name, found)
    out: dict[str, Any] = {"review_procedure": pin.procedure, "review_flow": pin.flow}
    if not review.opens:
        out[review.field] = installed(pin.procedure).flows[pin.flow].open
    return out


def at_send(type_name: str) -> bool:
    """Whether ``type_name``'s records are pinned as they're sent to a service, from its
    choice, rather than as they're created: a request's (ADR 0305)."""
    found = review_of(type_name)
    return (
        found is not None
        and found[1].opens
        and registry.effective(type_name).service.request is not None
    )


def not_ready(service: Project, type_name: str) -> str | None:
    """Why ``service`` can't take ``type_name``'s requests yet, for whoever would send it
    one: requests are pinned as they're sent, from the service's choice of how their
    deliverables are reviewed (ADR 0305), and it hasn't chosen. None when it can."""
    if not at_send(type_name):
        return None
    choice = chosen(service, type_name)
    if choice is not None:
        return readiness.signing_problem(installed(choice.procedure_id), choice.flow)
    t = registry.types()[type_name]
    return (
        f"It hasn't chosen how the deliverables of its {(t.label_plural or t.label).lower()} "
        "are reviewed, so it can't take them yet. Its Admins choose in Project settings → "
        "Starters."
    )


def pin_sent(
    user: User, entity: Entity, service: Project, *, reason: str = ""
) -> tuple[Pin, Revision | None]:
    """Pins a request as it's sent to ``service``, from the service's choice for its type:
    the service owns how its work is reviewed. ``entity`` is the request, locked. The pin
    is a revision of its own, ``sent``, by ``user`` for ``reason``, with its history row, as
    any change to a record's values is (ADR 0305): its trail says who pinned it, when and
    to what. A request pinned already keeps its pin, and gets no revision. Returns the pin
    it's held to, and the revision that pinned it. Raises :class:`ProcedureNotChosen`."""
    choice = chosen(service, entity.type)
    if choice is None:
        t = registry.types()[entity.type]
        raise ProcedureNotChosen(
            f"{service.name} hasn't chosen how the deliverables of its "
            f"{(t.label_plural or t.label).lower()} are reviewed, so it can't take this one "
            "yet. Its Admin chooses in Project settings → Starters."
        )
    pin = Pin(choice.procedure_id, choice.flow)
    unfit = misfits(entity.type, installed(pin.procedure), [pin.flow], own=False)
    if unfit:
        raise _unfit(unfit)
    if problem := readiness.signing_problem(installed(pin.procedure), pin.flow):
        raise ProcedureUnfit(problem)
    held = pin_of(entity)
    if held is not None:
        return held, None
    return pin, _write_pin(user, entity, pin, service, reason)


def _write_pin(user: User, locked: Entity, pin: Pin, service: Project, reason: str) -> Revision:
    """Writes a request's pin as its ``sent`` revision, checked as any change is, under the
    row's lock. A state that locks the request doesn't stop it, as it doesn't stop a hold
    (ADR 0321): the pin isn't an edit of what the lock keeps."""
    from iki_server.entities import pipeline, services, states
    from iki_server.entities.models import RevisionKind
    from iki_server.entities.values import shape

    note = reason.strip()
    said = f"Sent to {service.name}." + (f" {note}" if note else "")
    before = list(locked.locked_by)
    plan = pipeline.Plan(
        user=user,
        form=shape(locked.type),
        kind=RevisionKind.SENT,
        entity=locked,
        rows=services.Rows.of(services.specific(locked)),
        values={"review_procedure": pin.procedure, "review_flow": pin.flow},
        reason=said,
        project=locked.owner_project,
        hold_reason=said,
        # Which procedure reviews its deliverables isn't what a check reads (ADR 0080).
        rechecks=False,
    )
    checked = pipeline.evaluate(plan)
    if before:
        states.transition_lock(locked.pk, before, [])
        plan.rows = services.Rows.of(services.specific(locked))
    revision = pipeline.commit(plan, checked).revision
    assert revision is not None  # noqa: S101 - a pin's revision
    if before:
        states.transition_lock(locked.pk, [], before)
    locked.revision = revision.number
    return revision


def pin_of(entity: Entity) -> Pin | None:
    """The procedure and flow ``entity`` was pinned to, or None for one that isn't
    reviewed (or a registry entry)."""
    from iki_server.entities.values import shape

    if entity.registry_id is not None or review_of(entity.type) is None:
        return None
    part = shape(entity.type).part_of("review_procedure")
    row = part.model._default_manager.filter(pk=entity.pk).values(*PINNED_FIELDS).first()
    return _pin(row)


def _pin(row: Mapping[str, Any] | None) -> Pin | None:
    if not row or not row["review_procedure"]:
        return None
    return Pin(row["review_procedure"], row["review_flow"])


def pins_of(
    entities: Iterable[Entity], *, stored: Mapping[Any, Mapping[str, Any]] | None = None
) -> dict[Any, Pin | None]:
    """:func:`pin_of` for many records, from their stored values if already read."""
    from iki_server.entities.values import shape

    out: dict[Any, Pin | None] = {}
    by_type: dict[str, list[Any]] = {}
    for entity in entities:
        out[entity.pk] = None
        if entity.registry_id is None and review_of(entity.type) is not None:
            if stored is None:
                by_type.setdefault(entity.type, []).append(entity.pk)
            else:
                out[entity.pk] = _pin(stored[entity.pk])
    for type_name, ids in by_type.items():
        part = shape(type_name).part_of("review_procedure")
        rows = part.model._default_manager.filter(pk__in=ids).values("pk", *PINNED_FIELDS)
        for row in rows:
            out[row["pk"]] = _pin(row)
    return out


def bound(entities: Iterable[Entity], pinned: Mapping[Any, Pin | None]) -> dict[Any, Pin | None]:
    """``pinned``, what :func:`pins_of` read for ``entities``, each pin with its
    :func:`binding`: one read for all of them."""
    keys = {
        entity.pk: (entity.owner_project_id, entity.type, pin.procedure)
        for entity in entities
        if (pin := pinned.get(entity.pk)) is not None
        # A record that opens a review has no field of its own for its slots to play.
        and (found := review_of(entity.type)) is not None
        and not found[1].opens
    }
    bindings = _bindings(set(keys.values()))
    return {
        pk: replace(pin, binding=bindings[keys[pk]]) if pin is not None and pk in keys else pin
        for pk, pin in pinned.items()
    }


def binding(project_id: Any, type_name: str, qualified: str) -> dict[str, str]:  # noqa: ANN401 - a UUID
    """Who plays each of ``qualified``'s slots on ``type_name``'s records in the project:
    the binding its latest choice of that procedure made (the project's, else the
    deployment's), else each slot's ``iki/lab_roles`` role (ADR 0304)."""
    key = (project_id, type_name, qualified)
    return _bindings({key})[key]


def _bindings(keys: Set[tuple[Any, str, str]]) -> dict[tuple[Any, str, str], dict[str, str]]:
    """:func:`binding` for each project, type and procedure."""
    from iki_server.org import lab_roles

    out = _chosen_bindings(keys)
    for key in keys - out.keys():
        out[key] = procedures.default_binding(installed(key[2]), lab_roles.declared())
    return out


def chosen_binding(project_id: Any, type_name: str, qualified: str) -> dict[str, str] | None:  # noqa: ANN401 - a UUID
    """The binding the latest choice of ``qualified`` for ``type_name`` made, in the
    project or else the deployment, or None if it was never chosen there."""
    key = (project_id, type_name, qualified)
    return _chosen_bindings({key}).get(key)


def _chosen_bindings(
    keys: Set[tuple[Any, str, str]],
) -> dict[tuple[Any, str, str], dict[str, str]]:
    """:func:`chosen_binding` for each project, type and procedure that has one: one read."""
    if not keys:
        return {}
    # A follower is played as the record it follows is, however far it follows (ADR 0305).
    lineages = {type_name: governing(type_name) for _, type_name, _ in keys}
    made: dict[tuple[Any, str], list[Mapping[str, Any]]] = {}
    for row in Choice.objects.filter(
        Q(project_id__in={project_id for project_id, _, _ in keys if project_id is not None})
        | Q(project__isnull=True),
        entity_type__in={t for lineage in lineages.values() for t in lineage},
        procedure_id__in={qualified for _, _, qualified in keys},
    ).values("project_id", "procedure_id", "entity_type", "binding", "chosen_at"):
        made.setdefault((row["project_id"], row["procedure_id"]), []).append(row)
    out: dict[tuple[Any, str, str], dict[str, str]] = {}
    for project_id, type_name, qualified in keys:
        lineage = lineages[type_name]
        # The project's, else the deployment's.
        for owner in (project_id, None):
            rows = [r for r in made.get((owner, qualified), ()) if r["entity_type"] in lineage]
            if rows:
                latest = min(
                    rows,
                    key=lambda c: (
                        lineage.index(c["entity_type"]),
                        -c["chosen_at"].timestamp(),
                    ),
                )
                out[project_id, type_name, qualified] = dict(latest["binding"])
                break
    return out


def people_kind(type_name: str) -> procedures.PeopleKind:
    """Whether each person path of ``type_name``'s records names a list of people, one, or
    none, as a compiled flow reads them."""
    return _people(type_name)


def _people(type_name: str) -> procedures.PeopleKind:
    """For a person path of ``type_name``'s records: a list of people (True), one
    (False), or not a person (None)."""
    fields = registry.effective(type_name).fields

    def kind(path: str) -> bool | None:
        head, _, tail = path.partition(".")
        f: Field | None = fields.get(head)
        if f is not None and tail:
            if f.type != "ref" or len(f.to) != 1 or f.to[0] not in registry.types():
                return None
            f = registry.effective(f.to[0]).fields.get(tail)
        if f is None or not names_people(f):
            return None
        return f.type == "list"

    return kind


@lru_cache(maxsize=1024)
def _compiled(
    type_name: str, qualified: str, flow: str, bound: tuple[tuple[str, str], ...]
) -> Field:
    found = review_of(type_name)
    assert found is not None  # noqa: S101 - only reviewed types are pinned
    _, review = found
    placeholder = registry.effective(type_name).fields[review.field]
    compiled = procedures.review_field(
        review, installed(qualified), flow, binding=dict(bound), people=_people(type_name)
    )
    return replace(placeholder, states=compiled.states, initial=compiled.initial)


def flow_field(type_name: str, pin: Pin, bound: Mapping[str, str] | None = None) -> Field:
    """``type_name``'s review field as a record pinned to ``pin`` has it, its slots played
    by ``bound`` (no one, if not given: as guards' variables are typed)."""
    return _compiled(type_name, pin.procedure, pin.flow, tuple(sorted((bound or {}).items())))


def field_of(entity: Entity, pin: Pin | None = None) -> Field | None:
    """``entity``'s review field, with the states of the flow it's pinned to, or None for
    a record that isn't reviewed or has no review field of its own."""
    found = review_of(entity.type)
    if found is None or found[1].opens:
        return None
    pin = pin if pin is not None else pin_of(entity)
    if pin is None:
        return None
    held = pin.binding
    if held is None:
        held = binding(entity.owner_project_id, entity.type, pin.procedure)
    return flow_field(entity.type, pin, held)
