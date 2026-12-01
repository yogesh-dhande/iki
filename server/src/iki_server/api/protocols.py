"""Notebook protocols, their publication schedule, and recorded runs."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from ninja import Field, Query, Router, Schema
from pydantic import field_serializer

from iki_plugin_iki__core.models import NotebookProtocol
from iki_server.api import preconditions
from iki_server.api.common import caller, project, require
from iki_server.api.entities import CreatedOut, _created, _find, _invalid
from iki_server.api.notebooks import NotebookStartFromIn, ProtocolBlock, _blocks, _Closed, _entry
from iki_server.api.pagination import PageParams, page
from iki_server.api.preconditions import IfMatch
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page
from iki_server.entities import access, folders, notebooks, protocols, registry, services, states
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Invalid, to_json
from iki_server.org.permissions import Action

router = Router(tags=["notebook protocols"])

VersionLabel = Annotated[str, Field(min_length=1, max_length=100)]
Reason = Annotated[str, Field(max_length=2000)]


class NotebookProtocolIn(_Closed):
    project: UUID
    title: str = Field(min_length=1, max_length=200)


class NotebookProtocolOut(Schema):
    id: UUID
    hrid: str
    title: str
    revision: int
    archived_at: datetime | None


class ProtocolVersionIn(_Closed):
    version: VersionLabel = Field(description="The version identifier, unique within this method.")
    effective_from: date = Field(
        description="The UTC date when the approved and published method can start being used."
    )
    body: list[ProtocolBlock] = Field(
        max_length=200, description="Ordered method blocks. Omit block IDs for new blocks."
    )


class ProtocolVersionPatch(_Closed):
    version: VersionLabel | None = None
    effective_from: date | None = None
    body: list[ProtocolBlock] | None = Field(
        None, max_length=200, description="Replace the entire ordered body. Keep known block IDs."
    )
    reason: Reason = Field("", description="Required when editing a reopened version.")


class ProtocolPublicationIn(_Closed):
    state: Literal["published", "withdrawn"] = Field(
        description="Publish a signed version, or permanently withdraw a publication."
    )
    reason: Reason = Field("", description="Required when withdrawing a version.")


class ProtocolVersionSummary(Schema):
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
        description="The revision recording approval. Entries pin this revision."
    )
    body: list[ProtocolBlock]


class ProtocolStepIn(_Closed):
    status: Literal["done", "skipped"]
    reason: Reason = Field("", description="Required when skipping a required step.")


class ProtocolStepOut(Schema):
    block_id: UUID = Field(description="The step's block ID in the pinned protocol document.")
    required: bool
    status: Literal["pending", "done", "skipped"]
    by: UUID | None = Field(description="Who recorded the latest outcome.")
    at: datetime | None = Field(description="When Iki recorded the latest outcome.")
    reason: str | None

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


class ProtocolRunOut(Schema):
    id: UUID
    revision: int
    protocol: ProtocolSourceOut | None = Field(
        description="The immutable protocol pin, or null for an entry started without a protocol."
    )
    steps: list[ProtocolStepOut]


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
    entity = _find(caller(request), ref)
    if not registry.is_a(entity.type, kind):
        raise Problem(404, "No such notebook protocol or version.")
    return entity


@router.get("/notebook-protocols", response=Page[NotebookProtocolOut], summary="List protocols")
def list_notebook_protocols(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    """List the protocols owned by a project you can read, including archived protocols."""
    user = caller(request)
    owner = project(user, project_id, Action.PROJECT_READ)
    return page(
        access.visible_of(user, NotebookProtocol).filter(owner_project=owner),
        params,
    )


@router.post("/notebook-protocols", response={201: CreatedOut}, summary="Create a protocol")
def create_notebook_protocol(
    request: HttpRequest, payload: NotebookProtocolIn, response: HttpResponse
) -> Any:  # noqa: ANN401 - _created's status response
    """Create the method's catalogue record. Add a version to write the method itself."""
    user = caller(request)
    owner = project(user, payload.project, Action.PROJECT_EDIT)
    with _change_errors():
        saved = services.create(user, protocols.PROTOCOL, owner, {"title": payload.title})
    return _created(user, saved, response)


def _summary(entity: Entity, values: dict[str, Any], current: UUID | None) -> dict[str, Any]:
    return {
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
            and values["review"] == "approved"
            and protocols.approval_revision(entity) is not None
        ),
    }


@router.get(
    "/notebook-protocols/{ref}/versions",
    response=Page[ProtocolVersionSummary],
    summary="List a protocol's versions",
)
def list_notebook_protocol_versions(
    request: HttpRequest, ref: str, params: Query[PageParams]
) -> dict[str, Any]:
    """List draft, approved, published and withdrawn versions you can read. The version
    that can start an entry has startable set to true."""
    family = _typed(request, ref, protocols.PROTOCOL)
    owner = services.owner_of(family)
    user = caller(request)
    require(user, Action.PROJECT_READ, owner)
    rows = protocols.versions(family.pk, owner.pk).filter(pk__in=access.visible(user).values("pk"))
    result = page(rows, params, newest_first=True)
    current = protocols.current_version(family.pk, owner.pk) if family.archived_at is None else None
    records = result["items"]
    values = services.current_values_of(records)
    result["items"] = [_summary(record, values[record.pk], current) for record in records]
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
    Use the entity's review state and standard electronic signature flow to submit and
    approve it. Publish the approved version separately."""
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
        "approval_revision": protocols.approval_revision(entity),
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
    request: HttpRequest, ref: str, response: HttpResponse
) -> dict[str, Any]:
    """Read the version's method blocks and publication status. Use the returned ETag to
    edit or publish. The entity API also gives review transitions, history and signatures."""
    return _version(_typed(request, ref, protocols.VERSION), response)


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
    response={201: CreatedOut},
    summary="Start a notebook entry from an effective protocol",
)
def start_notebook_from_protocol(
    request: HttpRequest, ref: str, payload: NotebookStartFromIn, response: HttpResponse
) -> Any:  # noqa: ANN401 - _created's status response
    """Start in the protocol's own project from the selected current effective version.
    The entry pins the approval revision, copies the method with fresh block IDs, and
    starts each protocol step as pending. Use the protocol run API to record outcomes."""
    user = caller(request)
    entity = _typed(request, ref, protocols.VERSION)
    target = project(user, payload.project, Action.PROJECT_EDIT)
    with _change_errors(), transaction.atomic():
        if payload.folder is not None:
            # Take the organization lock before creating the record and its project link.
            target = folders.lock_for_edit(user, target)
            folders.get(target, payload.folder)
        saved = protocols.start_from(
            user,
            entity,
            target,
            title=payload.title,
            section_date=payload.section_date,
            type_name=payload.type,
            part_of=payload.part_of,
        )
        if payload.folder is not None:
            folders.change_placements(user, target, [saved.entity.pk], None, payload.folder)
    return _created(user, saved, response)


def _run(
    request: HttpRequest, entity: Entity, number: int, response: HttpResponse
) -> dict[str, Any]:
    run = protocols.run_at(caller(request), entity, number)
    preconditions.tagged(response, number)
    response["Cache-Control"] = "private, no-store"
    if run is None:
        return {"id": entity.pk, "revision": number, "protocol": None, "steps": []}
    return {
        "id": entity.pk,
        "revision": number,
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
        "steps": run.steps,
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
    entry revision. Step IDs refer to the pinned method, even if the copied body was
    edited. For a current run, use the ETag to record a step."""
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
    """Record done or skipped against a pinned step ID. Iki records the caller and time.
    Skipping a required step needs a reason. Every required step needs an outcome before
    the entry can be signed. A correction keeps the previous outcome in revision history."""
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
            revision=preconditions.expected(if_match),
        )
    return _run(request, entity, revision, response)
