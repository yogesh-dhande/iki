"""The notebook entry template library, including its revision history."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from django.db.models import Q
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema
from ninja.responses import Status

from iki_plugin_iki__core.models import NotebookTemplate
from iki_server.accounts.models import User
from iki_server.api import preconditions
from iki_server.api.common import caller, project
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
    _Closed,
    _start_in_folder,
    _started,
)
from iki_server.api.pagination import PageParams, page, page_sorted
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.protocols import _change_errors
from iki_server.api.schemas import Page
from iki_server.entities import (
    access,
    notebook_library,
    notebook_starters,
    notebook_templates,
    notebooks,
    services,
)
from iki_server.entities.models import Revision
from iki_server.entities.values import Invalid, to_json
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


class NotebookTemplateIn(_Closed):
    project: UUID
    entry_kind: notebooks.EntryKind = "note"
    title: str = Field(min_length=1, max_length=200)
    protocol: UUID | None = Field(
        None,
        description="An optional protocol catalogue ID. Each start selects its effective version.",
    )
    sharing: NotebookSharing | None = None
    starter: notebook_starters.Starter | None = Field(
        None, description="Populate a new library template with a stock working table document."
    )
    body: list[TemplateBlock] | None = Field(
        None,
        max_length=200,
        description="Ordered reusable blocks with blank answers and result rows. "
        "Omit to use the stock document for the selected kind.",
    )


class NotebookTemplatePatch(_Closed):
    entry_kind: notebooks.EntryKind | None = None
    title: str | None = Field(None, min_length=1, max_length=200)
    protocol: UUID | None = Field(None, description="Replace or clear the optional protocol.")
    sharing: NotebookSharing | None = Field(None, description="Null makes the template private.")
    body: list[TemplateBlock] | None = Field(
        None, max_length=200, description="Replace the ordered body. Preserve kept block IDs."
    )
    archived: bool | None = Field(None, description="Archive or restore in a separate change.")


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


class NotebookTemplateOut(NotebookTemplateSummary):
    body: list[TemplateBlock]
    sharing: NotebookSharing | None = Field(description="Visible through the owning project.")


class NotebookTemplateRevision(Schema):
    number: int
    kind: Literal["created", "edited", "archived", "restored", "migrated"]
    by: UUID | None
    at: datetime
    changed_fields: list[str]


class NotebookTemplateEdition(Schema):
    id: UUID
    entry_kind: notebooks.EntryKind
    revision: int
    title: str
    protocol: UUID | None
    body: list[TemplateBlock]
    sharing: NotebookSharing


def _owned(user: User, ref: str) -> NotebookTemplate:
    template = notebook_library.named(access.visible_of(user, NotebookTemplate), ref)
    if template is None or template.owner_project_id is None:
        raise Problem(404, "No such notebook template.")
    project(user, template.owner_project_id, Action.PROJECT_READ)
    return template


def _available(user: User, ref: str, project_id: UUID) -> NotebookTemplate:
    target = project(user, project_id, Action.PROJECT_READ)
    template = notebook_library.named(notebook_templates.catalogue(target), ref)
    if template is None:
        raise Problem(404, "No such notebook template.")
    return template


def _summary(row: NotebookTemplate, *, can_manage: bool) -> dict[str, Any]:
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
    }


def _edition(template: NotebookTemplate, number: int) -> dict[str, Any]:
    values = services.values_at(template, number)
    return {
        "id": template.pk,
        "revision": number,
        "title": values["title"],
        "entry_kind": values.get(notebooks.ENTRY_KIND) or "note",
        "protocol": values["protocol"],
        "sharing": values["sharing"] or notebook_library.PRIVATE,
        "body": _blocks(to_json(notebooks.body_field(), values[notebooks.BODY])),
    }


def _out(
    row: NotebookTemplate, user: User, response: HttpResponse, project_id: UUID | None = None
) -> dict[str, Any]:
    preconditions.tagged(response, row.revision)
    response["Cache-Control"] = "private, no-store"
    owner = row.owner_project
    own = owner is not None and project_id in (None, owner.pk)
    can_manage = own and owner is not None and notebook_library.can_manage(user, owner)
    out = _edition(row, row.revision)
    return {
        **_summary(row, can_manage=can_manage),
        **out,
        "sharing": out["sharing"] if own else None,
    }


@router.get(
    "/notebook-templates", response=Page[NotebookTemplateSummary], summary="List notebook templates"
)
def list_notebook_templates(
    request: HttpRequest,
    project_id: UUID,
    params: Query[PageParams],
    q: Annotated[str, Field(max_length=200)] = "",
    archived: bool = False,
) -> dict[str, Any]:
    """List active templates owned by or shared with the project. Archived lists are local."""
    user = caller(request)
    target = project(user, project_id, Action.PROJECT_READ)
    rows = notebook_templates.catalogue(target).filter(archived_at__isnull=not archived)
    if q := q.strip():
        rows = rows.filter(Q(title__icontains=q) | Q(hrid__icontains=q))
    result = page(rows, params)
    manage = notebook_library.can_manage(user, target)
    result["items"] = [
        _summary(row, can_manage=manage and row.owner_project_id == target.pk)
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
    request: HttpRequest, ref: str, response: HttpResponse, project_id: UUID | None = None
) -> dict[str, Any]:
    """Supply a receiving project to read a shared template."""
    user = caller(request)
    template = _owned(user, ref) if project_id is None else _available(user, ref, project_id)
    return _out(template, user, response, project_id)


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
    """Save an ordinary revision, including a change to sharing or an archive or restore."""
    user = caller(request)
    template = _owned(user, ref)
    values = payload.model_dump(mode="json", exclude_unset=True, exclude={"archived"})
    expected = preconditions.expected(if_match)
    with _change_errors():
        if payload.archived is not None:
            if values:
                raise Invalid({"archived": ["Archive or restore separately from other edits."]})
            saved = services.set_archived(
                user, template, payload.archived, expected_revision=expected
            )
        else:
            saved = services.update(user, template, values, expected_revision=expected)
    return _out(NotebookTemplate.objects.get(pk=saved.entity.pk), user, response)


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
    "/notebook-templates/{ref}/revisions/{number}",
    response=NotebookTemplateEdition,
    summary="Read a template revision in its owning project",
)
def get_notebook_template_revision(request: HttpRequest, ref: str, number: int) -> dict[str, Any]:
    template = _owned(caller(request), ref)
    if not Revision.objects.filter(entity=template, number=number).exists():
        raise Problem(404, "No such notebook template revision.")
    return _edition(template, number)


@router.post(
    "/notebook-templates/{ref}/start-from",
    response={201: NotebookStartOut},
    summary="Start an entry using a notebook template",
)
def start_notebook_from_template(
    request: HttpRequest, ref: str, payload: NotebookStartFromIn, response: HttpResponse
) -> Any:  # noqa: ANN401 - _started's status response
    """Use the current template and, when it specifies a protocol, the current effective
    publication available in the destination. The resulting entry has its own review."""
    user = caller(request)
    template = _available(user, ref, payload.project)
    target = project(user, payload.project, Action.PROJECT_EDIT)
    with _change_errors():
        saved = _start_in_folder(
            user,
            target,
            payload.folder,
            lambda owner: notebook_templates.start_from(user, template, owner, payload.start()),
        )
    return _started(user, saved, response)
