"""Controlled blank forms and the notebook entries issued from their approved editions."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypedDict, cast
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, QuerySet, Subquery, Value
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Coalesce

from iki_plugin_iki__core.models import NotebookTemplate
from iki_server.entities import notebook_library, notebooks, protocols, registry, services
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid, RowProblems, subtypes, to_json
from iki_server.org import permissions
from iki_server.org.models import LabRoleGrant
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.reviews import pins
from iki_server.reviews.models import Choice

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser
    from django_stubs_ext import WithAnnotations

    from iki_server.accounts.models import User
    from iki_server.entities import pipeline
    from iki_server.org.models import Project
    from iki_spec.model import State

TYPE = notebook_library.TEMPLATE
REVIEW_PROCEDURE = "iki/core.notebook_template_review@1"
AVAILABILITY = "availability"
ORIGINAL = "original_template"
REVIEW = "review"
FINAL = ("signed", "approved")
REGULATED = "regulated_qc"
LEGACY = "legacy"
BLOCKS = frozenset(
    {"section", "prose", "checklist", "prompt", "table", "working_table", "working_values"}
)


def experiment_body() -> list[dict[str, Any]]:
    return [
        {"kind": "prompt", "prompt_label": "Purpose", "prompt_hint": "What are you testing?"},
        {
            "kind": "prompt",
            "prompt_label": "Method",
            "prompt_hint": "Record the method or cite the protocol and version you followed.",
        },
        {
            "kind": "prompt",
            "prompt_label": "Observations",
            "prompt_hint": "Record what happened, and add relevant files or records.",
        },
    ]


def _family_editions(root: UUID | OuterRef) -> QuerySet[NotebookTemplate]:
    return NotebookTemplate.objects.filter(Q(pk=root) | Q(original_template_id=root))


def family_of(edition: NotebookTemplate) -> UUID:
    return edition.original_template_id or edition.pk


def family(root: UUID) -> QuerySet[NotebookTemplate]:
    """Every edition of a template, the first included."""
    return _family_editions(root)


def edition_numbers(editions: Iterable[NotebookTemplate]) -> dict[UUID, int]:
    """Each edition's number in its family, counted from 1 in the order they were created.
    Every edition is counted, a draft later archived or purged too, so a number always
    names the same edition."""
    roots = {family_of(e) for e in editions}
    if not roots:
        return {}
    numbers: dict[UUID, int] = {}
    seen: dict[UUID, int] = defaultdict(int)
    rows = NotebookTemplate.objects.filter(
        Q(pk__in=roots) | Q(original_template_id__in=roots)
    ).order_by("pk")
    for pk, first in rows.values_list("pk", "original_template_id"):
        # The first edition has none: it's its own family.
        original = cast("UUID | None", first)
        root = pk if original is None else original
        seen[root] += 1
        numbers[pk] = seen[root]
    return numbers


def current_in(project: Project, root: UUID) -> NotebookTemplate | None:
    """The family's edition entries start from in the project, if any."""
    return catalogue(project).filter(Q(pk=root) | Q(original_template_id=root)).first()


class _ApprovalRevision(TypedDict):
    approval_revision: int | None


def _approval() -> QuerySet[Revision]:
    # Only a final signature approves it: a signed return for correction (to "recorded")
    # or a submission is a signed review revision too, but not an approval.
    return (
        Revision.objects.filter(
            entity_id=OuterRef("pk"),
            state_field=REVIEW,
            state_to=OuterRef(REVIEW),
            state_to__in=FINAL,
        )
        .exclude(signatures=[])
        .order_by("-number")
    )


def with_approval_revision(
    rows: QuerySet[NotebookTemplate],
) -> QuerySet[WithAnnotations[NotebookTemplate, _ApprovalRevision]]:
    return rows.annotate(approval_revision=Subquery(_approval().values("number")[:1]))


def _approved(rows: QuerySet[NotebookTemplate]) -> QuerySet[NotebookTemplate]:
    return rows.filter(
        Q(review="signed", review_flow="research") | Q(review="approved", review_flow=REGULATED),
        Exists(_approval()),
        review_procedure=REVIEW_PROCEDURE,
        purged_at__isnull=True,
    )


def approved_revision(edition: NotebookTemplate) -> int | None:
    if edition.review_procedure != REVIEW_PROCEDURE or edition.review not in FINAL:
        return None
    return protocols.approval_revision(edition, services.current_values(edition))


def _latest_published(project: Project) -> QuerySet[NotebookTemplate]:
    """Each family's latest published edition, within the project's sharing scope."""
    rows = NotebookTemplate.objects.alias(family=Coalesce("original_template_id", "pk"))
    latest = _approved(_family_editions(OuterRef("family"))).order_by("-pk")
    return notebook_library.available(rows, project).filter(
        pk=Subquery(latest.values("pk")[:1]), archived_at__isnull=True
    )


def catalogue(project: Project) -> QuerySet[NotebookTemplate]:
    """The current published edition per family, within the project's sharing scope."""
    return _latest_published(project).filter(availability="active")


def retired_in(project: Project) -> QuerySet[NotebookTemplate]:
    """The families retired, within the project's sharing scope: each by its latest
    published edition, the one retired. Retiring it superseded the editions before it, so
    no edition of the family is in use until a new one is published (ADR 0335)."""
    return _latest_published(project).filter(availability="retired")


def matching(q: str) -> Q:
    """Of families' rows, those titled ``q`` or with a published edition whose ID it's in:
    an older edition's ID finds its template. A draft's ID finds only the draft, which only
    its staff can read."""
    published = _approved(NotebookTemplate.objects.filter(hrid__icontains=q)).annotate(
        root=Coalesce("original_template_id", "pk")
    )
    return (
        Q(title__icontains=q)
        | Q(hrid__icontains=q)
        | Q(pk__in=published.values("root"))
        | Q(original_template_id__in=published.values("root"))
    )


def retirements(editions: Iterable[UUID]) -> dict[UUID, Revision]:
    """The revision that retired each of ``editions`` that's retired: when, why and by whom,
    with the agent that acted for them."""
    ids = set(editions)
    if not ids:
        return {}
    rows = Revision.objects.filter(
        entity_id__in=ids, state_field=AVAILABILITY, state_to="retired"
    ).select_related("user", "agent")
    return {row.entity_id: row for row in rows.order_by("number")}


def _approver_role() -> Subquery:
    # As pins.binding does for this procedure: use the latest project binding,
    # including superseded choices, falling back to the deployment's binding.
    return Subquery(
        Choice.objects.filter(
            Q(project_id=OuterRef("membership__project_id")) | Q(project_id__isnull=True),
            entity_type=TYPE,
            procedure_id=REVIEW_PROCEDURE,
        )
        .annotate(approver=KeyTextTransform("approver", "binding"))
        .order_by(F("project_id").desc(nulls_last=True), "-chosen_at")
        .values("approver")[:1]
    )


#: The review state in which the approver role reads an edition (ADR 0335).
SUBMITTED = "submitted"


def staff_scope(user: User | AnonymousUser) -> Q:
    """Template managers see working editions, and the approver sees submissions."""
    return _staff_scope(user, Q(review=SUBMITTED))


def _staff_scope(user: User | AnonymousUser, submitted: Q) -> Q:
    """:func:`staff_scope`, with ``submitted`` saying when the approver reads an edition."""
    if not user.is_authenticated:
        return Q(pk__in=[])
    approver = Coalesce(
        _approver_role(),
        Value("iki/lab_roles.approver"),
    )
    scope = Q()
    for principal in permissions.principals(user):
        grants = LabRoleGrant.objects.filter(
            Q(membership__user=principal) | Q(membership__team__memberships__user=principal),
            membership__project_id=OuterRef("owner_project_id"),
        )
        scope &= Q(Exists(grants.filter(role=notebook_library.TEMPLATE_MANAGER))) | (
            submitted & Q(Exists(grants.filter(role=approver)))
        )
    return scope


def readers_once(edition: Entity, users: Iterable[User], states: Iterable[str]) -> set[UUID]:
    """Of ``users``, the IDs of those who'll read ``edition`` once its review is in one of
    ``states``, by their roles in its project: the approver role reads it once it's
    submitted, before then only its managers do (ADR 0335)."""
    project = edition.owner_project_id
    if SUBMITTED not in states or project is None:
        return set()
    from iki_server.entities import access

    found: set[UUID] = set()
    for user in users:
        if not getattr(user, "is_active", False):
            continue
        if (
            access.readable_projects(user).filter(pk=project).exists()
            and NotebookTemplate.objects.filter(pk=edition.pk, purged_at__isnull=True)
            .filter(_staff_scope(user, Q()))
            .exists()
        ):
            found.add(user.pk)
    return found


def readable(user: User, model: type[Entity]) -> Q:
    """Keep working forms out of ordinary entity reads as well as the library."""
    if model is not Entity and not issubclass(model, NotebookTemplate):
        return Q()
    editions = _approved(NotebookTemplate.objects.all())
    staff = NotebookTemplate.objects.filter(staff_scope(user))
    return (
        ~Q(type__in=subtypes(TYPE)) | Q(pk__in=editions.values("pk")) | Q(pk__in=staff.values("pk"))
    )


def requires_independent(project: Project, entry_type: str = notebooks.ENTRY) -> bool:
    return any(
        choice.flow == REGULATED
        for type_name in (TYPE, entry_type)
        if (choice := pins.chosen(project, type_name)) is not None
    )


def require_manager(user: User, project: Project) -> None:
    if not notebook_library.can_manage(user, project):
        raise PermissionDenied("Editing notebook templates requires the Template manager role.")


def validate_body(body: list[dict[str, Any]]) -> None:
    problems = {}
    for i, block in enumerate(body):
        kind = block["kind"]
        if kind not in BLOCKS:
            problems[str(i)] = ["Choose a section, instruction, checklist, prompt or empty table."]
        elif kind == "prompt" and block.get("prompt_answer") is not None:
            problems[f"{i}/prompt_answer"] = ["Leave the answer blank in a template."]
        elif kind == "checklist" and any(item.get("checked") for item in block["steps"]):
            problems[f"{i}/steps"] = ["Leave checklist steps unticked in a template."]
        elif kind == "table" and (block["table"]["rows"] or block["table"].get("step_id")):
            problems[f"{i}/table"] = ["A template table has columns only."]
        elif kind == "working_table" and block["working_table"]["rows"]:
            problems[f"{i}/working_table"] = ["A template table has columns only."]
    if problems:
        raise RowProblems(problems)


def validate_plan(plan: pipeline.Plan) -> None:
    if not registry.is_a(plan.type_name, TYPE) or not plan.values:
        return
    project = plan.project
    assert project is not None  # noqa: S101 - templates belong to a project
    if plan.state is not None:
        field, _, state = plan.state
        if field == AVAILABILITY or (field == REVIEW and state in FINAL):
            # The edition itself is already locked. Serialize adoption and
            # retirement with starts, which only need to lock the family.
            root = plan.stored.get(ORIGINAL) or plan.entity.pk
            _lock_family(root)
            if field == REVIEW and (why := _superseded_draft(root, plan.entity.pk)):
                raise Refused(why)
        return
    if ORIGINAL in plan.values and not plan.new:
        raise Invalid({ORIGINAL: ["A template edition stays in the family where it was created."]})
    if (
        plan.new
        and (root := plan.values.get(ORIGINAL))
        and not NotebookTemplate.objects.filter(
            pk=root, original_template__isnull=True, owner_project=project, purged_at__isnull=True
        ).exists()
    ):
        raise Invalid({ORIGINAL: ["Choose the first edition of a template in this project."]})
    if notebook_library.SHARING in plan.values:
        notebook_library.validate_sharing(project, plan.values[notebook_library.SHARING])
    if (protocol := plan.values.get("protocol")) and not protocols.catalogue(project).filter(
        pk=protocol, archived_at__isnull=True
    ).exists():
        raise Invalid({"protocol": ["Choose a protocol available in this project."]})


def _lock_family(root: UUID) -> None:
    Entity.objects.select_for_update(no_key=True).only("pk").get(pk=root)


def _superseded_draft(root: UUID, edition: UUID) -> str | None:
    if _approved(_family_editions(root)).filter(pk__gt=edition).exists():
        return "A newer edition is already published. Start a new draft."
    return None


def state_problem(
    user: User, entity: Entity, field: str, state: State, values: Mapping[str, Any]
) -> str | None:
    if field == AVAILABILITY:
        if state.name != "retired" or values[AVAILABILITY] != "active":
            return "A retired edition stays retired. Start a new draft to replace it."
        if entity.owner_project is None or not notebook_library.can_manage(
            user, entity.owner_project
        ):
            return "Retiring a template requires a Template manager with project editing access."
        if protocols.approval_revision(entity, values) is None:
            return "Only a published template edition can be retired."
    if field != REVIEW:
        return None
    if values.get("review_procedure") != REVIEW_PROCEDURE or values.get("review_flow") == LEGACY:
        return "Start a new draft of this template under the project's template approval procedure."
    if values[REVIEW] in FINAL:
        return "A published edition keeps its approval. Start a new draft."
    if state.name == "signed" and user.pk != entity.created_by_id:
        return "Only the author who created this edition can publish it in Research."
    if state.name in FINAL and (
        why := _superseded_draft(values.get(ORIGINAL) or entity.pk, entity.pk)
    ):
        return why
    if state.locks:
        try:
            validate_body(values.get(notebooks.BODY) or [])
        except RowProblems:
            return "Clear the recorded outcomes from the blank form before signing."
    return None


@transaction.atomic
def new_draft(
    user: User, source: NotebookTemplate, expected: int, changes: Mapping[str, Any]
) -> services.Saved:
    owner = services.owner_of(source)
    require_manager(user, owner)
    source = NotebookTemplate.objects.select_for_update(of=("entity",), no_key=True).get(
        pk=source.pk
    )
    root = family_of(source)
    if root != source.pk:
        _lock_family(root)
    if source.revision != expected:
        raise services.Stale(source.revision)
    latest = _approved(_family_editions(root)).order_by("-pk").first()
    if latest is not None and latest.pk != source.pk:
        raise Refused("Start a new draft from the most recently published edition.")
    if latest is None and source.review_flow != LEGACY:
        raise Refused("Keep editing the existing draft until the first edition is published.")
    values = services.current_values(source)
    inputs = {key: values[key] for key in ("title", notebooks.ENTRY_KIND, "protocol", "sharing")}
    body = to_json(notebooks.body_field(), values[notebooks.BODY])
    for block in body:
        block.pop("block_id")
    return services.create(
        user, TYPE, owner, {**inputs, notebooks.BODY: body, **changes, ORIGINAL: root}
    )


@transaction.atomic
def start_from(
    user: User, template: NotebookTemplate, target: Project, start: notebooks.Start
) -> services.Saved:
    permissions.require(user, Action.PROJECT_EDIT, target)
    start.check_type()
    _lock_family(family_of(template))
    live = catalogue(target).filter(pk=template.pk).first()
    if live is None:
        raise Refused("Choose a current, approved notebook template edition.")
    if live.review_flow != REGULATED and requires_independent(target, start.type_name):
        raise Refused("Choose a template edition signed by an independent approver.")
    revision = approved_revision(live)
    if revision is None:
        raise Refused("Choose a template edition with its final signature.")
    values = services.values_at(live, revision)
    body = notebooks.reusable_blocks(values[notebooks.BODY], start.section_date, template=True)
    start = replace(
        start, entry_kind=start.entry_kind or values.get(notebooks.ENTRY_KIND) or "note"
    )
    origin = notebooks.Origin(live.pk, revision, notebooks.TEMPLATE_ORIGIN)
    if protocol := values.get("protocol"):
        version = protocols.current_for(target, protocol)
        return protocols.start_run(user, version, target, start, extra=body, origin=origin)
    return services.create(
        user, start.type_name, target, start.values(body), _notebook_origin=origin
    )
