"""Choosing a type's review procedure (ADR 0302): a project's choice, by its Admin, and the
deployment's default for every project that hasn't chosen, by an Org Admin with a reason.

Any installed procedure that fits the type's needs, and those of every type that follows
it, can be chosen (ADR 0301); one that doesn't is refused with what it misses. A choice
binds each of the procedure's slots to a lab role, by default its ``iki/lab_roles`` role
(ADR 0304). A change supersedes the current choice, which is kept for the records pinned
under it, and is in the audit log.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models.functions import Now

from iki_server.audit import log as audit
from iki_server.entities import registry
from iki_server.org import lab_roles, permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.reviews import pins, readiness, sync
from iki_server.reviews.models import Choice, Procedure
from iki_spec import procedures
from iki_spec.model import ReviewProcedure, ReviewSpec

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.org.models import Project

__all__ = [
    "MAX_REASON",
    "PEOPLE_ONLY",
    "PeopleOnly",
    "choose",
    "clear",
    "fitting",
    "require_person",
    "reviewed",
]

MAX_REASON = 2000


#: Why a service account can't change how records are reviewed.
PEOPLE_ONLY = (
    "Changing how records are reviewed is a person’s act, kept with their name: a service "
    "account can’t do it. A person can let an app act for them, as far as they may, from "
    "Account → Apps."
)


class PeopleOnly(PermissionDenied):
    """A service account's own credential tried to change how records are reviewed: 403,
    saying so. ``detail`` is what the API says."""

    detail = PEOPLE_ONLY


def require_person(user: User) -> None:
    """Choosing, clearing or composing a review procedure is a person's act (ADR 0370):
    in a regulated lab it's a change to a controlled procedure, attributed to whoever made
    it. A service account's own credential is refused; an app or agent acting for a person
    by their consent or delegation acts as that person, named beside them (ADRs 0072,
    0073)."""
    if user.is_service_account:
        raise PeopleOnly(PEOPLE_ONLY)


def _require(user: User, project: Project | None) -> None:
    require_person(user)
    if project is None:
        permissions.require(user, Action.ORG_MANAGE)
    else:
        permissions.require(user, Action.PROJECT_MANAGE, project)


def reviewed(type_name: str) -> ReviewSpec:
    """The type's review, for a type whose own procedure can be chosen: refuses one that
    isn't reviewed, or follows another record's procedure."""
    return _reviewed(type_name)


def _reviewed(type_name: str) -> ReviewSpec:
    found = pins.review_of(type_name)
    if found is None:
        label = registry.types()[type_name].label if type_name in registry.types() else type_name
        raise Refused(f"{label} isn't reviewed: it has no review procedure to choose.")
    review = found[1]
    if review.by is not None:
        label = registry.types()[type_name].label
        raise Refused(
            f"{label} follows the review procedure of its {review.by}: choose that one's.",
            field="entity_type",
        )
    return review


def fitting(type_name: str) -> dict[str, list[str]]:
    """Each installed procedure a plugin declares now, with the flows that fit
    ``type_name`` and every type that follows it (those with no problems)."""
    _reviewed(type_name)
    out: dict[str, list[str]] = {}
    for qualified, procedure in sync.declared().items():
        flows = [f for f in procedure.flows if not pins.misfits(type_name, procedure, [f])]
        if flows:
            out[qualified] = flows
    return out


def _choosable(procedure: str, project: Project | None, type_name: str) -> ReviewProcedure | None:
    """An installed procedure version that can be chosen here: one an installed plugin
    declares, or one composed in the app for the type, here or as the deployment's
    default (ADR 0370)."""
    from iki_server.reviews.models import Composition

    declared = sync.declared().get(procedure)
    if declared is not None:
        return declared if Procedure.objects.filter(qualified=procedure).exists() else None
    owned = Composition.objects.filter(procedure_id=procedure, entity_type=type_name).filter(
        project__in=[project] if project is not None else []
    ) | Composition.objects.filter(
        procedure_id=procedure, entity_type=type_name, project__isnull=True
    )
    return pins.installed(procedure) if owned.exists() else None


def _reason(reason: str, *, required: bool) -> str:
    reason = reason.strip()
    if required and not reason:
        raise Refused(
            "Say why: a deployment's default is a controlled procedure change, kept with "
            "its reason.",
            field="reason",
        )
    if len(reason) > MAX_REASON:
        raise Refused(f"Say why in {MAX_REASON} characters or fewer.", field="reason")
    return reason


def _binding(
    procedure: ReviewProcedure,
    given: Mapping[str, str] | None,
) -> dict[str, str]:
    roles = lab_roles.declared()
    bound = procedures.default_binding(procedure, roles)
    for slot, role in (given or {}).items():
        if slot not in procedure.slots:
            raise Refused(
                f"{procedure.qualified_name} has no slot `{slot}`: it has "
                + ", ".join(f"`{s}`" for s in procedure.slots)
                + ".",
                field="binding",
            )
        if role not in roles:
            raise Refused(f"There's no lab role `{role}`.", field="binding")
        bound[slot] = role
    unbound = [s for s in procedure.slots if s not in bound]
    if unbound:
        raise Refused(
            "Choose who plays "
            + ", ".join(procedure.slots[s].label for s in unbound)
            + ": no lab role of that name is installed.",
            field="binding",
        )
    return bound


def choose(
    user: User,
    *,
    project: Project | None,
    type_name: str,
    procedure: str,
    flow: str,
    binding: Mapping[str, str] | None = None,
    reason: str = "",
    starter: str = "",
) -> Choice:
    """``project``'s choice for ``type_name`` (None: the deployment's default), replacing
    the current one. Raises :class:`Refused` for a procedure that doesn't fit."""
    _require(user, project)
    _reviewed(type_name)
    reason = _reason(reason, required=project is None)
    found = _choosable(procedure, project, type_name)
    if found is None:
        raise Refused(f"There's no review procedure {procedure} installed.", field="procedure")
    if flow not in found.flows:
        raise Refused(
            f"{procedure} has no flow `{flow}`: it has "
            + ", ".join(f"`{f}`" for f in found.flows)
            + ".",
            field="flow",
        )
    # It fits the type, and each type whose records follow its records' procedure.
    misfits = pins.misfits(type_name, found, [flow])
    if misfits:
        raise Refused(" ".join(misfits), field="procedure")
    bound = _binding(found, binding)
    from iki_server.reviews import compose

    with transaction.atomic():
        compose.lock(project, type_name)
        if problem := readiness.signing_problem(found, flow, lock=True):
            raise Refused(problem, field="flow")
        previous = (
            Choice.objects.select_for_update()
            .filter(project=project, entity_type=type_name, superseded_at__isnull=True)
            .first()
        )
        if previous is not None:
            Choice.objects.filter(pk=previous.pk).update(superseded_at=Now())
        choice = Choice.objects.create(
            project=project,
            entity_type=type_name,
            procedure_id=procedure,
            flow=flow,
            binding=bound,
            starter=starter,
            reason=reason,
            chosen_by=user,
        )
        audit.record(
            "review.default_set" if project is None else "review.procedure_chosen",
            actor=user,
            target=choice,
            project=project,
            data={
                "type": type_name,
                "procedure": procedure,
                "flow": flow,
                "binding": bound,
                **({"starter": starter} if starter else {}),
                **({"reason": reason} if reason else {}),
                **(
                    {"was": {"procedure": previous.procedure_id, "flow": previous.flow}}
                    if previous is not None
                    else {}
                ),
            },
        )
    return choice


def clear(user: User, *, project: Project | None, type_name: str, reason: str = "") -> bool:
    """Ends ``project``'s choice for ``type_name`` (None: the deployment's default). Its
    records keep their procedure; new ones follow whatever applies next, or are refused.
    Returns whether there was one."""
    _require(user, project)
    reason = _reason(reason, required=project is None)
    from iki_server.reviews import compose

    with transaction.atomic():
        compose.lock(project, type_name)
        current = (
            Choice.objects.select_for_update()
            .filter(project=project, entity_type=type_name, superseded_at__isnull=True)
            .first()
        )
        if current is None:
            return False
        Choice.objects.filter(pk=current.pk).update(superseded_at=Now())
        audit.record(
            "review.default_cleared" if project is None else "review.choice_cleared",
            actor=user,
            target=current,
            project=project,
            data={
                "type": type_name,
                "procedure": current.procedure_id,
                "flow": current.flow,
                **({"reason": reason} if reason else {}),
            },
        )
    return True
