"""The flows a reviewed type's records can follow, to draw (ADR 0306).

A reviewed type's review field has no states of its own: a record's are its pinned
procedure's flow (ADR 0301). So a type's flow lists, for its review field, each flow a
project could pin it to: those an installed starter offers for it (or for the types its
records follow), the project's current choice and the deployment's default, and a pin
asked for by name, such as a record's own. Each is compiled as the server enforces it,
its slots played by the roles that choice binds them to.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from iki_server.reviews import pins
from iki_server.reviews.models import Choice
from iki_spec.model import Field

if TYPE_CHECKING:
    from iki_server.org.models import Project

__all__ = ["Drawn", "DrawnFlow", "drawn"]


@dataclass
class DrawnFlow:
    procedure: str
    procedure_label: str
    flow: str
    label: str
    summary: str
    #: The review field as a record pinned to it has it; None for a type that only opens.
    field: Field | None
    starter: str | None = None
    suggested: bool = False
    chosen: bool = False
    default: bool = False
    pinned: bool = False
    #: The procedure's version number.
    version: int = 0
    #: For a version composed in the app (ADR 0370): who saved it, when and why.
    composed: dict[str, Any] | None = None


@dataclass
class Drawn:
    field: str | None
    follows: str | None
    flows: list[DrawnFlow] = dataclasses.field(default_factory=list)
    #: Pinned as it's sent, by the choice of the project it's sent to (ADR 0305).
    on_send: bool = False


def _current(project: Project | None, governing: list[str]) -> Choice | None:
    """The nearest current choice for one of the ``governing`` types, in ``project`` alone
    (None: the deployment's default alone)."""
    rows = list(
        Choice.objects.filter(
            project=project, entity_type__in=governing, superseded_at__isnull=True
        )
    )
    rows.sort(key=lambda c: governing.index(c.entity_type))
    return rows[0] if rows else None


@dataclass
class _Offer:
    procedure: str
    flow: str
    summary: str
    starter: str
    suggested: bool
    #: Who plays each slot as the starter binds it, before anyone chooses.
    binding: dict[str, str]


def _offered(governing: list[str]) -> Iterator[_Offer]:
    """Each flow an installed starter offers for one of the ``governing`` types."""
    from iki_server.setup import starters

    for qualified, (starter, procedure) in sorted(starters.declared().items()):
        if starter.governs not in governing:
            continue
        bound = starters.binding(starter, procedure)
        for flow in starter.flows:
            yield _Offer(
                procedure=starter.procedure,
                flow=flow,
                summary=starter.summaries.get(flow) or procedure.flows[flow].summary,
                starter=qualified,
                suggested=flow == starter.suggested,
                binding=bound,
            )


def _composed(flows: Iterator[DrawnFlow] | Any) -> None:  # noqa: ANN401 - DrawnFlows
    """Says who composed each app-owned version drawn: one read, and none when every one
    is a plugin's."""
    from iki_server.reviews import compose
    from iki_server.reviews.models import Composition

    flows = list(flows)
    owned = {f.procedure for f in flows if f.procedure.startswith(compose.APP)}
    if not owned:
        return
    rows = {
        c.procedure_id: c
        for c in Composition.objects.filter(procedure_id__in=owned).select_related("composed_by")
    }
    for f in flows:
        row = rows.get(f.procedure)
        if row is not None:
            f.composed = {
                "version": row.version,
                "project": row.project_id,
                "by": row.composed_by.name or row.composed_by.email,
                "at": row.composed_at,
                "reason": row.reason,
            }


def drawn(type_name: str, project: Project | None, pin: pins.Pin | None = None) -> Drawn | None:
    """``type_name``'s review flows, or None for a type that isn't reviewed."""
    found = pins.review_of(type_name)
    if found is None:
        return None
    _, review = found
    governing = pins.governing(type_name)
    chosen = _current(project, governing) if project is not None else None
    default = _current(None, governing)
    flows: dict[tuple[str, str], DrawnFlow] = {}

    def add(procedure: str, flow: str, summary: str | None = None) -> DrawnFlow:
        key = (procedure, flow)
        if key not in flows:
            installed = pins.installed(procedure)
            flows[key] = DrawnFlow(
                procedure=procedure,
                procedure_label=installed.label,
                flow=flow,
                label=installed.flows[flow].label,
                summary=summary or installed.flows[flow].summary,
                field=None,
                version=installed.version,
            )
        return flows[key]

    # Before a procedure is chosen, its slots are played as its starter binds them.
    offered: dict[str, dict[str, str]] = {}
    for offer in _offered(governing):
        made = add(offer.procedure, offer.flow, offer.summary)
        made.starter = made.starter or offer.starter
        made.suggested = made.suggested or offer.suggested
        offered.setdefault(offer.procedure, offer.binding)
    if default is not None:
        add(default.procedure_id, default.flow).default = True
    if chosen is not None:
        add(chosen.procedure_id, chosen.flow).chosen = True
    if pin is not None:
        add(pin.procedure, pin.flow).pinned = True
    _composed(flows.values())
    for (procedure, flow), made in flows.items():
        if review.opens:
            continue
        # Drawn with the roles that play its slots here: the project's binding, else the
        # deployment's, else its starter's, else each slot's shared role (ADR 0304).
        project_id = project.pk if project else None
        bound = pins.chosen_binding(project_id, type_name, procedure)
        if bound is None:
            bound = offered.get(procedure) or pins.binding(project_id, type_name, procedure)
        made.field = pins.flow_field(type_name, pins.Pin(procedure, flow), bound)
    return Drawn(
        field=None if review.opens else review.field,
        follows=review.by,
        flows=list(flows.values()),
        on_send=pins.at_send(type_name),
    )
