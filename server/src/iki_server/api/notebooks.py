"""Notebook editing on top of the entity, revision, file and review APIs."""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from django.db import transaction
from django.db.models import Count, F, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce, Greatest
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema
from pydantic import ConfigDict, StrictBool, StringConstraints

from iki_plugin_iki__core.models import NotebookEntry, NotebookFolder
from iki_server.accounts.models import User
from iki_server.api import preconditions
from iki_server.api.common import caller, project, require
from iki_server.api.entities import CreatedOut, _created, _find, _invalid
from iki_server.api.pagination import PageParams, page, page_by
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.schemas import AgentOut, Page, UserOut, agent_out
from iki_server.entities import access, notebooks, protocols, services
from iki_server.entities.models import Entity, NotebookEdit, Revision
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
    source_block_id: UUID | None = Field(
        None, description="The published step ID, populated by Iki for a copied protocol step."
    )


class PromptBlock(_Block):
    kind: Literal["prompt"]
    prompt_label: str = Field(min_length=1, max_length=200)
    prompt_hint: str | None = Field(None, max_length=2000)
    prompt_answer: str | None = Field(None, max_length=10000)


NotebookBlock = Annotated[
    SectionBlock
    | ProseBlock
    | ChecklistBlock
    | ImageBlock
    | FileBlock
    | ProtocolStepBlock
    | PromptBlock,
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
    user: UserOut | None = Field(description="Who saved it.")
    via: str
    agent: AgentOut | None = Field(
        description="The agent that saved it, acting for user, if one did (ADR 0072)."
    )
    created_at: datetime
    changes: list[NotebookBlockChangeOut]

    @staticmethod
    def resolve_agent(edit: NotebookEdit) -> dict[str, Any] | None:
        return agent_out(edit.agent, edit.client)


class NotebookSavedEditOut(NotebookEditOut):
    body: list[NotebookBlock]

    @staticmethod
    def resolve_body(edit: NotebookEdit) -> list[dict[str, Any]]:
        return _blocks(edit.body)


class NotebookChildOut(Schema):
    id: UUID
    hrid: str
    title: str
    type: str
    revision: int
    review: str
    review_label: str | None = Field(
        description="The review state's label in the procedure the entry is pinned to."
    )
    signed: bool = Field(description="Whether the entry is in a signed final state.")
    archived: bool


class NotebookFolderOut(Schema):
    id: UUID
    hrid: str
    name: str
    parent: UUID | None = Field(description="Empty at the root of the project's notebook.")
    revision: int
    entries: int = Field(description="The active entries filed directly in it.")


class NotebookEntrySummaryOut(NotebookChildOut):
    folder: UUID | None
    part_of: UUID | None
    locked: bool
    created_by: UserOut | None = Field(description="Who started the entry.")
    created_at: datetime
    checkpointed_at: datetime = Field(description="When its current revision was saved.")
    edited_at: datetime = Field(description="When its document or record last changed.")
    edited_by: UserOut | None = Field(description="Who made the last save.")
    pending: bool = Field(description="Whether autosaves are waiting for a checkpoint.")


class NotebookEntryFilters(PageParams):
    folder: UUID | None = Field(
        None, description="Only entries filed directly in this folder. See root."
    )
    root: bool = Field(False, description="Only entries at the root, in no folder.")
    q: str = Field("", max_length=200, description="Entries whose HRID or title contains it.")
    archived: bool = Field(False, description="Archived entries instead of active ones.")


class NotebookStartFromIn(_Closed):
    project: UUID
    title: str = Field(min_length=1, max_length=200)
    section_date: date = Field(description="The date to put on the copied sections.")
    type: str = Field(
        notebooks.ENTRY, description="The new entry's type, including any notebook entry subtype."
    )
    folder: UUID | None = None
    part_of: str | None = None

    def start(self) -> notebooks.Start:
        return notebooks.Start(self.title, self.section_date, self.type, self.folder, self.part_of)


class NotebookOriginPin(Schema):
    record_id: UUID
    record_revision: int


class NotebookProtocolSelection(NotebookOriginPin):
    selection: Literal["current_effective"]


class NotebookStartOut(CreatedOut):
    template_start: NotebookOriginPin | None = Field(
        description="The exact edition of the entry template used to start this entry."
    )
    protocol_start: NotebookProtocolSelection | None = Field(
        description="The current effective protocol version selected at creation, when applicable."
    )


def _started(user: User, saved: services.Saved, response: HttpResponse) -> Any:  # noqa: ANN401
    values = services.current_values(saved.entity)
    protocol = values.get(protocols.SOURCE) or []
    template = values.get(notebooks.TEMPLATE_ORIGIN) or []
    created = _created(user, saved, response)
    created.value["protocol_start"] = protocol[0] if protocol else None
    created.value["template_start"] = template[0] if template else None
    return created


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
    edits = NotebookEdit.objects.filter(entity=entry).defer("body").select_related("user", "agent")
    return page(edits, params, key="sequence", newest_first=True)


@router.get(
    "/notebook-entries/{ref}/edits/{sequence}",
    response=NotebookSavedEditOut,
    summary="Read the notebook document saved by an edit",
)
def get_notebook_edit(request: HttpRequest, ref: str, sequence: int) -> NotebookEdit:
    return NotebookEdit.objects.select_related("user", "agent").get(
        entity=_entry(request, ref, draft=True), sequence=sequence
    )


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
    reviews = _reviews(entries, values)
    children = []
    for entry in entries:
        fields = values[entry.pk]
        children.append(
            {
                "id": entry.pk,
                "hrid": entry.hrid,
                "title": fields["title"],
                "type": entry.type,
                "revision": entry.revision,
                **reviews[entry.pk],
                "archived": entry.archived_at is not None,
            }
        )
    result["items"] = children
    return result


def _reviews(entries: list[Any], values: dict[Any, dict[str, Any]]) -> dict[Any, dict[str, Any]]:
    """Each entry's review state, its label, and whether it's a signed final state."""
    pinned = pins.pins_of(entries)
    out = {}
    for entry in entries:
        state = values[entry.pk]["review"]
        pin = pinned[entry.pk]
        label = None
        signed = False
        if pin is not None:
            procedure = pins.installed(pin.procedure)
            found = procedure.states.get(state)
            label = found.label if found is not None else None
            signed = state == procedure.flows[pin.flow].route[-1] and bool(
                found is not None and found.signature
            )
        out[entry.pk] = {"review": state, "review_label": label, "signed": signed}
    return out


def _notebook_project(request: HttpRequest, project_id: UUID) -> Any:  # noqa: ANN401 - Project
    return project(caller(request), project_id, Action.PROJECT_READ)


@router.get(
    "/projects/{project_id}/notebook/folders",
    response=Page[NotebookFolderOut],
    summary="List a project's notebook folders",
)
def list_notebook_folders(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Active folders, oldest first, each with its parent and the number of active entries
    filed directly in it. Create, rename and move folders through the entity API."""
    target = _notebook_project(request, project_id)
    filed = NotebookEntry.objects.filter(
        folder=OuterRef("pk"), archived_at__isnull=True, purged_at__isnull=True
    )
    folders = NotebookFolder.objects.filter(
        owner_project=target, archived_at__isnull=True, purged_at__isnull=True
    ).annotate(
        entries=Coalesce(
            Subquery(filed.order_by().values("folder").annotate(n=Count("pk")).values("n")[:1]),
            0,
        )
    )
    result = page(folders, params)
    result["items"] = [
        {
            "id": f.pk,
            "hrid": f.hrid,
            "name": f.name,
            "parent": f.parent_id,
            "revision": f.revision,
            "entries": f.entries,
        }
        for f in result["items"]
    ]
    return result


def _entries_in(target: Any, filters: NotebookEntryFilters) -> QuerySet[NotebookEntry]:  # noqa: ANN401 - Project
    entries = NotebookEntry.objects.filter(
        owner_project=target,
        purged_at__isnull=True,
        archived_at__isnull=not filters.archived,
    )
    if filters.root:
        entries = entries.filter(folder__isnull=True)
    elif filters.folder is not None:
        entries = entries.filter(folder_id=filters.folder)
    if q := filters.q.strip():
        entries = entries.filter(Q(hrid__icontains=q) | Q(title__icontains=q))
    latest = NotebookEdit.objects.filter(entity=OuterRef("pk")).order_by("-sequence")
    revised = Revision.objects.filter(entity_id=OuterRef("pk")).order_by("-number")
    return entries.annotate(
        saved_at=Subquery(latest.values("created_at")[:1]),
        saver=Subquery(latest.values("user")[:1]),
        last_revision=Subquery(latest.values("revision")[:1]),
        has_edits=Subquery(latest.values("sequence")[:1]),
        reviser=Subquery(revised.values("user")[:1]),
        # An autosave, a checkpoint, or a change to the record itself (renamed, signed).
        edited_at=Greatest(F("saved_at"), F("updated_at")),
    )


@router.get(
    "/projects/{project_id}/notebook/entries",
    response=Page[NotebookEntrySummaryOut],
    summary="List a project's notebook entries",
)
def list_notebook_entries(
    request: HttpRequest, project_id: UUID, filters: Query[NotebookEntryFilters]
) -> dict[str, Any]:
    """The project's notebook entries, including experiments, most recently edited first.
    An autosave counts as an edit, so a draft being written comes first. Each says who
    started it and made the last save, and whether autosaves wait for a checkpoint."""
    from iki_server.accounts.models import User

    target = _notebook_project(request, project_id)
    result = page_by(
        _entries_in(target, filters).select_related("created_by"),
        filters,
        by=("-edited_at", "-pk"),
    )
    entries = result["items"]
    # The title and review state are the entry table's own columns: the body isn't read.
    reviews = _reviews(entries, {e.pk: {"review": e.review} for e in entries})

    def editor(entry: Any) -> Any:  # noqa: ANN401 - a user's ID
        saved = entry.saved_at is not None and entry.saved_at >= entry.updated_at
        return entry.saver if saved else entry.reviser

    editors = User.objects.in_bulk({editor(e) for e in entries} - {None})
    items = []
    for entry in entries:
        pending = entry.has_edits is not None and entry.last_revision is None
        items.append(
            {
                "id": entry.pk,
                "hrid": entry.hrid,
                "title": entry.title,
                "type": entry.type,
                "revision": entry.revision,
                **reviews[entry.pk],
                "archived": entry.archived_at is not None,
                "folder": entry.folder_id,
                "part_of": entry.part_of_id,
                "locked": entry.locked,
                "created_by": entry.created_by,
                "created_at": entry.created_at,
                "checkpointed_at": entry.updated_at,
                "edited_at": entry.edited_at,
                "edited_by": editors.get(editor(entry)),
                "pending": pending,
            }
        )
    result["items"] = items
    return result


class NotebookCopyProtocol(Schema):
    source_version: UUID
    effective_version: UUID
    version: str
    changed: bool = Field(description="The effective version differs from the source entry's pin.")


class NotebookCopyPreview(Schema):
    source: UUID
    source_revision: int
    body: list[NotebookBlock] = Field(
        description="Reusable blocks. Starting a run supplies the effective method separately."
    )
    protocol: NotebookCopyProtocol | None
    included: list[str] = Field(description="Categories of content carried into this new entry.")
    omitted: list[str] = Field(description="Categories of content excluded by the copy policy.")


@router.get(
    "/notebook-entries/{ref}/revisions/{number}/copy-preview",
    response=NotebookCopyPreview,
    summary="Preview reusable content from a notebook entry",
)
def preview_notebook_copy(
    request: HttpRequest, ref: str, number: int, project_id: UUID, section_date: date
) -> dict[str, Any]:
    """Preview the columns, prompts and method layout that carry over, and the effective
    protocol that would start. Creation checks the effective version again."""
    user = caller(request)
    source = _entry(request, ref)
    target = project(user, project_id, Action.PROJECT_EDIT)
    copy = notebooks.preview_copy(user, source, number, target, section_date)
    protocol = None
    if copy.version is not None:
        values = services.current_values(copy.version)
        protocol = {
            "source_version": copy.original_version,
            "effective_version": copy.version.pk,
            "version": values["version"],
            "changed": copy.version.pk != copy.original_version,
        }
    return {
        "source": source.pk,
        "source_revision": number,
        "body": _blocks(copy.body),
        "protocol": protocol,
        "included": sorted({row["kind"] for row in copy.body})
        + (["current_effective_protocol"] if protocol else []),
        "omitted": [
            "step_outcomes",
            "deviations",
            "results",
            "table_rows",
            "linked_samples",
            "requests",
            "material_movements",
            "signatures",
            "observations",
            "attachments",
            "prompt_answers",
            "review_history",
            "method_development_reason",
        ],
    }


@router.post(
    "/notebook-entries/{ref}/revisions/{number}/start-from",
    response={201: NotebookStartOut},
    summary="Copy reusable content from a notebook entry",
)
def start_notebook_from(
    request: HttpRequest,
    ref: str,
    number: int,
    payload: NotebookStartFromIn,
    response: HttpResponse,
) -> Any:  # noqa: ANN401 - _created's status response
    """Copy reusable layout and instructions with fresh IDs and empty tables and prompts.
    A protocol run starts from the current effective version. Provenance records the
    source entry revision and which protocol version this copy selected."""
    user = caller(request)
    source = _entry(request, ref)
    target = project(user, payload.project, Action.PROJECT_EDIT)
    try:
        saved = notebooks.start_from(user, source, number, target, payload.start())
    except Invalid as error:
        raise _invalid(error) from None
    return _started(user, saved, response)
