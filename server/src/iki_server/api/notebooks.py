"""Notebook editing on top of the entity, revision, file and review APIs."""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from django.db import transaction
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema
from pydantic import ConfigDict, StrictBool, StringConstraints

from iki_server.api import preconditions
from iki_server.api.common import caller, project, require
from iki_server.api.entities import CreatedOut, _created, _find, _invalid
from iki_server.api.pagination import PageParams, page
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page
from iki_server.entities import access, folders, notebooks, services
from iki_server.entities.models import Entity, NotebookEdit
from iki_server.entities.values import Invalid
from iki_server.org.permissions import Action
from iki_server.reviews import pins

router = Router(tags=["notebooks"])

CheckpointKind = Literal["checkpoint", "idle", "submit", "sign"]
Mark = Literal["bold", "italic", "underline", "code", "subscript", "superscript"]
Caption = Annotated[str, StringConstraints(min_length=1, max_length=2000)]


class _Closed(Schema):
    model_config = ConfigDict(extra="forbid")


class ProseSpan(_Closed):
    text: str = Field(
        min_length=1, max_length=10000, description="Literal text, including line breaks."
    )
    marks: list[Mark] | None = Field(None, max_length=6)


class ChecklistItem(_Closed):
    text: str = Field(min_length=1, max_length=1000)
    checked: StrictBool


class _Block(_Closed):
    block_id: UUID | None = Field(
        None, description="Returned by Iki. Preserve it for a kept block and omit it for a new one."
    )


class SectionBlock(_Block):
    kind: Literal["section"]
    date: date
    heading: str = Field(min_length=1, max_length=200)


class ProseBlock(_Block):
    kind: Literal["prose"]
    prose: list[ProseSpan] = Field(max_length=1000)
    method: StrictBool | None = Field(
        None, description="Copy these instructions when starting from this revision."
    )


class ChecklistBlock(_Block):
    kind: Literal["checklist"]
    steps: list[ChecklistItem] = Field(min_length=1, max_length=100)
    method: StrictBool | None = Field(
        None, description="Copy these instructions with every item unchecked."
    )


class ImageBlock(_Block):
    kind: Literal["image"]
    image: UUID = Field(description="An uploaded PNG, JPEG, TIFF, WebP or GIF file ID.")
    caption: Caption


class FileBlock(_Block):
    kind: Literal["file"]
    file: UUID = Field(description="An uploaded file ID.")
    caption: Caption


class ProtocolStepBlock(_Block):
    kind: Literal["step"]
    instruction: str = Field(min_length=1, max_length=4000)
    required: StrictBool = Field(description="A run must record an outcome for this required step.")


NotebookBlock = Annotated[
    SectionBlock | ProseBlock | ChecklistBlock | ImageBlock | FileBlock | ProtocolStepBlock,
    Field(discriminator="kind"),
]


class NotebookDraftOut(Schema):
    id: UUID
    revision: int = Field(
        description="The current entity revision. Its ETag is the write precondition."
    )
    edit: int = Field(description="The draft version. Send it as edit on autosave and checkpoint.")
    pending: bool = Field(description="Whether autosaves are waiting for a checkpoint.")
    body: list[NotebookBlock]


class NotebookAutosaveIn(_Closed):
    edit: int = Field(ge=0, description="The draft version you read.")
    body: list[NotebookBlock] = Field(
        max_length=200,
        description="The entire document, in order. Preserve the block IDs you received.",
    )
    reason: str = Field(
        "", max_length=2000, description="Required after an entry's lock is lifted."
    )


class NotebookCheckpointIn(_Closed):
    edit: int = Field(ge=0, description="The draft version you read.")
    kind: CheckpointKind = Field(
        "checkpoint",
        description="Why the editor saved a revision. Use submit or sign before reviewing "
        "and starting the corresponding signature.",
    )
    reason: str = Field(
        "", max_length=2000, description="Required after an entry's lock is lifted."
    )


class NotebookBlockChangeOut(Schema):
    block_id: UUID
    kind: Literal["inserted", "edited", "removed", "moved"]


class NotebookEditOut(Schema):
    sequence: int
    base_revision: int
    revision: int | None = Field(description="The new entity revision for a checkpoint.")
    kind: Literal["autosave", "checkpoint", "idle", "submit", "sign"]
    user_id: UUID | None
    via: str
    created_at: datetime
    changes: list[NotebookBlockChangeOut]


class NotebookSavedEditOut(NotebookEditOut):
    body: list[NotebookBlock]


class NotebookChildOut(Schema):
    id: UUID
    hrid: str
    title: str
    type: str
    revision: int
    review: str
    signed: bool = Field(description="Whether the entry is in a signed final state.")
    archived: bool


class NotebookStartFromIn(_Closed):
    project: UUID
    title: str = Field(min_length=1, max_length=200)
    section_date: date = Field(description="The date to put on the copied sections.")
    type: str = Field(
        notebooks.ENTRY, description="The new entry's type, including any notebook entry subtype."
    )
    folder: UUID | None = Field(
        None, description="Optionally file the new record in this project folder."
    )
    part_of: str | None = None


def _entry(request: HttpRequest, ref: str, *, draft: bool = False) -> Entity:
    user = caller(request)
    entity = _find(user, ref)
    if not notebooks.is_entry(entity.type):
        raise Problem(404, "No such notebook entry.")
    owner = entity.owner_project_id
    if draft and (owner is None or not access.readable_projects(user).filter(pk=owner).exists()):
        raise Problem(404, "No such notebook draft.")
    return entity


def _blocks(body: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in block.items() if v is not None} for block in body]


def _draft(entity: Entity, response: HttpResponse) -> dict[str, Any]:
    # Resolve the revision and its editable document under the same row lock.
    locked = Entity.objects.select_for_update(no_key=True).get(pk=entity.pk)
    edit, body, pending = notebooks.draft(locked)
    response["ETag"] = f'"{locked.revision}"'
    response["Cache-Control"] = "private, no-store"
    return {
        "id": locked.pk,
        "revision": locked.revision,
        "edit": edit,
        "body": _blocks(body),
        "pending": pending,
    }


def _change(
    request: HttpRequest,
    ref: str,
    response: HttpResponse,
    if_match: str | None,
    apply: Callable[[Entity, int], None],
) -> dict[str, Any]:
    entity = _entry(request, ref)
    require(caller(request), Action.PROJECT_EDIT, services.owner_of(entity))
    revision = preconditions.expected(if_match)
    try:
        apply(entity, revision)
    except services.Stale as error:
        raise preconditions.stale_revision(error.current) from None
    except Invalid as error:
        raise _invalid(error) from None
    return _draft(entity, response)


@router.get(
    "/notebook-entries/{ref}/draft",
    response=NotebookDraftOut,
    summary="Resume a notebook entry",
    openapi_extra={
        "responses": {
            200: {
                "headers": {
                    "ETag": {"description": "The entity revision.", "schema": {"type": "string"}}
                }
            }
        }
    },
)
@transaction.atomic
def get_notebook_draft(request: HttpRequest, ref: str, response: HttpResponse) -> dict[str, Any]:
    """Read the latest saved draft as a reader of the owning project. Use the entity API
    for the title, folder, project and pinned review procedure."""
    return _draft(_entry(request, ref, draft=True), response)


@router.put(
    "/notebook-entries/{ref}/draft",
    response=NotebookDraftOut,
    summary="Autosave a notebook draft",
    openapi_extra=preconditions.changes(),
)
@transaction.atomic
def save_notebook_draft(
    request: HttpRequest,
    ref: str,
    payload: NotebookAutosaveIn,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Append the edit with its actor and changed block IDs. The entity's numbered
    revision stays fixed until checkpoint. If the draft changed, 409 includes its current
    edit number. If the entity revision changed, this answers 412 with its current ETag."""
    body = [block.model_dump(mode="json", exclude_none=True) for block in payload.body]
    return _change(
        request,
        ref,
        response,
        if_match,
        lambda entity, revision: notebooks.autosave(
            caller(request),
            entity,
            body,
            revision=revision,
            edit=payload.edit,
            reason=payload.reason,
        ),
    )


@router.post(
    "/notebook-entries/{ref}/checkpoints",
    response=NotebookDraftOut,
    summary="Checkpoint a notebook draft",
    openapi_extra=preconditions.changes(),
)
@transaction.atomic
def checkpoint_notebook(
    request: HttpRequest,
    ref: str,
    payload: NotebookCheckpointIn,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Save pending edits as a numbered entity revision. The editor calls this at a manual
    checkpoint, after idle, or before submission or signature. Review the returned
    revision before signing. If the draft is already checkpointed, return it as it is."""
    return _change(
        request,
        ref,
        response,
        if_match,
        lambda entity, revision: notebooks.checkpoint(
            caller(request),
            entity,
            payload.kind,
            revision=revision,
            edit=payload.edit,
            reason=payload.reason,
        ),
    )


@router.get(
    "/notebook-entries/{ref}/edits",
    response=Page[NotebookEditOut],
    summary="List notebook block edits and checkpoints",
)
def list_notebook_edits(
    request: HttpRequest,
    ref: str,
    params: Query[PageParams],
) -> dict[str, Any]:
    """Newest first. Checkpoints include the resulting entity revision.
    Read a single edit to see its document snapshot."""
    entry = _entry(request, ref, draft=True)
    edits = NotebookEdit.objects.filter(entity=entry).defer("body")
    return page(edits, params, key="sequence", newest_first=True)


@router.get(
    "/notebook-entries/{ref}/edits/{sequence}",
    response=NotebookSavedEditOut,
    summary="Read the notebook document saved by an edit",
)
def get_notebook_edit(request: HttpRequest, ref: str, sequence: int) -> dict[str, Any]:
    edit = NotebookEdit.objects.get(entity=_entry(request, ref, draft=True), sequence=sequence)
    info = NotebookEditOut.from_orm(edit).model_dump()
    return {**info, "body": _blocks(edit.body)}


@router.get(
    "/notebook-entries/{ref}/children",
    response=Page[NotebookChildOut],
    summary="List child notebook entries",
)
def list_notebook_children(
    request: HttpRequest,
    ref: str,
    params: Query[PageParams],
) -> dict[str, Any]:
    """List the current children that the caller can open, including their review states.
    A parent's signature exposes its historical child revisions in its signed evidence."""
    user = caller(request)
    parent = _entry(request, ref)
    visible = access.visible(user).values("pk")
    result = page(notebooks.children([parent.pk]).filter(pk__in=visible), params)
    entries = result["items"]
    values = services.current_values_of(entries)
    pinned = pins.pins_of(entries)
    children = []
    for entry in entries:
        fields = values[entry.pk]
        state = fields["review"]
        pin = pinned[entry.pk]
        signed = False
        if pin is not None:
            procedure = pins.installed(pin.procedure)
            signed = state == procedure.flows[pin.flow].route[-1] and bool(
                procedure.states[state].signature
            )
        children.append(
            {
                "id": entry.pk,
                "hrid": entry.hrid,
                "title": fields["title"],
                "type": entry.type,
                "revision": entry.revision,
                "review": state,
                "signed": signed,
                "archived": entry.archived_at is not None,
            }
        )
    result["items"] = children
    return result


@router.post(
    "/notebook-entries/{ref}/revisions/{number}/start-from",
    response={201: CreatedOut},
    summary="Start a new notebook entry from a saved revision",
)
def start_notebook_from(
    request: HttpRequest,
    ref: str,
    number: int,
    payload: NotebookStartFromIn,
    response: HttpResponse,
) -> Any:  # noqa: ANN401 - _created's status response
    """Copy dated section headings and prose or checklist instructions explicitly marked
    as method. The new entry gets fresh block IDs and unchecked checklists. Its own review
    procedure is chosen at creation. Source provenance names the exact revision."""
    user = caller(request)
    source = _entry(request, ref)
    target = project(user, payload.project, Action.PROJECT_EDIT)
    try:
        with transaction.atomic():
            if payload.folder is not None:
                # Take the organization lock before creating the record and its project link.
                target = folders.lock_for_edit(user, target)
                folders.get(target, payload.folder)
            saved = notebooks.start_from(
                user,
                source,
                number,
                target,
                title=payload.title,
                section_date=payload.section_date,
                type_name=payload.type,
                part_of=payload.part_of,
            )
            if payload.folder is not None:
                folders.change_placements(user, target, [saved.entity.pk], None, payload.folder)
    except Invalid as error:
        raise _invalid(error) from None
    return _created(user, saved, response)
