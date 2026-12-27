"""The notebook entry template library, including its revision history."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema
from ninja.responses import Status

from iki_plugin_iki__core.models import NotebookEntry_started_from_template, NotebookTemplate
from iki_server.accounts.models import User
from iki_server.api import preconditions
from iki_server.api.common import caller, project
from iki_server.api.inputs import RequestBody
from iki_server.api.notebook_library import NotebookSharing
from iki_server.api.notebooks import (
    ChecklistBlock,
    NotebookStartFromIn,
    NotebookStartOut,
    PromptBlock,
    ProseBlock,
    ResultTableBlock,
    SectionBlock,
    WorkingTableBlock,
    WorkingValuesBlock,
    _blocks,
    _start_in_folder,
    _started,
    stored,
)
from iki_server.api.pagination import PageParams, page, page_sorted
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.protocols import _change_errors
from iki_server.api.schemas import Page, PersonRef
from iki_server.entities import (
    access,
    notebook_library,
    notebook_starters,
    notebook_templates,
    notebooks,
    resolve,
    services,
)
from iki_server.entities.models import Revision
from iki_server.entities.notebook_templates import retirements
from iki_server.entities.values import Invalid, to_json
from iki_server.org.models import Project
from iki_server.org.permissions import Action

router = Router(tags=["notebook entry templates"])

TemplateBlock = Annotated[
    SectionBlock
    | ProseBlock
    | ChecklistBlock
    | PromptBlock
    | ResultTableBlock
    | WorkingTableBlock
    | WorkingValuesBlock,
    Field(discriminator="kind"),
]


class NotebookTemplateIn(RequestBody):
    project: UUID
    entry_kind: notebooks.EntryKind = "note"
    title: str = Field(min_length=1, max_length=200)
    protocol: resolve.RecordRef | None = Field(
        None,
        description="A protocol catalogue ID or HRID. Each start selects its effective version.",
    )
    sharing: NotebookSharing | None = None
    starter: notebook_starters.Starter | None = Field(
        None,
        description="Populate a new template draft with a stock working table document. "
        "Publish the edition through the project's template approval flow before starting entries.",
    )
    body: list[TemplateBlock] | None = Field(
        None,
        max_length=200,
        description="Ordered reusable blocks with blank answers and result rows. "
        "Omit to use the stock document for the selected kind.",
    )


class NotebookTemplateChanges(RequestBody):
    entry_kind: notebooks.EntryKind | None = None
    title: str | None = Field(None, min_length=1, max_length=200)
    protocol: resolve.RecordRef | None = Field(
        None, description="Replace or clear the optional protocol."
    )
    sharing: NotebookSharing | None = Field(None, description="Null makes the template private.")
    body: list[TemplateBlock] | None = Field(
        None, max_length=200, description="Replace the ordered body. Preserve kept block IDs."
    )


class NotebookTemplatePatch(NotebookTemplateChanges):
    archived: bool | None = Field(None, description="Archive or restore a draft separately.")
    reason: str = Field(
        "",
        max_length=2000,
        description="Required for corrections in a regulated project "
        "and edits to a returned draft.",
    )


class NotebookTemplateRetired(Schema):
    at: datetime = Field(description="When it was retired.")
    reason: str = Field(description="Why, as its Template manager gave it.")
    by: PersonRef | None = Field(
        description="Who retired it. Null when read from a project it's shared with."
    )
    agent: str | None = Field(
        description="The app or agent that retired it for them, if one did. Null when read "
        "from a project it's shared with."
    )


class NotebookTemplateSummary(Schema):
    id: UUID
    entry_kind: notebooks.EntryKind
    hrid: str
    owner_project: UUID
    revision: int
    title: str
    protocol: UUID | None
    archived_at: datetime | None
    can_manage: bool
    family_id: UUID = Field(description="Stable ID shared by all editions of this template.")
    edition: int = Field(
        description="Its number among its template's editions, from 1 in the order they were "
        "created. A draft later archived keeps its number, so a number always names one edition."
    )
    approved_revision: int | None = Field(description="Revision carrying the final signature.")
    review: str | None
    review_flow: str | None
    availability: Literal["active", "retired"]
    retired: NotebookTemplateRetired | None = Field(
        description="A retired edition's retirement. Retiring the latest published edition "
        "supersedes the ones before it: no edition of the template is in use until a new one "
        "is published."
    )
    can_start: bool = Field(
        description="This edition is current and meets the project's approval requirements."
    )
    edit_reason_required: bool = Field(
        False,
        description="A draft returned for correction: each edit needs a reason until it's "
        "submitted again.",
    )


class NotebookTemplateEditionRow(NotebookTemplateSummary):
    current: bool = Field(
        description="The edition the owning project's entries start from now: its latest "
        "published, active edition."
    )
    approved_at: datetime | None = Field(description="When its final signature was recorded.")


class NotebookTemplateOut(NotebookTemplateSummary):
    correction_reason_required: bool = False
    body: list[TemplateBlock]
    sharing: NotebookSharing | None = Field(description="Visible through the owning project.")


class NotebookTemplateRevision(Schema):
    number: int
    kind: Literal["created", "edited", "archived", "restored", "migrated", "state_changed"]
    by: UUID | None
    at: datetime
    changed_fields: list[str]


class NotebookTemplateCurrent(Schema):
    id: UUID
    hrid: str
    edition: int


class NotebookTemplateRetiredEdition(NotebookTemplateRetired):
    id: UUID
    hrid: str
    edition: int


class NotebookTemplateEdition(Schema):
    id: UUID
    hrid: str
    edition: int = Field(description="Its number among its template's editions.")
    current: NotebookTemplateCurrent | None = Field(
        description="The template's edition entries start from now in the project read for, "
        "if any: this one, a newer one, or none once it's retired or no longer shared."
    )
    retired_edition: NotebookTemplateRetiredEdition | None = Field(
        description="When none is current because its latest published edition was retired: "
        "that edition, and when, why and by whom it was retired."
    )
    entry_kind: notebooks.EntryKind
    revision: int
    title: str
    protocol: UUID | None
    body: list[TemplateBlock]
    sharing: NotebookSharing | None


def _resolve_template(user: User, project_id: UUID | None, values: dict[str, Any]) -> None:
    if (protocol := values.get("protocol")) and resolve.is_hrid(protocol):
        values["protocol"] = str(resolve.record_ids(user, [protocol], project_id)[protocol])


def _owned(user: User, ref: str) -> NotebookTemplate:
    template = notebook_library.named(access.visible_of(user, NotebookTemplate), ref)
    if template is None or template.owner_project_id is None:
        raise Problem(404, "No such notebook template.")
    project(user, template.owner_project_id, Action.PROJECT_READ)
    return template


def _available(user: User, ref: str, target: Project) -> NotebookTemplate:
    # Also resolve an owned edition to give the project a specific refusal on
    # an outdated start. An unpublished edition is visible only to its staff.
    # A retired template stays readable where it was shared, to say why it was retired.
    rows = NotebookTemplate.objects.filter(
        Q(pk__in=notebook_templates.catalogue(target).values("pk"))
        | Q(pk__in=notebook_templates.retired_in(target).values("pk"))
        | Q(
            pk__in=access.visible_of(user, NotebookTemplate)
            .filter(owner_project=target)
            .values("pk")
        )
    )
    template = notebook_library.named(rows, ref)
    if template is None:
        raise Problem(404, "No such notebook template.")
    return template


def _retired(revision: Revision | None, *, named: bool) -> dict[str, Any] | None:
    """A retirement, as the reader is told it: who retired it only where it's kept."""
    if revision is None:
        return None
    return {
        "at": revision.created_at,
        "reason": revision.reason,
        "by": revision.user if named else None,
        "agent": revision.agent.client_name if named and revision.agent is not None else None,
    }


def _summary(
    row: NotebookTemplate,
    *,
    can_manage: bool,
    can_start: bool,
    approved_revision: int | None,
    edition: int,
    retired: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": row.pk,
        "hrid": row.hrid,
        "owner_project": row.owner_project_id,
        "revision": row.revision,
        "title": row.title,
        "entry_kind": row.entry_kind,
        "protocol": row.protocol,
        "archived_at": row.archived_at,
        "can_manage": can_manage,
        "family_id": notebook_templates.family_of(row),
        "edition": edition,
        "edit_reason_required": bool(row.has_been_locked and not row.locked_by),
        "approved_revision": approved_revision,
        "review": row.review if row.review_procedure else None,
        "review_flow": row.review_flow,
        "availability": row.availability,
        "retired": retired,
        "can_start": can_start,
    }


def _edition(
    template: NotebookTemplate, number: int, target: Project, *, show_sharing: bool = True
) -> dict[str, Any]:
    values = services.values_at(template, number)
    root = notebook_templates.family_of(template)
    current = notebook_templates.current_in(target, root)
    retired = (
        None
        if current
        else notebook_templates.retired_in(target)
        .filter(Q(pk=root) | Q(original_template_id=root))
        .first()
    )
    numbers = notebook_templates.edition_numbers(
        [template, *(e for e in (current, retired) if e is not None)]
    )
    retirement = (
        _retired(
            retirements([retired.pk]).get(retired.pk),
            named=retired.owner_project_id == target.pk,
        )
        if retired
        else None
    )
    return {
        "id": template.pk,
        "hrid": template.hrid,
        "edition": numbers[template.pk],
        "current": {"id": current.pk, "hrid": current.hrid, "edition": numbers[current.pk]}
        if current
        else None,
        "retired_edition": {
            **retirement,
            "id": retired.pk,
            "hrid": retired.hrid,
            "edition": numbers[retired.pk],
        }
        if retired and retirement
        else None,
        "revision": number,
        "title": values["title"],
        "entry_kind": values.get(notebooks.ENTRY_KIND) or "note",
        "protocol": values["protocol"],
        "sharing": (values["sharing"] or notebook_library.PRIVATE) if show_sharing else None,
        "body": _blocks(to_json(notebooks.body_field(), values[notebooks.BODY])),
    }


def _out(
    row: NotebookTemplate, user: User, response: HttpResponse, target: Project | None = None
) -> dict[str, Any]:
    owner = services.owner_of(row)
    target = target or owner
    own = target.pk == owner.pk
    can_manage = own and notebook_library.can_manage(user, owner)
    approved = notebook_templates.approved_revision(row)
    can_start = (
        approved is not None
        and notebook_templates.catalogue(target).filter(pk=row.pk).exists()
        and (
            row.review_flow == notebook_templates.REGULATED
            or not notebook_templates.requires_independent(target)
        )
    )
    number = approved or row.revision
    preconditions.tagged(response, row.revision if can_manage else number)
    response["Cache-Control"] = "private, no-store"
    retired = (
        _retired(retirements([row.pk]).get(row.pk), named=own)
        if row.availability == "retired"
        else None
    )
    return {
        **_summary(
            row,
            can_manage=can_manage,
            can_start=can_start,
            approved_revision=approved,
            edition=notebook_templates.edition_numbers([row])[row.pk],
            retired=retired,
        ),
        "correction_reason_required": own and owner.regulated,
        **_edition(row, row.revision if can_manage else number, target, show_sharing=own),
    }


#: Which of the library's templates to list: those in use and the drafts, the retired ones,
#: or the archived drafts.
Show = Literal["in_use", "retired", "archived"]


@router.get(
    "/notebook-templates", response=Page[NotebookTemplateSummary], summary="List notebook templates"
)
def list_notebook_templates(
    request: HttpRequest,
    project_id: Annotated[UUID, Query(alias="project")],
    params: Query[PageParams],
    q: Annotated[str, Field(max_length=200)] = "",
    show: Show = "in_use",
) -> dict[str, Any]:
    """List the project's template library, one row for each template: by default the
    current edition of each one in use, and the drafts visible to you; with ``show``, the
    retired templates, each by the edition retired, or the archived drafts. Finding templates
    in use by ``q`` finds retired ones too, marked by their ``availability``."""
    user = caller(request)
    target = project(user, project_id, Action.PROJECT_READ)
    independent = notebook_templates.requires_independent(target)
    # Another project's edition is listed where it could start entries: here, if this
    # project needs independent approval, only an independently approved one.
    usable = (
        Q(owner_project=target) | Q(review_flow=notebook_templates.REGULATED)
        if independent
        else Q()
    )
    drafts = NotebookTemplate.objects.filter(
        notebook_templates.staff_scope(user),
        owner_project=target,
        purged_at__isnull=True,
        archived_at__isnull=show != "archived",
    ).exclude(review__in=notebook_templates.FINAL)
    q = q.strip()
    if show == "archived":
        rows = drafts
    else:
        retired = notebook_templates.retired_in(target).filter(usable)
        listed = Q(pk__in=retired.values("pk"))
        if show == "in_use":
            listed = (
                Q(pk__in=notebook_templates.catalogue(target).filter(usable).values("pk"))
                | Q(pk__in=drafts.values("pk"))
                | (listed if q else Q(pk__in=[]))
            )
        rows = NotebookTemplate.objects.filter(listed)
    if q:
        rows = rows.filter(notebook_templates.matching(q))
    result = page(notebook_templates.with_approval_revision(rows), params)
    manage = notebook_library.can_manage(user, target)
    numbers = notebook_templates.edition_numbers(result["items"])
    retired_by = retirements(r.pk for r in result["items"] if r.availability == "retired")
    result["items"] = [
        _summary(
            row,
            can_manage=manage and row.owner_project_id == target.pk,
            can_start=row.approval_revision is not None
            and row.availability == "active"
            and (not independent or row.review_flow == notebook_templates.REGULATED),
            approved_revision=row.approval_revision,
            edition=numbers[row.pk],
            retired=_retired(retired_by.get(row.pk), named=row.owner_project_id == target.pk),
        )
        for row in result["items"]
    ]
    return result


class NotebookTemplateStarter(Schema):
    id: notebook_starters.Starter
    title: str


@router.get(
    "/projects/{project_id}/notebook/template-starters",
    response=Page[NotebookTemplateStarter],
    summary="List starters for a project's notebook template library",
)
def list_notebook_template_starters(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    project(caller(request), project_id, Action.PROJECT_READ)
    return page_sorted(
        ({"id": key, "title": label} for key, label in notebook_starters.LABELS.items()),
        params,
        by=(f"notebook-template-starters:{project_id}",),
        key=lambda starter: (starter["id"],),
    )


@router.post(
    "/notebook-templates",
    response={201: NotebookTemplateOut},
    summary="Create a notebook template",
)
def create_notebook_template(
    request: HttpRequest, payload: NotebookTemplateIn, response: HttpResponse
) -> Status[dict[str, Any]]:
    """Save a reusable document in the owning project's library as a Template manager."""
    user = caller(request)
    owner = project(user, payload.project, Action.PROJECT_EDIT)
    values = payload.model_dump(mode="json", exclude={"project", "starter"}, exclude_none=True)
    if payload.starter is not None:
        if payload.body is not None:
            raise Problem(
                422,
                "Choose a starter or provide a template body.",
                errors=[{"pointer": "#/body", "detail": "Omit body when using a starter."}],
            )
        values["body"] = notebook_starters.document(payload.starter)
    elif payload.body is None:
        values["body"] = (
            notebook_templates.experiment_body() if payload.entry_kind == "experiment" else []
        )
    else:
        values["body"] = [stored(block) for block in payload.body]
    _resolve_template(user, owner.pk, values)
    with _change_errors():
        saved = services.create(user, notebook_templates.TYPE, owner, values)
    template = NotebookTemplate.objects.get(pk=saved.entity.pk)
    response["Location"] = f"/api/v1/notebook-templates/{template.pk}"
    return Status(201, _out(template, user, response))


@router.get(
    "/notebook-templates/{ref}",
    response=NotebookTemplateOut,
    summary="Read a notebook template",
    openapi_extra=preconditions.reads(),
)
def get_notebook_template(
    request: HttpRequest,
    ref: str,
    response: HttpResponse,
    project_id: Annotated[UUID | None, Query(alias="project")] = None,
) -> dict[str, Any]:
    """Supply a receiving project to read a shared template."""
    user = caller(request)
    target = project(user, project_id, Action.PROJECT_READ) if project_id is not None else None
    template = _owned(user, ref) if target is None else _available(user, ref, target)
    return _out(template, user, response, target)


@router.patch(
    "/notebook-templates/{ref}",
    response=NotebookTemplateOut,
    summary="Edit a notebook template",
    openapi_extra=preconditions.changes(),
)
def edit_notebook_template(
    request: HttpRequest,
    ref: str,
    payload: NotebookTemplatePatch,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Change a working edition or archive or restore a draft."""
    user = caller(request)
    template = _owned(user, ref)
    values = payload.model_dump(mode="json", exclude_unset=True, exclude={"archived", "reason"})
    _resolve_template(user, template.owner_project_id, values)
    expected = preconditions.expected(if_match)
    with _change_errors():
        if payload.archived is not None:
            if values:
                raise Invalid({"archived": ["Archive or restore separately from other edits."]})
            saved = services.set_archived(
                user, template, payload.archived, expected_revision=expected, reason=payload.reason
            )
        else:
            saved = services.update(
                user, template, values, expected_revision=expected, reason=payload.reason
            )
    return _out(NotebookTemplate.objects.get(pk=saved.entity.pk), user, response)


@router.post(
    "/notebook-templates/{ref}/editions",
    response={201: NotebookTemplateOut},
    summary="Draft a successor template edition",
    openapi_extra=preconditions.changes(),
)
def create_notebook_template_edition(
    request: HttpRequest,
    ref: str,
    response: HttpResponse,
    payload: NotebookTemplateChanges | None = None,
    if_match: IfMatch = None,
) -> Status[dict[str, Any]]:
    """Copy the latest publication into a separately reviewed draft."""
    user = caller(request)
    source = _owned(user, ref)
    changes = payload.model_dump(mode="json", exclude_unset=True) if payload is not None else {}
    _resolve_template(user, source.owner_project_id, changes)
    with _change_errors():
        saved = notebook_templates.new_draft(
            user, source, preconditions.expected(if_match), changes
        )
    template = NotebookTemplate.objects.get(pk=saved.entity.pk)
    response["Location"] = f"/api/v1/notebook-templates/{template.pk}"
    return Status(201, _out(template, user, response))


@router.get(
    "/notebook-templates/{ref}/revisions",
    response=Page[NotebookTemplateRevision],
    summary="List the owning project's template revisions",
)
def list_notebook_template_revisions(
    request: HttpRequest, ref: str, params: Query[PageParams]
) -> dict[str, Any]:
    template = _owned(caller(request), ref)
    result = page(Revision.objects.filter(entity=template), params, newest_first=True)
    result["items"] = [
        {
            "number": row.number,
            "kind": row.kind,
            "by": row.user_id,
            "at": row.created_at,
            "changed_fields": row.changed_fields,
        }
        for row in result["items"]
    ]
    return result


@router.get(
    "/notebook-templates/{ref}/editions",
    response=Page[NotebookTemplateEditionRow],
    summary="List a template's editions in its owning project",
)
def list_notebook_template_editions(
    request: HttpRequest, ref: str, params: Query[PageParams]
) -> dict[str, Any]:
    """Every edition of the template you may read, newest first: its published editions,
    and to its Template managers its drafts, or to its approver those submitted."""
    user = caller(request)
    template = _owned(user, ref)
    owner = services.owner_of(template)
    root = notebook_templates.family_of(template)
    rows = access.visible_of(user, NotebookTemplate).filter(
        pk__in=notebook_templates.family(root).values("pk"), purged_at__isnull=True
    )
    result = page(notebook_templates.with_approval_revision(rows), params, newest_first=True)
    numbers = notebook_templates.edition_numbers(result["items"])
    current = notebook_templates.current_in(owner, root)
    signed = Q(pk__in=[])
    for row in result["items"]:
        if row.approval_revision is not None:
            signed |= Q(entity_id=row.pk, number=row.approval_revision)
    approved_at = {
        (entity, number): at
        for entity, number, at in Revision.objects.filter(signed).values_list(
            "entity_id", "number", "created_at"
        )
    }
    manage = notebook_library.can_manage(user, owner)
    independent = notebook_templates.requires_independent(owner)
    retired_by = retirements(r.pk for r in result["items"] if r.availability == "retired")
    result["items"] = [
        {
            **_summary(
                row,
                can_manage=manage,
                can_start=current is not None
                and current.pk == row.pk
                and (not independent or row.review_flow == notebook_templates.REGULATED),
                approved_revision=row.approval_revision,
                edition=numbers[row.pk],
                retired=_retired(retired_by.get(row.pk), named=True),
            ),
            "current": current is not None and current.pk == row.pk,
            "approved_at": approved_at.get((row.pk, row.approval_revision)),
        }
        for row in result["items"]
    ]
    return result


@router.get(
    "/notebook-templates/{ref}/revisions/{number}",
    response=NotebookTemplateEdition,
    summary="Read a template revision in its owning project",
)
def get_notebook_template_revision(
    request: HttpRequest,
    ref: str,
    number: int,
    project_id: Annotated[UUID | None, Query(alias="project")] = None,
) -> dict[str, Any]:
    """A receiving project can also read the exact edition it used for an existing entry."""
    user = caller(request)
    if project_id is None:
        template = _owned(user, ref)
        if Revision.objects.filter(entity=template, number=number).exists():
            return _edition(template, number, services.owner_of(template))
    else:
        target = project(user, project_id, Action.PROJECT_READ)
        source = notebook_library.named(
            NotebookTemplate.objects.filter(purged_at__isnull=True), ref
        )
        if source is not None:
            available = notebook_templates.catalogue(target).filter(pk=source.pk)
            issued = NotebookEntry_started_from_template.objects.filter(
                record_id=source.pk,
                record_revision=number,
                entity__owner_project=target,
                entity__purged_at__isnull=True,
            )
            if issued.exists() or (
                available.exists() and notebook_templates.approved_revision(source) == number
            ):
                return _edition(
                    source, number, target, show_sharing=source.owner_project_id == target.pk
                )
    raise Problem(404, "No such notebook template revision.")


@router.post(
    "/notebook-templates/{ref}/start-from",
    response={201: NotebookStartOut},
    summary="Start an entry using a notebook template",
)
def start_notebook_from_template(
    request: HttpRequest, ref: str, payload: NotebookStartFromIn, response: HttpResponse
) -> Any:  # noqa: ANN401 - _started's status response
    """Use the current approved edition and, if specified, the protocol's effective version."""
    user = caller(request)
    target = project(user, payload.project, Action.PROJECT_EDIT)
    template = _available(user, ref, target)
    with _change_errors():
        saved = _start_in_folder(
            user,
            target,
            payload.folder,
            lambda owner: notebook_templates.start_from(user, template, owner, payload.start()),
        )
    return _started(user, saved, response)
