"""Moves: one deployment's work going to another, project by project (ADR 0380).

``/moves`` are this deployment's work moving out: read-only until an Org Admin ends or
abandons the move. ``/move-imports`` are another deployment's work moving in.
"""

import base64
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from django.http import HttpRequest
from ninja import Field, Query, Router, Schema
from ninja.responses import Status

from iki_server.api.bundles import ExportOut, ImportOut, PeopleMappingIn, PeopleMappingOut
from iki_server.api.common import caller, require, team
from iki_server.api.files import PartOut, _invalid, _storage
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page, PersonRef
from iki_server.bundles import moves
from iki_server.bundles.models import (
    BundleImport,
    Move,
    MoveProject,
    OutgoingMove,
    OutgoingMoveProject,
)
from iki_server.files import services as files
from iki_server.org.permissions import Action, can
from iki_server.org.services import Refused

router = Router(tags=["moves"])


# --- Where it's from ---------------------------------------------------------------------------


class MoveStartIn(RequestBody):
    reason: str = Field(
        min_length=1,
        max_length=2000,
        description="Why the work moves: the move, its bundles and the audit log keep it.",
    )


class OutgoingProjectOut(Schema):
    id: UUID = Field(alias="project_id")
    name: str
    slug: str
    export: ExportOut = Field(description="Its whole-project bundle (ADR 0378).")

    @staticmethod
    def resolve_name(row: OutgoingMoveProject) -> str:
        return row.project.name

    @staticmethod
    def resolve_slug(row: OutgoingMoveProject) -> str:
        return row.project.slug


class SkippedProject(Schema):
    id: UUID
    name: str
    why: Literal["sample"]


class OutgoingMoveOut(Schema):
    id: UUID
    state: Literal["exporting", "ready", "failed", "ended", "abandoned"]
    reason: str
    read_only_reason: str = Field(
        description="What read-only mode says while the move is under way."
    )
    error: str = Field(description="Why a bundle couldn't be written, if one couldn't.")
    started_by: PersonRef
    started_at: datetime
    sealed_at: datetime | None = Field(
        description="When every bundle was written and the manifest signed."
    )
    projects: list[OutgoingProjectOut]
    skipped: list[SkippedProject] = Field(description="Projects that stay here: samples.")
    finished_by: PersonRef | None = Field(description="Who ended or abandoned it.")
    finished_at: datetime | None
    finish_reason: str
    receipt: dict[str, Any] = Field(
        description="What the other deployment reported it applied, when the move ended."
    )

    @staticmethod
    def resolve_projects(move: OutgoingMove) -> list[OutgoingMoveProject]:
        return list(
            move.projects.select_related(
                "project__team", "export__project", "export__requested_by"
            ).order_by("project__name")
        )


class SignedManifestOut(Schema):
    manifest: str = Field(description="move.json, as signed.")
    signature: str = Field(description="Its Ed25519 signature, in base64: move.json.sig.")


class MoveEndIn(RequestBody):
    reason: str = Field(min_length=1, max_length=2000)
    receipt: dict[str, Any] = Field(
        description="The receipt the deployment it moved to gives once every project is "
        "applied (GET /move-imports/{id}/receipt there)."
    )


class MoveAbandonIn(RequestBody):
    reason: str = Field(min_length=1, max_length=2000)


def _outgoing(request: HttpRequest, move_id: UUID) -> OutgoingMove:
    me = caller(request)
    found = OutgoingMove.objects.select_related("started_by", "finished_by").filter(pk=move_id)
    move = found.first()
    if move is None or not can(me, Action.ORG_MANAGE):
        raise Problem(404, "No such move, or it isn't yours to see.")
    return move


def _refusal(error: Refused) -> Exception:
    if error.field:
        return _invalid(error)
    return Problem(409, str(error), code="refused")


@router.post("/moves", response={202: OutgoingMoveOut}, summary="Start moving this deployment")
def start_move(request: HttpRequest, payload: MoveStartIn) -> Status[OutgoingMove]:
    """Puts this deployment in read-only mode, naming the move, and writes a whole-project
    bundle of each project but samples in the background (202). Once they're all written,
    the move's manifest is signed: read the move until it's ready. Needs an Org Admin who
    is the Admin of every project, and a token's admin scope."""
    me = caller(request)
    require(me, Action.ORG_MANAGE)
    _storage()
    try:
        move = moves.start(me, reason=payload.reason)
    except Refused as error:
        raise _refusal(error) from None
    return Status(202, _outgoing(request, move.pk))


@router.get("/moves", response=Page[OutgoingMoveOut], summary="This deployment's moves")
def list_moves(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    """Newest first."""
    require(caller(request), Action.ORG_MANAGE)
    found = OutgoingMove.objects.select_related("started_by", "finished_by")
    return page(found, params, newest_first=True)


@router.get("/moves/{move_id}", response=OutgoingMoveOut, summary="A move from here")
def get_move(request: HttpRequest, move_id: UUID) -> OutgoingMove:
    return _outgoing(request, move_id)


@router.get(
    "/moves/{move_id}/manifest", response=SignedManifestOut, summary="A move's signed manifest"
)
def move_manifest(request: HttpRequest, move_id: UUID) -> dict[str, str]:
    """move.json and its signature, once every bundle is written: they go with the bundles
    to the deployment the work moves to."""
    move = _outgoing(request, move_id)
    try:
        manifest, signature = moves.signed_manifest(move)
    except Refused as error:
        raise Problem(409, str(error), code="refused") from None
    return {"manifest": manifest.decode(), "signature": base64.b64encode(signature).decode()}


@router.post("/moves/{move_id}/end", response=OutgoingMoveOut, summary="End a move")
def end_move(request: HttpRequest, move_id: UUID, payload: MoveEndIn) -> OutgoingMove:
    """Once the deployment it moved to applied every project, as its receipt says: this one
    leaves read-only mode. Allowed while it's read-only, which is how that ends."""
    move = _outgoing(request, move_id)
    try:
        moves.end(caller(request), move, reason=payload.reason, receipt=payload.receipt)
    except Refused as error:
        raise _refusal(error) from None
    return _outgoing(request, move_id)


@router.post("/moves/{move_id}/abandon", response=OutgoingMoveOut, summary="Abandon a move")
def abandon_move(request: HttpRequest, move_id: UUID, payload: MoveAbandonIn) -> OutgoingMove:
    """This deployment leaves read-only mode and keeps its work. Allowed while it's
    read-only, which is how that ends."""
    move = _outgoing(request, move_id)
    try:
        moves.abandon(caller(request), move, reason=payload.reason)
    except Refused as error:
        raise _refusal(error) from None
    return _outgoing(request, move_id)


# --- Where it goes -----------------------------------------------------------------------------


class MoveImportIn(RequestBody):
    manifest: str = Field(max_length=16 * 1024 * 1024, description="move.json, as signed.")
    signature: str = Field(max_length=200, description="move.json.sig, in base64.")
    team: UUID = Field(description="The team its new projects are made in.")
    names: dict[str, str] = Field(
        default_factory=dict,
        description="New names for its projects here, by their slug there: for a name the "
        "team has already.",
    )
    people_mapping: PeopleMappingIn | None = Field(
        None,
        description="The reviewed email mapping (ADR 0382) of the source's people to people "
        "here: one for all its projects, which each project's import has.",
    )


class MoveSource(Schema):
    deployment_id: UUID
    deployment: str = Field(description="Its environment's name, which others may share.")
    label: str = Field(description="The deployment as people know it.")
    url: str
    started_by: dict[str, str]
    reason: str
    created_at: datetime


class MovingProject(Schema):
    id: UUID
    name: str
    slug: str


class MoveImportProjectOut(Schema):
    regulated_source: bool = Field(
        description="The source requires regulated corrections. "
        "Applying the move keeps this protection here."
    )

    @staticmethod
    def resolve_regulated_source(row: MoveProject) -> bool:
        return moves.regulated_source(row)

    source_project: UUID = Field(description="Its ID where it's from.")
    name: str = Field(description="Its name where it's from.")
    slug: str
    group: int = Field(description="Projects of one group are applied together.")
    depends_on: list[UUID] = Field(
        description="The move's projects it refers to, by their IDs there."
    )
    project: MovingProject = Field(description="The project here it goes into.")
    state: Literal["pending", "applied", "failed"]
    why: str = Field(description="Why it stopped, or what it waits for.")
    applied_at: datetime | None
    bundle_import: ImportOut | None = Field(
        alias="bundle_import",
        description="Its import: read its plan, people and entities there (/imports/{id}).",
    )


class MoveImportOut(Schema):
    id: UUID = Field(description="The move's ID, the same where it's from.")
    state: Literal["importing", "review", "applying", "complete", "stopped", "abandoned"]
    source: MoveSource
    team: MovingProject
    requested_by: PersonRef
    people_mapping: PeopleMappingOut | None = Field(
        description="The reviewed email mapping of its people, one for all its projects, if "
        "it has one."
    )
    plan: str | None = Field(
        description="Once every project not applied is planned: what applying confirms "
        "they were reviewed as. Give it back to apply them."
    )
    projects: list[MoveImportProjectOut]
    applied_by: PersonRef | None
    reason: str
    created_at: datetime
    completed_at: datetime | None

    @staticmethod
    def resolve_state(move: Move) -> str:
        return moves.state_of(move)

    @staticmethod
    def resolve_source(move: Move) -> dict[str, Any]:
        return dict(move.source)

    @staticmethod
    def resolve_people_mapping(move: Move) -> dict[str, Any] | None:
        return move.people_mapping or None

    @staticmethod
    def resolve_plan(move: Move) -> str | None:
        return moves.token(move)

    @staticmethod
    def resolve_projects(move: Move) -> list[MoveProject]:
        return list(
            move.projects.select_related(
                "project",
                "bundle_import__upload",
                "bundle_import__requested_by",
                "bundle_import__applied_by",
            )
        )


class MoveUploadOut(Schema):
    bundle_import: UUID = Field(description="The import whose archive is to be sent.")
    source_project: UUID
    file: str = Field(description="The archive's file name, as the manifest gives it.")
    sha256: str
    size: int
    parts: list[PartOut]


class MoveImportStartedOut(MoveImportOut):
    uploads: list[MoveUploadOut] = Field(
        description="The archives to send, each in parts, as an upload's; then complete each "
        "import (POST /imports/{id}/complete)."
    )


class MoveApplyIn(RequestBody):
    plan: str = Field(
        min_length=64, max_length=64, description="The move's plan, as you reviewed it."
    )
    reason: str = Field(min_length=1, max_length=2000)


def _incoming(request: HttpRequest, move_id: UUID) -> Move:
    me = caller(request)
    move = Move.objects.select_related("team", "requested_by", "applied_by").filter(pk=move_id)
    found = move.first()
    if found is None or not can(me, Action.ORG_MANAGE):
        raise Problem(404, "No such move, or it isn't yours to see.")
    return found


def _started(request: HttpRequest, received: moves.Received) -> Any:  # noqa: ANN401 - a Move
    move = _incoming(request, received.move.pk)
    rows = {r.bundle_import_id: r for r in MoveProject.objects.filter(move=move)}
    uploads = []
    for made in received.uploading:
        made = BundleImport.objects.select_related("upload").get(pk=made.pk)
        row = rows[made.pk]
        uploads.append(
            {
                "bundle_import": made.pk,
                "source_project": row.source_project,
                "file": made.upload.name,
                "sha256": made.sha256,
                "size": made.size,
                "parts": files.parts(made.upload),
            }
        )
    move.uploads = uploads  # type: ignore[attr-defined]
    return move


@router.post(
    "/move-imports",
    response={201: MoveImportStartedOut, 200: MoveImportStartedOut},
    summary="Import a move from another deployment",
)
def import_move(request: HttpRequest, payload: MoveImportIn) -> Status[Any]:
    """Checks the manifest's signature with the key this deployment trusts for where it's
    from (IKI_BUNDLE_TRUSTED_KEYS), makes a project for each of its projects in the team (or
    finds the one an earlier import of it went into), and starts an import of each bundle
    (201). Send each archive's parts, then complete each import: each is planned. Importing
    the same manifest again resumes it (200). Needs an Org Admin, a member of the team, and a
    token's admin scope."""
    me = caller(request)
    require(me, Action.ORG_MANAGE)
    _storage()
    target = team(me, payload.team, Action.PROJECT_CREATE)
    move_id = _move_id(payload.manifest)
    resumed = move_id is not None and Move.objects.filter(pk=move_id).exists()
    try:
        received = moves.receive(
            me,
            manifest=payload.manifest.encode(),
            signature=payload.signature,
            team=target,
            names=payload.names,
            people_mapping=payload.people_mapping.dict() if payload.people_mapping else None,
        )
    except Refused as error:
        raise _refusal(error) from None
    return Status(200 if resumed else 201, _started(request, received))


def _move_id(manifest: str) -> UUID | None:
    """The move a manifest names, if it names one: :func:`moves.receive` checks the rest."""
    import json

    try:
        return UUID(json.loads(manifest).get("id"))
    except (ValueError, AttributeError, TypeError):
        return None


@router.get("/move-imports", response=Page[MoveImportOut], summary="Moves from other deployments")
def list_move_imports(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    """Newest first."""
    require(caller(request), Action.ORG_MANAGE)
    found = Move.objects.select_related("team", "requested_by", "applied_by")
    return page(found, params, newest_first=True)


@router.get("/move-imports/{move_id}", response=MoveImportOut, summary="A move here")
def get_move_import(request: HttpRequest, move_id: UUID) -> Move:
    """Where each of its projects stands, with its import and plan."""
    return _incoming(request, move_id)


@router.post("/move-imports/{move_id}/apply", response={202: MoveImportOut}, summary="Apply a move")
def apply_move_import(request: HttpRequest, move_id: UUID, payload: MoveApplyIn) -> Status[Move]:
    """Applies its projects' plans as reviewed, in the manifest's order, each all or
    nothing, and a group of projects that refer to each other together (202). One that
    stops stops what needs it, not the rest. If a plan changed since the review, nothing is
    applied (409, ``stale_plan``)."""
    move = _incoming(request, move_id)
    try:
        moves.apply(caller(request), move, reason=payload.reason, reviewed=payload.plan)
    except moves.StaleReview as error:
        raise Problem(409, str(error), code="stale_plan") from None
    except Refused as error:
        raise _refusal(error) from None
    return Status(202, _incoming(request, move_id))


@router.put(
    "/move-imports/{move_id}/people-mapping",
    response={202: MoveImportOut},
    summary="Say who a move's people are here",
)
def set_move_people_mapping(
    request: HttpRequest, move_id: UUID, payload: PeopleMappingIn
) -> Status[Move]:
    """Gives the move a reviewed email mapping (ADR 0382), replacing any it had: one for all
    its projects. Each project's import not applied yet is planned again with it (202), so
    the move's ``plan`` changes: review the plans again before applying them."""
    move = _incoming(request, move_id)
    try:
        moves.set_mapping(caller(request), move, payload.csv, name=payload.name)
    except Refused as error:
        raise _refusal(error) from None
    return Status(202, _incoming(request, move_id))


@router.delete(
    "/move-imports/{move_id}/people-mapping",
    response={202: MoveImportOut},
    summary="Take away a move's email mapping",
)
def remove_move_people_mapping(request: HttpRequest, move_id: UUID) -> Status[Move]:
    """Plans each project's import not applied yet again without one (202)."""
    move = _incoming(request, move_id)
    try:
        moves.set_mapping(caller(request), move, None)
    except Refused as error:
        raise _refusal(error) from None
    return Status(202, _incoming(request, move_id))


@router.post(
    "/move-imports/{move_id}/retry",
    response=MoveImportStartedOut,
    summary="Plan a move's projects again",
)
def retry_move_import(request: HttpRequest, move_id: UUID) -> Any:  # noqa: ANN401 - a Move
    """Plans again each project not applied; one whose archive didn't arrive, or was refused,
    gets a new import, whose archive is to be sent again. What's applied stays."""
    move = _incoming(request, move_id)
    _storage()
    try:
        received = moves.retry(caller(request), move)
    except Refused as error:
        raise _refusal(error) from None
    return _started(request, received)


@router.post(
    "/move-imports/{move_id}/abandon",
    response=MoveImportOut,
    summary="Stop importing a move",
)
def abandon_move_import(request: HttpRequest, move_id: UUID, payload: MoveAbandonIn) -> Move:
    """Discards the imports of its projects not applied. What's applied stays, as the record
    of it."""
    move = _incoming(request, move_id)
    try:
        moves.abandon_here(caller(request), move, reason=payload.reason)
    except Refused as error:
        raise _refusal(error) from None
    return _incoming(request, move_id)


class ReceiptProject(Schema):
    source_project: UUID
    sha256: str
    project: UUID
    bundle_import: UUID | None = Field(alias="import")
    applied_at: datetime | None


class MoveReceiptOut(Schema):
    kind: Literal["MoveReceipt"]
    move: UUID
    source_deployment: UUID
    target: dict[str, str]
    complete: bool
    completed_at: datetime | None
    projects: list[ReceiptProject]


@router.get(
    "/move-imports/{move_id}/receipt",
    response=dict[str, Any],
    summary="What this deployment applied of a move",
)
def move_receipt(request: HttpRequest, move_id: UUID) -> dict[str, Any]:
    """For the deployment it's from to end the move with, once every project is applied."""
    return moves.receipt(_incoming(request, move_id))


__all__ = ["router"]
_ = (PageParams, MoveReceiptOut)
