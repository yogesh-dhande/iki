"""Notebook protocols, their publication schedule, and recorded runs."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema, Status
from pydantic import field_serializer

from iki_plugin_iki__core.models import NotebookProtocol
from iki_server.api import preconditions
from iki_server.api.common import caller, project, require
from iki_server.api.entities import ChangeReasons, CreatedOut, _created, _invalid
from iki_server.api.inputs import RequestBody
from iki_server.api.notebook_document import public_pin
from iki_server.api.notebook_library import NotebookSharing
from iki_server.api.notebooks import (
    NotebookBlock,
    NotebookOriginPin,
    NotebookStartFromIn,
    NotebookStartOut,
    ProtocolBlock,
    _blocks,
    _entry,
    _start_in_folder,
    _started,
)
from iki_server.api.pagination import PageParams, page
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page
from iki_server.entities import (
    access,
    corrections,
    notebook_library,
    notebooks,
    protocols,
    registry,
    resolve,
    services,
    states,
)
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid, to_json
from iki_server.org import permissions
from iki_server.org.permissions import Action

router = Router(tags=["notebook protocols"])

VersionLabel = Annotated[str, Field(min_length=1, max_length=100)]
Reason = Annotated[str, Field(max_length=2000)]


class NotebookProtocolPatch(RequestBody):
    reason: Reason | None = None
    title: str | None = Field(None, min_length=1, max_length=200)
    sharing: NotebookSharing | None = Field(
        None, description="Replace sharing. Null restricts access to the owning project."
    )


class NotebookProtocolOut(Schema):
    correction_reason_required: bool = False
    edit_reason_required: bool = False
    id: UUID
    hrid: str
    title: str
    revision: int
    archived_at: datetime | None
    owner_project: UUID
    sharing: NotebookSharing | None = Field(
        description="The sharing settings. Available in the owning project."
    )


class ProtocolVersionIn(RequestBody):
    version: VersionLabel = Field(description="The version identifier, unique within this method.")
    effective_from: date = Field(
        description="The UTC date when the approved and published method can start being used."
    )
    body: list[ProtocolBlock] = Field(
        max_length=200, description="Ordered method blocks. Omit block IDs for new blocks."
    )


class NotebookProtocolIn(RequestBody):
    project: UUID
    title: str = Field(min_length=1, max_length=200)
    sharing: NotebookSharing | None = None
    first_version: ProtocolVersionIn = Field(
        description="The draft of its first version, made with it: its identifier, the date "
        "it takes effect and its method, which can be empty and written later."
    )


class ProtocolVersionPatch(RequestBody):
    version: VersionLabel | None = None
    effective_from: date | None = None
    body: list[ProtocolBlock] | None = Field(
        None, max_length=200, description="Replace the entire ordered body. Keep known block IDs."
    )
    reason: Reason = Field(
        "",
        description="Required for corrections in a regulated project "
        "and edits to a reopened version.",
    )


class ProtocolPublicationIn(RequestBody):
    state: Literal["published", "withdrawn"] = Field(
        description="Publish a signed version, or permanently withdraw a publication."
    )
    reason: Reason = Field("", description="Required when withdrawing a version.")


class ProtocolVersionSummary(Schema):
    correction_reason_required: bool = False
    edit_reason_required: bool = False
    id: UUID
    hrid: str
    revision: int
    protocol: UUID
    version: str
    effective_from: date
    archived_at: datetime | None
    review: str
    publication: Literal["unpublished", "published", "withdrawn"]
    startable: bool = Field(
        description="Whether this is the current effective version and can start entries."
    )


class ProtocolVersionOut(ProtocolVersionSummary):
    review_procedure: str
    review_flow: str
    approval_revision: int | None = Field(
        description="The revision of the final authorship or approval signature. Entries pin it."
    )
    body: list[ProtocolBlock]


class NotebookProtocolCreatedOut(Schema):
    protocol: NotebookProtocolOut
    first_version: ProtocolVersionSummary = Field(
        description="Its first version's draft, which follows the project's protocol approval."
    )


class ProtocolStepIn(RequestBody):
    status: protocols.Outcome
    reason: Reason = Field(
        "",
        description="Required for a deviation, skip, regulated correction, reopened entry "
        "or pending signature.",
    )
    performed: Reason = Field("", description="Required for a deviation. What was done instead.")


class ProtocolStepOut(Schema):
    block_id: UUID = Field(description="The step's block ID in the pinned protocol document.")
    entry_block_id: UUID | None = Field(description="The ID of its corresponding block in the run.")
    required: bool
    status: Literal["pending", "done", "done_with_deviation", "skipped"]
    by: UUID | None = Field(description="Who recorded the latest outcome.")
    at: datetime | None = Field(description="When Iki recorded the latest outcome.")
    reason: str | None
    performed: str | None = None

    @field_serializer(
        "at", return_type=Annotated[str, Field(json_schema_extra={"format": "date-time"})] | None
    )
    def serialize_at(self, value: datetime | None) -> str | None:
        # The response is compared with the signed record, including subsecond precision.
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z") if value else None


class ProtocolSourceOut(Schema):
    id: UUID
    hrid: str
    version: str
    revision: int
    effective_from: date
    body: list[ProtocolBlock]
    newer_version_note: str | None = Field(
        description="A plain note if a later version has been published, including a scheduled one."
    )


class ProtocolRunAddition(Schema):
    block: NotebookBlock
    after_step: UUID | None = Field(description="The preceding published step's ID, if present.")
    before_step: UUID | None = Field(description="The following published step's ID, if present.")


class ProtocolRunDifference(Schema):
    deviations: list[ProtocolStepOut]
    skipped: list[ProtocolStepOut]
    additions: list[ProtocolRunAddition]


class ProtocolRunOut(Schema):
    can: ChangeReasons = Field(
        default_factory=lambda: ChangeReasons.model_validate({}),
        description="Reasons required for changes to the current entry.",
    )
    id: UUID
    revision: int
    protocol: ProtocolSourceOut | None = Field(
        description="The immutable protocol pin, or null for an entry started without a protocol."
    )
    template_start: NotebookOriginPin | None = Field(
        description="The template edition used when starting this entry, if any."
    )
    no_established_method_reason: str | None = Field(
        description="The saved reason for writing a newly developed method in the entry."
    )
    steps: list[ProtocolStepOut]
    differences: ProtocolRunDifference


@contextmanager
def _change_errors() -> Iterator[None]:
    try:
        yield
    except Invalid as error:
        raise _invalid(error) from None
    except services.Stale as error:
        raise preconditions.stale_revision(error.current) from None
    except PermissionDenied as error:
        raise Problem(403, str(error) or None) from None


def _typed(request: HttpRequest, ref: str, kind: str) -> Entity:
    entity = resolve.find(caller(request), ref)
    if not registry.is_a(entity.type, kind):
        raise Problem(404, "No such notebook protocol or version.")
    return entity


def _reason_flags(rule: corrections.Reasons) -> dict[str, bool]:
    return {
        "correction_reason_required": rule.regulated_data,
        "edit_reason_required": rule.reopened or rule.pending,
    }


def _family_out(
    family: NotebookProtocol, *, show_sharing: bool, rule: corrections.Reasons | None = None
) -> dict[str, Any]:
    return {
        **(_reason_flags(rule or corrections.rules([family])[family.pk]) if show_sharing else {}),
        "id": family.pk,
        "hrid": family.hrid,
        "title": family.title,
        "revision": family.revision,
        "archived_at": family.archived_at,
        "owner_project": family.owner_project_id,
        "sharing": (family.sharing or notebook_library.PRIVATE) if show_sharing else None,
    }


def _catalogued_family(request: HttpRequest, ref: str, project_id: UUID | None) -> NotebookProtocol:
    user = caller(request)
    if project_id is None:
        found = notebook_library.named(access.visible_of(user, NotebookProtocol), ref)
    else:
        target = project(user, project_id, Action.PROJECT_READ)
        found = notebook_library.named(protocols.catalogue(target), ref)
    if found is None:
        raise Problem(404, "No such notebook protocol.")
    return found


@router.get("/notebook-protocols", response=Page[NotebookProtocolOut], summary="List protocols")
def list_notebook_protocols(
    request: HttpRequest,
    project_id: Annotated[UUID, Query(alias="project")],
    params: Query[PageParams],
) -> dict[str, Any]:
    """List the project's protocols and the active protocols shared with it."""
    user = caller(request)
    target = project(user, project_id, Action.PROJECT_READ)
    result = page(protocols.catalogue(target), params)
    rules = corrections.rules([row for row in result["items"] if row.owner_project_id == target.pk])
    result["items"] = [
        _family_out(row, show_sharing=row.pk in rules, rule=rules.get(row.pk))
        for row in result["items"]
    ]
    return result


@router.post(
    "/notebook-protocols",
    response={201: NotebookProtocolCreatedOut},
    summary="Create a protocol with its first version",
)
def create_notebook_protocol(
    request: HttpRequest, payload: NotebookProtocolIn, response: HttpResponse
) -> Status[dict[str, Any]]:
    """Create the method's catalogue record and its first version's draft, together: if
    either is refused, neither is made. The draft follows the project's chosen protocol
    approval; without one, it's refused (409 `procedure_not_chosen`) and a project Admin
    chooses one in its starters."""
    user = caller(request)
    owner = project(user, payload.project, Action.PROJECT_EDIT)
    with _change_errors():
        family, first = protocols.create(
            user,
            owner,
            payload.model_dump(mode="json", exclude={"project", "first_version"}),
            payload.first_version.model_dump(mode="json", exclude_none=True),
        )
    stored = NotebookProtocol.objects.get(pk=family.entity.pk)
    version = Entity.objects.get(pk=first.entity.pk)
    values = services.values_at(version, version.revision)
    response["Location"] = f"/api/v1/notebook-protocols/{stored.pk}"
    return Status(
        201,
        {
            "protocol": _family_out(stored, show_sharing=True),
            "first_version": _summary(version, values, None),
        },
    )


@router.get(
    "/notebook-protocols/{ref}",
    response=NotebookProtocolOut,
    summary="Read a notebook protocol",
    openapi_extra=preconditions.reads(),
)
def get_notebook_protocol(
    request: HttpRequest,
    ref: str,
    response: HttpResponse,
    project_id: Annotated[UUID | None, Query(alias="project")] = None,
) -> dict[str, Any]:
    """Read a catalogue record. Supply the receiving project to read a shared protocol."""
    entity = _catalogued_family(request, ref, project_id)
    preconditions.tagged(response, entity.revision)
    return _family_out(entity, show_sharing=project_id in (None, entity.owner_project_id))


@router.patch(
    "/notebook-protocols/{ref}",
    response=NotebookProtocolOut,
    summary="Edit protocol sharing or title",
    openapi_extra=preconditions.changes(),
)
def edit_notebook_protocol(
    request: HttpRequest,
    ref: str,
    payload: NotebookProtocolPatch,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Change the owning project's catalogue title or sharing permissions."""
    user = caller(request)
    entity = _typed(request, ref, protocols.PROTOCOL)
    require(user, Action.PROJECT_EDIT, services.owner_of(entity))
    with _change_errors():
        saved = services.update(
            user,
            entity,
            payload.model_dump(mode="json", exclude_unset=True, exclude={"reason"}),
            expected_revision=preconditions.expected(if_match),
            reason=payload.reason or "",
        )
    stored = NotebookProtocol.objects.get(pk=saved.entity.pk)
    preconditions.tagged(response, stored.revision)
    return _family_out(stored, show_sharing=True)


def _summary(
    entity: Entity,
    values: dict[str, Any],
    current: UUID | None,
    rule: corrections.Reasons | None = None,
) -> dict[str, Any]:
    return {
        **_reason_flags(rule or corrections.rules([entity])[entity.pk]),
        "id": entity.pk,
        "hrid": entity.hrid,
        "revision": entity.revision,
        "archived_at": entity.archived_at,
        **{
            k: values[k] for k in ("protocol", "version", "effective_from", "review", "publication")
        },
        "startable": (
            current == entity.pk
            and entity.archived_at is None
            and values["publication"] == "published"
            and protocols.approval_revision(entity, values) is not None
        ),
    }


@router.get(
    "/notebook-protocols/{ref}/versions",
    response=Page[ProtocolVersionSummary],
    summary="List a protocol's versions",
)
def list_notebook_protocol_versions(
    request: HttpRequest,
    ref: str,
    params: Query[PageParams],
    project_id: Annotated[UUID | None, Query(alias="project")] = None,
) -> dict[str, Any]:
    """List versions for the owning project, or the current effective publication for
    a receiving project supplied as `project`."""
    family = _catalogued_family(request, ref, project_id)
    user = caller(request)
    current = (
        protocols.current_version(family.pk, family.owner_project_id)
        if family.archived_at is None
        else None
    )
    rows = protocols.versions(family.pk, family.owner_project_id)
    if permissions.can(user, Action.PROJECT_READ, services.owner_of(family)):
        rows = rows.filter(pk__in=access.visible(user).values("pk"))
    elif current is not None:
        rows = rows.filter(pk=current, publication="published", archived_at__isnull=True)
    else:
        rows = rows.none()
    result = page(rows, params, newest_first=True)
    records = result["items"]
    values = services.current_values_of(records)
    rules = corrections.rules(records)
    result["items"] = [
        _summary(record, values[record.pk], current, rules[record.pk]) for record in records
    ]
    return result


@router.post(
    "/notebook-protocols/{ref}/versions",
    response={201: CreatedOut},
    summary="Draft a protocol version",
)
def create_notebook_protocol_version(
    request: HttpRequest, ref: str, payload: ProtocolVersionIn, response: HttpResponse
) -> Any:  # noqa: ANN401 - _created's status response
    """Draft a method under the project's pinned review procedure for NotebookProtocolVersion.
    Use the entity's signature flow for research authorship or independent approval.
    Publish the signed version separately."""
    family = _typed(request, ref, protocols.PROTOCOL)
    owner = services.owner_of(family)
    user = caller(request)
    require(user, Action.PROJECT_EDIT, owner)
    with _change_errors():
        saved = services.create(
            user,
            protocols.VERSION,
            owner,
            {**payload.model_dump(mode="json", exclude_none=True), "protocol": str(family.pk)},
        )
    return _created(user, saved, response)


def _version(entity: Entity, response: HttpResponse) -> dict[str, Any]:
    values = services.values_at(entity, entity.revision)
    family = NotebookProtocol.objects.filter(
        pk=values["protocol"],
        owner_project_id=entity.owner_project_id,
        archived_at__isnull=True,
        purged_at__isnull=True,
    ).first()
    current = (
        protocols.current_version(family.pk, family.owner_project_id)
        if family is not None
        else None
    )
    preconditions.tagged(response, entity.revision)
    response["Cache-Control"] = "private, no-store"
    return {
        **_summary(entity, values, current),
        "body": _blocks(to_json(notebooks.body_field(), values[notebooks.BODY])),
        "approval_revision": protocols.approval_revision(entity, values),
        "review_procedure": values["review_procedure"],
        "review_flow": values["review_flow"],
    }


@router.get(
    "/notebook-protocol-versions/{ref}",
    response=ProtocolVersionOut,
    summary="Read a protocol version",
    openapi_extra=preconditions.reads(),
)
def get_notebook_protocol_version(
    request: HttpRequest,
    ref: str,
    response: HttpResponse,
    project_id: Annotated[UUID | None, Query(alias="project")] = None,
) -> dict[str, Any]:
    """Read the method and its publication status. Supply the receiving project to read
    a shared effective version. The owner can read review transitions and history."""
    if project_id is None:
        entity = _typed(request, ref, protocols.VERSION)
    else:
        user = caller(request)
        target = project(user, project_id, Action.PROJECT_READ)
        shared = protocols.visible_version(user, ref, target)
        if shared is None:
            raise Problem(404, "No such notebook protocol version.")
        entity = shared
    return _version(entity, response)


@router.patch(
    "/notebook-protocol-versions/{ref}",
    response=ProtocolVersionOut,
    summary="Edit a protocol draft",
    openapi_extra=preconditions.changes(),
)
def edit_notebook_protocol_version(
    request: HttpRequest,
    ref: str,
    payload: ProtocolVersionPatch,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Edit the draft's identifier, date or method blocks. The signed method is locked."""
    entity = _typed(request, ref, protocols.VERSION)
    user = caller(request)
    require(user, Action.PROJECT_EDIT, services.owner_of(entity))
    with _change_errors():
        saved = services.update(
            user,
            entity,
            payload.model_dump(mode="json", exclude_unset=True, exclude={"reason"}),
            expected_revision=preconditions.expected(if_match),
            reason=payload.reason,
        )
    return _version(Entity.objects.get(pk=saved.entity.pk), response)


@router.post(
    "/notebook-protocol-versions/{ref}/publication",
    response=ProtocolVersionOut,
    summary="Publish or withdraw a protocol version",
    openapi_extra=preconditions.changes(),
)
def set_notebook_protocol_publication(
    request: HttpRequest,
    ref: str,
    payload: ProtocolPublicationIn,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Requires the Protocol publisher role. Publish only after signed approval.
    Successors take effect after their predecessors. Withdrawal requires a reason and
    prevents new starts without changing any entry already pinned to the version."""
    entity = _typed(request, ref, protocols.VERSION)
    with _change_errors():
        change = states.set_state(
            caller(request),
            entity,
            protocols.PUBLICATION,
            payload.state,
            expected_revision=preconditions.expected(if_match),
            reason=payload.reason,
        )
    entity.revision = change.number
    return _version(entity, response)


@router.post(
    "/notebook-protocol-versions/{ref}/start-from",
    response={201: NotebookStartOut},
    summary="Start a notebook entry from an effective protocol",
)
def start_notebook_from_protocol(
    request: HttpRequest, ref: str, payload: NotebookStartFromIn, response: HttpResponse
) -> Any:  # noqa: ANN401 - _created's status response
    """Start in a project with access to the selected current effective version. The
    entry pins the signed method and starts each required step as pending."""
    user = caller(request)
    target = project(user, payload.project, Action.PROJECT_EDIT)
    entity = protocols.visible_version(user, ref, target)
    if entity is None:
        raise Problem(404, "No such notebook protocol version.")
    with _change_errors():
        saved = _start_in_folder(
            user,
            target,
            payload.folder,
            lambda owner: protocols.start_run(user, entity, owner, payload.start()),
        )
    return _started(user, saved, response)


def _run(
    request: HttpRequest, entity: Entity, number: int, response: HttpResponse
) -> dict[str, Any]:
    can = corrections.rules([entity])[entity.pk].flags()
    values = services.values_at(entity, number)
    run = protocols.run_at(caller(request), entity, number, values=values)
    origin = values.get(notebooks.TEMPLATE_ORIGIN) or []
    template_start = public_pin(origin[0]) if origin else None
    preconditions.tagged(response, number)
    response["Cache-Control"] = "private, no-store"
    if run is None:
        return {
            "id": entity.pk,
            "revision": number,
            "protocol": None,
            "can": can,
            "template_start": template_start,
            "no_established_method_reason": values.get(protocols.NO_METHOD),
            "steps": [],
            "differences": {"deviations": [], "skipped": [], "additions": []},
        }
    return {
        "id": entity.pk,
        "revision": number,
        "can": can,
        "protocol": {
            "id": run.source.pk,
            "hrid": run.source.hrid,
            "version": run.version,
            "revision": run.revision,
            "effective_from": run.effective_from,
            "body": _blocks(run.body),
            "newer_version_note": (
                "A newer protocol version has been published." if run.newer_version_exists else None
            ),
        },
        "template_start": template_start,
        "no_established_method_reason": None,
        "steps": run.steps,
        "differences": {
            "deviations": [step for step in run.steps if step["status"] == "done_with_deviation"],
            "skipped": [step for step in run.steps if step["status"] == "skipped"],
            "additions": [{**row, "block": _blocks([row["block"]])[0]} for row in run.additions],
        },
    }


@router.get(
    "/notebook-entries/{ref}/protocol-run",
    response=ProtocolRunOut,
    summary="Read the pinned protocol and step outcomes",
    openapi_extra=preconditions.reads(),
)
def get_notebook_protocol_run(
    request: HttpRequest,
    ref: str,
    response: HttpResponse,
    revision: Annotated[int | None, Field(ge=1)] = None,
) -> dict[str, Any]:
    """Read the method this entry started from and its outcomes at the current or a given
    entry revision, with deviations, skips and additions around the published steps.
    Each outcome names the pinned and copied block IDs. An experiment without an
    established method sets no_established_method_reason in its entity values and
    writes the method in its body. This endpoint reads that reason at the requested
    revision. Use the current ETag to record outcomes."""
    entity = _entry(request, ref)
    if (
        revision is not None
        and not Revision.objects.filter(entity=entity, number=revision).exists()
    ):
        raise Problem(404, "No such notebook entry revision.")
    return _run(request, entity, entity.revision if revision is None else revision, response)


@router.put(
    "/notebook-entries/{ref}/protocol-run/steps/{block_id}",
    response=ProtocolRunOut,
    summary="Record a protocol step outcome",
    openapi_extra=preconditions.changes(),
)
def record_notebook_protocol_step(
    request: HttpRequest,
    ref: str,
    block_id: UUID,
    payload: ProtocolStepIn,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Record done, done with a deviation, or skipped against a published step ID.
    Iki records the caller and time. Deviations require substitute work and a reason.
    Skips require a reason. Corrections keep the previous outcome in revision history."""
    entity = _entry(request, ref)
    user = caller(request)
    require(user, Action.PROJECT_EDIT, services.owner_of(entity))
    with _change_errors():
        revision = protocols.record_step(
            user,
            entity,
            block_id,
            payload.status,
            payload.reason,
            payload.performed,
            revision=preconditions.expected(if_match),
        )
    return _run(request, entity, revision, response)


class FinishProtocolStepsIn(RequestBody):
    reason: Reason = Field(
        "",
        description="Required for a regulated correction, a reopened entry or a pending signature.",
    )


@router.post(
    "/notebook-entries/{ref}/protocol-run/finish-steps",
    response=ProtocolRunOut,
    summary="Mark the remaining required protocol steps done",
    openapi_extra=preconditions.changes(),
)
def finish_notebook_protocol_steps(
    request: HttpRequest,
    ref: str,
    payload: FinishProtocolStepsIn,
    response: HttpResponse,
    if_match: IfMatch = None,
) -> dict[str, Any]:
    """Record every pending required step as done in one revision under the caller's name."""
    entity = _entry(request, ref)
    user = caller(request)
    with _change_errors():
        revision = protocols.finish_steps(
            user, entity, revision=preconditions.expected(if_match), reason=payload.reason
        )
    return _run(request, entity, revision, response)
