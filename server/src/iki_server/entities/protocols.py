"""Controlled notebook methods and the entries that run their approved revisions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, date
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from django.db import transaction
from django.db.models import (
    Case,
    DateField,
    Exists,
    Func,
    JSONField,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, Coalesce, TruncDate
from django.http import Http404
from django.utils import timezone

from iki_plugin_iki__core.models import (
    NotebookProtocol,
    NotebookProtocolVersion,
    NotebookProtocolVersion_body,
)
from iki_server.audit import log
from iki_server.entities import access, notebook_library, notebooks, registry
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid, RowProblems, to_json
from iki_server.files.models import File
from iki_server.org import permissions
from iki_server.org.calendar import CalendarDate, Evaluation
from iki_server.org.models import Project
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.reviews import pins
from iki_server.signatures.models import Signature

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.entities import pipeline, services
    from iki_spec.model import Field, State

PROTOCOL = "iki/core.NotebookProtocol"
VERSION = "iki/core.NotebookProtocolVersion"
SOURCE = "protocol_version"
STEPS = "protocol_steps"
PUBLICATION = "publication"
REVIEW = "review"
APPROVED = "approved"
SIGNED = "signed"
REVIEW_PROCEDURE = "iki/core.notebook_protocol_review@2"
SET_BY_RUN = "is recorded by Iki when starting or recording a step of a protocol run."
STEP_LINK = "source_block_id"
NO_METHOD = "no_established_method_reason"
STEP_PROBLEM = (
    "Keep every published protocol step in its original order and wording. "
    "Record a departure as a deviation."
)
WITH_FIRST_VERSION = (
    "A protocol is made with its first version. Create it in Notebook → Protocols, or with "
    "POST /api/v1/notebook-protocols."
)
Outcome = Literal["done", "done_with_deviation", "skipped"]
STEPS_NEEDED = "Record an outcome for each required protocol step before signing or locking."


#: Set while :func:`create` makes a protocol with its first version, the only way one is made.
_creating: ContextVar[bool] = ContextVar("creating_protocol", default=False)


@dataclass
class RunStart:
    version: UUID
    revision: int
    steps: list[dict[str, Any]]
    files: frozenset[UUID]
    evaluation: Evaluation = field(default_factory=Evaluation)


@dataclass
class Run:
    source: Entity
    revision: int
    version: str
    effective_from: date
    body: list[dict[str, Any]]
    newer_version_exists: bool
    steps: list[dict[str, Any]]
    additions: list[dict[str, Any]]


def is_version(type_name: str) -> bool:
    return registry.is_a(type_name, VERSION)


def has_notebook_body(type_name: str) -> bool:
    return (
        notebooks.is_entry(type_name)
        or is_version(type_name)
        or registry.is_a(type_name, notebook_library.TEMPLATE)
    )


def run_field(type_name: str, field: str) -> bool:
    return field in (SOURCE, STEPS) and notebooks.is_entry(type_name)


def versions(protocol: UUID, project: UUID | None) -> QuerySet[NotebookProtocolVersion]:
    return NotebookProtocolVersion.objects.filter(
        protocol_id=protocol, owner_project_id=project, purged_at__isnull=True
    )


def _schedule(candidates: QuerySet[NotebookProtocolVersion]) -> QuerySet[NotebookProtocolVersion]:
    # A withdrawal before the effective date cancels the scheduled change. A withdrawal
    # on or after that date does not put an older version back in force.
    canceled = (
        Revision.objects.filter(
            entity_id=OuterRef("pk"),
            state_field=PUBLICATION,
            state_to="withdrawn",
        )
        .annotate(
            withdrawn_on=Coalesce(
                Cast(
                    KeyTextTransform(
                        "today",
                        Func(
                            "date_rules",
                            Value('$[*] ? (@.rule == "notebook_protocol.withdrawn")'),
                            template="jsonb_path_query_first(%(expressions)s::jsonpath)",
                            output_field=JSONField(),
                        ),
                    ),
                    DateField(),
                ),
                TruncDate("created_at", tzinfo=UTC),
            )
        )
        .filter(
            withdrawn_on__lt=OuterRef("effective_from"),
        )
    )
    return candidates.filter(publication__in=["published", "withdrawn"]).exclude(Exists(canceled))


def current_version(
    protocol: UUID, project: UUID | None, *, calendar: CalendarDate | None = None
) -> UUID | None:
    if calendar is None:
        zone = (
            Project.objects.filter(pk=project).values_list("time_zone", flat=True).first()
            if project is not None
            else None
        )
        calendar = Evaluation().date_in(zone)
    return (
        _schedule(versions(protocol, project))
        .filter(effective_from__lte=calendar.today)
        .order_by("-effective_from", "-pk")
        .values_list("pk", flat=True)
        .first()
    )


def catalogue(project: Project) -> QuerySet[NotebookProtocol]:
    return notebook_library.available(NotebookProtocol.objects.all(), project)


def create(
    user: User, project: Project, values: Mapping[str, Any], first_version: Mapping[str, Any]
) -> tuple[services.Saved, services.Saved]:
    """A new protocol and the draft of its first version, made together: a protocol is
    where a method's versions are kept, so it never exists without one, and a refusal of
    either, such as a project that hasn't chosen how its versions are approved, leaves
    nothing behind."""
    from iki_server.entities import services

    # The version's review procedure first, so a refusal draws no protocol identifier.
    pins.stamp(project, VERSION, first_version)
    token = _creating.set(True)
    try:
        with transaction.atomic():
            family = services.create(user, PROTOCOL, project, values)
            version = services.create(
                user, VERSION, project, {**first_version, "protocol": str(family.entity.pk)}
            )
    finally:
        _creating.reset(token)
    return family, version


def available_version(family: NotebookProtocol) -> NotebookProtocolVersion:
    candidate = current_version(family.pk, family.owner_project_id)
    if candidate is None:
        raise Refused("This protocol has no current effective version available to run.")
    version = (
        versions(family.pk, family.owner_project_id)
        .filter(pk=candidate, publication="published", archived_at__isnull=True)
        .first()
    )
    if version is None:
        raise Refused("This protocol has no current effective version available to run.")
    return version


def shared_versions(projects: QuerySet[Project]) -> QuerySet[NotebookProtocolVersion]:
    """Current effective publications readable in the given destination projects."""
    project_ids = list(projects.values_list("pk", flat=True))
    if not project_ids:
        return NotebookProtocolVersion.objects.none()
    families = NotebookProtocol.objects.filter(
        notebook_library.shared_to(project_ids), purged_at__isnull=True
    )
    batch = Evaluation()
    zones = families.order_by().values_list("owner_project__time_zone", flat=True).distinct()
    today = Case(
        *(
            When(owner_project__time_zone=zone, then=Value(batch.date_in(zone).today))
            for zone in zones
        ),
        output_field=DateField(),
    )
    current = (
        _schedule(
            NotebookProtocolVersion.objects.filter(
                protocol_id=OuterRef("protocol_id"),
                owner_project_id=OuterRef("owner_project_id"),
                purged_at__isnull=True,
            )
        )
        .filter(effective_from__lte=today)
        .order_by("-effective_from", "-pk")
        .values("pk")[:1]
    )
    return NotebookProtocolVersion.objects.filter(
        protocol_id__in=families.values("pk"),
        pk=Subquery(current),
        publication="published",
        archived_at__isnull=True,
        purged_at__isnull=True,
    )


def shared_files(projects: QuerySet[Project]) -> QuerySet[File]:
    """Files in the current shared method document, excluding draft and superseded files."""
    blocks = NotebookProtocolVersion_body.objects.filter(entity__in=shared_versions(projects))
    return File.objects.filter(Q(pk__in=blocks.values("file")) | Q(pk__in=blocks.values("image")))


def visible_version(user: User, ref: str, project: Project) -> NotebookProtocolVersion | None:
    direct = access.visible_of(user, NotebookProtocolVersion)
    if found := notebook_library.named(direct, ref):
        return found
    projects = access.readable_projects(user).filter(pk=project.pk)
    return notebook_library.named(shared_versions(projects), ref)


def _research(values: Mapping[str, Any]) -> bool:
    return (
        values.get("review_procedure") == REVIEW_PROCEDURE
        and values.get("review_flow") == "research"
    )


def publication_field(publication: Field, review: Field, procedure: str, flow: str) -> Field:
    if procedure != REVIEW_PROCEDURE or flow != "research":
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
    """Find the revision carrying the controlled document's final signature."""
    final = values[REVIEW]
    if final not in (APPROVED, SIGNED):
        return None
    procedure = pins.installed(values["review_procedure"])
    if procedure.flows[values["review_flow"]].route[-1] != final:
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
        return "The protocol version needs its final signature before publication."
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
    if (
        _schedule(versions(protocol, project))
        .filter(effective_from__gte=values["effective_from"])
        .exists()
    ):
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
    if notebooks.is_entry(entity.type) and (state.signatures or state.locks):
        try:
            protect_body(
                values.get(notebooks.BODY) or [], protected_steps(entity, values.get(SOURCE))
            )
        except RowProblems:
            return STEP_PROBLEM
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
    if plan.new and registry.is_a(plan.type_name, PROTOCOL) and not _creating.get():
        # Not through the entities API, a spreadsheet or an action: a protocol without a
        # version is a method no one can write.
        raise Refused(WITH_FIRST_VERSION)
    if registry.is_a(plan.type_name, PROTOCOL) and notebook_library.SHARING in plan.values:
        assert plan.project is not None  # noqa: S101 - a protocol belongs to a project
        notebook_library.validate_sharing(plan.project, plan.values[notebook_library.SHARING])
    if notebooks.is_entry(plan.type_name):
        method = (NO_METHOD, SOURCE, "protocol_id", "protocol_revision")
        if any(key in plan.values for key in method):
            fields = plan.form.fields()
            values = {
                key: plan.values[key] if key in plan.values else plan.stored.get(key)
                for key in method
                if key in fields
            }
            if values[NO_METHOD] and any(values.get(key) for key in method[1:]):
                raise Invalid({NO_METHOD: ["Choose an established protocol or give a reason."]})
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
        if state == "withdrawn":
            plan.evaluation.record(
                plan.evaluation.date_for(plan.entity.owner_project),
                "notebook_protocol.withdrawn",
                "today",
            )


def current_for(target: Project, protocol_id: UUID) -> NotebookProtocolVersion:
    family = catalogue(target).filter(pk=protocol_id, archived_at__isnull=True).first()
    if family is None:
        raise Refused("This protocol is unavailable in the running project.")
    return available_version(family)


@transaction.atomic
def start_run(
    user: User,
    source: Entity,
    target: Project,
    start: notebooks.Start,
    *,
    extra: Sequence[dict[str, Any]] = (),
    origin: notebooks.Origin | None = None,
) -> services.Saved:
    from iki_server.entities import services

    if not is_version(source.type):
        raise Http404
    permissions.require(user, Action.PROJECT_EDIT, target)
    start.check_type()
    locked = Entity.objects.select_for_update(no_key=True).get(pk=source.pk)
    values = services.current_values(services.specific(locked))
    family = _family(values["protocol"], locked.owner_project_id, lock=True)
    if (
        family is None
        or family.archived_at is not None
        or locked.archived_at is not None
        or locked.purged_at is not None
    ):
        raise Refused("Choose an active notebook protocol.")
    if not catalogue(target).filter(pk=family.pk).exists():
        if access.can_read(user, source):
            raise Refused("This protocol is not shared with the running project.")
        raise Http404
    if values[PUBLICATION] != "published":
        raise Refused("Choose a published protocol version that has not been withdrawn.")
    revision = approval_revision(locked, values)
    if revision is None:
        raise Refused("Choose a protocol version approved by signature.")
    evaluation = Evaluation()
    calendar = evaluation.date_for(locked.owner_project)
    if values["effective_from"] > calendar.today:
        raise Refused("This protocol version has not reached its effective date.")
    if current_version(family.pk, family.owner_project_id, calendar=calendar) != locked.pk:
        raise Refused("Choose the current effective version of this protocol.")

    evaluation.record(calendar, "notebook_protocol.effective_version", "today")
    body = services.values_at(locked, revision)[notebooks.BODY]
    steps = [
        {
            "block_id": block["block_id"],
            "required": block["required"],
            "status": "pending",
            "by": None,
            "at": None,
            "reason": None,
            "performed": None,
        }
        for block in body
        if block["kind"] == "step" and block["required"]
    ]
    copied = to_json(notebooks.body_field(), body)
    for block in copied:
        source_id = block.pop("block_id")
        if block["kind"] == "step":
            block[STEP_LINK] = source_id
        if block["kind"] == "section":
            block["date"] = start.section_date.isoformat()
        if block["kind"] == "checklist":
            for item in block["steps"]:
                item["checked"] = False
    return services.create(
        user,
        start.type_name,
        target,
        start.values([*copied, *extra]),
        _notebook_origin=origin,
        _protocol_run=RunStart(
            locked.pk,
            revision,
            steps,
            frozenset(
                UUID(block[key]) for block in copied for key in ("image", "file") if block.get(key)
            ),
            evaluation,
        ),
    )


def _initial_body(entry: Entity) -> list[dict[str, Any]]:
    from iki_server.entities import services

    return cast("list[dict[str, Any]]", services.values_at(entry, 1)[notebooks.BODY])


def _pinned_version(pin: dict[str, Any]) -> Entity:
    return Entity.objects.filter(pk=pin["record_id"], purged_at__isnull=True).get()


def copy_source(entry: Entity, pin: dict[str, Any]) -> tuple[UUID, UUID, set[str]]:
    from iki_server.entities import services

    try:
        version = _pinned_version(pin)
    except Entity.DoesNotExist:
        raise Refused("The source's protocol is unavailable.") from None
    values = services.values_at(version, pin["record_revision"])
    ids = {row["block_id"] for row in _initial_body(entry)[: len(values[notebooks.BODY])]}
    return version.pk, values["protocol"], ids


def protected_steps(entry: Entity, pin: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [block for block in _initial_body(entry) if block["kind"] == "step"] if pin else []


def restore_ids(
    current: list[dict[str, Any]], protected: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    # Runs created before step protection may have lost a copied step. Preserve its
    # original ID when an editor restores the published step.
    ids = {row["block_id"] for row in current}
    return [*current, *(row for row in protected if row["block_id"] not in ids)]


def protect_body(rows: Sequence[dict[str, Any]], protected: list[dict[str, Any]]) -> None:
    if not protected and not any(row.get(STEP_LINK) for row in rows):
        return
    expected = {row["block_id"]: row for row in protected}
    kept = []
    for index, row in enumerate(rows):
        original = expected.get(row.get("block_id"))
        if original is None:
            if row.get(STEP_LINK):
                raise RowProblems({f"{index}/{STEP_LINK}": ["is assigned by Iki."]})
            continue
        if any(
            row.get(key) != value for key, value in original.items() if key != STEP_LINK
        ) or row.get(STEP_LINK) not in (None, original.get(STEP_LINK)):
            raise RowProblems({str(index): [STEP_PROBLEM]})
        if original.get(STEP_LINK):
            row[STEP_LINK] = original[STEP_LINK]
        kept.append(row["block_id"])
    if kept != list(expected):
        raise RowProblems({"": [STEP_PROBLEM]})


def _step_links(initial: list[dict[str, Any]], method: list[dict[str, Any]]) -> dict[str, str]:
    original = (row["block_id"] for row in method if row["kind"] == "step")
    copied = (row for row in initial[: len(method)] if row["kind"] == "step")
    # The original 62u copy preserved order precisely at revision 1. Read that
    # revision for older runs, even if someone changed the current document.
    return {
        row["block_id"]: row.get(STEP_LINK) or source
        for row, source in zip(copied, original, strict=True)
    }


def _additions(
    body: list[dict[str, Any]], initial_ids: set[str], links: dict[str, str]
) -> list[dict[str, Any]]:
    added = []
    before = None
    previous = None
    for row in reversed(body):
        if source := links.get(row["block_id"]):
            previous = source
        if row["block_id"] not in initial_ids:
            added.append({"block": row, "before_step": previous, "after_step": None})
    added.reverse()
    by_block = {item["block"]["block_id"]: item for item in added}
    for row in body:
        if source := links.get(row["block_id"]):
            before = source
        if item := by_block.get(row["block_id"]):
            item["after_step"] = before
    return added


def run_at(
    user: User, entry: Entity, revision: int, *, values: Mapping[str, Any] | None = None
) -> Run | None:
    from iki_server.entities import services

    if not access.can_read(user, entry):
        raise Http404
    values = services.values_at(entry, revision) if values is None else values
    if not (source := values.get(SOURCE)):
        return None
    pin = source[0]
    try:
        version = _pinned_version(pin)
    except Entity.DoesNotExist:
        raise Http404("The pinned protocol version isn't available.") from None
    number = pin["record_revision"]
    pinned = services.values_at(version, number)
    may_see_updates = access.can_read(user, version) or (
        entry.owner_project is not None
        and permissions.can(user, Action.PROJECT_READ, entry.owner_project)
        and catalogue(entry.owner_project).filter(pk=pinned["protocol"]).exists()
    )
    newer = may_see_updates and (
        versions(pinned["protocol"], version.owner_project_id)
        .filter(
            publication="published",
            effective_from__gt=pinned["effective_from"],
        )
        .exists()
    )
    body = to_json(notebooks.body_field(), pinned[notebooks.BODY])
    initial = _initial_body(entry)
    links = _step_links(initial, pinned[notebooks.BODY])
    by_source = {source: block_id for block_id, source in links.items()}
    return Run(
        version,
        number,
        pinned["version"],
        pinned["effective_from"],
        body,
        newer,
        [
            {**row, "entry_block_id": by_source.get(row["block_id"])}
            for row in values.get(STEPS) or []
        ],
        _additions(
            to_json(notebooks.body_field(), values.get(notebooks.BODY) or []),
            {block["block_id"] for block in initial[: len(body)]},
            links,
        ),
    )


def _check_outcomes(user: User, entry: Entity, steps: Sequence[dict[str, Any]]) -> None:
    """Each outcome is a numbered value from its first save. Identify the copied
    blocks in the entry, including runs created before step links were stored."""
    from iki_server.entities import corrections, notebook_corrections

    rule = corrections.rules([entry])[entry.pk]
    affected = {row["block_id"] for row in steps}
    recorded = {row["block_id"] for row in steps if row["status"] != "pending"}
    if not (rule.reopened or rule.pending or (rule.regulated and recorded)):
        return
    run = run_at(user, entry, entry.revision)
    assert run is not None  # noqa: S101 - checked the pinned protocol under the entry lock
    ids = {row["block_id"]: row["entry_block_id"] for row in run.steps}
    causes = notebook_corrections.entry_causes(rule, {ids[key] for key in affected})
    if rule.regulated and recorded:
        causes["recorded_content"] = {ids[key] for key in recorded}
    raise notebook_corrections.ReasonRequired(causes)


@transaction.atomic
def record_step(
    user: User,
    entry: Entity,
    step: UUID,
    status: Outcome,
    reason: str,
    performed: str = "",
    *,
    revision: int,
) -> int:
    from iki_server.entities import services

    locked = notebooks._locked(user, entry, revision)
    values = services.current_values(services.specific(locked))
    rows = cast("list[dict[str, Any]]", values.get(STEPS) or [])
    block_id = str(step)
    row = next((item for item in rows if item["block_id"] == block_id), None)
    if row is None or not row["required"] or not values.get(SOURCE):
        raise Http404("No such step in this notebook entry's protocol.")
    reason, performed = reason.strip(), performed.strip()
    if status == "done_with_deviation" and not performed:
        raise Invalid({"performed": ["Describe what you did in place of the published step."]})
    if performed and status != "done_with_deviation":
        raise Invalid({"performed": ["Describe substitute work only for a deviation."]})
    for name, text in (("reason", reason), ("performed", performed)):
        if len(text) > 2000 or "\x00" in text:
            raise Invalid({name: ["Use at most 2000 characters and no null characters."]})
    outcome = {
        "status": status,
        "by": user.pk,
        "reason": (reason or None) if status != "done" else None,
        "performed": performed or None,
    }
    if all(row.get(key) == value for key, value in outcome.items()):
        return locked.revision
    if not reason:
        _check_outcomes(user, locked, [row])
        if status != "done":
            raise Invalid({"reason": ["Say why you deviated from or skipped the published step."]})
    row.update(outcome, at=timezone.now())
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
            "performed": performed,
            "revision": saved.revision.number,
        },
    )
    return saved.revision.number


@transaction.atomic
def finish_steps(user: User, entry: Entity, *, revision: int, reason: str = "") -> int:
    from iki_server.entities import services

    locked = notebooks._locked(user, entry, revision)
    values = services.current_values(services.specific(locked))
    if not values.get(SOURCE):
        raise Http404("This notebook entry has no protocol run.")
    rows = cast("list[dict[str, Any]]", values.get(STEPS) or [])
    pending = [row for row in rows if row["required"] and row["status"] == "pending"]
    if not pending:
        return locked.revision
    if not reason.strip():
        _check_outcomes(user, locked, pending)
    now = timezone.now()
    for row in pending:
        row.update(status="done", by=user.pk, at=now, reason=None, performed=None)
    saved = services.update(
        user, locked, {}, expected_revision=revision, reason=reason.strip(), _protocol_steps=rows
    )
    assert saved.revision is not None  # noqa: S101 - pending steps changed
    log.record(
        "notebook.protocol_step_recorded",
        actor=user,
        target=locked,
        project=locked.owner_project,
        data={
            "steps": [row["block_id"] for row in pending],
            "status": "done",
            "revision": saved.revision.number,
        },
    )
    return saved.revision.number
