"""Notebook editing on top of the entity, revision, file and review APIs."""

from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from django.db import transaction
from django.db.models import F, OuterRef, Q, QuerySet, Subquery
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema
from pydantic import (
    BaseModel,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    StringConstraints,
    TypeAdapter,
)

from iki_plugin_iki__core.models import NotebookEntry, NotebookEntry_body
from iki_server.accounts.models import User
from iki_server.api import notebook_document, preconditions
from iki_server.api.common import caller, project, require
from iki_server.api.entities import (
    ChangeReasons,
    CreatedOut,
    NamedOut,
    _created,
    _invalid,
    _searching,
)
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import (
    PageParams,
    cursor_values,
    named_first,
    page,
    page_by,
    page_sorted,
)
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.schemas import (
    AgentOut,
    NotebookAmendmentChain,
    NotebookSearchMatchOut,
    Page,
    UserOut,
    agent_out,
)
from iki_server.api.spreadsheets import FieldTargetOut, field_targets
from iki_server.entities import (
    access,
    folders,
    notebook_amendments,
    notebook_capture,
    notebook_corrections,
    notebook_files,
    notebook_references,
    notebook_search,
    notebook_used_by,
    notebook_working,
    notebooks,
    protocols,
    resolve,
    services,
)
from iki_server.entities import search as entity_search
from iki_server.entities.models import (
    Entity,
    NotebookEdit,
    NotebookLastEdit,
    NotebookRunSnapshot,
    Revision,
)
from iki_server.entities.page_order import RecordOrder
from iki_server.entities.values import (
    Invalid,
    RowProblems,
    ids_in,
    problems_of,
    shape,
    subtypes,
    to_json,
)
from iki_server.entities.working_math import WorkingProblemKind
from iki_server.org.models import Project
from iki_server.org.permissions import Action
from iki_server.reviews import pins
from iki_server.runs.services import visible_runs
from iki_server.spreadsheets import mapping
from iki_spec import units
from iki_spec.working_limits import LIMITS, NAME_PATTERN

router = Router(tags=["notebooks"])

CheckpointKind = Literal["checkpoint", "idle", "submit", "sign"]
Mark = Literal["bold", "italic", "underline", "code", "subscript", "superscript"]
Caption = Annotated[str, StringConstraints(min_length=1, max_length=2000)]


def supplied(given: BaseModel) -> dict[str, Any]:
    """A block or a request holding blocks in API form, with an optional field
    left out when it's null, and a required one kept, as a named value still being typed
    keeps its null ``value``."""
    dumped: dict[str, Any] = given.model_dump(mode="json", exclude_none=True)
    _keep_required_nulls(given, dumped)
    return dumped


def stored(block: BaseModel) -> dict[str, Any]:
    return notebook_document.block(supplied(block), public=False)


def _keep_required_nulls(given: object, dumped: object) -> None:
    if isinstance(given, BaseModel) and isinstance(dumped, dict):
        for name, field in type(given).model_fields.items():
            value = getattr(given, name)
            if value is None:
                if field.is_required():
                    dumped[name] = None
            elif name in dumped:
                _keep_required_nulls(value, dumped[name])
    elif isinstance(given, list) and isinstance(dumped, list):
        for each, out in zip(given, dumped, strict=True):
            _keep_required_nulls(each, out)
    elif isinstance(given, dict) and isinstance(dumped, dict):
        for each, out in zip(given.values(), dumped.values(), strict=True):
            _keep_required_nulls(each, out)


class ProseSpan(RequestBody):
    text: str = Field(
        min_length=1, max_length=10000, description="Literal text, including line breaks."
    )
    marks: list[Mark] | None = Field(None, max_length=6)
    mention: resolve.RecordRef | None = Field(
        None,
        description="A record, worker run or file this span mentions. Its text is @, with no "
        "marks: readers are shown the target as each can open it. Absent from a span of text.",
        # Only a mention has one: a document reads back as it was saved.
        exclude_if=lambda value: value is None,
    )


class ChecklistItem(RequestBody):
    text: str = Field(min_length=1, max_length=1000)
    checked: StrictBool


class _Block(RequestBody):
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


class NotebookEntityPin(RequestBody):
    entity_id: resolve.RecordRef
    entity_revision: int = Field(ge=1, le=2147483647, description="Set by Iki.")
    entry_revision: int | None = Field(None, ge=1, le=2147483647, description="Set by Iki.")


class FileBlock(_Block):
    kind: Literal["file"]
    file: UUID = Field(description="An existing project file, including an in-place registration.")
    caption: Caption
    file_entities: list[NotebookEntityPin] | None = Field(
        None, max_length=notebook_files.MAX_PINS, description="Import results pinned by Iki."
    )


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


CellText = Annotated[str, StringConstraints(max_length=10000)]
CellScalar = CellText | StrictInt | StrictFloat | StrictBool | None
CellValue = CellScalar | Annotated[list[CellScalar], Field(max_length=100)]


class NotebookResultColumn(RequestBody):
    field: str = Field(min_length=1, max_length=112, description="The target type's field name.")
    unit: str | None = Field(
        None,
        max_length=80,
        description="Input UCUM unit of a quantity column. Defaults to the type's unit.",
    )


class NotebookResultRow(RequestBody):
    id: UUID = Field(
        description="Client-generated stable row ID. Keep it when editing or retrying."
    )
    cells: list[CellValue] = Field(
        max_length=50,
        description="One value per ordered column, with null for a blank. Quantities accept "
        "a number in the column unit or text with an explicit unit. List fields accept arrays.",
    )


class NotebookResultTable(RequestBody):
    type: str = Field(min_length=1, max_length=112, description="The qualified record type name.")
    step_id: UUID | None = Field(
        None,
        description="The stable block ID of an earlier step in this entry's body, if linked.",
    )
    columns: list[NotebookResultColumn] = Field(min_length=1, max_length=50)
    rows: list[NotebookResultRow] = Field(max_length=100)
    decimal: Literal["point", "comma"] | None = Field(
        None,
        description="The decimal mark typed numbers use: point (1,234.5) or comma (1.234,5). "
        "Null until someone says: until then a number that reads both ways, such as 1,234, is "
        "an ambiguous problem. Fixed once a row is submitted.",
    )


class ResultTableBlock(_Block):
    kind: Literal["table"]
    table: NotebookResultTable


WorkingName = Annotated[str, StringConstraints(pattern=NAME_PATTERN)]
WorkingNumber = StrictInt | StrictFloat
WorkingText = Annotated[StrictStr, StringConstraints(min_length=1, max_length=200)]


class WorkingValue(RequestBody):
    value: WorkingNumber | None
    unit: str | None = Field(None, max_length=80)


class WorkingValuesBlock(_Block):
    kind: Literal["working_values"]
    working_values: dict[WorkingName, WorkingValue] = Field(max_length=LIMITS["values"])


class WorkingColumn(RequestBody):
    name: WorkingName
    label: str = Field(min_length=1, max_length=200)
    type: Literal["number", "text"] | None = Field(
        None,
        description="text for labels such as a fraction or tube name, which formulas can't "
        "use; number (or null) for numbers. Either can hold records chosen by ID, unless "
        "the column has a unit, a formula or a planned column.",
    )
    unit: str | None = Field(None, max_length=80)
    formula: str | None = Field(
        None,
        min_length=1,
        max_length=LIMITS["formula"],
        description="Arithmetic over row names, entry values or record fields. "
        "Functions are sum, mean, sd (sample standard deviation) and round (half to even).",
    )
    planned: WorkingName | None = Field(
        None, description="Name of the planned column to compare with this actual column."
    )


class WorkingEntity(RequestBody):
    entity_id: resolve.RecordRef


class WorkingRow(RequestBody):
    id: UUID = Field(description="Client-generated stable row ID.")
    cells: dict[WorkingName, WorkingNumber | WorkingEntity | WorkingText | None] = Field(
        max_length=LIMITS["columns"],
        description="Each column's cell by its name: a number, a record, or text in a text column.",
    )
    pins: dict[WorkingName, NotebookEntityPin] | None = Field(None, max_length=LIMITS["columns"])
    differences: dict[WorkingName, WorkingNumber] | None = Field(
        None,
        max_length=LIMITS["columns"],
        description="Actual minus planned in the actual column's unit.",
    )


class WorkingTable(RequestBody):
    columns: list[WorkingColumn] = Field(min_length=1, max_length=LIMITS["columns"])
    rows: list[WorkingRow] = Field(max_length=LIMITS["rows"])


class WorkingTableBlock(_Block):
    kind: Literal["working_table"]
    working_table: WorkingTable


WorkingBlock = Annotated[WorkingTableBlock | WorkingValuesBlock, Field(discriminator="kind")]


class NotebookWorkingPreview(RequestBody):
    blocks: list[WorkingBlock] = Field(max_length=200)


class NotebookWorkingProblem(Schema):
    pointer: str = Field(
        description="A JSON pointer into the request: a block, a table's columns, a row's "
        "cell such as #/blocks/1/working_table/rows/{row_id}/total, or a named value."
    )
    detail: str
    kind: WorkingProblemKind = Field(
        description="Whether the author needs to fill an input, the referenced record lacks "
        "a value, the formula needs correcting, or the calculation failed."
    )


class NotebookWorkingPreviewOut(Schema):
    blocks: list[WorkingBlock]
    problems: list[NotebookWorkingProblem] = Field(
        description="What couldn't be calculated, and why. Every other row is calculated."
    )


class MentionBlock(_Block):
    kind: Literal["mention"]
    entity_id: resolve.RecordRef


class EntityBlock(_Block):
    kind: Literal["entity"]
    entity_id: resolve.RecordRef
    entity_revision: int | None = Field(None, ge=1, le=2147483647, description="Set by Iki.")
    entry_revision: int | None = Field(None, ge=1, le=2147483647, description="Set by Iki.")
    run_snapshot: str | None = Field(None, pattern="^[0-9a-f]{64}$", description="Set by Iki.")


MethodBlock = (
    SectionBlock
    | ProseBlock
    | ChecklistBlock
    | ImageBlock
    | FileBlock
    | ProtocolStepBlock
    | PromptBlock
)
ProtocolBlock = Annotated[MethodBlock, Field(discriminator="kind")]
NotebookBlock = Annotated[
    MethodBlock
    | ResultTableBlock
    | MentionBlock
    | EntityBlock
    | WorkingTableBlock
    | WorkingValuesBlock,
    Field(discriminator="kind"),
]


class NotebookReferenceFile(Schema):
    id: UUID
    artifact: bool = False
    name: str
    media_type: str
    size: int


class NotebookReferenceValue(Schema):
    field: str
    label: str
    value: str | int | float | bool
    unit: str | None


class NotebookReferenceTarget(Schema):
    id: UUID
    title: str
    type: str
    hrid: str | None = None
    revision: int | None = None
    entry_revision: int | None = None
    run_snapshot: str | None = None
    pinned: bool = False
    newer_version_available: bool = False
    values: list[NotebookReferenceValue] = Field(default_factory=list)
    files: list[NotebookReferenceFile] = Field(default_factory=list)


class NotebookReferenceOut(Schema):
    block_id: UUID = Field(
        description="The block that holds it: a text block for a mention in text, or a "
        "working table for a record in its cells."
    )
    kind: Literal["mention", "entity"]
    entity_id: UUID = Field(description="The record, worker run or file it names.")
    target: NotebookReferenceTarget | None = Field(
        description="Null if the target cannot be opened by this caller."
    )


class NotebookMentionOut(Schema):
    id: UUID
    hrid: str
    title: str
    revision: int


class NotebookUsedEntityOut(Schema):
    id: UUID
    hrid: str
    title: str


class NotebookUsedByOut(NotebookMentionOut):
    used: list[NotebookUsedEntityOut] = Field(
        description="What it used of the records the entry made, in the order they were made: "
        "at most 5."
    )
    used_count: int = Field(description="How many of the records the entry made it used.")


class NotebookLiftOut(Schema):
    revision: int = Field(description="The revision whose state change lifted the lock.")
    user: UserOut | None = Field(description="Who changed its state.")
    at: datetime | None = Field(description="When.")
    reason: str = Field(description="The reason they gave.")
    state_from: NamedOut | None = Field(description="The locking state it left.")
    state_to: NamedOut = Field(description="The state it was set to.")


class NotebookCorrectionOut(Schema):
    lifted: NotebookLiftOut | None = Field(description="The state change that lifted its lock.")
    reason: str = Field(
        description="The reason you gave for your own saves since then, or empty if you haven't "
        "given one. Send a reason with each autosave and checkpoint: this one, or another."
    )


class _NotebookDraftState(Schema):
    can: ChangeReasons = Field(
        default_factory=lambda: ChangeReasons.model_validate({}),
        description="The reasons this entry requires when saving or archiving it.",
    )
    id: UUID
    revision: int = Field(
        description="The current entity revision. Its ETag is the write precondition."
    )
    edit: int = Field(description="The draft version. Send it as edit on autosave and checkpoint.")
    pending: bool = Field(description="Whether autosaves are waiting for a checkpoint.")
    pending_reason: str = Field(
        default_factory=str,
        description="Your latest reason on a pending autosave, or empty. Each agent has its own.",
    )
    needs_signing_checkpoint: bool = Field(
        description="Whether signing or locking the entry waits for a checkpoint of kind sign "
        "or submit, even with nothing pending: it pins the record blocks, working tables and "
        "files the signature covers. True while autosaves are pending."
    )
    correction: NotebookCorrectionOut | None = Field(
        description="Set when the entry has been locked and its lock was lifted, as when "
        "review returns it: each autosave and checkpoint then needs a reason (ADR 0120)."
    )


class NotebookDraftOut(_NotebookDraftState):
    body: list[NotebookBlock]


class NotebookSavedBlock(Schema):
    index: int = Field(ge=0, description="The zero-based position in the saved draft.")
    block: NotebookBlock


class NotebookAutosaveOut(_NotebookDraftState):
    block_count: int = Field(ge=0, description="Number of blocks in the saved draft.")
    changes: list[NotebookSavedBlock] = Field(
        description="Blocks whose saved content differs from the request, in document order."
    )


_NOTEBOOK_BLOCK: TypeAdapter[NotebookBlock] = TypeAdapter(NotebookBlock)


class NotebookAutosaveIn(RequestBody):
    edit: int = Field(ge=0, description="The draft version you read.")
    body: list[NotebookBlock] = Field(
        max_length=200,
        description="The entire document, in order. Preserve the block IDs you received.",
    )
    reason: str = Field(
        "",
        max_length=2000,
        description="Send a reason on each edit after an unlock or with a pending signature. "
        "For regulated edits, a 422 notebook_reason_required means the document "
        "changes protected content. Supply the reason and retry with the same edit number.",
    )


class NotebookCheckpointIn(RequestBody):
    edit: int = Field(ge=0, description="The draft version you read.")
    kind: CheckpointKind = Field(
        "checkpoint",
        description="Why the editor saved a revision. Use submit or sign before reviewing "
        "and starting the corresponding signature.",
    )
    reason: str = Field(
        "",
        max_length=2000,
        description="Required after an unlock or to lapse a pending signature. A regulated "
        "checkpoint keeps the reasons on its autosaves when this is empty.",
    )


class NotebookResultColumnsOut(Schema):
    type: str
    fields: list[FieldTargetOut]


class NotebookCaptureCheckIn(RequestBody):
    block_id: UUID | None = Field(
        None,
        description="Existing table block ID. Omit to check a new table before autosave.",
    )
    table: NotebookResultTable


class NotebookCaptureSubmitIn(RequestBody):
    edit: int = Field(ge=1, description="The saved draft edit containing the table to submit.")
    reason: str = Field("", max_length=2000, pattern=r"^[^\x00]*$")


class NotebookCaptureProblem(Schema):
    column: int | None = Field(description="Zero-based column position, or null for a row issue.")
    field: str | None = Field(description="The corresponding field of the type, when known.")
    detail: str
    kind: Literal["ambiguous"] | None = None


class NotebookCapturedEntity(Schema):
    id: UUID
    hrid: str
    revision: int = Field(description="The result revision originally created by this row.")
    entry_revision: int | None = Field(description="The corresponding registry entry revision.")
    source_edit: int = Field(description="The exact notebook edit from which the row was captured.")


class NotebookCaptureRowOut(Schema):
    id: UUID
    status: Literal["pending", "ready", "invalid", "submitted"]
    entity: NotebookCapturedEntity | None = Field(
        description="The submitted result and its pin, if readable.",
    )
    problems: list[NotebookCaptureProblem]


class NotebookCaptureOut(Schema):
    submission_id: UUID | None
    complete: bool
    edit: int
    rows: list[NotebookCaptureRowOut]


class NotebookCaptureSource(Schema):
    entry_id: UUID
    entry_hrid: str
    block_id: UUID
    row_id: UUID
    submission_id: UUID
    source_edit: int = Field(description="Read this edit to see the exact source cells.")
    revision: int
    entry_revision: int | None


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
    reason: str = Field(
        description="Why, for a save after the entry's lock was lifted. A checkpoint's is its "
        "revision's."
    )

    @staticmethod
    def resolve_agent(edit: NotebookEdit) -> dict[str, Any] | None:
        return agent_out(edit.agent)


class NotebookSavedEditOut(NotebookEditOut):
    body: list[NotebookBlock]

    @staticmethod
    def resolve_body(edit: NotebookEdit) -> list[dict[str, Any]]:
        return _blocks(edit.body)


class NotebookChildOut(Schema):
    id: UUID
    entry_kind: notebooks.EntryKind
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


class NotebookEntrySummaryOut(NotebookChildOut):
    amendment_chain: NotebookAmendmentChain | None = None
    part_of: UUID | None
    locked: bool
    created_by: UserOut | None = Field(description="Who started the entry.")
    created_at: datetime
    checkpointed_at: datetime = Field(description="When its current revision was saved.")
    edited_at: datetime = Field(description="When its document or record last changed.")
    edited_by: UserOut | None = Field(description="Who made the last save.")
    pending: bool = Field(description="Whether autosaves are waiting for a checkpoint.")
    notebook_matches: list[NotebookSearchMatchOut] = Field(
        default_factory=list, description="Matching blocks in the readable numbered document."
    )


class NotebookEntryFilters(PageParams):
    entry_kind: notebooks.EntryKind | None = Field(None, description="Filter by entry kind.")
    q: str = Field(
        "", max_length=200, description="Text in the entry’s HRID, title or numbered document."
    )
    archived: bool = Field(False, description="Archived entries instead of active ones.")


class NotebookStartFromIn(RequestBody):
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
    entry_kind: notebooks.EntryKind | None = Field(
        None, description="Defaults to the source entry or template's kind, when there is one."
    )

    def start(self) -> notebooks.Start:
        return notebooks.Start(
            self.title, self.section_date, self.type, self.part_of, self.entry_kind
        )


class NotebookOriginPin(Schema):
    entity_id: UUID
    entity_revision: int


class NotebookProtocolSelection(NotebookOriginPin):
    selection: Literal["current_effective"]


class NotebookStartOut(CreatedOut):
    template_start: NotebookOriginPin | None = Field(
        description="The exact edition of the entry template used to start this entry."
    )
    protocol_start: NotebookProtocolSelection | None = Field(
        description="The current effective protocol version selected at creation, when applicable."
    )


@transaction.atomic
def _start_in_folder(
    user: User,
    target: Project,
    folder: UUID | None,
    create: Callable[[Project], services.Saved],
) -> services.Saved:
    if folder is not None:
        # Filing takes the organization lock before locking records or creating links.
        target = folders.lock_for_edit(user, target)
        folders.get(target, folder)
    saved = create(target)
    if folder is not None:
        folders.change_placements(user, target, [saved.entity.pk], None, folder)
    return saved


def _started(user: User, saved: services.Saved, response: HttpResponse) -> Any:  # noqa: ANN401
    values = services.current_values(saved.entity)
    protocol = values.get(protocols.SOURCE) or []
    template = values.get(notebooks.TEMPLATE_ORIGIN) or []
    created = _created(user, saved, response)
    created.value["protocol_start"] = (
        notebook_document.public_pin(protocol[0]) if protocol else None
    )
    created.value["template_start"] = (
        notebook_document.public_pin(template[0]) if template else None
    )
    return created


def _entry(request: HttpRequest, ref: str, *, draft: bool = False) -> Entity:
    user = caller(request)
    entity = resolve.find(user, ref)
    if not notebooks.is_entry(entity.type):
        raise Problem(404, "No such notebook entry.")
    owner = entity.owner_project_id
    if draft and (owner is None or not access.readable_projects(user).filter(pk=owner).exists()):
        raise Problem(404, "No such notebook draft.")
    return entity


class NotebookAmendmentIn(RequestBody):
    title: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)
    body: list[NotebookBlock] = Field(default_factory=list, max_length=200)
    values: dict[str, Any] = Field(default_factory=dict, description="Additional subtype fields.")


@router.get(
    "/notebook-entries/{ref}/amendments",
    response=NotebookAmendmentChain,
    summary="Read a notebook entry's amendment links and current released conclusion",
)
def get_notebook_amendments(
    request: HttpRequest, ref: str, response: HttpResponse
) -> notebook_amendments.Chain:
    response["Cache-Control"] = "private, no-store"
    return notebook_amendments.chain(caller(request), _entry(request, ref))


@router.post(
    "/notebook-entries/{ref}/amendments",
    response={201: CreatedOut},
    summary="Start a reasoned addendum to a signed notebook entry",
    openapi_extra=preconditions.changes(status=201),
)
def start_notebook_amendment(
    request: HttpRequest,
    ref: str,
    payload: NotebookAmendmentIn,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> Any:  # noqa: ANN401 - _created's status response
    user = caller(request)
    source = _entry(request, ref)
    body = [stored(block) for block in payload.body]
    try:
        saved = notebook_amendments.start(
            user,
            source,
            preconditions.expected(if_match),
            payload.reason,
            {**payload.values, "title": payload.title, notebooks.BODY: body},
        )
    except services.Stale as error:
        raise preconditions.stale_revision(error.current) from None
    except Invalid as error:
        raise _invalid(error) from None
    return _created(user, saved, response)


def _blocks(body: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        notebook_document.block({k: v for k, v in block.items() if v is not None}, public=True)
        for block in body
    ]


def _lift(entity: Entity, revision: Revision) -> dict[str, Any]:
    state = services.state_change(entity, revision)

    return {
        "revision": revision.number,
        "user": revision.user,
        "at": revision.created_at,
        "reason": revision.reason,
        "state_from": state["from"],
        "state_to": state["to"],
    }


def _draft(request: HttpRequest, entity: Entity, response: HttpResponse) -> dict[str, Any]:
    from iki_server.entities import corrections

    # Resolve the revision and its editable document under the same row lock.
    locked = Entity.objects.select_for_update(no_key=True).get(pk=entity.pk)
    edit, body, pending = notebooks.draft(locked)
    user = caller(request)
    correction = notebooks.correction(locked, user)
    flags = corrections.rules([locked])[locked.pk].flags()
    # Regulated corrections depend on the proposed edit. Ask on the server's refusal.
    flags.pop("correction_reason_required")
    response["ETag"] = f'"{locked.revision}"'
    response["Cache-Control"] = "private, no-store"
    return {
        "id": locked.pk,
        "revision": locked.revision,
        "edit": edit,
        "can": flags,
        "pending_reason": notebook_corrections.pending_reason(locked, user.pk) if pending else "",
        "body": _blocks(body),
        "pending": pending,
        "needs_signing_checkpoint": pending
        or locked.pk in notebook_references.awaiting_signing_checkpoint([(locked, body)]),
        "correction": correction
        and {
            **correction,
            "lifted": correction["lifted"] and _lift(locked, correction["lifted"]),
        },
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
    return _draft(request, entity, response)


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
    for the title, project and pinned review procedure. Project folders file the entry."""
    return _draft(request, _entry(request, ref, draft=True), response)


@router.put(
    "/notebook-entries/{ref}/draft",
    response=NotebookDraftOut | NotebookAutosaveOut,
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
    changes_only: bool = False,
) -> dict[str, Any]:
    """Append the edit with its actor and changed block IDs. The entity's numbered
    revision stays fixed until checkpoint. If the draft changed, 409 includes its current
    edit number. If the entity revision changed, this answers 412 with its current ETag.

    With changes_only, take the first block_count blocks of the request and use changes
    to replace or append blocks by index. This gives the saved body without echoing it.
    """
    body = [stored(block) for block in payload.body]
    saved = _change(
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
    if not changes_only:
        return saved
    saved_body = saved.pop("body")
    return {
        **saved,
        "block_count": len(saved_body),
        "changes": [
            {"index": index, "block": block}
            for index, block in enumerate(saved_body)
            if index >= len(payload.body)
            or payload.body[index] != _NOTEBOOK_BLOCK.validate_python(block)
        ],
    }


class NotebookFileAttach(RequestBody):
    edit: int = Field(ge=0, description="The saved draft edit. Use zero for a new entry.")
    file: UUID
    block_id: UUID | None = Field(
        None, description="Replace the file in this block and keep its caption."
    )
    caption: Caption | None = Field(None, description="Required when adding a block.")
    reason: str = Field("", max_length=2000)


class NotebookFileAction(Schema):
    name: str
    label: str
    params: list[str]


class NotebookImportedEntity(NotebookEntityPin):
    hrid: str
    type: str


class NotebookVersionFile(Schema):
    id: UUID
    name: str
    media_type: str
    size: int = Field(description="Bytes.")
    sha256: str


class NotebookFileVersion(Schema):
    file_id: UUID
    file: NotebookVersionFile | None = Field(
        description="Null if the caller can no longer read the file."
    )
    edit: int = Field(description="The draft edit that first saved it in the block.")
    saved_at: datetime
    revision: int | None = Field(
        description="The first numbered revision that kept it, or null if none did yet."
    )


class NotebookFileSource(Schema):
    entry_id: UUID
    entry_hrid: str
    block_id: UUID
    file_id: UUID
    revision: int | None
    edit: int


#: What each kind of ``units.COMMON_UNITS`` measures, by its first unit.
WORKING_UNIT_KINDS = {
    "kg": "Mass",
    "g/mol": "Molar mass",
    "mol": "Amount of substance",
    "L": "Volume",
    "m": "Length",
    "mol/L": "Molar concentration",
    "g/L": "Mass concentration",
    "d": "Time",
    "Hz": "Frequency",
    "Cel": "Temperature",
    "bar": "Pressure",
    "kJ/mol": "Molar energy",
    "kJ": "Energy",
    "m2": "Area",
    "L/(mol.cm)": "Molar extinction coefficient",
    "mL/(mg.cm)": "Mass extinction coefficient",
    "[g]": "Relative centrifugal force",
    "mL/min": "Flow rate",
    "%": "Proportion",
}


class WorkingUnitOut(Schema):
    code: str = Field(description="UCUM, as a working table saves it.")
    symbol: str = Field(description="As people write it.")
    factor: str = Field(
        description="Its size in UCUM's base units, exactly: a whole number or a fraction, "
        "such as 1/1000000000 for uL. An amount converts from one unit of a kind to another "
        "times the first's factor, divided by the second's."
    )


class WorkingUnitKindOut(Schema):
    label: str = Field(description="What its units measure, such as Volume.")
    units: list[WorkingUnitOut] = Field(
        description="Units that convert to each other, most used first."
    )


class WorkingUnitsOut(Schema):
    kinds: list[WorkingUnitKindOut] = Field(description="Each kind of amount, and its units.")


@router.get(
    "/notebook-working-units",
    response=WorkingUnitsOut,
    summary="List the units a working table offers",
)
def list_working_units(request: HttpRequest, response: HttpResponse) -> dict[str, Any]:
    """The units labs type amounts in, by what they measure. A working table calculates
    with linear units only, so a temperature is offered in kelvin. Units of one kind
    convert to each other; a planned column and its actual column take units of one kind."""
    caller(request)
    response["Cache-Control"] = "private, max-age=86400"
    return {
        "kinds": [
            {
                "label": WORKING_UNIT_KINDS[kind[0]],
                "units": [
                    {"code": code, "symbol": units.symbol(code), "factor": str(unit.factor)}
                    for code in kind
                    if not (unit := units.parse(code)).is_special
                ],
            }
            for kind in units.COMMON_UNITS
        ]
    }


@router.post(
    "/notebook-entries/{ref}/working-tables/preview",
    response=NotebookWorkingPreviewOut,
    summary="Calculate working table values without saving",
)
def preview_notebook_working_tables(
    request: HttpRequest, ref: str, payload: NotebookWorkingPreview
) -> dict[str, Any]:
    """Send working tables and named values together. Every row that can be is calculated;
    `problems` says where the rest can't be and why, such as a row still to be filled in.
    Copy the calculated cells into the draft. A signing checkpoint verifies them again
    against its own revision pins, and refuses values that differ."""
    user = caller(request)
    entry = _entry(request, ref, draft=True)
    owner = services.owner_of(entry)
    require(user, Action.PROJECT_EDIT, owner)
    blocks = [
        notebook_document.block(block.model_dump(mode="json"), public=False)
        for block in payload.blocks
    ]
    notebook_references.resolve_body(user, owner.pk, blocks)
    try:
        notebooks.validate_body(blocks)
    except ValueError as error:
        raise _invalid(Invalid(problems_of("blocks", error))) from None
    problems: list[NotebookWorkingProblem] = []
    try:
        notebook_working.prepare(user, owner, entry.type, blocks, preview=True)
    except RowProblems as error:
        # What a table holds while it's written: answered, not refused, so the rows that
        # can be are calculated.
        problems = [
            NotebookWorkingProblem(
                pointer=f"#/blocks/{where}",
                detail=issue.detail,
                kind=WorkingProblemKind(issue.kind or WorkingProblemKind.CALCULATION_FAULT),
            )
            for where, issues in error.problems.items()
            for issue in issues
        ]
    return {"blocks": _blocks(blocks), "problems": problems}


@router.post(
    "/notebook-entries/{ref}/file-blocks",
    response=NotebookDraftOut,
    summary="Attach or replace a project file",
    openapi_extra=preconditions.changes(),
)
@transaction.atomic
def attach_notebook_file(
    request: HttpRequest,
    ref: str,
    payload: NotebookFileAttach,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Attach an existing file ID. To upload new bytes, use the project's normal upload,
    wait for its file ID, then attach it here. Attaching never starts format triggers."""

    def attach(entry: Entity, revision: int) -> None:
        locked = Entity.objects.select_for_update(no_key=True).get(pk=entry.pk)
        edit, body, _ = notebooks.draft(locked)
        if revision != locked.revision:
            raise services.Stale(locked.revision)
        if payload.edit != edit:
            raise notebooks.StaleDraft(edit)
        if payload.block_id is None:
            if payload.caption is None:
                raise Invalid({"caption": ["Enter a caption for the new file block."]})
            body.append({"kind": "file", "file": str(payload.file), "caption": payload.caption})
        else:
            if payload.caption is not None:
                raise Invalid({"caption": ["The replacement keeps the block's existing caption."]})
            block = next(
                (
                    block
                    for block in body
                    if block["block_id"] == str(payload.block_id) and block["kind"] == "file"
                ),
                None,
            )
            if block is None:
                raise Problem(404, "No such file block in this draft.")
            block["file"] = str(payload.file)
        notebooks.autosave(
            caller(request), locked, body, revision=revision, edit=edit, reason=payload.reason
        )

    return _change(request, ref, response, if_match, attach)


@router.get(
    "/files/{file_id}/actions",
    response=Page[NotebookFileAction],
    summary="List available actions that accept a file",
)
def list_file_actions(
    request: HttpRequest,
    file_id: UUID,
    project_id: Annotated[UUID, Query(alias="project")],
    params: Query[PageParams],
) -> dict[str, Any]:
    """Return matching file parameters for actions the caller can launch in this project."""
    user = caller(request)
    target = project(user, project_id, Action.PROJECT_READ)
    file = access.shareable_files(user, target).select_related("blob").filter(pk=file_id).first()
    if file is None:
        raise Problem(404, "No such file in this project.")
    return page_sorted(
        notebook_files.actions(user, target, file),
        params,
        by=(f"file-actions:{target.pk}:{file_id}",),
        key=lambda action: (action["name"],),
    )


@router.get(
    "/notebook-entries/{ref}/file-blocks/{block_id}/entities",
    response=Page[NotebookImportedEntity],
    summary="List the records imported from a notebook block's file",
)
def list_notebook_file_entities(
    request: HttpRequest,
    ref: str,
    block_id: UUID,
    params: Query[PageParams],
    revision: Annotated[int | None, Field(ge=1)] = None,
    draft: bool = False,
) -> dict[str, Any]:
    """Read live import results for an open draft or the pins from a numbered revision."""
    user = caller(request)
    entry = _entry(request, ref, draft=draft)
    if draft and revision is not None:
        raise Problem(
            422,
            "Choose a revision or the draft.",
            errors=[
                {"parameter": "revision", "detail": "Omit the revision when requesting the draft."}
            ],
        )
    if revision is not None and revision > entry.revision:
        raise Problem(404, "No such notebook revision.")
    if draft:
        edit, body, _ = notebooks.draft(entry)
        scope = f"draft:{edit}"
    else:
        number = revision or entry.revision
        body = notebook_references.body_at(entry, number)
        scope = f"revision:{number}"
    block = next(
        (block for block in body if block["block_id"] == str(block_id) and block["kind"] == "file"),
        None,
    )
    if block is None:
        raise Problem(404, "No such notebook file block.")
    file_id = UUID(str(block["file"]))
    if not access.readable_files(user).filter(pk=file_id).exists():
        raise Problem(404, "No such notebook file block.")
    pins = block.get("file_records")
    if pins is None or (draft and not entry.locked):
        if not draft and (revision is not None or entry.locked):
            pins = []
        else:
            live = notebook_files.records(user, services.owner_of(entry), file_id)
            found = page(live.select_related("entry"), params)
            found["items"] = [
                {
                    **notebook_document.public_pin(notebook_references.record_pin(record)),
                    "hrid": record.hrid,
                    "type": record.type,
                }
                for record in found["items"]
            ]
            return found
    records = notebook_references.targets(user, {UUID(pin["record_id"]) for pin in pins})
    return page_sorted(
        (
            {**notebook_document.public_pin(pin), "hrid": record.hrid, "type": record.type}
            for pin in pins
            if (record := records.get(UUID(pin["record_id"]))) is not None
        ),
        params,
        by=(f"notebook-file-records:{entry.pk}:{block_id}:{scope}",),
        key=lambda pin: (pin["entity_id"],),
    )


@router.get(
    "/notebook-entries/{ref}/file-blocks/{block_id}/versions",
    response=Page[NotebookFileVersion],
    summary="List the files a notebook file block has held",
)
def list_notebook_file_versions(
    request: HttpRequest, ref: str, block_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """Newest first: the file it holds in the saved draft, then each it held before it was
    replaced. Each comes with the draft edit and first numbered revision that kept it."""
    user = caller(request)
    entry = _entry(request, ref, draft=True)
    found = notebook_files.versions(user, entry, block_id)
    if not found:
        raise Problem(404, "No such notebook file block.")
    shown = page_sorted(
        enumerate(found),
        params,
        by=(f"notebook-file-versions:{entry.pk}:{block_id}:{found[0]['edit']}",),
        key=lambda pair: (pair[0],),
    )
    shown["items"] = [version for _, version in shown["items"]]
    return shown


@router.get(
    "/entities/{ref}/notebook-file-sources",
    response=Page[NotebookFileSource],
    summary="List the notebook file blocks that supplied an imported record",
)
def list_notebook_file_sources(
    request: HttpRequest, ref: str, params: Query[PageParams]
) -> dict[str, Any]:
    user = caller(request)
    record = resolve.find(user, ref)
    return page_sorted(
        notebook_files.backlinks(user, record),
        params,
        by=(f"notebook-file-sources:{record.pk}",),
        key=lambda source: (str(source["entry_id"]), source["block_id"], source["file_id"]),
    )


@router.post(
    "/notebook-entries/{ref}/result-tables/check",
    response=NotebookCaptureOut,
    summary="Check result table cells without saving",
)
def check_notebook_result_table(
    request: HttpRequest, ref: str, payload: NotebookCaptureCheckIn
) -> dict[str, Any]:
    """Check unsaved cells using the same conversion, field and record rules as submission.
    Send all rows to check for duplicates across the table. Problems name the row ID and
    column position. A null column identifies a problem that belongs to the whole row."""
    entity = _entry(request, ref, draft=True)
    try:
        return notebook_capture.check(
            caller(request),
            entity,
            payload.table.model_dump(mode="json"),
            payload.block_id,
        )
    except Invalid as error:
        raise _invalid(error) from None


@router.get(
    "/notebook-entries/{ref}/result-tables/columns",
    response=NotebookResultColumnsOut,
    summary="List fields and input units for a result table",
)
def get_notebook_result_columns(request: HttpRequest, ref: str, type: str) -> dict[str, Any]:
    """Fields the selected type can take from table cells, including reference targets,
    choices and suggested input units. A field with why_not cannot be selected."""
    user = caller(request)
    entity = _entry(request, ref, draft=True)
    project = services.owner_of(entity)
    require(user, Action.PROJECT_EDIT, project)
    if not mapping.is_type(type) or shape(type).entity_type.is_lab_list:
        raise _invalid(Invalid({"type": ["Choose a concrete record type."]}))
    require(user, access.edit_action(type), project)
    return {"type": type, "fields": field_targets(type)}


@router.get(
    "/notebook-entries/{ref}/result-tables/{block_id}",
    response=NotebookCaptureOut,
    summary="Read a saved result table's submission status",
)
def get_notebook_result_table(request: HttpRequest, ref: str, block_id: UUID) -> dict[str, Any]:
    """Find the submission and result revisions after reopening the draft. Pending
    rows have not been captured. Use the check operation to see current problems."""
    return notebook_capture.status(caller(request), _entry(request, ref, draft=True), block_id)


@router.post(
    "/notebook-entries/{ref}/result-tables/{block_id}/submit",
    response=NotebookCaptureOut,
    summary="Submit or resume a notebook result table",
    openapi_extra=preconditions.changes(tagged=False),
)
def submit_notebook_result_table(
    request: HttpRequest,
    ref: str,
    block_id: UUID,
    payload: NotebookCaptureSubmitIn,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Submit the saved table. Each successful row makes a record and keeps its exact
    result revision for review. If some rows fail, correct the pending rows in the draft
    and submit the new edit with a new Idempotency-Key. Already submitted
    rows keep their records. A completed submission can be replayed with its original
    key and preconditions. Correct a submitted value through the record's API."""
    entity = _entry(request, ref, draft=True)
    try:
        return notebook_capture.submit(
            caller(request),
            entity,
            block_id,
            revision=preconditions.expected(if_match),
            edit=payload.edit,
            reason=payload.reason.strip(),
        )
    except services.Stale as error:
        raise preconditions.stale_revision(error.current) from None
    except Invalid as error:
        raise _invalid(error) from None


@router.get(
    "/entities/{ref}/notebook-source",
    response=NotebookCaptureSource,
    summary="Read a captured record's source notebook row",
)
def get_notebook_result_source(request: HttpRequest, ref: str) -> dict[str, Any]:
    """Locate the entry, edit, block and row that produced this record, when the caller
    can read the source notebook's owning project."""
    user = caller(request)
    return notebook_capture.source(user, resolve.find(user, ref))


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
    revision before signing. A signing checkpoint also pins embedded records."""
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


_PREVIEW_FIELDS = frozenset(
    {"bool", "date", "datetime", "decimal", "enum", "float", "int", "quantity", "string"}
)


def _reference_files(user: User, ids: set[UUID]) -> dict[UUID, dict[str, Any]]:
    return (
        {
            pk: {"id": pk, "name": name, "media_type": media, "size": size}
            for pk, name, media, size in access.readable_files(user)
            .filter(pk__in=ids)
            .values_list("pk", "name", "media_type", "blob__size")
        }
        if ids
        else {}
    )


def _resolve_references(user: User, blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not blocks:
        return []
    ids = {UUID(block["record_id"]) for block in blocks}
    records = notebook_references.targets(user, ids)
    # Keyed by position: a text block can mention several targets.
    wanted = {}
    for key, block in enumerate(blocks):
        if record := records.get(UUID(block["record_id"])):
            revision = block.get("record_revision") or record.revision
            entry_revision = block.get("entry_revision")
            if entry_revision is None and record.entry is not None:
                entry_revision = record.entry.revision
            wanted[key] = (record, revision, entry_revision)
    versions = services.values_and_entries_at(list(wanted.values()))
    values_at = {key: values for key, (values, _) in zip(wanted, versions, strict=True)}
    attachments = {
        key: ids_in(shape(wanted[key][0].type).fields(), values_at[key])["file"]
        for key, block in enumerate(blocks)
        if block["kind"] == "record" and key in wanted
    }
    files = _reference_files(
        user, (ids - records.keys()) | {pk for found in attachments.values() for pk in found}
    )
    runs = notebook_references.run_documents(user, ids - records.keys() - files.keys())
    snapshots = NotebookRunSnapshot.objects.in_bulk(
        {block["run_snapshot"] for block in blocks if block.get("run_snapshot")}
    )
    resolved = []
    for key, block in enumerate(blocks):
        target_id = UUID(block["record_id"])
        pinned = block.get("record_revision") is not None
        target = None
        if key in wanted:
            record, revision, entry_revision = wanted[key]
            fields = shape(record.type).fields()
            shown = {name: to_json(fields[name], value) for name, value in values_at[key].items()}
            previews = (
                [
                    {
                        "field": name,
                        "label": field.label or name,
                        "value": shown[name],
                        "unit": field.unit,
                    }
                    for name, field in fields.items()
                    if field.type in _PREVIEW_FIELDS and shown.get(name) is not None
                ]
                if block["kind"] == "record"
                else []
            )
            target = {
                "id": target_id,
                "hrid": record.hrid,
                "type": record.type,
                "title": resolve.title(record, shown),
                "revision": revision,
                "entry_revision": entry_revision,
                "pinned": pinned,
                "newer_version_available": pinned
                and (
                    record.revision > revision
                    or (
                        entry_revision is not None
                        and record.entry is not None
                        and record.entry.revision > entry_revision
                    )
                ),
                "values": previews[:12],
                "files": [files[pk] for pk in sorted(attachments.get(key, ())) if pk in files],
            }
        elif file := files.get(target_id):
            target = {
                "id": target_id,
                "type": "file",
                "title": file["name"],
                "revision": 1,
                "pinned": pinned,
                "files": [file] if block["kind"] == "record" else [],
            }
        elif run := runs.get(target_id):
            digest = block.get("run_snapshot")
            snapshot = snapshots.get(digest)
            valid = snapshot is not None and (
                notebook_references.run_digest(snapshot.content) == digest
                and snapshot.content["pk"] == str(target_id)
            )
            if digest is None or valid:
                shown_run = snapshot.content if valid and snapshot is not None else run
                record_block = block["kind"] == "record"
                target = {
                    "id": target_id,
                    "hrid": shown_run["hrid"],
                    "type": "run",
                    "title": shown_run["action"],
                    "run_snapshot": digest,
                    "pinned": valid,
                    "newer_version_available": valid
                    and (notebook_references.run_digest(run) != digest),
                    "values": [
                        {"field": k, "label": label, "value": shown_run[k], "unit": None}
                        for k, label in (
                            ("status", "Status"),
                            ("started_at", "Started"),
                            ("finished_at", "Finished"),
                        )
                        if record_block and shown_run[k] is not None
                    ],
                    "files": [
                        {**artifact, "artifact": True}
                        for artifact in shown_run["artifact_metadata"]
                    ]
                    if record_block
                    else [],
                }
        resolved.append(
            {
                "block_id": block["block_id"],
                "kind": "entity" if block["kind"] == "record" else block["kind"],
                "entity_id": target_id,
                "target": target,
            }
        )
    return resolved


@router.get(
    "/notebook-entries/{ref}/references",
    response=Page[NotebookReferenceOut],
    summary="Resolve the record references in a notebook document",
)
def notebook_references_out(
    request: HttpRequest,
    ref: str,
    response: HttpResponse,
    params: Query[PageParams],
    revision: Annotated[int | None, Field(ge=1)] = None,
    draft: bool = False,
) -> dict[str, Any]:
    """Resolve the latest numbered revision, a specific revision, or the saved draft.
    Each target and attached file is checked against the caller's current access."""
    entry = _entry(request, ref, draft=draft)
    if draft and revision is not None:
        raise Problem(
            422,
            "Choose a revision or the draft.",
            errors=[
                {"parameter": "revision", "detail": "Omit the revision when requesting the draft."}
            ],
        )
    if draft:
        edit, body, _ = notebooks.draft(entry)
        document = f"draft:{edit}"
        if (
            not entry.locked
            and notebook_references.has_blocks(body)
            and not notebook_references.current_checkpoints([entry])
        ):
            body = [
                {k: v for k, v in block.items() if k not in notebook_references.PIN_FIELDS}
                for block in body
            ]
    else:
        number = entry.revision if revision is None else revision
        if number > entry.revision:
            raise Problem(404, "No such notebook revision.")
        body = notebook_references.body_at(entry, number)
        document = f"revision:{number}"
    found = page_sorted(
        enumerate(notebook_references.references(body)),
        params,
        by=(f"notebook-references:{entry.pk}:{document}",),
        key=lambda pair: (pair[0],),
    )
    found["items"] = _resolve_references(caller(request), [block for _, block in found["items"]])
    response["Cache-Control"] = "private, no-store"
    return found


@router.get(
    "/notebook-references/{entity_id}/mentioned-in",
    response=Page[NotebookMentionOut],
    summary="List notebook entries mentioning a record or file",
)
def list_notebook_mentions(
    request: HttpRequest, entity_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """List readable entries whose latest checkpoint mentions or embeds this target."""
    user = caller(request)
    if not (
        access.readable(user).filter(pk=entity_id).exists()
        or access.readable_files(user).filter(pk=entity_id).exists()
        or visible_runs(user).filter(pk=entity_id).exists()
    ):
        raise Problem(404, "No such record or file.")
    return mentioned_in(user, entity_id, params)


def mentioned_in(user: User, record_id: UUID, params: PageParams) -> dict[str, Any]:
    """The entries the user can read whose latest checkpoint mentions or embeds a target:
    in its text, as a mention block or as a record block. The caller checks the target."""
    # A text block's mentions are found through the prose index (migration 0015).
    blocks = NotebookEntry_body.objects.filter(
        Q(record_id=str(record_id)) | Q(kind="prose", prose__contains=[{"mention": str(record_id)}])
    ).values("entity_id")
    entries = access.visible_of(user, NotebookEntry).filter(pk__in=blocks)
    return page(entries, params)


@router.get(
    "/notebook-entries/{ref}/used-by",
    response=Page[NotebookUsedByOut],
    summary="List the later notebook entries that used what an entry made",
)
def list_notebook_used_by(
    request: HttpRequest, ref: str, params: Query[PageParams]
) -> dict[str, Any]:
    """The entries you can read that used a record this entry's result tables or file
    blocks made, or a record made from one: by mentioning it, showing it as a record block,
    naming it in a working table, drawing on it in their lineage or making a record from
    it in a result table. Each lists the entry's records it used."""
    user = caller(request)
    return used_by(user, _entry(request, ref), params)


USED_SHOWN = 5


def used_by(user: User, entry: Entity, params: PageParams) -> dict[str, Any]:
    """The entries that used what ``entry`` made, as `list_notebook_used_by` reads them."""
    using = notebook_used_by.used_by(user, entry)
    found = page(access.visible_of(user, NotebookEntry).filter(pk__in=list(using)), params)
    wanted = {record for other in found["items"] for record in using[other.pk][:USED_SHOWN]}
    records = list(Entity.objects.filter(pk__in=wanted))
    values = services.current_values_of(records)
    named = {
        record.pk: {
            "id": record.pk,
            "hrid": record.hrid,
            "title": resolve.title(record, values[record.pk]),
        }
        for record in records
    }
    found["items"] = [
        {
            "id": other.pk,
            "hrid": other.hrid,
            "title": other.title,
            "revision": other.revision,
            "used": [named[pk] for pk in using[other.pk][:USED_SHOWN] if pk in named],
            "used_count": len(using[other.pk]),
        }
        for other in found["items"]
    ]
    return found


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
                "entry_kind": entry.entry_kind,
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
                found is not None and found.signed
            )
        out[entry.pk] = {"review": state, "review_label": label, "signed": signed}
    return out


def _notebook_project(request: HttpRequest, project_id: UUID) -> Any:  # noqa: ANN401 - Project
    return project(caller(request), project_id, Action.PROJECT_READ)


def _entries_in(target: Project, filters: NotebookEntryFilters) -> QuerySet[Entity]:
    # Use the owning project's index to pick notebook IDs. The notebook-specific
    # columns are looked up by those keys, without scanning notebook rows elsewhere.
    entries = Entity.objects.filter(
        owner_project=target,
        type__in=sorted(subtypes(notebooks.ENTRY)),
        purged_at__isnull=True,
        archived_at__isnull=not filters.archived,
    )
    notebook = NotebookEntry.objects.filter(pk=OuterRef("pk"))
    if filters.entry_kind is not None:
        of_kind = notebook.filter(entry_kind=filters.entry_kind).values("pk")[:1]
        entries = entries.filter(pk=Subquery(of_kind))
    latest = NotebookEdit.objects.filter(entity=OuterRef("pk")).order_by("-sequence")
    revised = Revision.objects.filter(entity_id=OuterRef("pk")).order_by("-number")
    return entries.annotate(
        title=Subquery(notebook.values("title")[:1]),
        entry_kind=Subquery(notebook.values("entry_kind")[:1]),
        review=Subquery(notebook.values("review")[:1]),
        part_of_id=Subquery(notebook.values("part_of_id")[:1]),
        saved_at=Subquery(latest.values("created_at")[:1]),
        saver=Subquery(latest.values("user")[:1]),
        last_revision=Subquery(latest.values("revision")[:1]),
        has_edits=Subquery(latest.values("sequence")[:1]),
        reviser=Subquery(revised.values("user")[:1]),
        # An autosave, a checkpoint, or a change to the record itself (renamed, signed).
        edited_at=F("notebooklastedit__edited_at"),
    )


_RECENT = ("-edited_at", "-pk")
_ENTRY_WINDOW = 128


def _recent_keys(
    project_id: UUID, archived: bool, entries: QuerySet[Entity], params: PageParams, count: int
) -> list[UUID]:
    """Seek the project index and check eligibility before cutting the page."""
    order = RecordOrder("edited_at", descending=True)
    eligible = entries.filter(pk=OuterRef("entity_id")).values("pk")[:1]
    recent = (
        NotebookLastEdit.objects.filter(project_id=project_id, archived=archived)
        .alias(id=F("pk"), eligible=Subquery(eligible))
        .filter(eligible__isnull=False)
    )
    if params.cursor:
        at, key = cursor_values(params.cursor, _RECENT)
        recent = recent.filter(order.past(datetime.fromisoformat(at), UUID(key)))
    return list(recent.order_by(*order.columns()).values_list("pk", flat=True)[:count])


def _entry_page(
    user: User,
    project_id: UUID,
    filters: NotebookEntryFilters,
    entries: QuerySet[Entity],
    params: PageParams,
) -> dict[str, Any]:
    """Check a page of recent keys first. Only a short page needs matches
    outside it. Both selections and the returned details share one snapshot."""
    text = filters.q.strip()
    count = params.limit + 1
    # A text window includes spare keys so an occasional miss can still
    # fill the page and its look-ahead without searching the whole project.
    window = max(_ENTRY_WINDOW, count) if text else count
    recent = _recent_keys(project_id, filters.archived, entries, params, window)
    keys = recent
    if text and recent:

        def matches(ids: set[UUID] | None) -> Q:
            titles = NotebookEntry.objects.filter(pk=OuterRef("pk"), title__icontains=text)
            documents = notebook_search.matching(user, text, project=project_id, ids=ids)
            return (
                Q(hrid__icontains=text)
                | Q(pk=Subquery(titles.values("pk")[:1]))
                | Q(pk__in=documents.values("pk"))
            )

        first = entries.filter(access.by_ids(recent), matches(set(recent)))
        keys = list(first.values_list("pk", flat=True))
        if len(recent) == window and len(keys) < count:
            rest = entries.exclude(pk__in=recent).filter(matches(None))
            keys.extend(_recent_keys(project_id, filters.archived, rest, params, count - len(keys)))
    return page_by(entries.filter(access.by_ids(keys)), params, by=_RECENT)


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

    user = caller(request)
    target = _notebook_project(request, project_id)
    with _searching(consistent=True), access.projects_read_now(user):
        # The entry whose whole ID was typed first, then the most recently edited.
        result = named_first(
            _entries_in(target, filters).select_related("created_by"),
            filters,
            entity_search.named_by(filters.q),
            lambda found, params: _entry_page(user, target.pk, filters, found, params),
        )
        entries = result["items"]
        matches = notebook_search.previews(user, filters.q, entries, project=target.pk)
    amendments = notebook_amendments.chains(user, entries)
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
                "entry_kind": entry.entry_kind,
                "type": entry.type,
                "revision": entry.revision,
                **reviews[entry.pk],
                "archived": entry.archived_at is not None,
                "part_of": entry.part_of_id,
                "amendment_chain": amendments.get(entry.pk),
                "locked": entry.locked,
                "created_by": entry.created_by,
                "created_at": entry.created_at,
                "checkpointed_at": entry.updated_at,
                "edited_at": entry.edited_at,
                "edited_by": editors.get(editor(entry)),
                "pending": pending,
                "notebook_matches": matches.get(entry.pk, []),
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
    request: HttpRequest,
    ref: str,
    number: int,
    project_id: Annotated[UUID, Query(alias="project")],
    section_date: date,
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
        "included": sorted(
            {"entity" if row["kind"] == "record" else row["kind"] for row in copy.body}
        )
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
        saved = _start_in_folder(
            user,
            target,
            payload.folder,
            lambda owner: notebooks.start_from(user, source, number, owner, payload.start()),
        )
    except Invalid as error:
        raise _invalid(error) from None
    return _started(user, saved, response)


@router.get(
    "/projects/{project_id}/notebook/result-columns",
    response=NotebookResultColumnsOut,
    summary="List fields and input units for a template's result table",
)
def get_project_result_columns(request: HttpRequest, project_id: UUID, type: str) -> dict[str, Any]:
    """Fields a result table of the type can take from cells, for a notebook template the
    project keeps: a template has no entry to ask. A field with why_not cannot be selected."""
    project(caller(request), project_id, Action.PROJECT_EDIT)
    if not mapping.is_type(type) or shape(type).entity_type.is_lab_list:
        raise _invalid(Invalid({"type": ["Choose a concrete record type."]}))
    return {"type": type, "fields": field_targets(type)}
