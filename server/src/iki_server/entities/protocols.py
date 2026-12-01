"""Controlled notebook methods and the entries that run their approved revisions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from django.db import transaction
from django.db.models import Exists, OuterRef, QuerySet
from django.http import Http404
from django.utils import timezone

from iki_plugin_iki__core.models import NotebookProtocol, NotebookProtocolVersion
from iki_server.audit import log
from iki_server.entities import access, notebooks, registry
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid, to_json
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.signatures.models import Signature

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.entities import pipeline, services
    from iki_server.org.models import Project
    from iki_spec.model import Field, State

PROTOCOL = "iki/core.NotebookProtocol"
VERSION = "iki/core.NotebookProtocolVersion"
SOURCE = "protocol_version"
STEPS = "protocol_steps"
PUBLICATION = "publication"
REVIEW = "review"
APPROVED = "approved"
SIGNED = "signed"
RESEARCH = "iki/core.notebook_protocol_review@2"
SET_BY_RUN = "is recorded by Iki when starting or recording a step of a protocol run."
STEPS_NEEDED = "Record an outcome for each required protocol step before signing or locking."


@dataclass
class RunStart:
    version: UUID
    revision: int
    steps: list[dict[str, Any]]


@dataclass
class Run:
    source: Entity
    revision: int
    version: str
    effective_from: date
    body: list[dict[str, Any]]
    newer_version_exists: bool
    steps: list[dict[str, Any]]


def is_version(type_name: str) -> bool:
    return registry.is_a(type_name, VERSION)


def has_notebook_body(type_name: str) -> bool:
    return notebooks.is_entry(type_name) or is_version(type_name)


def run_field(type_name: str, field: str) -> bool:
    return field in (SOURCE, STEPS) and notebooks.is_entry(type_name)


def versions(protocol: UUID, project: UUID | None) -> QuerySet[NotebookProtocolVersion]:
    return NotebookProtocolVersion.objects.filter(
        protocol_id=protocol, owner_project_id=project, purged_at__isnull=True
    )


def _schedule(protocol: UUID, project: UUID | None) -> QuerySet[NotebookProtocolVersion]:
    # A withdrawal before the effective date cancels the scheduled change. A withdrawal
    # on or after that date does not put an older version back in force.
    canceled = Revision.objects.filter(
        entity_id=OuterRef("pk"),
        state_field=PUBLICATION,
        state_to="withdrawn",
        created_at__date__lt=OuterRef("effective_from"),
    )
    return (
        versions(protocol, project)
        .filter(publication__in=["published", "withdrawn"])
        .exclude(Exists(canceled))
    )


def _today() -> date:
    return datetime.now(UTC).date()


def current_version(protocol: UUID, project: UUID | None) -> UUID | None:
    return (
        _schedule(protocol, project)
        .filter(effective_from__lte=_today())
        .order_by("-effective_from", "-pk")
        .values_list("pk", flat=True)
        .first()
    )


def _research(values: Mapping[str, Any]) -> bool:
    return values.get("review_procedure") == RESEARCH and values.get("review_flow") == "research"


def publication_field(publication: Field, review: Field, procedure: str, flow: str) -> Field:
    if procedure != RESEARCH or flow != "research":
        return publication
    return replace(
        publication,
        states={
            **publication.states,
            "published": replace(
                publication.states["published"], set_by=review.states[SIGNED].set_by
            ),
        },
    )


def approval_revision(entity: Entity, values: Mapping[str, Any]) -> int | None:
    """Find the revision carrying the method's final signature."""
    final = values[REVIEW]
    if final not in (APPROVED, SIGNED):
        return None
    carried = (
        Revision.objects.filter(
            entity=entity,
            number__lte=entity.revision,
            state_field=REVIEW,
            state_to=final,
        )
        .only("number", "signatures")
        .order_by("-number")
        .first()
    )
    if carried is None or not carried.signatures:
        return None
    signed = Signature.objects.filter(
        pk__in=carried.signatures,
        entity=entity,
        revision=carried.number - 1,
        field=REVIEW,
        state=final,
    )
    return carried.number if signed.count() == len(carried.signatures) else None


def _family(protocol: UUID, project: UUID | None, *, lock: bool = False) -> NotebookProtocol | None:
    family = NotebookProtocol.objects.filter(
        pk=protocol, owner_project_id=project, purged_at__isnull=True
    )
    if lock:
        # The version's entity row is already locked on publication and start.
        family = family.select_for_update(of=("entity",), no_key=True)
    return family.first()


def _publication_problem(
    entity: Entity,
    state: str,
    values: Mapping[str, Any],
    user: User | None,
    *,
    lock: bool = False,
) -> str | None:
    current = values[PUBLICATION]
    if state == "withdrawn":
        return None if current == "published" else "Only a published protocol can be withdrawn."
    if current != "unpublished":
        return "A protocol version can be published only once."
    revision = approval_revision(entity, values)
    if revision is None:
        return "Sign the protocol version before publishing it."
    if (
        _research(values)
        and not Signature.objects.filter(
            entity=entity, revision=revision - 1, field=REVIEW, state=SIGNED, signer=user
        ).exists()
    ):
        return "Only the author who signed this research protocol can publish it."
    protocol, project = values["protocol"], entity.owner_project_id
    family = _family(protocol, project, lock=lock)
    if family is None or family.archived_at is not None:
        return "Restore the notebook protocol before publishing a version."
    if _schedule(protocol, project).filter(effective_from__gte=values["effective_from"]).exists():
        return "A successor protocol version must take effect after its predecessor."
    return None


def state_problem(
    user: User, entity: Entity, field: str, state: State, values: Mapping[str, Any]
) -> str | None:
    steps = values.get(STEPS)
    if (
        (state.signatures or state.locks)
        and steps
        and notebooks.is_entry(entity.type)
        and any(row["required"] and row["status"] == "pending" for row in steps)
    ):
        return STEPS_NEEDED
    if not is_version(entity.type):
        return None
    if field == PUBLICATION and state.name in ("published", "withdrawn"):
        return _publication_problem(entity, state.name, values, user)
    if field == REVIEW:
        if values[PUBLICATION] != "unpublished":
            return "A published or withdrawn method keeps its approval. Draft a new version."
        if state.signatures and not values.get(notebooks.BODY):
            return "Write the protocol method before signing it."
    return None


def validate_plan(plan: pipeline.Plan) -> None:
    if not is_version(plan.type_name):
        return
    if plan.new:
        family = _family(plan.values["protocol"], plan.entity.owner_project_id, lock=True)
        if family is None or family.archived_at is not None:
            raise Invalid({"protocol": ["Choose an active notebook protocol in this project."]})
    if plan.state is None:
        return
    field, _, state = plan.state
    if field == PUBLICATION:
        # Serialize publish, withdraw and start against the same schedule, even when
        # they name different versions. Recheck after acquiring its row lock.
        protocol = plan.stored.get("protocol")
        project = plan.entity.owner_project_id
        if state == "withdrawn":
            _family(protocol, project, lock=True)
        values = {
            key: plan.stored.get(key)
            for key in (
                PUBLICATION,
                REVIEW,
                "protocol",
                "effective_from",
                "review_procedure",
                "review_flow",
            )
        }
        if why := _publication_problem(plan.entity, state, values, plan.user, lock=True):
            raise Refused(why)


@transaction.atomic
def start_from(
    user: User,
    source: Entity,
    target: Project,
    *,
    title: str,
    section_date: date,
    type_name: str,
    folder: UUID | None,
    part_of: str | None,
) -> services.Saved:
    from iki_server.entities import services

    if not is_version(source.type) or not access.can_read(user, source):
        raise Http404
    permissions.require(user, Action.PROJECT_EDIT, target)
    if source.owner_project_id != target.pk:
        raise Refused("Start this protocol in the project that owns it.")
    if not notebooks.is_entry(type_name):
        raise Invalid({"type": ["Choose a notebook entry type."]})
    locked = Entity.objects.select_for_update(no_key=True).get(pk=source.pk)
    values = services.current_values(services.specific(locked))
    family = _family(values["protocol"], target.pk, lock=True)
    if (
        family is None
        or family.archived_at is not None
        or locked.archived_at is not None
        or locked.purged_at is not None
    ):
        raise Refused("Choose an active notebook protocol.")
    if values[PUBLICATION] != "published":
        raise Refused("Choose a published protocol version that has not been withdrawn.")
    revision = approval_revision(locked, values)
    if revision is None:
        raise Refused("Choose a protocol version approved by signature.")
    if values["effective_from"] > _today():
        raise Refused("This protocol version has not reached its effective date.")
    if current_version(family.pk, target.pk) != locked.pk:
        raise Refused("Choose the current effective version of this protocol.")

    body = services.values_at(locked, revision)[notebooks.BODY]
    steps = [
        {
            "block_id": block["block_id"],
            "required": block["required"],
            "status": "pending",
            "by": None,
            "at": None,
            "reason": None,
        }
        for block in body
        if block["kind"] == "step"
    ]
    copied = to_json(notebooks.body_field(), body)
    for block in copied:
        block.pop("block_id")
        if block["kind"] == "section":
            block["date"] = section_date.isoformat()
        if block["kind"] == "checklist":
            for item in block["steps"]:
                item["checked"] = False
    return services.create(
        user,
        type_name,
        target,
        {
            "title": title,
            "folder": str(folder) if folder else None,
            "part_of": part_of,
            notebooks.BODY: copied,
        },
        _protocol_run=RunStart(locked.pk, revision, steps),
    )


def run_at(user: User, entry: Entity, revision: int) -> Run | None:
    from iki_server.entities import services

    values = services.values_at(entry, revision)
    if not (source := values.get(SOURCE)):
        return None
    pin = source[0]
    version = access.visible(user).filter(pk=pin["record_id"]).first()
    if version is None:
        raise Http404("The pinned protocol version isn't available.")
    number = pin["record_revision"]
    pinned = services.values_at(version, number)
    newer = (
        versions(pinned["protocol"], version.owner_project_id)
        .filter(
            pk__in=access.visible(user).values("pk"),
            publication="published",
            effective_from__gt=pinned["effective_from"],
        )
        .exists()
    )
    return Run(
        version,
        number,
        pinned["version"],
        pinned["effective_from"],
        to_json(notebooks.body_field(), pinned[notebooks.BODY]),
        newer,
        values.get(STEPS) or [],
    )


@transaction.atomic
def record_step(
    user: User,
    entry: Entity,
    step: UUID,
    status: Literal["done", "skipped"],
    reason: str,
    *,
    revision: int,
) -> int:
    from iki_server.entities import services

    locked = notebooks._locked(user, entry, revision)
    values = services.current_values(services.specific(locked))
    rows = cast("list[dict[str, Any]]", values.get(STEPS) or [])
    block_id = str(step)
    row = next((item for item in rows if item["block_id"] == block_id), None)
    if row is None or not values.get(SOURCE):
        raise Http404("No such step in this notebook entry's protocol.")
    reason = reason.strip()
    if status == "skipped" and row["required"] and not reason:
        raise Invalid({"reason": ["Say why you skipped this required step."]})
    if len(reason) > 2000 or "\x00" in reason:
        raise Invalid({"reason": ["Use at most 2000 characters and no null characters."]})
    if (row["status"], row["by"], row["reason"]) == (status, user.pk, reason or None):
        return locked.revision
    row.update(status=status, by=user.pk, at=timezone.now(), reason=reason or None)
    saved = services.update(
        user, locked, {}, expected_revision=revision, reason=reason, _protocol_steps=rows
    )
    assert saved.revision is not None  # noqa: S101 - the recorded outcome changes
    log.record(
        "notebook.protocol_step_recorded",
        actor=user,
        target=locked,
        project=locked.owner_project,
        data={
            "step": block_id,
            "status": status,
            "reason": reason,
            "revision": saved.revision.number,
        },
    )
    return saved.revision.number
